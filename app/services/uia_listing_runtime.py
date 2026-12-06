"""UIA acquisition in the existing Automation/observation ledgers.

The v5 read-only snapshot contract and its importer remain the full-listing
authority. No Queue request is published and no platform-write handler exists.
Captures are fenced durable events so a reclaimed read reuses committed input.
"""
from __future__ import annotations

import json
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM, OrderReadOnlyRequest
from app.adapters.mayi_huatuan_uia import UiaProductList, UiaProductRow, UiaProductScan, UiaReadError, _uia_digest
from app.automation_models import AutomationJob, AutomationRunOutcome
from app.enums import AutomationRunStatus
from app.repositories.automation_repository import _insert_event, validate_live_automation_claim_in_transaction
from app.services.automation import CHILD_ONLY, FULL_MARKET_SCAN, INTERVAL_MINUTES, LISTING_STATUS_SCAN, ONLINE_PULSE
from app.services.current_sales_observation import import_current_sales_capture
from app.services.listing_automation_runtime import ListingScanParentDispatchHandler
from app.services.product_observation import ProductObservationBatchInput, ProductObservationImporter, ProductObservationInput, ProductObservationMappingContext, listing_snapshot_to_observation_batch
from app.services.shadowbot_listing_action_contract import build_listing_action_request, compute_listing_result_hash
from app.services.shadowbot_listing_sync import fail_listing_sync_batch, import_listing_sync_result, mapping_source_version, mark_listing_sync_ack, prepare_listing_sync_batch

UIA_LIGHT_JOB_ID = "AUTOMATION-UIA-LIGHT-SCAN-10M"
UIA_FULL_JOB_ID = "AUTOMATION-UIA-FULL-SCAN-HOURLY"
UIA_LISTING_CHILD_JOB_ID = "AUTOMATION-UIA-LISTING-STATUS-CHILD"
UIA_CAPTURE_EVENT = "UIA_PRODUCT_LISTS_CAPTURED"
UIA_SOURCE_EVENT = "UIA_LISTING_SOURCE_PREPARED"


def uia_listing_jobs():
    common = {"platform_name": MAYI_HUATUAN_PLATFORM, "acquisition_channel": "READ_ONLY_UIA", "catchup_policy": "LATEST_ONLY"}
    return (
        AutomationJob(UIA_LIGHT_JOB_ID, ONLINE_PULSE, "UIA 双列表轻扫描", True,
                      INTERVAL_MINUTES, "10", 60,
                      {**common, "max_lateness_seconds": 600, "coverage_by_full_scan": False}),
        AutomationJob(UIA_FULL_JOB_ID, FULL_MARKET_SCAN, "UIA 上架中与待上架完整扫描", True,
                      INTERVAL_MINUTES, "60", 70,
                      {**common, "max_lateness_seconds": 3600, "interval_offset_minutes": 10}),
        AutomationJob(UIA_LISTING_CHILD_JOB_ID, LISTING_STATUS_SCAN, "UIA 商品状态采集", False,
                      CHILD_ONLY, "-", 70, {**common, "requires_ui_channel": True}),
    )


