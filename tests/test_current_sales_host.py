"""Isolated host, incident/outbox handoff and the shared F1 startup setting."""

import json
import sys
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.enums import IncidentStatus
from app.operations_web.app import create_application
from app.operations_web.composition import OperationsWebSettings
from app.repositories.operational_incident_repository import (
    OperationalIncidentRepository,
)
from app.services.current_sales_recovery import (
    CurrentSalesRecoveryService,
    ConfirmedCalibrationFailure,
    HEALTH_SOURCE,
    OBSERVATION_EVENT,
    current_sales_cadence_from_environment,
)
from app.services.notification_outbox import FakeSender, NotificationOutboxService
from app.services.runtime_master_data import RuntimeMasterDataProvider
from scripts import run_automation_service as host
from scripts.run_shadowbot_queue_services import build_execution_coordinator
from tests.test_current_sales_recovery import (
    CADENCE,
    NOW,
    Reader,
    _mappings,
    _runtime,
    _recovery_web,
)


def records(runtime, table):
    with runtime.connect_read() as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM " + table)]


def assert_read_only(runtime):
    for table in (
        "tasks",
        "review_tasks",
        "shadowbot_operations",
        "inventory_transactions",
    ):
        assert not records(runtime, table)


def _uia_composition(tmp_path, monkeypatch):
    from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
    from app.services.runtime_master_data import RuntimeMappingSnapshot
    from app.services.uia_listing_runtime import UiaListingHandlers, uia_listing_jobs
    from tests.test_mayi_huatuan_uia import ScriptedProductPort, _product_tokens, _tree
    from app.services.operational_time import OperationalTimeService

    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    runtime.init_schema()
    from app.repositories.automation_repository import AutomationRepository
    repo = AutomationRepository(runtime)
    for job in uia_listing_jobs():
        repo.upsert_job(job, now=NOW)
    day = OperationalTimeService().classify(NOW).platform_trade_date
    today = _tree(_product_tokens("today", day=day, qty="7"))
    online = _tree(_product_tokens("online", day=day, qty="40", price="9.50"))
    waiting = _tree(["待上架", "商品名称", "等级", "规格", "单位", "可售量", "售价", "暂无信息"])
    port = ScriptedProductPort(now=NOW + timedelta(minutes=5), views={"today": [today] * 12, "online": [online] * 20, "waiting": [waiting] * 12})
    master = SimpleNamespace(configured_account_id="", ensure_shadowbot_locator=lambda path: path,
        mapping_snapshot=lambda: RuntimeMappingSnapshot("PRE_CUTOVER", 0, "", _mappings(), "sha256:" + "9" * 64))
    locator = tmp_path / "locator.json"
    locator.write_text(json.dumps({"schema_version": "shadowbot-product-identity-mapping-1.0", "platform_name": MAYI_HUATUAN_PLATFORM,
        "mappings": [{"internal_sku": "SYN-A", "expected_product_name": "合成玫瑰甲", "expected_grade": "A级", "status": "active"}]}, ensure_ascii=False), encoding="utf-8")
    return runtime, repo, port, master, UiaListingHandlers(runtime, port.reader(), master, locator)


def test_uia_same_runtime_light_full_import_consumers_and_restart(tmp_path, monkeypatch):
    from app.services.automation import AutomationService, FULL_MARKET_SCAN
    from app.services.current_sales import CurrentSalesQueryService
    from app.services.listing_scan_quality import ListingScanQualityService
    from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
    from app.services.uia_listing_runtime import UIA_CAPTURE_EVENT, UIA_FULL_JOB_ID, UIA_LIGHT_JOB_ID
    runtime, repo, port, master, listing = _uia_composition(tmp_path, monkeypatch)
    handlers = {**listing.handlers(), FULL_MARKET_SCAN: listing.dispatch}
    cycle = AutomationService(repo, handlers=handlers, clock=lambda: port.now, lease_seconds=600).run_cycle()
    assert not cycle.errors
    runs = repo.list_runs()
    assert all(run.run_status.value == "SUCCESS" for run in runs), [(r.job_id, r.run_status, r.error_message) for r in runs]
    assert {UIA_FULL_JOB_ID, UIA_LIGHT_JOB_ID} <= {run.job_id for run in runs}
    assert not cycle.scheduled.merged_run_ids  # full cannot cover sales responsibility
    current = CurrentSalesQueryService(runtime).read(platform_name=MAYI_HUATUAN_PLATFORM, platform_product_name="合成玫瑰甲", grade="A级",
                                                   now=port.now, expected_cadence=CADENCE)
    assert current.quantity == 7 and current.quality == "CONFIRMED"
    quality = ListingScanQualityService(runtime, master_data=master, clock=lambda: port.now).latest(platform_name=MAYI_HUATUAN_PLATFORM, internal_sku="SYN-A")
    assert quality.operating_fact_qualified, quality.fact_reason_codes
    observations = records(runtime, "product_observation_items")
    assert {row["observed_inventory"] for row in observations} == {40}
    assert {row["observed_price"] for row in observations} == {"9.50"}
    assert len(records(runtime, "listing_sync_snapshots")) == 1
    assert sum(e["event_type"] == UIA_CAPTURE_EVENT for e in records(runtime, "automation_run_events")) == 2
    before = len(port.opened)
    AutomationService(repo, handlers=handlers, clock=lambda: port.now, lease_seconds=600).run_cycle()
    assert len(port.opened) == before
    for table in ("tasks", "inventory_transactions", "shadowbot_operations"):
        assert not records(runtime, table)


