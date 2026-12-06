"""Import Xunmeng captures through existing fenced Runtime ledgers (P1 D4)."""
from __future__ import annotations

import hashlib
import json
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from app.adapters.mayi_huatuan_uia import UiaProductList, UiaProductRow, UiaProductScan
from app.adapters.xunmeng_order import session_order_batch
from app.adapters.xunmeng_products import PLATFORM
from app.repositories.automation_repository import (
    AutomationRepository,
    ORDER_SCAN_TARGET_SELECTED,
    validate_live_automation_claim_in_transaction,
)
from app.services.automation import LISTING_STATUS_SCAN, ONLINE_PULSE
from app.services.master_data_management import MasterDataManagementService
from app.services.operational_time import OperationalTimeService
from app.services.order_observation import OrderObservationImporter
from app.services.product_observation import (
    ProductObservationBatchInput,
    ProductObservationImporter,
    ProductObservationInput,
    ProductObservationMappingContext,
    listing_snapshot_to_observation_batch,
)
from app.services.runtime_master_data import RuntimeMasterDataProvider
from app.services.shadowbot_listing_action_contract import build_listing_action_request, compute_listing_result_hash
from app.services.shadowbot_listing_sync import import_listing_sync_result, mark_listing_sync_ack, prepare_listing_sync_batch
from app.services.uia_listing_runtime import UiaListingHandlers, _event, _plain
from app.shadowbot_contract_primitives import sha256_json


def import_product_mappings(runtime, capture, sku_by_digest, *, actor):
    """Persist explicit mappings; a later clean capture cannot reactivate a disabled identity."""
    service = MasterDataManagementService(runtime)
    existing = {r.platform_product_identity_digest: r for r in service.repository.list_mapping_records()
                if r.platform_name == PLATFORM}
    rows = {r["platform_product_identity_digest"]: r for r in capture.mapping_rows(sku_by_digest)}
    # An incomplete card may still match an already known identity.
    for digest, record in existing.items():
        parts = json.loads(record.platform_product_identity_json)["components"]
        if any(not r.identity and (r.name or r.grade) and (not r.name or r.name == record.platform_product_name)
               and (not r.grade or r.grade == record.grade)
               and (not r.stems_per_bunch or r.stems_per_bunch == parts.get("stems_per_bunch"))
               for r in capture.rows):
            rows[digest] = dict(mapping_status="DISABLED", internal_sku=None,
                                platform_product_identity_json=record.platform_product_identity_json,
                                platform_product_name=record.platform_product_name, grade=record.grade,
                                mapping_id=record.mapping_id)
    for digest, row in rows.items():
        current = existing.get(digest)
        status = row["mapping_status"]
        if status == "UNMAPPED" or (current and current.mapping_status == "DISABLED"):
            continue
        if current and status == current.mapping_status:
            if current.internal_sku != row["internal_sku"]:
                raise ValueError("XUNMENG_MAPPING_CONFLICT")
            continue
        fields = dict(mapping_id=current.mapping_id if current else row["mapping_id"], platform_name=PLATFORM,
                      account_id=current.account_id if current else "default",
                      platform_product_identity=json.loads(row["platform_product_identity_json"]),
                      platform_product_name=row["platform_product_name"], grade=row["grade"],
                      mapping_status=status, internal_sku=row["internal_sku"], actor=actor,
                      idempotency_key=f"XM-{digest}-{status}-{row['internal_sku']}")
        if current:
            service.update_mapping(**fields, expected_version=current.version)
        else:
            service.create_mapping(**fields)


class _PlatformLocator(RuntimeMasterDataProvider):
    def ensure_shadowbot_locator(self, path, **kwargs):
        return super().ensure_shadowbot_locator(path, platform_name=PLATFORM)