def _plain(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _decode_scan(payload):
    def page(value):
        return UiaProductList(
            value["page"], date.fromisoformat(value["selected_date"]) if value["selected_date"] else None,
            datetime.fromisoformat(value["coverage_started_at"]) if value["coverage_started_at"] else None,
            value["total_quantity"], tuple(UiaProductRow(**{**row, "price": Decimal(row["price"]) if row["price"] is not None else None,
                "observed_at": datetime.fromisoformat(row["observed_at"]) if row.get("observed_at") else None}) for row in value["rows"]),
            value["end_marker"], datetime.fromisoformat(value["scan_started_at"]),
            datetime.fromisoformat(value["scan_completed_at"]), value["content_sha256"])
    return UiaProductScan(datetime.fromisoformat(payload["scan_started_at"]),
                          datetime.fromisoformat(payload["scan_completed_at"]),
                          page(payload["first"]), page(payload["second"]), payload["full"])


def _event(runtime, context, kind, value=None):
    """Read or append exactly one immutable, claim-bound event."""
    with closing(runtime.connect_write()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        validate_live_automation_claim_in_transaction(connection, context.claim, now=context.clock())
        rows = connection.execute("SELECT payload_json FROM automation_run_events WHERE run_id=? AND event_type=?",
                                  (context.claim.run.run_id, kind)).fetchall()
        if rows:
            if len(rows) != 1:
                raise ValueError("UIA source event is not unique")
            stored = json.loads(rows[0][0])
            if set(stored) != {"value", "sha256"} or _uia_digest(stored["value"]) != stored["sha256"]:
                raise ValueError("UIA source event content mismatch")
            if value is not None and stored["value"] != value:
                raise ValueError("UIA source replay conflict")
            return stored["value"]
        if value is not None:
            _insert_event(connection, run_id=context.claim.run.run_id, event_type=kind,
                          from_status=AutomationRunStatus.RUNNING, to_status=AutomationRunStatus.RUNNING,
                          payload={"value": value, "sha256": _uia_digest(value)}, created_at=context.clock())
        return value


class UiaListingHandlers:
    def __init__(self, runtime, reader, master_data, mapping_path):
        self.runtime, self.reader, self.master_data, self.mapping_path = runtime, reader, master_data, mapping_path

    def handlers(self):
        return {ONLINE_PULSE: self.light, LISTING_STATUS_SCAN: self.full}

    def dispatch(self, run, context):
        return ListingScanParentDispatchHandler(child_job_id=UIA_LISTING_CHILD_JOB_ID)(run, context)

    def _scan(self, run, context, *, full):
        value = _event(self.runtime, context, UIA_CAPTURE_EVENT)
        if value is None:
            method = self.reader.read_listing_status_read_only if full else self.reader.read_light_scan_read_only
            setter = getattr(self.reader, "set_wait_callback", None)
            if callable(setter):
                setter(context.heartbeat)
            try:
                scan = method(OrderReadOnlyRequest("READ_ONLY", run.run_id, f"UIA-{run.run_id}",
                                                    run.platform_name, run.platform_trade_date))
                if not isinstance(scan, UiaProductScan) or scan.full is not full:
                    raise ValueError("UIA capture scope mismatch")
                value = _plain(asdict(scan))
                _event(self.runtime, context, UIA_CAPTURE_EVENT, value)
            finally:
                if callable(setter):
                    setter(None)
        scan = _decode_scan(value)
        if (scan.full is not full or not scan.first.end_marker or not scan.second.end_marker
                or (scan.first.page, scan.second.page) != (("online", "waiting") if full else ("today", "online"))
                or not scan.scan_started_at <= scan.first.scan_started_at <= scan.first.scan_completed_at
                <= scan.second.scan_started_at <= scan.second.scan_completed_at <= scan.scan_completed_at
                or context.operational_time.classify(scan.scan_started_at).platform_trade_date != run.platform_trade_date
                or context.operational_time.classify(scan.scan_completed_at).platform_trade_date != run.platform_trade_date):
            raise ValueError("UIA capture interval or scope mismatch")
        return scan

    def light(self, run, context):
        if run.job_id != UIA_LIGHT_JOB_ID:
            raise ValueError("UIA light handler job mismatch")
        if context.operational_time.classify(context.clock()).platform_trade_date != run.platform_trade_date:
            return AutomationRunOutcome(AutomationRunStatus.SKIPPED, error_code="UIA_TRADE_DAY_ENDED")
        scan = self._scan(run, context, full=False)
        mappings = self.master_data.mapping_snapshot().mappings
        counts = Counter((row.name, row.grade) for row in scan.second.rows)
        unique = tuple(row for row in scan.second.rows if counts[row.name, row.grade] == 1)
        complete = len(unique) == len(scan.second.rows)
        batch = ProductObservationBatchInput(
            f"UIA-LIGHT-{run.run_id}", run.run_id, run.platform_name, ONLINE_PULSE,
            "ACCEPTED" if complete else "PARTIAL", scan.scan_started_at, scan.scan_completed_at,
            {"pages": ["online"], "uia_lists": _plain(asdict(scan)), "associations": scan.associations()},
            complete, complete,
            tuple(ProductObservationInput(row.name, row.grade, row.observed_at or scan.second.scan_completed_at, True,
                                           "uia:" + _uia_digest(row.key), row.price, row.quantity,
                                           "sha256:" + _uia_digest(_plain(asdict(row)))) for row in unique),
            "" if complete else "UIA_LISTING_MAPPING_GRANULARITY_UNSUPPORTED")
        imported = ProductObservationImporter(self.runtime, mappings=mappings, operational_time=context.operational_time,
                                               clock=context.clock).import_batch(batch, claim=context.claim)
        sales_error = ""
        if scan.first.selected_date == run.platform_trade_date:
            try:
                capture = scan.first.sales_capture()
            except UiaReadError as exc:
                sales_error = str(exc)
            else:
                import_current_sales_capture(self.runtime, capture, claim=context.claim, now=context.clock())
        else:
            sales_error = "UIA_TODAY_SUPPLY_PRIOR_SALES_DAY"
        return AutomationRunOutcome(AutomationRunStatus.SUCCESS if complete and not sales_error else AutomationRunStatus.PARTIAL,
                                    output_manifest_sha256=imported.content_sha256, error_code=sales_error or batch.error_code,
                                    event_payload={"product_observation_batch_id": imported.observation_batch_id,
                                                   "sales_qualified": not sales_error, "platform_write_performed": False})

    def full(self, run, context):
        if run.job_id != UIA_LISTING_CHILD_JOB_ID:
            raise ValueError("UIA full handler job mismatch")
        if context.operational_time.classify(context.clock()).platform_trade_date != run.platform_trade_date:
            return AutomationRunOutcome(AutomationRunStatus.SKIPPED, error_code="UIA_TRADE_DAY_ENDED")
        batch_id = f"UIA-LISTING-{run.run_id}"
        source = _event(self.runtime, context, UIA_SOURCE_EVENT)
        try:
            mapping = self.master_data.mapping_snapshot()
            if source is None:
                manifest = prepare_listing_sync_batch(self.runtime, batch_id=batch_id, platform_name=run.platform_name,
                                                       mapping_path=self.mapping_path, master_data_provider=self.master_data)
                context.bind_input_manifest(manifest["manifest_sha256"])
                request = build_listing_action_request(manifest, execution_profile="production", applet_uri="",
                                                       execution_attempt_id=f"UIA-READ-{run.run_id}", capture_evidence=False)
                with closing(self.runtime.connect_write()) as connection, connection:
                    validate_live_automation_claim_in_transaction(connection, context.claim, now=context.clock())
                    connection.execute("UPDATE shadowbot_listing_action_batches SET instruction_hash=?,execution_attempt_id=? WHERE batch_id=? AND status='PREPARED'",
                                       (request["instruction_hash"], request["execution_attempt_id"], batch_id))
                source = {"manifest": manifest, "request": request}
                _event(self.runtime, context, UIA_SOURCE_EVENT, source)
            manifest, request = source["manifest"], source["request"]
            if manifest["mapping_source_version"] != mapping_source_version(self.mapping_path):
                raise ValueError("UIA mapping changed during acquisition")
            scan = self._scan(run, context, full=True)
            snapshot = self._snapshot(scan, request, mapping.mappings)
            result = {"schema_version": "shadowbot-listing-action-batch-result-1.0", "contract_version": 5,
                      "action_type": "sync_status", "batch_id": batch_id, "execution_attempt_id": request["execution_attempt_id"],
                      "execution_mode": "READ_ONLY", "manifest_sha256": manifest["manifest_sha256"],
                      "instruction_hash": request["instruction_hash"], "request_file_sha256": "sha256:" + _uia_digest(request),
                      "result_id": snapshot["result_id"], "started_at": scan.scan_started_at.isoformat(),
                      "ended_at": scan.scan_completed_at.isoformat(), "snapshot": snapshot}
            result["result_payload_sha256"] = compute_listing_result_hash(result)
            result_hash = _uia_digest(result)
            # Immutable allowed-field archive beside this isolated Runtime.
            # Existing hash-bound evidence is read/verified, never rewritten.
            archive_dir = Path(self.runtime.db_path).parent / "uia-read-evidence"
            archive_dir.mkdir(parents=True, exist_ok=True)
            archive = archive_dir / f"{result_hash}.json"
            try:
                with archive.open("x", encoding="utf-8", newline="\n") as stream:
                    stream.write(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
            except FileExistsError:
                pass
            if json.loads(archive.read_text(encoding="utf-8")) != result:
                raise ValueError("UIA immutable evidence archive mismatch")
            summary = import_listing_sync_result(self.runtime, request=request, result=result, result_file_sha256=result_hash,
                                                  source_result_path=str(archive), automation_claim=context.claim, clock=context.clock)
            mark_listing_sync_ack(self.runtime, result_id=summary["result_id"], written=True)
            authority = ProductObservationMappingContext(mapping.authority_mode, mapping.authority_generation,
                                                          mapping.mapping_snapshot_sha256, mapping.mappings.mapping_version,
                                                          manifest["mapping_source_version"])
            observation = listing_snapshot_to_observation_batch(snapshot, automation_run_id=run.run_id,
                                                                source_manifest_sha256=manifest["manifest_sha256"],
                                                                source_result_sha256=result_hash, operational_time=context.operational_time,
                                                                mapping_authority=authority)
            imported = ProductObservationImporter(self.runtime, mappings=mapping.mappings, operational_time=context.operational_time,
                                                   clock=context.clock).import_batch(observation, claim=context.claim)
            return AutomationRunOutcome(AutomationRunStatus.SUCCESS, output_manifest_sha256=imported.content_sha256,
                                        event_payload={"source_snapshot_id": summary["snapshot_id"],
                                                       "product_observation_batch_id": imported.observation_batch_id,
                                                       "acquisition_channel": "READ_ONLY_UIA", "platform_write_performed": False})
        except Exception:
            # Do not erase a verified source when downstream observation import
            # fails. The reclaimed Run reuses its durable capture and receipt.
            with closing(self.runtime.connect_read()) as connection:
                row = connection.execute("SELECT status FROM shadowbot_listing_action_batches WHERE batch_id=?", (batch_id,)).fetchone()
            if row and row[0] == "PREPARED":
                fail_listing_sync_batch(self.runtime, batch_id=batch_id)
            raise

    @staticmethod
    def _snapshot(scan, request, mappings):
        groups = {}
        for page in (scan.first, scan.second):
            for row in page.rows:
                groups.setdefault((row.name, row.grade), {"online": [], "waiting": []})[page.page].append(row)
        for record in mappings.records:
            if record.platform_name == request["platform_name"] and record.is_effective_at(scan.scan_completed_at):
                groups.setdefault((record.platform_product_name, record.grade), {"online": [], "waiting": []})
        snapshot_id, result_id = f"UIA-SNAPSHOT-{request['batch_id']}", f"UIA-RESULT-{request['batch_id']}"
        items = []
        for index, ((name, grade), pages) in enumerate(sorted(groups.items())):
            if len(pages["online"]) > 1 or len(pages["waiting"]) > 1 or len({row.key for rows in pages.values() for row in rows}) > 1:
                raise UiaReadError("UIA_LISTING_MAPPING_GRANULARITY_UNSUPPORTED")
            resolution = mappings.resolve(platform_name=request["platform_name"], platform_product_name=name, grade=grade,
                                          observed_at=scan.scan_completed_at)
            online, waiting = len(pages["online"]), len(pages["waiting"])
            ambiguous = resolution.internal_sku is None and bool(resolution.candidate_internal_skus)
            location = "ambiguous" if ambiguous else "both" if online and waiting else "online_only" if online else "waiting_only" if waiting else "neither"
            item = {"snapshot_item_id": f"{snapshot_id}-ITEM-{index:04d}", "internal_sku": resolution.internal_sku,
                    "product_name": name, "grade": grade, "page_identity_key": "uia:" + _uia_digest([name, grade]),
                    "affected_internal_skus": sorted(set(resolution.candidate_internal_skus)),
                    "online_occurrences": online, "waiting_occurrences": waiting, "mapping_ambiguous": ambiguous,
                    "listing_location": location, "diagnostic_code": "" if resolution.internal_sku else "UIA_MAPPING_UNRESOLVED"}
            for page in (scan.first, scan.second):
                row = pages[page.page][0] if pages[page.page] else None
                item.update({f"{page.page}_row_identities": ["uia:" + _uia_digest(row.key)] if row else [],
                             f"{page.page}_observed_price": str(row.price) if row else None,
                             f"{page.page}_observed_inventory": row.quantity if row else None,
                             f"{page.page}_observed_at": (row.observed_at or page.scan_completed_at).isoformat() if row else None})
            items.append(item)
        return {"schema_version": "shadowbot-listing-sync-snapshot-1.0", "snapshot_id": snapshot_id,
                "platform_name": request["platform_name"], "execution_attempt_id": request["execution_attempt_id"],
                "mapping_source_version": request["mapping_source_version"], "result_id": result_id,
                "scan_started_at": scan.scan_started_at.isoformat(), "scan_completed_at": scan.scan_completed_at.isoformat(),
                "online_scan_started_at": scan.first.scan_started_at.isoformat(), "online_scan_completed_at": scan.first.scan_completed_at.isoformat(),
                "waiting_scan_started_at": scan.second.scan_started_at.isoformat(), "waiting_scan_completed_at": scan.second.scan_completed_at.isoformat(),
                "online_scan_complete": True, "waiting_scan_complete": True, "snapshot_complete": True,
                "online_end_marker_verified": True, "waiting_end_marker_verified": True,
                "instruction_hash": request["instruction_hash"], "status": "VERIFIED", "error_code": "",
                "evidence_manifest_sha256": "sha256:" + _uia_digest(_plain(asdict(scan))), "items": items}