def test_uia_native_runtime_imports_price_and_owner_qualified_sales(tmp_path, monkeypatch):
    from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
    from app.services.automation import AutomationService, FULL_MARKET_SCAN
    from app.services.current_sales import CurrentSalesQueryService
    from app.services.uia_listing_runtime import UIA_LIGHT_JOB_ID
    from tests.test_mayi_huatuan_uia import _native_snapshot, _native_parent_hash, _tree
    from zoneinfo import ZoneInfo

    runtime, repo, port, master, listing = _uia_composition(tmp_path, monkeypatch)
    today = _native_snapshot("today", now=port.now, grade="A级")
    today = replace(today, source_context={**today.source_context, "selected_date": port.now.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()})
    today.source_context["parent_content_sha256"] = _native_parent_hash(today.source_context)
    online = _native_snapshot("online", now=port.now, grade="A级", qty="40")
    waiting = _native_snapshot("waiting", now=port.now)
    waiting = replace(waiting, tree=_tree(["商品名称搜索", "上架中", "待上架", "筛选", "等级", "暂无数据", "首页", "商品管理"]))
    port.product_views = {"today": iter([today] * 12), "online": iter([online] * 20), "waiting": iter([waiting] * 12)}
    cycle = AutomationService(repo, handlers={**listing.handlers(), FULL_MARKET_SCAN: listing.dispatch},
                              clock=lambda: port.now, lease_seconds=600).run_cycle()
    assert not cycle.errors
    light = next(run for run in repo.list_runs() if run.job_id == UIA_LIGHT_JOB_ID)
    assert light.run_status.value == "SUCCESS" and not light.error_code
    state = CurrentSalesQueryService(runtime).read(platform_name=MAYI_HUATUAN_PLATFORM, platform_product_name="合成玫瑰甲", grade="A级",
                                                 now=port.now, expected_cadence=CADENCE)
    assert state.quantity == 7 and state.quality == "CONFIRMED"
    assert state.selected.coverage_started_at == port.now.replace(hour=10, minute=0, second=0, microsecond=0) - timedelta(days=1)
    assert {item["observed_inventory"] for item in records(runtime, "product_observation_items")} == {40}
    assert {item["observed_price"] for item in records(runtime, "product_observation_items")} == {"9.50"}
    assert len(records(runtime, "listing_sync_snapshots")) == 1
    opened = list(port.opened)
    restarted = CurrentSalesQueryService(type(runtime)(runtime.db_path))
    assert restarted.read(platform_name=MAYI_HUATUAN_PLATFORM, platform_product_name="合成玫瑰甲", grade="A级",
                          now=port.now, expected_cadence=CADENCE).quantity == 7
    AutomationService(repo, handlers={**listing.handlers(), FULL_MARKET_SCAN: listing.dispatch},
                      clock=lambda: port.now, lease_seconds=600).run_cycle()
    assert port.opened == opened
    # Full's existing missing-product projection may create a local Review.
    # It must still create no execution Task, platform operation or stock write.
    for table in ("tasks", "shadowbot_operations", "inventory_transactions"):
        assert not records(runtime, table)


@pytest.mark.parametrize("empty_page", ["waiting", "online"])
def test_native_full_migration_reaches_existing_importer_and_restart(tmp_path, monkeypatch, empty_page):
    from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
    from app.services.automation import AutomationService, FULL_MARKET_SCAN
    from app.services.listing_scan_quality import ListingScanQualityService
    from app.services.uia_listing_runtime import UIA_LIGHT_JOB_ID
    from tests.test_mayi_huatuan_windows_uia import ListingDesktop

    runtime, repo, old_port, master, listing = _uia_composition(tmp_path, monkeypatch)
    sdk = ListingDesktop()
    sdk.now, sdk.grade, sdk.quantity = old_port.now, "A级", "40"
    sdk.empty_pages = {empty_page}
    if empty_page == "online":
        sdk.listing_empty_marker = "暂无商品"
    listing.reader = sdk.listing_reader()
    repo.upsert_job(replace(repo.get_job(UIA_LIGHT_JOB_ID), enabled=False), now=sdk.now)
    handlers = {**listing.handlers(), FULL_MARKET_SCAN: listing.dispatch}
    cycle = AutomationService(repo, handlers=handlers, clock=lambda: sdk.now, lease_seconds=600).run_cycle()
    assert not cycle.errors
    assert all(run.run_status.value == "SUCCESS" for run in repo.list_runs())
    assert sdk.actions.count("商品管理") == sdk.actions.count("{END}") == sdk.actions.count("{HOME}") == 1
    assert "首页" not in sdk.actions and "wheel" not in sdk.actions
    assert len(records(runtime, "listing_sync_snapshots")) == 1
    assert {row["observed_price"] for row in records(runtime, "product_observation_items")} == {"9.50"}
    assert {row["observed_inventory"] for row in records(runtime, "product_observation_items")} == {40}
    reopened = type(runtime)(runtime.db_path)
    fact = ListingScanQualityService(reopened, master_data=master, clock=lambda: sdk.now).latest(
        platform_name=MAYI_HUATUAN_PLATFORM, internal_sku="SYN-A")
    assert fact.operating_fact_qualified, fact.fact_reason_codes
    before = list(sdk.actions)
    AutomationService(repo, handlers=handlers, clock=lambda: sdk.now, lease_seconds=600).run_cycle()
    assert sdk.actions == before
    for table in ("tasks", "shadowbot_operations", "inventory_transactions", "notification_delivery_attempts"):
        assert not records(runtime, table)


