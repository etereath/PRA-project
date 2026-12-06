"""Claim-bound Jincheng acquisition using the existing Runtime ledgers."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal

from app.adapters.jincheng_order import JinchengOrderReadOnlyAdapter
from app.adapters.jincheng_products import JinchengProduct, audit_for_runtime
from app.adapters.mayi_huatuan_uia import UiaProductList, UiaProductRow, UiaProductScan, _uia_digest
from app.automation_models import AutomationRunOutcome
from app.enums import AutomationRunStatus
from app.repositories.automation_repository import validate_live_automation_claim_in_transaction
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.automation import LISTING_STATUS_SCAN, ONLINE_PULSE, ORDER_SCAN
from app.services.master_data_management import MasterDataManagementService
from app.services.order_observation import JINCHENG_ORDER_PLATFORM as PLATFORM, OrderObservationImporter
from app.services.product_observation import (
    ProductObservationBatchInput,
    ProductObservationImporter,
    ProductObservationInput,
    ProductObservationMappingContext,
    listing_snapshot_to_observation_batch,
)
from app.services.runtime_master_data import RuntimeMasterDataProvider
from app.services.shadowbot_queue import _atomic_write, read_checked_queue_json
from app.services.shadowbot_listing_action_contract import (
    build_listing_action_request,
    compute_listing_result_hash,
)
from app.services.shadowbot_listing_sync import (
    import_listing_sync_result,
    mapping_source_version,
    mark_listing_sync_ack,
    prepare_listing_sync_batch,
)
from app.services.uia_listing_runtime import UiaListingHandlers, _event


def reconcile_source_results(ctx, db_path):
    """Find the archived batch by its receipt, or the still-unarchived worker result."""
    paths, request = ctx.worker.paths, ctx.request
    if db_path.is_file():
        with closing(SQLiteRuntimeRepository(db_path).connect_read()) as db:
            if ctx.version == 5:
                receipt = db.execute(
                    "SELECT execution_attempt_id,result_sha256 FROM shadowbot_listing_result_receipts "
                    "WHERE result_id=? AND batch_id=?",
                    (request["source_result_id"], request["batch_id"]),
                ).fetchone()
            else:
                receipt = db.execute(
                    "SELECT r.execution_attempt_id,r.result_sha256 FROM shadowbot_commit_result_receipts r "
                    "JOIN shadowbot_commit_batch_items i ON r.batch_id=i.batch_id "
                    "WHERE i.operation_id=? AND i.item_execution_attempt_id=?",
                    (request["operation_id"], request["source_execution_attempt_id"]),
                ).fetchone()
        if receipt:
            attempt, digest = receipt
            if not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*", attempt):
                raise ValueError("RECONCILE_SOURCE_MISMATCH")
            filename = attempt + ".result.json"
            path = paths.archive / attempt / filename
            result, data = read_checked_queue_json(path if path.is_file() else paths.results / filename)
            if hashlib.sha256(data).hexdigest() != digest.removeprefix("sha256:"):
                raise ValueError("RECONCILE_SOURCE_MISMATCH")
            yield result
            return
    for path in paths.results.glob("*.result.json"):
        yield read_checked_queue_json(path)[0]


class _PlatformLocator(RuntimeMasterDataProvider):
    """Scope the legacy no-argument prepare hook to the WP-03 platform locator."""

    def ensure_shadowbot_locator(self, path):
        return super().ensure_shadowbot_locator(path, platform_name=PLATFORM)


def import_jincheng_mapping(runtime, capture, *, identity_digest, internal_sku, actor, idempotency_key):
    """Import one operator-selected SKU; rebuilding the locator is safe to retry."""
    audit = audit_for_runtime(capture.rows, runtime.db_path)
    matches = [row for row, (key, unique) in zip(capture.rows, audit) if unique and key == identity_digest]
    if capture.status != "COMPLETE" or not capture.end_marker_verified or len(matches) != 1:
        raise ValueError("JINCHENG_IDENTITY_UNPROVEN")
    row = matches[0]
    provider = _PlatformLocator(runtime)
    sku = internal_sku.strip().upper()
    for record in provider.mapping_snapshot().mappings.records:
        if (
            record.platform_name == PLATFORM
            and record.mapping_status.value == "VERIFIED"
            and record.internal_sku == sku
            and record.platform_product_identity_digest != identity_digest
        ):
            raise ValueError("JINCHENG_SKU_ALREADY_MAPPED")
    components = row.identity["components"]
    MasterDataManagementService(runtime).create_mapping(
        mapping_id="JC-" + identity_digest[7:],
        platform_name=PLATFORM,
        account_id="jincheng",
        platform_product_identity=row.identity,
        platform_product_name=components["platform_product_name"],
        grade=components["grade"] + "级",
        mapping_status="VERIFIED",
        internal_sku=sku,
        actor=actor,
        idempotency_key=idempotency_key,
    )
    return provider.ensure_shadowbot_locator(runtime.db_path.with_suffix(".json"))


def _read_products(mode):
    from app.uia_process import collect_jincheng_scan

    return collect_jincheng_scan(mode, "今日送货" if mode == "light" else "")


def _decode_rows(products):
    return tuple(
        JinchengProduct(
            raw["name"],
            raw["grade"],
            raw["specification"],
            raw["stems_per_bunch"],
            raw["listing_state"],
            raw["sold_out_badge"],
            raw["available_bunches"],
            Decimal(raw["display_price"]),
            tuple((k, Decimal(v)) for k, v in raw["named_prices"].items()),
        )
        for raw in products["rows"]
    )


class JinchengRuntime:
    def __init__(self, runtime, *, product_reader=_read_products, order_reader=None):
        self.runtime = runtime
        self.master_data = _PlatformLocator(runtime)
        self.product_reader = product_reader
        self.order_reader = order_reader

    def handlers(self):
        return {ONLINE_PULSE: self.observe, LISTING_STATUS_SCAN: self.observe, ORDER_SCAN: self.closing}

    def observe(self, run, context):
        if (
            run != context.claim.run
            or run.platform_name != PLATFORM
            or run.job_type not in {ONLINE_PULSE, LISTING_STATUS_SCAN}
        ):
            raise ValueError("JINCHENG_RUN_SCOPE_MISMATCH")
        full = run.job_type == LISTING_STATUS_SCAN
        mode = "full" if full else "light"
        kind = "JINCHENG_PRODUCT_CAPTURED"
        mapping = self.master_data.mapping_snapshot()
        if mapping.authority_mode != "DB_AUTHORITY":
            raise ValueError("JINCHENG_RUNTIME_MAPPING_REQUIRED")
        capture = _event(self.runtime, context, kind)
        if capture is None:
            capture = self.product_reader(mode)
            if (
                capture["mode"] != mode
                or capture["workbench_start"] is not True
                or capture["workbench_end"] is not True
                or capture["status"] not in {"PARTIAL", "SUCCESS"}
            ):
                raise ValueError("JINCHENG_CAPTURE_SCOPE_UNCONFIRMED")
            products = capture["sections"]["products"]
            rows = _decode_rows(products)
            audit = audit_for_runtime(rows, self.runtime.db_path)
            cards = [
                {
                    **raw,
                    "identity": row.identity if key else None,
                    "unique": unique,
                    "supply_price": str(row.supply_price),
                }
                for raw, row, (key, unique) in zip(products["rows"], rows, audit)
            ]
            capture = _event(
                self.runtime,
                context,
                kind,
                {
                    "mode": mode,
                    "round_status": capture["status"],
                    "products": {**products, "rows": cards},
                    "started": capture["scan_started_at"],
                    "completed": capture["scan_completed_at"],
                    "mapping_sha256": mapping.mapping_snapshot_sha256,
                },
            )
        started, completed = (datetime.fromisoformat(capture[k]) for k in ("started", "completed"))
        if (
            capture["mode"] != mode
            or started > completed
            or any(
                context.operational_time.classify(t).platform_trade_date != run.platform_trade_date
                for t in (started, completed, context.clock())
            )
        ):
            raise ValueError("JINCHENG_CAPTURE_TRADE_DAY_MISMATCH")
        products = capture["products"]
        rows = _decode_rows(products)
        audit = audit_for_runtime(rows, self.runtime.db_path)
        reason = products["reason"]
        if (
            products["status"] != "COMPLETE"
            or products["end_marker_verified"] is not True
            or not rows
            or products["observed_card_count"] != len(rows)
        ):
            reason = reason or "JINCHENG_COVERAGE_UNPROVEN"
        if not full:
            counts = dict(products["tab_counts"])
            if (counts.get("全部"), counts.get("出售中"), counts.get("已售罄")) != (
                len(rows),
                sum(r.listing_state == "ONLINE" for r in rows),
                sum(r.sold_out_badge for r in rows),
            ):
                reason = "JINCHENG_LIGHT_COUNTS_MISMATCH"
        if capture["mapping_sha256"] != mapping.mapping_snapshot_sha256:
            raise ValueError("JINCHENG_MAPPING_CHANGED")
        pages = {"online": [], "waiting": []}
        positives = []
        display_keys = set()
        for row, raw, (key, unique) in zip(rows, products["rows"], audit):
            if not unique or not raw["unique"]:
                reason = "JINCHENG_IDENTITY_UNPROVEN"
                continue
            name = row.identity["components"]["platform_product_name"]
            grade = row.identity["components"]["grade"] + "级"
            args = dict(
                platform_name=PLATFORM, platform_product_name=name, grade=grade, observed_at=completed
            )
            by_identity = mapping.mappings.resolve(**args, platform_product_identity_digest=key)
            by_display = mapping.mappings.resolve(**args)
            if row.listing_state == "PENDING_ACTIVATION":
                if full and by_identity.mapping_status.value not in {"UNMAPPED", "DISABLED"}:
                    reason = "JINCHENG_PENDING_ACTIVATION_PRESENT"
                continue
            if (
                row.listing_state not in {"ONLINE", "OFFLINE"}
                or (name, grade) in display_keys
                or by_identity != by_display
            ):
                reason = "JINCHENG_LISTING_IDENTITY_AMBIGUOUS"
                continue
            display_keys.add((name, grade))
            price = row.supply_price.quantize(Decimal("0.01"))
            online = row.listing_state == "ONLINE"
            pages["online" if online else "waiting"].append(
                UiaProductRow(name, grade, row.specification, "扎", row.available_bunches, price, completed)
            )
            if online:
                positives.append(
                    ProductObservationInput(
                        name,
                        grade,
                        completed,
                        True,
                        key,
                        price,
                        row.available_bunches,
                        "sha256:" + _uia_digest(raw),
                    )
                )
        if full and reason:
            return AutomationRunOutcome(AutomationRunStatus.PARTIAL, error_code=reason)
        importer = ProductObservationImporter(
            self.runtime,
            mappings=mapping.mappings,
            operational_time=context.operational_time,
            clock=context.clock,
        )
        if full:

            def page(label):
                return UiaProductList(
                    label,
                    None,
                    None,
                    None,
                    tuple(pages[label]),
                    "全部列表终点",
                    completed,
                    completed,
                    _uia_digest(products),
                )

            scan = UiaProductScan(started, completed, page("online"), page("waiting"), True)
            batch = self._full_batch(run, context, scan, mapping)
        else:
            batch = ProductObservationBatchInput(
                "JC-LIGHT-" + run.run_id,
                run.run_id,
                PLATFORM,
                ONLINE_PULSE,
                "PARTIAL" if reason else "ACCEPTED",
                started,
                completed,
                {"pages": ["online"]},
                not reason,
                not reason,
                tuple(positives),
                reason,
            )
        result = importer.import_batch(batch, claim=context.claim)
        reason = reason or ("JINCHENG_ROUND_PARTIAL" if capture["round_status"] == "PARTIAL" else "")
        return AutomationRunOutcome(
            AutomationRunStatus.PARTIAL if reason else AutomationRunStatus.SUCCESS,
            output_manifest_sha256=result.content_sha256,
            error_code=reason,
            event_payload={"product_observation_batch_id": result.observation_batch_id},
        )

    def _full_batch(self, run, context, scan, mapping):
        path = self.master_data.ensure_shadowbot_locator(self.runtime.db_path.with_suffix(".json"))
        locator = json.loads(path.read_text(encoding="utf-8"))
        if locator["mapping_snapshot_sha256"] != mapping.mapping_snapshot_sha256:
            raise ValueError("JINCHENG_MAPPING_CHANGED")
        kind = "JINCHENG_V5_REQUEST_PREPARED"
        request = _event(self.runtime, context, kind)
        if request is None:
            manifest = prepare_listing_sync_batch(
                self.runtime,
                batch_id="JC-FULL-" + run.run_id,
                platform_name=PLATFORM,
                mapping_path=path,
                master_data_provider=self.master_data,
            )
            request = build_listing_action_request(
                manifest,
                execution_profile="production",
                applet_uri="",
                execution_attempt_id="JC-READ-" + run.run_id,
                window_title="锦成入驻商家",
            )
            _event(self.runtime, context, kind, request)
        if request["mapping_source_version"] != mapping_source_version(path) or (
            json.loads(path.read_text(encoding="utf-8")) != locator
        ):
            raise ValueError("JINCHENG_MAPPING_CHANGED")
        context.bind_input_manifest(request["manifest_sha256"])
        with closing(self.runtime.connect_write()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            validate_live_automation_claim_in_transaction(db, context.claim, now=context.clock())
            db.execute(
                "UPDATE shadowbot_listing_action_batches SET instruction_hash=?,execution_attempt_id=? "
                "WHERE batch_id=? AND status='PREPARED'",
                (request["instruction_hash"], request["execution_attempt_id"], request["batch_id"]),
            )
        snapshot = UiaListingHandlers._snapshot(scan, request, mapping.mappings)
        result = {
            k: request[k]
            for k in (
                "contract_version",
                "action_type",
                "batch_id",
                "execution_attempt_id",
                "execution_mode",
                "manifest_sha256",
                "instruction_hash",
            )
        }
        result.update(
            schema_version="shadowbot-listing-action-batch-result-1.0",
            snapshot=snapshot,
            result_id=snapshot["result_id"],
            started_at=scan.scan_started_at.isoformat(),
            ended_at=scan.scan_completed_at.isoformat(),
            request_file_sha256="sha256:" + _uia_digest(request),
        )
        result["result_payload_sha256"] = compute_listing_result_hash(result)
        digest = _uia_digest(result)
        archive = self.runtime.db_path.parent / "uia-read-evidence" / (digest + ".json")
        if not archive.is_file():
            _atomic_write(
                archive,
                json.dumps(result, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8"),
            )
        if mapping_source_version(archive) != "sha256:" + digest:
            raise ValueError("JINCHENG_SOURCE_ARCHIVE_MISMATCH")
        summary = import_listing_sync_result(
            self.runtime,
            request=request,
            result=result,
            result_file_sha256=digest,
            source_result_path=str(archive),
            automation_claim=context.claim,
            clock=context.clock,
        )
        mark_listing_sync_ack(self.runtime, result_id=summary["result_id"], written=True)
        return listing_snapshot_to_observation_batch(
            snapshot,
            automation_run_id=run.run_id,
            source_manifest_sha256=request["manifest_sha256"],
            source_result_sha256=digest,
            operational_time=context.operational_time,
            mapping_authority=ProductObservationMappingContext(
                mapping.authority_mode,
                mapping.authority_generation,
                mapping.mapping_snapshot_sha256,
                mapping.mappings.mapping_version,
                request["mapping_source_version"],
            ),
        )

    def closing(self, run, context, *, target=None):
        if run != context.claim.run or run.platform_name != PLATFORM or run.job_type != ORDER_SCAN:
            raise ValueError("JINCHENG_RUN_SCOPE_MISMATCH")
        target = context.bind_order_scan_target_trade_date(
            target or run.platform_trade_date - timedelta(days=1)
        )
        if target >= run.platform_trade_date:
            raise ValueError("JINCHENG_HISTORICAL_DAY_REQUIRED")
        kind = "JINCHENG_ORDERS_CAPTURED"

        def read(day):
            value = _event(self.runtime, context, kind)
            if value is None:
                if self.order_reader is None:
                    from app.uia_process import collect_jincheng_scan

                    value = collect_jincheng_scan("closing", day.isoformat())
                else:
                    value = self.order_reader(day)
                _event(self.runtime, context, kind, value)
            return value

        batch = JinchengOrderReadOnlyAdapter(read, operational_time=context.operational_time).scan(
            observation_batch_id="JC-ORDER-" + run.run_id,
            automation_run_id=run.run_id,
            platform_name=PLATFORM,
            requested_platform_trade_date=target,
        )
        result = OrderObservationImporter(
            self.runtime, operational_time=context.operational_time, clock=context.clock
        ).import_batch(batch, claim=context.claim, mappings=self.master_data.mapping_snapshot().mappings)
        return AutomationRunOutcome(
            AutomationRunStatus.SUCCESS,
            output_manifest_sha256=result.content_sha256,
            event_payload={"order_observation_batch_id": result.observation_batch_id},
        )