class XunmengRuntime:
    def __init__(self, runtime, *, clock):
        self.runtime = runtime
        self.automation = AutomationRepository(runtime)
        self.time = OperationalTimeService(policies=self.automation.load_operational_time_policies())
        self.master = _PlatformLocator(runtime)
        self.clock = clock

    def write_mapping_enabled(self, capture, sku, digest):
        """The worker's preflight uses the current authority even for an older queued request."""
        if capture.tab != "全部" or not digest:
            return False
        if any(not row.unique for row in capture.rows):
            import_product_mappings(self.runtime, capture, {}, actor="xunmeng-uia")
        snapshot = self.master.mapping_snapshot()
        matches = [r for r in snapshot.mappings.records if r.platform_name == PLATFORM
                   and r.platform_product_identity_digest == digest and r.is_effective_at(self.clock())]
        return (snapshot.authority_mode == "DB_AUTHORITY" and len(matches) == 1
                and matches[0].mapping_status.value == "VERIFIED"
                and (not sku or matches[0].internal_sku == sku))

    def import_orders(self, claim, capture, *, target):
        if claim.run.platform_name != PLATFORM:
            raise ValueError("XUNMENG_RUN_MISMATCH")
        batch = session_order_batch(capture, requested_platform_trade_date=target,
                                    automation_run_id=claim.run.run_id, observation_batch_id="XM-" + claim.run.run_id)
        if not any(e.event_type == ORDER_SCAN_TARGET_SELECTED for e in self.automation.list_events(claim.run.run_id)):
            self.automation.bind_order_scan_target_trade_date(claim, target_trade_date=target, clock=self.clock)
        return OrderObservationImporter(self.runtime, operational_time=self.time, clock=self.clock).import_batch(
            batch, claim=claim, mappings=self.master.mapping_snapshot().mappings)

    def import_products(self, claim, capture, *, started, completed):
        run = claim.run
        full = run.job_type == LISTING_STATUS_SCAN
        if (run.platform_name != PLATFORM or run.job_type not in {ONLINE_PULSE, LISTING_STATUS_SCAN}
                or capture.tab != ("全部" if full else "出售中") or started > completed):
            raise ValueError("XUNMENG_PRODUCT_SCOPE_UNCONFIRMED")
        mapping = self.master.mapping_snapshot()
        importer = ProductObservationImporter(self.runtime, mappings=mapping.mappings,
                                               operational_time=self.time, clock=self.clock)
        eligible = [r for r in capture.rows if r.unique and r.status in {"online", "offline", "expired", "frozen"}
                    and r.inventory is not None and r.price is not None and r.price > 0]
        # The shared observation importer resolves by name and grade. Never project a different spec.
        by_display = {(r.platform_product_name, r.grade): r.platform_product_identity_digest
                      for r in mapping.mappings.records if r.platform_name == PLATFORM and r.internal_sku}
        if any(by_display.get((r.name, r.grade), r.digest) != r.digest for r in eligible):
            raise ValueError("XUNMENG_MAPPING_SPEC_MISMATCH")
        complete = len(eligible) == len(capture.rows) and capture.completeness == "COMPLETE"
        if not full:
            batch = ProductObservationBatchInput(
                "XM-" + run.run_id, run.run_id, PLATFORM, ONLINE_PULSE, "ACCEPTED" if complete else "PARTIAL",
                started, completed, {"pages": ["online"], "tab": capture.tab, "marker": capture.marker},
                complete, complete, tuple(ProductObservationInput(
                    r.name, r.grade, completed, True, r.digest, r.price, r.inventory,
                    sha256_json(_plain(asdict(r)))) for r in eligible if r.status == "online"),
                "" if complete else "XUNMENG_PRODUCT_LIST_PARTIAL")
        else:
            if not complete:
                raise ValueError("XUNMENG_FULL_SCAN_INCOMPLETE")
            mapped_digests = {r.platform_product_identity_digest for r in mapping.mappings.records
                              if r.platform_name == PLATFORM and r.internal_sku}
            if any(r.status not in {"online", "offline"} and r.digest in mapped_digests for r in capture.rows):
                raise ValueError("XUNMENG_NON_LISTING_STATE_PRESENT")
            batch = self._full_source(claim, capture, mapping, started, completed)
        return importer.import_batch(batch, claim=claim)

    def _full_source(self, claim, capture, mapping, started, completed):
        run_id = claim.run.run_id
        batch_id = "XM-" + run_id
        source_digest = sha256_json(_plain(asdict(capture)))
        pages = []
        for page in ("online", "waiting"):
            rows = tuple(UiaProductRow(r.name, r.grade, str(r.stems_per_bunch), "枝/扎", r.inventory,
                                       r.price, completed) for r in capture.rows
                         if r.status == ("online" if page == "online" else "offline"))
            pages.append(UiaProductList(page, None, None, None, rows, capture.marker, completed,
                                        completed, source_digest))
        scan = UiaProductScan(started, completed, *pages, True)
        context = SimpleNamespace(claim=claim, clock=self.clock)
        # Exact replay after the run finishes uses the immutable accepted receipt.
        with closing(self.runtime.connect_read()) as db:
            receipt = db.execute(
                "SELECT result_sha256, manifest_sha256 FROM shadowbot_listing_result_receipts WHERE batch_id=?",
                (batch_id,)).fetchone()
        if receipt:
            source_events = [e.payload for e in self.automation.list_events(run_id)
                             if e.event_type == "XUNMENG_FULL_SOURCE"]
            if len(source_events) != 1 or sha256_json(source_events[0]["value"], prefixed=False) != source_events[0]["sha256"]:
                raise ValueError("XUNMENG_FULL_SOURCE_CHANGED")
            digest = receipt["result_sha256"]
            path = Path(self.runtime.db_path).parent / "uia-read-evidence" / (digest + ".json")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("XUNMENG_EVIDENCE_CONFLICT")
            snapshot = json.loads(content.decode("utf-8"))["snapshot"]
            if snapshot["evidence_manifest_sha256"] != sha256_json(_plain(asdict(scan))):
                raise ValueError("XUNMENG_FULL_SOURCE_CHANGED")
            return listing_snapshot_to_observation_batch(
                snapshot, automation_run_id=run_id, source_manifest_sha256=receipt["manifest_sha256"],
                source_result_sha256=digest, operational_time=self.time,
                mapping_authority=ProductObservationMappingContext(**source_events[0]["value"]["authority"]))
        source = _event(self.runtime, context, "XUNMENG_FULL_SOURCE")
        locator = self.master.ensure_shadowbot_locator(Path(self.runtime.db_path).with_suffix(".json"))
        if source is None:
            manifest = prepare_listing_sync_batch(self.runtime, batch_id=batch_id, platform_name=PLATFORM,
                                                  mapping_path=locator, master_data_provider=self.master)
            request = build_listing_action_request(manifest, execution_profile="production", applet_uri="",
                                                   execution_attempt_id="XM-READ-" + run_id, capture_evidence=False)
            self.automation.bind_run_input_manifest(claim, manifest_sha256=manifest["manifest_sha256"], clock=self.clock)
            authority = ProductObservationMappingContext(mapping.authority_mode, mapping.authority_generation,
                                                         mapping.mapping_snapshot_sha256, mapping.mappings.mapping_version,
                                                         request["mapping_source_version"])
            source = _event(self.runtime, context, "XUNMENG_FULL_SOURCE",
                            {"request": request, "source_digest": source_digest, "authority": asdict(authority)})
        request = source["request"]
        if (source["source_digest"] != source_digest
                or request["mapping_source_version"] != "sha256:" + hashlib.sha256(locator.read_bytes()).hexdigest()):
            raise ValueError("XUNMENG_FULL_SOURCE_CHANGED")
        with closing(self.runtime.connect_write()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            validate_live_automation_claim_in_transaction(db, claim, now=self.clock())
            db.execute("UPDATE shadowbot_listing_action_batches SET instruction_hash=?, execution_attempt_id=? "
                       "WHERE batch_id=? AND status='PREPARED'",
                       (request["instruction_hash"], request["execution_attempt_id"], batch_id))
        snapshot = UiaListingHandlers._snapshot(scan, request, mapping.mappings)
        result = dict(schema_version="shadowbot-listing-action-batch-result-1.0", contract_version=5,
                      action_type="sync_status", batch_id=batch_id, execution_attempt_id=request["execution_attempt_id"],
                      execution_mode="READ_ONLY", manifest_sha256=request["manifest_sha256"],
                      instruction_hash=request["instruction_hash"], request_file_sha256=sha256_json(request),
                      result_id=snapshot["result_id"], started_at=started.isoformat(), ended_at=completed.isoformat(),
                      snapshot=snapshot)
        result["result_payload_sha256"] = compute_listing_result_hash(result)
        content = json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(content).hexdigest()
        path = Path(self.runtime.db_path).parent / "uia-read-evidence" / (digest + ".json")
        path.parent.mkdir(exist_ok=True)
        try:
            with path.open("xb") as output:
                output.write(content)
        except FileExistsError:
            if path.read_bytes() != content:
                raise ValueError("XUNMENG_EVIDENCE_CONFLICT")
        receipt = import_listing_sync_result(self.runtime, request=request, result=result, result_file_sha256=digest,
                                             source_result_path=str(path), automation_claim=claim, clock=self.clock)
        mark_listing_sync_ack(self.runtime, result_id=receipt["result_id"], written=True)
        return listing_snapshot_to_observation_batch(snapshot, automation_run_id=run_id,
                                                     source_manifest_sha256=request["manifest_sha256"],
                                                     source_result_sha256=digest, operational_time=self.time,
                                                     mapping_authority=ProductObservationMappingContext(**source["authority"]))