def test_native_failure_context_reaches_existing_run_and_new_process_readback(tmp_path, monkeypatch):
    from app.adapters.mayi_huatuan_windows_uia import WindowsMayiHuatuanOrderReader
    from app.services.automation import AutomationService, FULL_MARKET_SCAN
    from app.services.uia_listing_runtime import UIA_LIGHT_JOB_ID, UIA_LISTING_CHILD_JOB_ID
    from tests.test_mayi_huatuan_windows_uia import diagnostic_error_worker
    runtime, repo, port, master, listing = _uia_composition(tmp_path, monkeypatch)
    listing.reader = WindowsMayiHuatuanOrderReader(listing_worker_target=diagnostic_error_worker)
    repo.upsert_job(replace(repo.get_job(UIA_LIGHT_JOB_ID), enabled=False), now=port.now)
    handlers = {**listing.handlers(), FULL_MARKET_SCAN: listing.dispatch}
    AutomationService(repo, handlers=handlers, clock=lambda: port.now, lease_seconds=600).run_cycle()
    failed = next(run for run in repo.list_runs() if run.job_id == UIA_LISTING_CHILD_JOB_ID)
    assert failed.run_status.value == "FAILED"
    for marker in ("FROZEN_DETAIL", "UIA_FROZEN_HEADER_MISMATCH", "recoveries=1"):
        assert marker in failed.error_message
    reopened = type(repo)(type(runtime)(runtime.db_path)).get_run(failed.run_id)
    assert reopened.error_message == failed.error_message
    for table in ("tasks", "shadowbot_operations", "inventory_transactions", "notification_delivery_attempts", "product_observation_batches"):
        assert not records(runtime, table)


def test_recovered_evening_capture_uses_existing_importer_and_restart(tmp_path, monkeypatch):
    from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
    from app.services.current_sales import CurrentSalesQueryService
    from app.services.current_sales_recovery import current_sales_recovery_jobs
    from tests.test_mayi_huatuan_uia import RecoverableCurrentPort
    runtime, repo, unused_port, master, listing = _uia_composition(tmp_path, monkeypatch)
    port = RecoverableCurrentPort(["网络异常"])
    for job in repo.list_jobs():
        repo.upsert_job(replace(job, enabled=False), now=port.now)
    for job in current_sales_recovery_jobs(enabled=True):
        repo.upsert_job(job, now=port.now)
    service = CurrentSalesRecoveryService(runtime, expected_cadence=timedelta(minutes=10))
    reader = port.reader()
    cycle = service.run_cycle(reader=reader, mappings_provider=lambda: master.mapping_snapshot().mappings,
                              clock=lambda: port.now, regular_observation=True, uia_listing=listing)
    assert not cycle.errors
    assert all(run.run_status.value == "SUCCESS" for run in repo.list_runs())
    assert port.recoveries == [("frozen", "UIA_NETWORK_OR_LOAD_ERROR")]
    reopened = type(runtime)(runtime.db_path)
    state = CurrentSalesQueryService(reopened).read_all(platform_name=MAYI_HUATUAN_PLATFORM, now=port.now,
                                                       expected_cadence=timedelta(minutes=10))
    assert state.total.quantity == 2 and state.total.quality == "CONFIRMED"
    accepted = [event for event in records(runtime, "automation_run_events") if event["event_type"] == "CURRENT_TRADE_DAY_SALES_ACCEPTED"]
    assert len(accepted) == 1
    before = list(port.opened)
    service.run_cycle(reader=reader, mappings_provider=lambda: master.mapping_snapshot().mappings,
                      clock=lambda: port.now, regular_observation=True, uia_listing=listing)
    assert port.opened == before
    for table in ("tasks", "shadowbot_operations", "inventory_transactions", "notification_delivery_attempts"):
        assert not records(runtime, table)


@pytest.mark.parametrize("second_fails", [False, True])
def test_new_day_failed_first_read_continues_on_next_cadence(tmp_path, monkeypatch, second_fails):
    from app.services.current_sales_recovery import current_sales_recovery_jobs
    from tests.test_mayi_huatuan_uia import RecoverableCurrentPort, ScriptedCurrentSalesPort

    runtime, repo, _, master, listing = _uia_composition(tmp_path, monkeypatch)
    first = RecoverableCurrentPort(["网络异常"], persistent=True)
    cadence = timedelta(minutes=10)
    for job in repo.list_jobs():
        repo.upsert_job(replace(job, enabled=False), now=first.now)
    for job in current_sales_recovery_jobs(enabled=True):
        repo.upsert_job(job, now=first.now)

    def cycle(port):
        service = CurrentSalesRecoveryService(type(runtime)(runtime.db_path), expected_cadence=cadence)
        service.run_cycle(reader=port.reader(), mappings_provider=lambda: master.mapping_snapshot().mappings,
                          clock=lambda: port.now, regular_observation=True, uia_listing=listing)
        return service.current(now=port.now)

    assert cycle(first).selected is None
    failed = [r for r in repo.list_runs() if r.error_code == "UIA_NETWORK_OR_LOAD_ERROR"]
    assert len(failed) == 1
    next_due = failed[0].finished_at + cadence
    second = (RecoverableCurrentPort(["网络异常"], persistent=True) if second_fails else ScriptedCurrentSalesPort())
    second.now = next_due - timedelta(seconds=1)
    assert cycle(second).selected is None and not second.opened
    second.now = next_due
    state = cycle(second)
    assert second.opened
    if second_fails:
        assert state.selected is None
    else:
        assert state.quality == "CONFIRMED" and state.quantity == 2
    actions = list(second.opened)
    if second_fails:
        second.now += cadence
    cycle(second)
    assert second.opened == actions
    assert repo.get_run(failed[0].run_id).run_status.value == "FAILED"
    assert_read_only(runtime)


def test_uia_reclaimed_full_run_reuses_committed_capture_and_source(tmp_path, monkeypatch):
    from app.services.automation import AutomationService, FULL_MARKET_SCAN
    from app.services.product_observation import ProductObservationImporter
    from app.services.uia_listing_runtime import UIA_FULL_JOB_ID, UIA_LIGHT_JOB_ID
    runtime, repo, port, master, listing = _uia_composition(tmp_path, monkeypatch)
    # Limit this failure reproduction to the full-listing child.
    repo.upsert_job(replace(repo.get_job(UIA_LIGHT_JOB_ID), enabled=False), now=port.now)
    original = ProductObservationImporter.import_batch
    def crash(self, *args, **kwargs):
        raise SystemExit("synthetic process exit after source receipt")
    monkeypatch.setattr(ProductObservationImporter, "import_batch", crash)
    handlers = {**listing.handlers(), FULL_MARKET_SCAN: listing.dispatch}
    with pytest.raises(SystemExit):
        AutomationService(repo, handlers=handlers, clock=lambda: port.now, lease_seconds=60).run_cycle()
    assert len(records(runtime, "listing_sync_snapshots")) == 1
    before = len(port.opened)
    port.advance(61)
    monkeypatch.setattr(ProductObservationImporter, "import_batch", original)
    cycle = AutomationService(repo, handlers=handlers, clock=lambda: port.now, lease_seconds=60).run_cycle()
    assert not cycle.errors and len(port.opened) == before
    assert len(records(runtime, "listing_sync_snapshots")) == 1
    assert len(records(runtime, "product_observation_batches")) == 1
    receipt = records(runtime, "shadowbot_listing_result_receipts")[0]
    from pathlib import Path
    archive = Path(receipt["source_result_path"])
    assert archive.is_file() and receipt["ack_state"] == "WRITTEN"
    assert json.loads(archive.read_text(encoding="utf-8"))["execution_mode"] == "READ_ONLY"
    assert next(run for run in repo.list_runs() if run.job_id == UIA_FULL_JOB_ID).run_status.value == "SUCCESS"


def test_full_listing_retains_disabled_observation_without_granting_sku(tmp_path, monkeypatch):
    from app.services.automation import AutomationService, FULL_MARKET_SCAN
    from app.services.product_mapping import compile_product_mapping_rows
    from app.services.runtime_master_data import RuntimeMappingSnapshot
    from app.services.uia_listing_runtime import UIA_LIGHT_JOB_ID
    runtime, repo, port, master, listing = _uia_composition(tmp_path, monkeypatch)
    mappings = compile_product_mapping_rows([{"mapping_id": "DISABLED-A", "mapping_kind": "PRODUCT",
        "platform_name": "蚂蚁花团供应商", "platform_product_name": "合成玫瑰甲", "grade": "A级",
        "candidate_internal_sku": "SYN-A", "mapping_status": "DISABLED"}], source_workbook_sha256="d" * 64)
    master.mapping_snapshot = lambda: RuntimeMappingSnapshot("PRE_CUTOVER", 0, "", mappings, "sha256:" + "d" * 64)
    repo.upsert_job(replace(repo.get_job(UIA_LIGHT_JOB_ID), enabled=False), now=port.now)
    cycle = AutomationService(repo, handlers={**listing.handlers(), FULL_MARKET_SCAN: listing.dispatch}, clock=lambda: port.now).run_cycle()
    assert not cycle.errors and all(run.run_status.value == "SUCCESS" for run in repo.list_runs())
    items = records(runtime, "product_observation_items")
    assert len(items) == 1 and items[0]["mapping_status"] == "DISABLED" and items[0]["internal_sku"] is None
    assert items[0]["observed_price"] == "9.50" and items[0]["observed_inventory"] == 40
    # Reopening the same completed window must retain the disabled fact.
    before = len(port.opened)
    AutomationService(repo, handlers={**listing.handlers(), FULL_MARKET_SCAN: listing.dispatch}, clock=lambda: port.now).run_cycle()
    assert len(port.opened) == before and records(runtime, "product_observation_items") == items
    for table in ("tasks", "shadowbot_operations", "inventory_transactions"):
        assert not records(runtime, table)


@pytest.mark.parametrize("kind", ["same_source", "existing_target", "unknown_schema"])
def test_preparation_copy_rejects_unsafe_output_before_writing(tmp_path, kind):
    import sqlite3
    from scripts.runtime_master_data_cutover import prepare_legacy_copy
    source = tmp_path / "source.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE runtime_schema_migrations(schema_version INTEGER)")
        connection.execute("INSERT INTO runtime_schema_migrations VALUES(18)")
    target = source if kind == "same_source" else tmp_path / "candidate.sqlite3"
    if kind == "existing_target":
        target.write_bytes(b"existing-candidate")
    before = source.read_bytes()
    target_before = target.read_bytes() if target.exists() else None
    evidence = tmp_path / "evidence"
    with pytest.raises(ValueError):
        prepare_legacy_copy(source=source, target=target, evidence_directory=evidence,
                            products=tmp_path / "products.xlsx", mappings=tmp_path / "mappings.xlsx",
                            accounts={}, actor="test", idempotency_key="test")
    assert source.read_bytes() == before and not evidence.exists()
    assert target.read_bytes() == target_before if target_before is not None else not target.exists()


@pytest.mark.parametrize("status,sku,candidates", [("DISABLED", None, ["OTHER"]), ("VERIFIED", "SYN-A", ["SYN-A"])])
def test_blocked_listing_identity_still_rejects_candidate_drift_or_sku_grant(status, sku, candidates):
    from app.enums import ProductMappingStatus
    from app.listing_observation_identity import ListingObservationSourceIdentity
    from app.services.product_observation import ProductObservationError, _validate_resolved_listing_identities
    identity = ListingObservationSourceIdentity("ITEM-A", "online", "KEY-A", "sha256:" + "1" * 64,
                                                ProductMappingStatus.AMBIGUOUS, None, ("SYN-A",))
    with pytest.raises(ProductObservationError, match="mapping identity drifted"):
        _validate_resolved_listing_identities(source_identities=[identity], resolved_items=[{
            "evidence_sha256": identity.evidence_sha256, "mapping_status": status,
            "internal_sku": sku, "candidate_internal_skus": candidates}])


def test_uia_supported_factory_has_no_historical_sdk_fallback():
    from app.adapters.mayi_huatuan_windows_uia import build_windows_order_reader
    from app.adapters.mayi_huatuan_uia import UiaReadError
    with pytest.raises(UiaReadError, match="SUPPORTED_SKY_PORT_REQUIRED"):
        build_windows_order_reader()


def test_uia_light_cadence_owns_daytime_sales_without_duplicate_regular_read(tmp_path, monkeypatch):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW)
    assert reader.calls == 1
    _, _, port, _, listing = _uia_composition(tmp_path, monkeypatch)
    port.now = NOW + CADENCE
    cycle = service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: port.now,
                              regular_observation=True, uia_listing=listing)
    assert not cycle.errors
    assert reader.calls == 1  # normal daytime acquisition belongs to Light Scan
    current = service.current(now=port.now)
    assert current.quantity == 7 and service.health(current, now=port.now).level == "S0"
    assert all(not isinstance(item, __import__('datetime').date) for item in port.opened)


def test_incident_failure_retry_recovery_and_outbox_replay(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader(
        ConfirmedCalibrationFailure(scope="PLATFORM", evidence_sha256="a" * 64)
    )
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: NOW,
        notification_channel="fake",
    )
    service.run_cycle(**kwargs)
    incident = OperationalIncidentRepository(runtime).list_active()[0]
    assert incident.source_type == HEALTH_SOURCE and incident.severity == "S4"
    assert not incident.blocks_finalization
    events = records(runtime, "operational_incident_events")
    notifications = records(runtime, "notification_outbox")
    assert len(events) == len(notifications) == 2
    service.run_cycle(**kwargs)
    assert records(runtime, "operational_incident_events") == events
    assert records(runtime, "notification_outbox") == notifications
    assert reader.calls == 1
    state = service.current(now=NOW)
    service.request(
        now=NOW, retry_of_run_id=service.health(state, now=NOW).recovery_run_id
    )
    reader.failure = None
    service.run_cycle(**kwargs)
    assert service.health(service.current(now=NOW), now=NOW).level == "S0"
    assert not OperationalIncidentRepository(runtime).list_active()
    assert records(runtime, "operational_incidents")[0]["incident_status"] == "RESOLVED"
    count = len(records(runtime, "notification_outbox"))
    assert count == 4
    service.sync_health_incident(
        now=NOW + timedelta(seconds=1), notification_channel="fake"
    )
    assert len(records(runtime, "notification_outbox")) == count
    # Only FakeSender is ever invoked. Real Outbox leases and delivery persist.
    sender = FakeSender()
    outbox = NotificationOutboxService(runtime)
    for _ in range(count):
        assert outbox.deliver_once(sender) is not None
    assert len(sender.calls) == count
    assert outbox.deliver_once(sender) is None
    assert_read_only(runtime)


@pytest.mark.parametrize("failure_phase", ["detection", "resolution"])
def test_event_repairs_outbox_after_exit_even_when_incident_resolved(
    tmp_path, monkeypatch, failure_phase
):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    original = NotificationOutboxService.enqueue
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: NOW,
        notification_channel="fake",
    )
    calls = 0

    def fail_at_boundary(self, **kwargs):
        nonlocal calls
        calls += 1
        if calls == (1 if failure_phase == "detection" else 2):
            raise SystemExit("synthetic exit after immutable incident event")
        return original(self, **kwargs)

    monkeypatch.setattr(NotificationOutboxService, "enqueue", fail_at_boundary)
    with pytest.raises(SystemExit, match="synthetic exit"):
        service.run_cycle(**kwargs)
    assert len(records(runtime, "notification_outbox")) == (
        0 if failure_phase == "detection" else 1
    )
    monkeypatch.setattr(NotificationOutboxService, "enqueue", original)
    restarted = CurrentSalesRecoveryService(runtime, expected_cadence=CADENCE)
    restarted.run_cycle(**kwargs)
    assert len(records(runtime, "notification_outbox")) == 2
    assert not OperationalIncidentRepository(runtime).list_active()
    assert reader.calls == 1
    assert_read_only(runtime)


def test_prior_trade_day_incident_ends_without_claiming_historical_recovery(tmp_path):
    runtime, _, service = _runtime(tmp_path, enabled=False)
    service.request(now=NOW)
    service.sync_health_incident(now=NOW, notification_channel="fake")
    old = OperationalIncidentRepository(runtime).list_active()[0]
    later = NOW + timedelta(days=1)
    service.request(now=later)
    service.sync_health_incident(now=later, notification_channel="fake")
    old = OperationalIncidentRepository(runtime).get(old.incident_id)
    assert old.incident_status is IncidentStatus.RESOLVED
    assert (
        "不推断历史平台恢复成功"
        in OperationalIncidentRepository(runtime)
        .list_events(old.incident_id)[-1]
        .event_payload["transition"]["reason"]
    )
    assert len(OperationalIncidentRepository(runtime).list_active()) == 1
    assert_read_only(runtime)


def test_notification_failure_does_not_stop_calibration_or_change_health(
    tmp_path, monkeypatch
):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    original = NotificationOutboxService.enqueue

    def unavailable(self, **kwargs):
        raise RuntimeError("synthetic outbox failure")

    monkeypatch.setattr(NotificationOutboxService, "enqueue", unavailable)
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: NOW,
        notification_channel="fake",
    )
    cycle = service.run_cycle(**kwargs)
    assert cycle.errors == ("CURRENT_SALES_INCIDENT_SYNC_FAILED",)
    assert reader.calls == 1
    assert service.health(service.current(now=NOW), now=NOW).level == "S0"
    assert not records(runtime, "notification_outbox")
    monkeypatch.setattr(NotificationOutboxService, "enqueue", original)
    assert not service.run_cycle(**kwargs).errors
    assert len(records(runtime, "notification_outbox")) == 2
    assert reader.calls == 1


def test_regular_cadence_read_is_not_a_confirmed_recovery_failure(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    service.run_cycle(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: NOW,
        regular_observation=True,
    )
    fresh = service.current(now=NOW)
    later = fresh.selected.observed_at + CADENCE
    reader.failure = ConfirmedCalibrationFailure(
        scope="PLATFORM", evidence_sha256="b" * 64
    )
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: later,
        regular_observation=True,
    )
    service.run_cycle(**kwargs)
    assert reader.calls == 2
    assert service.health(service.current(now=later), now=later).level == "S1"
    events = records(runtime, "automation_run_events")
    assert sum(row["event_type"] == OBSERVATION_EVENT for row in events) == 1
    service.run_cycle(**kwargs)
    assert reader.calls == 2
    later += CADENCE
    service.run_cycle(**kwargs)
    assert reader.calls == 3
    assert service.health(service.current(now=later), now=later).level == "S4"
    assert_read_only(runtime)


def test_successful_regular_reads_keep_current_fresh_without_repeated_recovery(
    tmp_path,
):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    original = reader.capture
    current = NOW
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: current,
        regular_observation=True,
        notification_channel="fake",
    )
    service.run_cycle(**kwargs)
    previous_ref = service.current(now=current).selected.source_ref
    for step in (1, 2):
        shift = step * CADENCE
        current = NOW + shift
        reader.capture = replace(
            original,
            scan_started_at=original.scan_started_at + shift,
            scan_completed_at=original.scan_completed_at + shift,
            rows=tuple(
                replace(row, observed_at=row.observed_at + shift)
                for row in original.rows
            ),
        )
        assert not service.run_cycle(**kwargs).errors
        state = service.current(now=current)
        assert state.quantity == 5 and state.freshness == "FRESH"
        assert state.selected.source_ref != previous_ref
        previous_ref = state.selected.source_ref
        assert service.health(state, now=current).level == "S0"
        service.run_cycle(**kwargs)
        assert reader.calls == step + 1
    events = records(runtime, "automation_run_events")
    assert sum(row["event_type"] == OBSERVATION_EVENT for row in events) == 2
    assert (
        sum(row["event_type"] == "CURRENT_SALES_RECOVERY_REQUESTED" for row in events)
        == 1
    )
    assert len(records(runtime, "notification_outbox")) == 2
    assert_read_only(runtime)


def host_args(tmp_path, monkeypatch):
    monkeypatch.setenv("PRA_CURRENT_SALES_CADENCE_SECONDS", "900")
    monkeypatch.setenv("DEFAULT_NOTIFICATION_CHANNEL", "fake")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_automation_service",
            "--once",
            "--runtime-db",
            str(tmp_path / "runtime.sqlite3"),
            "--heartbeat",
            str(tmp_path / "heartbeat.json"),
        ],
    )


@pytest.mark.parametrize("default_clock", [False, True])
def test_host_runs_restarts_and_retains_existing_pause(tmp_path, monkeypatch, default_clock):
    from app.adapters import mayi_huatuan_uia as uia
    monkeypatch.setattr(uia, "uia_utc_now", lambda: NOW)
    host_args(tmp_path, monkeypatch)
    monkeypatch.setattr(
        RuntimeMasterDataProvider,
        "snapshot",
        lambda self: SimpleNamespace(mappings=_mappings()),
    )
    reader = Reader()
    assert host.main(current_sales_reader=reader, clock=None if default_clock else lambda: NOW) == 0
    heartbeat = json.loads((tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert (
        heartbeat["status"] == "STOPPED"
        and heartbeat["mode"] == "CURRENT_SALES_READ_ONLY"
    )
    assert heartbeat["platform_write_handlers_registered"] is False
    assert reader.calls == 1
    assert host.main(current_sales_reader=reader, clock=lambda: NOW) == 0
    assert reader.calls == 1
    runtime, repo, service = _runtime(tmp_path, enabled=False)
    future = NOW + timedelta(hours=1)
    assert host.main(current_sales_reader=reader, clock=lambda: future) == 0
    assert reader.calls == 1
    assert not service.configured_job().enabled
    assert_read_only(runtime)


def test_host_accepts_bounded_uia_reader_and_reuses_source_after_restart(
    tmp_path, monkeypatch
):
    from app.services.operational_time import OperationalTimeService
    from tests.test_mayi_huatuan_uia import (
        ScriptedProductPort,
        _product_tokens,
        _tree,
    )

    host_args(tmp_path, monkeypatch)
    monkeypatch.setattr(
        RuntimeMasterDataProvider,
        "snapshot",
        lambda self: SimpleNamespace(mappings=_mappings()),
    )
    tokens = _product_tokens("today", day=OperationalTimeService().classify(NOW).platform_trade_date)
    tree = _tree(tokens)
    port = ScriptedProductPort(now=NOW, views={"today": [tree, tree]})
    reader = port.reader()
    assert host.main(current_sales_reader=reader, clock=lambda: port.now) == 0
    assert host.main(current_sales_reader=reader, clock=lambda: port.now) == 0
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository

    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    service = CurrentSalesRecoveryService(runtime, expected_cadence=CADENCE)
    assert service.current(now=port.now).quantity == 3 and port.observations == 2
    heartbeat = json.loads((tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert heartbeat["status"] == "STOPPED"
    assert heartbeat["platform_write_handlers_registered"] is False
    assert_read_only(runtime)


def test_windows_uia_cli_selects_fixed_factory_and_keeps_read_only_host(tmp_path, monkeypatch):
    from app.adapters import mayi_huatuan_windows_uia as native
    host_args(tmp_path, monkeypatch)
    sys.argv.append("--windows-uia-read-only")
    monkeypatch.setattr(RuntimeMasterDataProvider, "snapshot", lambda self: SimpleNamespace(mappings=_mappings()))
    calls = []
    reader = Reader()
    monkeypatch.setattr(native, "build_windows_order_reader", lambda **kwargs: calls.append(kwargs) or reader)
    assert host.main(clock=lambda: NOW) == 0
    assert calls == [{"uri_file": None, "native": True, "credential_config": None,
                      "max_seconds": 300, "absolute_deadline": None}] and reader.calls == 1
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    assert CurrentSalesRecoveryService(runtime, expected_cadence=CADENCE).current(now=NOW).quantity == 5
    assert_read_only(runtime)


def test_host_absolute_deadline_stops_after_resume_without_another_cycle(tmp_path, monkeypatch):
    host_args(tmp_path, monkeypatch)
    sys.argv.remove("--once")
    args = host.build_parser().parse_args(sys.argv[1:])
    args.stop_at = NOW + timedelta(seconds=10)
    state = {"now": NOW}
    monkeypatch.setattr(RuntimeMasterDataProvider, "snapshot", lambda self: SimpleNamespace(mappings=_mappings()))
    monkeypatch.setattr(host.time, "sleep", lambda seconds: state.update(now=NOW + timedelta(hours=3)))
    reader = Reader()
    assert host._run_current_sales_host(args, cadence=CADENCE, reader=reader, clock=lambda: state["now"]) == 0
    assert reader.calls == 1
    heartbeat = json.loads((tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert heartbeat["status"] == "STOPPED" and heartbeat["reason"] == "STOP_DEADLINE"
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
    runtime = SQLiteRuntimeRepository(args.runtime_db)
    assert all(row["started_at"] is None or row["started_at"] < args.stop_at.isoformat()
               for row in records(runtime, "automation_runs"))


def test_recovery_stop_check_prevents_materializing_or_claiming_runs(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    before = records(runtime, "automation_runs")
    result = service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW,
                               should_stop=lambda: True, regular_observation=True)
    assert result.blocked_reason == "STOP_REQUEST" and reader.calls == 0
    assert records(runtime, "automation_runs") == before


def test_automation_stop_check_prevents_next_claim_in_same_cycle(tmp_path):
    from app.services.automation import AutomationService, FULL_MARKET_SCAN
    from app.automation_models import AutomationRunOutcome
    from app.enums import AutomationRunStatus
    runtime, repo, service = _runtime(tmp_path)
    service.request(now=NOW)
    service.request_observation(now=NOW)
    state = {"stopped": False, "calls": 0}
    def handler(run, context):
        state.update(stopped=True, calls=state["calls"] + 1)
        return AutomationRunOutcome(AutomationRunStatus.SUCCESS)
    result = AutomationService(repo, handlers={FULL_MARKET_SCAN: handler}, clock=lambda: NOW,
                should_stop=lambda: state["stopped"]).run_cycle()
    assert state["calls"] == 1 and len(result.claimed_run_ids) == 1
    assert result.blocked_reason == "STOP_REQUEST"


def test_host_stop_at_parser_requires_timezone():
    with pytest.raises(Exception, match="timezone"):
        host._parse_stop_at("2026-10-12T19:10:00")
    assert host._parse_stop_at("2026-10-12T19:10:00+08:00").hour == 11


def test_host_keeps_disabled_legacy_history_and_stops_between_cycles(tmp_path, monkeypatch):
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
    from app.repositories.automation_repository import AutomationRepository
    from app.services.automation import ensure_default_automation_jobs

    host_args(tmp_path, monkeypatch)
    sys.argv.remove("--once")
    stop_file = tmp_path / "stop.request"
    sys.argv += ["--stop-file", str(stop_file)]
    monkeypatch.setattr(RuntimeMasterDataProvider, "snapshot", lambda self: SimpleNamespace(mappings=_mappings()))
    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    runtime.init_schema()
    repo = AutomationRepository(runtime)
    ensure_default_automation_jobs(repo, platform_name="蚂蚁花团供应商", now=NOW)
    for job in repo.list_jobs():
        repo.upsert_job(replace(job, enabled=False), now=NOW)
    before = records(runtime, "automation_jobs")
    monkeypatch.setattr(host.time, "sleep", lambda seconds: stop_file.write_text("stop", encoding="utf-8"))
    reader = Reader()
    assert host.main(current_sales_reader=reader, clock=lambda: NOW) == 0
    assert reader.calls == 1
    heartbeat = json.loads((tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert heartbeat["status"] == "STOPPED" and heartbeat["reason"] == "STOP_REQUEST"
    after = {row["job_id"]: row for row in records(runtime, "automation_jobs")}
    assert all(after[row["job_id"]] == row for row in before)
    count = len(records(runtime, "automation_runs"))
    stop_file.unlink()
    assert host.main(current_sales_reader=reader, clock=lambda: NOW) == 0
    assert reader.calls == 1 and len(records(runtime, "automation_runs")) == count
    assert_read_only(runtime)


@pytest.mark.parametrize("blocker", ["missing_cadence", "legacy", "uri_without_flag", "reader_and_flag", "dependency"])
def test_windows_uia_cli_rejects_unqualified_startup_before_runtime(tmp_path, monkeypatch, blocker):
    from app.adapters import mayi_huatuan_windows_uia as native
    host_args(tmp_path, monkeypatch)
    def unavailable(**kwargs):
        raise ValueError("WINDOWS_UIA_DEPENDENCY_UNAVAILABLE")
    monkeypatch.setattr(native, "build_windows_order_reader", unavailable)
    if blocker == "uri_without_flag":
        sys.argv += ["--miniprogram-uri-file", str(tmp_path / "private.txt")]
    else:
        sys.argv.append("--windows-uia-read-only")
    if blocker == "missing_cadence":
        monkeypatch.delenv("PRA_CURRENT_SALES_CADENCE_SECONDS")
    if blocker == "legacy":
        sys.argv.append("--enable-order-read-only")
    with pytest.raises(ValueError):
        host.main(current_sales_reader=Reader() if blocker == "reader_and_flag" else None, clock=lambda: NOW)
    assert not (tmp_path / "runtime.sqlite3").exists()


@pytest.mark.parametrize("blocker", ["reader", "legacy_flag", "legacy_job", "lock"])
def test_host_fail_closed_before_read_or_legacy_dispatch(
    tmp_path, monkeypatch, blocker
):
    host_args(tmp_path, monkeypatch)
    reader = Reader()
    if blocker == "reader":
        with pytest.raises(ValueError, match="qualified read-only reader"):
            host.main()
        assert not (tmp_path / "runtime.sqlite3").exists()
    elif blocker == "legacy_flag":
        sys.argv.append("--enable-order-read-only")
        with pytest.raises(ValueError, match="legacy"):
            host.main(current_sales_reader=reader)
        assert not (tmp_path / "runtime.sqlite3").exists()
    elif blocker == "legacy_job":
        runtime, repo, _ = _runtime(tmp_path)
        from app.services.automation import ensure_default_automation_jobs

        ensure_default_automation_jobs(repo, platform_name="蚂蚁花团供应商", now=NOW)
        before = records(runtime, "automation_jobs")
        assert host.main(current_sales_reader=reader, clock=lambda: NOW) == 2
        assert records(runtime, "automation_jobs") == before
        assert not records(runtime, "automation_runs")
    else:
        heartbeat = tmp_path / "heartbeat.json"
        heartbeat.write_text('{"owner":"running"}', encoding="utf-8")
        with host.ProcessFileLock(
            host.automation_service_lock_path(tmp_path / "runtime.sqlite3")
        ):
            assert host.main(current_sales_reader=reader) == 2
        assert json.loads(heartbeat.read_text(encoding="utf-8")) == {"owner": "running"}
        assert not (tmp_path / "runtime.sqlite3").exists()
    assert reader.calls == 0


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "1.5", "infinity"])
def test_shared_cadence_rejects_invalid_configuration(raw):
    with pytest.raises(ValueError):
        current_sales_cadence_from_environment(
            {"PRA_CURRENT_SALES_CADENCE_SECONDS": raw}
        )


def test_web_and_queue_use_same_explicit_environment_setting(tmp_path, monkeypatch):
    source = {
        "PRA_ENV": "development",
        "PRA_WEB_PUBLIC_SCHEME": "http",
        "PRA_COOKIE_SECURE": "false",
        "PRA_CURRENT_SALES_CADENCE_SECONDS": "900",
    }
    settings = OperationsWebSettings.from_environment(source, project_root=tmp_path)
    assert settings.current_sales_expected_cadence == CADENCE
    runtime, _, _ = _runtime(tmp_path)
    _, container, _ = _recovery_web(runtime, tmp_path)
    container = replace(
        container,
        settings=replace(
            container.settings,
            current_sales_expected_cadence=settings.current_sales_expected_cadence,
        ),
    )
    app = create_application(container)
    assert app.execution_authorization.current_sales_expected_cadence == CADENCE
    assert app.current_sales_recovery.expected_cadence == CADENCE
    monkeypatch.setenv("PRA_ENV", "development")
    monkeypatch.setenv("PRA_CURRENT_SALES_CADENCE_SECONDS", "900")
    coordinator = build_execution_coordinator(
        runtime,
        SimpleNamespace(executor=None),
        products=tmp_path / "products.xlsx",
        queue_dir=tmp_path / "queue",
    )
    assert coordinator.service.current_sales_expected_cadence == CADENCE
    assert current_sales_cadence_from_environment({}) is None
