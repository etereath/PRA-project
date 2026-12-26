from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
import html
import json
import re
from types import SimpleNamespace
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from app.adapters.mayi_huatuan_order import page_capture_from_json
from app.enums import AutomationRunStatus, ReviewTaskStatus
from app.operations_web.app import create_application
from app.operations_web.auth import Capability, Principal, PrincipalCapabilityBackend
from app.operations_web.composition import OperationsWebPaths, OperationsWebSettings, build_container
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.repositories.workbook_repository import save_table_records
from app.review_policy import allowed_review_statuses
from app.services.automation import AutomationExecutionContext
from app.services.current_sales_recovery import CurrentSalesRecoveryService
from app.services.current_sales_observation import CurrentTradeDaySalesCapture, CurrentTradeDaySalesRow
from app.services.daily_closing import DailyClosingService, closing_jobs, CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID, REVIEW_TYPE
from app.services.notification_outbox import NotificationOutboxService, FeishuOutboxSender
from app.services.operational_time import OperationalTimeService
from tests.test_current_sales_recovery import _runtime
from tests.test_order_observation import FIXTURE, _mappings
from tests.test_operations_web_read_models import _call_app, _login, _write_products
from tests.test_daily_supply import _inventory
from app.services.runtime_master_data import RuntimeMasterDataProvider
from tests.test_current_sales_host import host_args
from scripts import run_automation_service as host


DAY = date(2026, 7, 31)
NINETEEN = datetime(2026, 7, 31, 11, tzinfo=timezone.utc)


class ClosingReader:
    def __init__(self, clock):
        self.clock = clock
        self.history_calls = 0
        self.current_calls = 0
        self.history_failure = False
        self.partial = False
        self.ack_failure = False
        self.history_qty = 10
        self.current_total = None
        self.last_historical = False

    def read_orders_read_only(self, request):
        assert request.execution_mode == "READ_ONLY"
        now = self.clock()
        current_day = OperationalTimeService().classify(now).platform_trade_date
        self.last_historical = request.requested_platform_trade_date < current_day
        assert self.last_historical, "intraday observations must use cumulative sales"
        if self.last_historical:
            self.history_calls += 1
            if self.history_failure:
                raise TimeoutError("synthetic historical page timeout")
        else:
            self.current_calls += 1
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        data["selected_platform_trade_date"] = request.requested_platform_trade_date.isoformat()
        data["scan_started_at"] = data["scan_completed_at"] = now.isoformat()
        created = f"{request.requested_platform_trade_date} 17:00:00" if self.last_historical else now.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        quantities = iter((self.current_total // 2, self.current_total - self.current_total // 2)) if self.current_total is not None else None
        for row in data["rows"]:
            row["order_created_at"] = created
            row["observed_at"] = now.isoformat()
            row["purchase_sequence"] = "第7次购买"
            if self.last_historical:
                row["order_qty"] = self.history_qty
            elif quantities is not None and row["platform_product_name"] == "合成玫瑰甲":
                row["order_qty"] = next(quantities)
        if self.partial and self.last_historical:
            data["scroll_completed"] = False
            data["no_more_marker_visible"] = False
        return page_capture_from_json(data)

    def read_current_trade_day_sales_read_only(self, request):
        now = self.clock()
        self.last_historical = False
        self.current_calls += 1
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        quantities = iter((self.current_total // 2, self.current_total - self.current_total // 2)) if self.current_total is not None else None
        totals = {}
        for row in data["rows"]:
            quantity = int(row["order_qty"])
            if quantities is not None and row["platform_product_name"] == "合成玫瑰甲":
                quantity = next(quantities)
            key = (row["platform_product_name"], row["grade"])
            totals[key] = totals.get(key, 0) + quantity
        return CurrentTradeDaySalesCapture(
            request.requested_platform_trade_date, now, now,
            tuple(CurrentTradeDaySalesRow(name, grade, qty) for (name, grade), qty in totals.items()),
            "扎", True, "NO_MORE", "EXPLICIT_PAGE_DATE", "a" * 64, "b" * 64,
        )

    def acknowledge_last_result(self):
        if self.ack_failure and self.last_historical:
            raise OSError("synthetic ACK response loss")


@pytest.fixture
def cycle(tmp_path):
    runtime, repo, service = _runtime(tmp_path)
    for job in closing_jobs():
        repo.upsert_job(job, now=NINETEEN)
    state = {"now": NINETEEN}
    def clock():
        return state["now"]
    reader = ClosingReader(clock)
    def run():
        return service.run_cycle(reader=reader, mappings_provider=_mappings, clock=clock,
            notification_channel="fake", regular_observation=True, owner_token="isolated-combined-host")
    return runtime, repo, service, DailyClosingService(runtime), reader, state, run


def _window(monkeypatch, status, start=DAY, end=DAY):
    rule = dict(platform_name="蚂蚁花团供应商", start_trade_date=start.isoformat(),
                end_trade_date=end.isoformat(), status=status)
    monkeypatch.setenv("PRA_TRADING_WINDOWS", json.dumps([rule]))
    return rule


def test_trade_windows_require_explicit_unambiguous_owner_decision(monkeypatch):
    from app.services.trading_status import trading_status

    platform = "蚂蚁花团供应商"
    monkeypatch.delenv("PRA_TRADING_WINDOWS", raising=False)
    assert trading_status(platform, DAY) == "UNKNOWN"
    rule = _window(monkeypatch, "CONFIRMED_CLOSED")
    assert trading_status(platform, DAY) == "CONFIRMED_CLOSED"
    assert trading_status("锦成", DAY) == trading_status(platform, DAY + timedelta(days=1)) == "UNKNOWN"
    for invalid in ("bad", "[{}]", json.dumps([rule, dict(rule, status="CONFIRMED_OPEN")]),
                    json.dumps([dict(rule, end_trade_date="2026-07-30")])):
        monkeypatch.setenv("PRA_TRADING_WINDOWS", invalid)
        assert trading_status(platform, DAY) == "UNKNOWN"


def test_closed_skips_empty_work_once_without_claiming_zero(cycle, monkeypatch):
    runtime, _, _, service, reader, _, run = cycle
    before = _inventory(runtime)
    _window(monkeypatch, "CONFIRMED_CLOSED", end=DAY + timedelta(days=1))
    for _ in range(2):
        assert not run().errors
    from app.services.uia_listing_runtime import UiaListingHandlers, uia_listing_jobs
    _, repo, recovery, _, _, _, _ = cycle
    for job in uia_listing_jobs():
        repo.upsert_job(job, now=NINETEEN)
    assert not recovery.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NINETEEN,
        notification_channel="fake", uia_listing=UiaListingHandlers(runtime, reader, None, None)).errors
    assert not any(item.job_id in {job.job_id for job in uia_listing_jobs()} for item in repo.list_runs(limit=20))
    assert reader.history_calls == reader.current_calls == 0
    model = service.view(DAY)
    result, = model["results"].values()
    assert result.parent_status == "SKIPPED" and result.child_status is None
    assert result.read_result == "skipped" and not result.locked and not result.batch_id
    assert not model["history"] and not model["reviews"] and _inventory(runtime) == before


def test_closed_next_trade_day_does_not_hide_previous_day_closing(cycle, monkeypatch):
    _, _, _, service, reader, state, run = cycle
    tomorrow = DAY + timedelta(days=1)
    _window(monkeypatch, "CONFIRMED_CLOSED", tomorrow, tomorrow)
    state["now"] = NINETEEN - timedelta(hours=1)
    run()
    state["now"] = NINETEEN
    run()
    assert reader.current_calls == 0 and reader.history_calls == 1
    result, = service.view(DAY)["results"].values()
    assert result.target_trade_date == DAY and result.read_result == "orders_found" and result.locked
    assert not service.history(tomorrow)


def test_open_without_wechat_keeps_failed_child_visible_and_preserves_review(cycle, monkeypatch):
    from app.adapters.mayi_huatuan_uia import UiaReadError
    from app.operations_web.closing import render_closing
    from app.operations_web.queries import OperationsQueryService

    runtime, _, _, service, reader, state, run = cycle
    _window(monkeypatch, "CONFIRMED_OPEN", end=DAY + timedelta(days=1))

    def unavailable(request):
        raise UiaReadError("UIA_READER_PORT_FAILED")

    monkeypatch.setattr(reader, "read_orders_read_only", unavailable)
    monkeypatch.setattr(reader, "read_current_trade_day_sales_read_only", unavailable)
    run()
    run()
    model = service.view(DAY)
    assert model["trading_status"] == "CONFIRMED_OPEN"
    assert len(model["results"]) == 2 and not model["history"]
    for result in model["results"].values():
        assert (result.parent_status, result.child_status, result.read_result) == ("SUCCESS", "FAILED", "read_failed")
        assert not result.locked
    assert "读取失败" in render_closing(model, csrf_token="test", can_maintain=False)
    base = runtime.db_path.parent
    paths = OperationsWebPaths(runtime.db_path, base / "products.xlsx", base / "price.xlsx",
                               base / "listing.xlsx", base / "queue")
    query = OperationsQueryService(runtime, paths, now_provider=lambda: state["now"])
    rows = query._run_table(page=1, page_size=20).rows
    assert any(row[2] == DAY.isoformat() and "SUCCESS" in row[3] and "读取失败" in row[3] for row in rows)
    for parent, _, _ in model["runs"]:
        detail = query._run_detail(parent.run_id)
        assert detail.state.state.value == "failed" and "读取失败" in detail.state.title
    review, = model["reviews"]
    _window(monkeypatch, "CONFIRMED_CLOSED", end=DAY + timedelta(days=1))
    run()
    after = service.view(DAY)
    assert after["reviews"] == (review,) and after["results"] == model["results"]


def test_only_complete_trusted_empty_is_zero(cycle, monkeypatch):
    from app.adapters.mayi_huatuan_order import MayiHuatuanOrderPageCapture

    runtime, _, _, service, reader, _, run = cycle
    before = _inventory(runtime)
    _window(monkeypatch, "CONFIRMED_OPEN")
    monkeypatch.setattr(reader, "read_orders_read_only", lambda request:
                        MayiHuatuanOrderPageCapture(DAY, NINETEEN, NINETEEN, True, True, False, True, 1))
    run()
    run()
    model = service.view(DAY)
    result, = model["results"].values()
    assert result.read_result == "zero_orders_complete" and result.locked
    assert len(model["history"]) == 1 and model["history"][0]["quantity"] == 0
    assert not model["reviews"] and _inventory(runtime) == before


@pytest.mark.parametrize("refund_only", [False, True])
def test_closing_retains_zero_refunds_in_hashed_source_and_rejects_tampering(cycle, refund_only, monkeypatch):
    from decimal import Decimal
    import sqlite3
    runtime, _, _, closing_service, reader, _, run = cycle
    original = reader.read_orders_read_only
    def refunded(request):
        capture = original(request)
        refunds = tuple(replace(row, order_qty=0, order_transaction_amount="0", purchase_sequence=None) for row in capture.rows[:1])
        return replace(capture, rows=() if refund_only else capture.rows, zero_refund_rows=refunds)
    reader.read_orders_read_only = refunded
    reader.ack_failure = True  # persisted source recovery must retain refunds too
    inventory = _inventory(runtime)
    assert not run().errors
    evidence = closing_service.history(DAY)[0]
    assert evidence["zero_refund_count"] == 1
    assert evidence["purchase_sequence_missing"] == 1
    assert evidence["quantity"] == (0 if refund_only else 30)
    from app.operations_web.closing import render_closing
    view = closing_service.view(DAY)
    assert len(view["zero_refund_items"]) == 1
    assert "已退款" in render_closing(view, csrf_token="synthetic", can_maintain=False)
    assert _inventory(runtime) == inventory
    run()
    assert reader.history_calls == 1 and len(closing_service.history(DAY)) == 1
    batch_id = evidence["observation_batch_id"]
    assert DailyClosingService(SQLiteRuntimeRepository(runtime.db_path)).qualified_batch(batch_id, target=DAY) == {
        k: evidence[k] for k in ("observation_batch_id", "content_sha256", "observed_at", "order_count", "zero_refund_count", "quantity", "transaction_amount", "purchase_sequence_missing")}
    with closing(runtime.connect_read()) as connection:
        stored = connection.execute("SELECT requested_range_json FROM order_observation_batches WHERE observation_batch_id=?", (batch_id,)).fetchone()
        metadata = json.loads(stored[0])
        count = connection.execute("SELECT COUNT(*) FROM order_observation_items WHERE observation_batch_id=?", (batch_id,)).fetchone()[0]
    assert count == (0 if refund_only else 3)
    assert metadata["zero_refund_items"][0]["source_status"] == "REFUNDED"
    assert Decimal(metadata["zero_refund_items"][0]["order_transaction_amount"]) == 0
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), closing(runtime.connect_write()) as connection, connection:
        metadata["zero_refund_items"][0]["platform_product_name"] = "changed refund identity"
        connection.execute("UPDATE order_observation_batches SET requested_range_json=? WHERE observation_batch_id=?",
                           (json.dumps(metadata), batch_id))
    original_read = runtime.connect_read
    class CorruptSourceRead:
        def __init__(self):
            self.connection = original_read()
        def execute(self, sql, params=()):
            cursor = self.connection.execute(sql, params)
            if sql.startswith("SELECT * FROM order_observation_batches"):
                row = dict(cursor.fetchone())
                row["requested_range_json"] = json.dumps(metadata)
                return SimpleNamespace(fetchone=lambda: row)
            return cursor
        def close(self):
            self.connection.close()
    monkeypatch.setattr(runtime, "connect_read", CorruptSourceRead)
    with pytest.raises(ValueError, match="hash|capability"):
        closing_service.qualified_batch(batch_id, target=DAY)


@pytest.mark.parametrize("starting_stock", [0, 15])
def test_activated_closing_posts_once_and_corrects_the_same_sku_baseline(tmp_path, monkeypatch, starting_stock):
    from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM, MayiHuatuanOrderPageCapture, MayiHuatuanOrderPageRow
    from app.repositories.automation_repository import AutomationRepository
    from app.repositories.inventory_repository import InventoryRepository
    from app.repositories.master_data_repository import RuntimeMasterDataRepository
    from app.services.automation import AutomationService, FULL_MARKET_SCAN, ORDER_SCAN, ensure_default_automation_jobs
    from app.services.authoritative_inventory import InventoryApplicationService, sqlite_logical_snapshot_sha256
    from scripts.activate_f3_operating_cycle import activate
    from tests import test_runtime_master_data as md
    from tests.inventory_cutover_support import insert_cutover_order_snapshot

    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    runtime.init_schema()
    repo = AutomationRepository(runtime)
    now = NINETEEN - timedelta(days=1, hours=3)
    ensure_default_automation_jobs(repo, platform_name=MAYI_HUATUAN_PLATFORM, now=now)
    monkeypatch.setattr(md, "PLATFORM", MAYI_HUATUAN_PLATFORM)
    products, mappings = md._sources(tmp_path)
    master_service, _, imported = md._import_candidate(runtime, products, mappings)
    md._activate_candidate(master_service, imported, products, mappings)
    catalog = RuntimeMasterDataRepository(runtime)
    product, = catalog.list_products()
    batch = insert_cutover_order_snapshot(runtime, batch_id="f3-inventory-start",
        platform_name=MAYI_HUATUAN_PLATFORM, platform_trade_date=DAY - timedelta(days=1),
        observed_at=now - timedelta(minutes=1))
    InventoryApplicationService(runtime, clock=lambda: now).bootstrap(
        [replace(product, current_stock=starting_stock)], snapshot_sha256="sha256:" + "a" * 64,
        runtime_snapshot_sha256=sqlite_logical_snapshot_sha256(runtime), cutover_order_observation_batch_id=batch,
        actor="owner", idempotency_key="stock-bootstrap", freeze_validator=lambda: True)
    assert activate(runtime, now=now, actor="owner")["first_stock_trade_date"] == DAY.isoformat()
    assert activate(runtime, now=now, actor="owner")["status"] == "ALREADY_ACTIVE"
    now = NINETEEN
    quantity = 5

    class Reader:
        def read_orders_read_only(self, request):
            row = MayiHuatuanOrderPageRow(f"{DAY} 17:00:00", product.product_name, product.grade,
                                           quantity, 20 if quantity else 0, now, 1)
            return MayiHuatuanOrderPageCapture(DAY, now, now, True, True, True, False, 1,
                rows=(row,) if quantity else (), zero_refund_rows=() if quantity else (row,))

    def process():
        # Reopen the database and reconstruct the owner on every invocation.
        reopened = SQLiteRuntimeRepository(runtime.db_path)
        closing_service = DailyClosingService(reopened)
        dispatch, read = closing_service.handlers(reader=Reader(), mappings_provider=catalog.compiled_mappings,
                                                  clock=lambda: now)
        AutomationService(AutomationRepository(reopened), clock=lambda: now,
            handlers={FULL_MARKET_SCAN: dispatch, ORDER_SCAN: read},
            allowed_job_ids={CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID}).run_cycle()
        return InventoryRepository(reopened).get_balance(product.internal_sku).current_qty

    service = DailyClosingService(runtime)
    service.tick(now=now, notification_channel="fake")
    if starting_stock == 0:
        for _ in range(2):
            assert process() == 0
            service.tick(now=now, notification_channel="fake")
        model = service.view(DAY)
        assert not model["history"] and len(model["reviews"]) == 1
        results = list(model["results"].values())
        assert len(results) == 2 and results[0].batch_id == results[1].batch_id
        for result in results:
            assert result.read_result == "orders_found" and not result.locked
            assert "余额不足" in result.inventory_result
        with closing(runtime.connect_read()) as c:
            assert not c.execute("SELECT 1 FROM inventory_transactions "
                                 "WHERE source_type='DAILY_CLOSING_ORDERS'").fetchone()
        return
    assert process() == 10
    assert process() == 10
    result, = service.view(DAY)["results"].values()
    assert result.read_result == "orders_found" and result.locked and "-5" in result.inventory_result
    assert len(service.history(DAY)) == 1
    for quantity, expected in [(3, 12), (0, 15), (16, 15)]:
        now += timedelta(minutes=1)
        service.request_maintenance(Principal("owner", frozenset({"SYSTEM_ADMIN"})),
            authorization=PrincipalCapabilityBackend(), target=DAY, reason="核对订单",
            idempotency_key=f"adjust-{quantity}", expected_source=service.history(DAY)[0]["observation_batch_id"], now=now)
        assert process() == expected
    assert len(service.history(DAY)) == 3
    with closing(runtime.connect_read()) as c:
        assert [r[0] for r in c.execute("SELECT inventory_delta FROM inventory_transactions "
            "WHERE source_type='DAILY_CLOSING_ORDERS' ORDER BY rowid")] == [-5, 2, 3]


def test_cross_day_closing_locks_once_without_changing_current_sales_or_inventory(cycle):
    runtime, _, service, closing_service, reader, state, run = cycle
    before = _inventory(runtime)
    state["now"] = NINETEEN - timedelta(minutes=30)
    run()
    assert reader.history_calls == 0 and service.current(now=state["now"]).quantity == 5
    state["now"] = NINETEEN
    assert not run().errors
    model = closing_service.view(DAY)
    assert model["history"][0]["quantity"] == 30
    assert model["snapshot"] and all(item.purchase_sequence == 7 for item in model["snapshot"].items)
    assert service.current(now=state["now"]).quantity == 5
    state["now"] += timedelta(hours=1)
    run()
    assert service.current(now=state["now"]).scope.platform_trade_date == DAY + timedelta(days=1)
    assert service.current(now=state["now"]).quantity == 5
    restarted = CurrentSalesRecoveryService(SQLiteRuntimeRepository(runtime.db_path), expected_cadence=timedelta(minutes=15))
    restarted.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: state["now"], notification_channel="fake")
    assert reader.history_calls == 1
    assert len(closing_service.history(DAY)) == 1
    assert _inventory(runtime) == before


def test_two_failures_stop_at_closing_s2_and_do_not_degrade_current_provider(cycle):
    runtime, _, service, closing_service, reader, state, run = cycle
    reader.history_failure = True
    run()
    assert reader.history_calls == 1
    run()
    assert reader.history_calls == 2
    for _ in range(2):
        run()
    assert reader.history_calls == 2
    model = closing_service.view(DAY)
    assert not model["history"] and model["active"] is None
    assert len(model["reviews"]) == 1
    assert model["reviews"][0].review_payload["severity"] == "S2"
    assert allowed_review_statuses(model["reviews"][0]) == ()
    assert service.health(service.current(now=state["now"]), now=state["now"]).level == "S0"
    with closing(runtime.connect_read()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM notification_outbox WHERE notification_type=?", (REVIEW_TYPE,)).fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM notification_outbox WHERE related_review_task_id=?", (model["reviews"][0].review_task_id,)).fetchone()[0] == 1


def test_partial_frozen_source_is_never_locked_as_zero(cycle):
    _, _, _, service, reader, _, run = cycle
    reader.partial = True
    run()
    run()
    assert reader.history_calls == 2
    assert service.history(DAY) == ()
    assert len(service.view(DAY)["reviews"]) == 1
    assert all(item.read_result == "read_failed" for item in service.view(DAY)["results"].values())


def test_lost_ack_recovers_committed_source_without_rescan(cycle):
    _, _, _, service, reader, _, run = cycle
    reader.ack_failure = True
    run()
    assert len(service.history(DAY)) == 1
    run()
    assert reader.history_calls == 1


def test_committed_import_survives_local_closing_publication_failure(cycle, monkeypatch):
    _, _, _, service, reader, _, run = cycle
    original = DailyClosingService._lock
    def fail(*args, **kwargs):
        raise OSError("synthetic local storage interruption")
    monkeypatch.setattr(DailyClosingService, "_lock", fail)
    run()
    assert not service.history(DAY) and reader.history_calls == 1
    monkeypatch.setattr(DailyClosingService, "_lock", original)
    run()
    assert len(service.history(DAY)) == 1 and reader.history_calls == 1


def test_interrupted_attempt_is_not_read_again_after_lease_reclaim(cycle):
    _, repo, _, service, reader, state, run = cycle
    service.tick(now=state["now"], notification_channel="fake")
    parent = repo.list_runs(job_id=CLOSING_JOB_ID)[0]
    claim = repo.claim_run(run_id=parent.run_id, owner_token="before-crash", now=state["now"], lease_seconds=600)
    context = AutomationExecutionContext(claim=claim, repository=repo, operational_time=service.time_service(), clock=lambda: state["now"], lease_seconds=600)
    dispatch, _ = service.handlers(reader=reader, mappings_provider=_mappings, clock=lambda: state["now"])
    outcome = dispatch(parent, context)
    repo.finish_run(context.claim, outcome, now=state["now"])
    child = repo.list_runs(job_id=CLOSING_ORDER_JOB_ID)[0]
    child_claim = repo.claim_run(run_id=child.run_id, owner_token="crashed-read", now=state["now"], lease_seconds=600)
    child_context = AutomationExecutionContext(claim=child_claim, repository=repo, operational_time=service.time_service(), clock=lambda: state["now"], lease_seconds=600)
    assert service._mark_started(child_context, now=state["now"])
    state["now"] += timedelta(seconds=601)
    run()
    assert reader.history_calls == 0
    assert repo.get_run(child.run_id).error_code == "CLOSING_INTERRUPTED_WITHOUT_RESULT"
    run()
    assert reader.history_calls == 1 and len(service.history(DAY)) == 1


def test_notification_outage_repairs_from_run_after_closing_succeeds(cycle, monkeypatch):
    runtime, _, _, service, reader, _, run = cycle
    reader.history_failure = True
    original = NotificationOutboxService.enqueue
    def fail(self, **kwargs):
        if kwargs["notification_type"] == REVIEW_TYPE:
            raise OSError("synthetic notification storage failure")
        return original(self, **kwargs)
    monkeypatch.setattr(NotificationOutboxService, "enqueue", fail)
    assert "CLOSING_REPORT_PENDING" in run().errors
    reader.history_failure = False
    run()
    assert service.history(DAY)
    monkeypatch.setattr(NotificationOutboxService, "enqueue", original)
    run()
    with closing(runtime.connect_read()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM notification_outbox WHERE notification_type=?", (REVIEW_TYPE,)).fetchone()[0] == 1
    assert reader.history_calls == 2


def test_authenticated_maintenance_handoff_repairs_s2_and_retains_old_source(cycle, tmp_path):
    runtime, _, _, service, reader, state, run = cycle
    reader.history_failure = True
    run()
    run()
    settings = OperationsWebSettings(environment="development", public_scheme="http", cookie_secure=False,
        admin_username="admin", admin_password="synthetic-password",
        paths=OperationsWebPaths(runtime.db_path, tmp_path / "products.xlsx", tmp_path / "price.xlsx", tmp_path / "listing.xlsx", tmp_path / "queue"))
    container = build_container(settings)
    app = create_application(container, current_sales_expected_cadence=timedelta(minutes=15))
    app.queries.now_provider = lambda: state["now"]
    cookie = _login(app, container)
    def form():
        status, _, body = _call_app(app, path="/management/closing", query="date=" + DAY.isoformat(), cookie=cookie)
        assert status == "200 OK", body
        block = re.search(r'<form method="post" action="/management/closing/maintenance">(.*?)</form>', body, re.S).group(1)
        fields = {name: html.unescape(value) for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', block)}
        return {**fields, "reason": "合成管理员历史核验"}
    def post(values, selected_cookie=cookie):
        return _call_app(app, path="/management/closing/maintenance", method="POST", form=values, cookie=selected_cookie)
    values = form()
    assert post(values, "")[0] == "303 See Other"
    assert post({**values, "csrf_token": "wrong"})[0] == "403 Forbidden"
    with pytest.raises(PermissionError):
        service.request_maintenance(Principal("manager", frozenset({Capability.MANAGE_BUSINESS})), authorization=PrincipalCapabilityBackend(),
            target=DAY, reason="test", idempotency_key="test", expected_source="", now=state["now"])
    assert post(values)[0] == "303 See Other"
    assert reader.history_calls == 2  # POST only hands off
    reader.history_failure = False
    run()
    assert reader.history_calls == 3
    assert post(values)[0] == "303 See Other"  # response replay after result
    reviews = [r for r in runtime.list_review_tasks() if r.review_type == REVIEW_TYPE]
    assert len(reviews) == 1 and reviews[0].review_status is ReviewTaskStatus.APPROVED
    assert reviews[0].resolved_by == "admin"
    with closing(runtime.connect_read()) as connection:
        row = connection.execute("SELECT notification_id,status FROM notification_outbox WHERE related_review_task_id=?", (reviews[0].review_task_id,)).fetchone()
        assert row["status"] == "CANCELLED"
    notification = replace(runtime.get_notification_outbox(row["notification_id"]), channel="feishu")
    prepared, token = NotificationOutboxService(runtime)._prepare_delivery_notification(notification, FeishuOutboxSender())
    assert prepared == notification and token == ""  # no one-click review token can replace authenticated maintenance
    old = service.history(DAY)[0]["observation_batch_id"]
    next_values = form()
    reader.history_qty = 15
    state["now"] += timedelta(seconds=1)
    assert post(next_values)[0] == "303 See Other"
    run()
    history = service.history(DAY)
    assert len(history) == 2 and history[0]["quantity"] == 45 and history[1]["observation_batch_id"] == old
    assert post({**next_values, "idempotency_key": "stale-new-submit"})[0] == "400 Bad Request"
    status, _, body = _call_app(app, path="/management/closing", query="date=" + DAY.isoformat(), cookie=cookie)
    assert status == "200 OK" and "第几次购买" in body and "45 扎" in body
    assert all(work.run_status not in {AutomationRunStatus.RUNNING, AutomationRunStatus.SCHEDULED} for _, _, work in service.view(DAY)["runs"])


def test_shared_host_opt_in_restarts_and_refuses_legacy_composition(cycle, tmp_path, monkeypatch):
    runtime, repo, _, service, reader, state, _ = cycle
    with closing(runtime.connect_write()) as connection, connection:
        connection.execute("DELETE FROM automation_jobs WHERE job_id IN (?,?)", (CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID))
    host_args(tmp_path, monkeypatch)
    monkeypatch.setenv("PRA_ENABLE_DAILY_CLOSING", "1")
    monkeypatch.setattr(RuntimeMasterDataProvider, "snapshot", lambda self: SimpleNamespace(mappings=_mappings()))
    assert host.main(current_sales_reader=reader, clock=lambda: state["now"]) == 0
    heartbeat = json.loads((tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert heartbeat["mode"] == "CURRENT_SALES_AND_CLOSING_READ_ONLY"
    assert heartbeat["platform_write_handlers_registered"] is False
    assert len(service.history(DAY)) == 1 and reader.history_calls == 1
    assert host.main(current_sales_reader=reader, clock=lambda: state["now"]) == 0
    assert reader.history_calls == 1
    jobs = repo.list_jobs()
    monkeypatch.delenv("PRA_CURRENT_SALES_CADENCE_SECONDS")
    with pytest.raises(ValueError, match="isolated"):
        host.main()
    monkeypatch.setenv("PRA_ENABLE_DAILY_CLOSING", "0")
    assert host.main() == 2
    assert repo.list_jobs() == jobs
    assert reader.history_calls == 1
    with closing(runtime.connect_read()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM platform_trade_day_summaries").fetchone()[0] == 0


def test_shared_host_pause_retains_responsibility_without_creating_scans(cycle):
    _, repo, _, service, reader, state, run = cycle
    from app.services.current_sales_recovery import RECOVERY_JOB_ID
    job = repo.get_job(RECOVERY_JOB_ID)
    repo.upsert_job(replace(job, enabled=False), now=state["now"])
    result = run()
    assert result.blocked_reason == "CURRENT_SALES_RECOVERY_PAUSED"
    assert reader.history_calls == 0 and reader.current_calls == 0
    assert service.view(DAY)["host_paused"] is True
    assert not repo.list_runs(job_id=CLOSING_JOB_ID)
    with pytest.raises(ValueError, match="暂停"):
        service.request_maintenance(Principal("admin", frozenset({Capability.SYSTEM_ADMIN})),
            authorization=PrincipalCapabilityBackend(), target=DAY, reason="test", idempotency_key="pause", expected_source="", now=state["now"])
    repo.upsert_job(job, now=state["now"])
    run()
    assert reader.history_calls == 1 and service.history(DAY)


def test_one_runtime_closing_and_authenticated_supply_follow_new_day_commitment(cycle, tmp_path):
    runtime, _, _, closing_service, reader, state, run = cycle
    inventory = _inventory(runtime)
    reader.current_total = 20
    run()
    old_source = closing_service.history(DAY)[0]
    products = tmp_path / "products.xlsx"
    _write_products(products)
    workbook = load_workbook(products)
    workbook["data"]["B2"] = "合成玫瑰甲"
    workbook.save(products)
    workbook.close()
    mappings = tmp_path / "mappings.xlsx"
    save_table_records("platform_mappings", mappings, [])
    settings = OperationsWebSettings(environment="development", public_scheme="http", cookie_secure=False,
        admin_username="admin", admin_password="synthetic-password",
        paths=OperationsWebPaths(runtime.db_path, products, tmp_path / "price.xlsx", tmp_path / "listing.xlsx", tmp_path / "queue", platform_mappings_workbook=mappings))
    container = build_container(settings)
    app = create_application(container, current_sales_expected_cadence=timedelta(minutes=15))
    app.queries.now_provider = lambda: state["now"]
    cookie = _login(app, container)
    target = DAY + timedelta(days=1)
    query = urlencode({"date": target.isoformat(), "group": json.dumps(("合成玫瑰甲", "A级", "扎"))})
    for stage, quantity, expected in (("CARRYOVER_CONFIRMED", 40, None), ("PRODUCTION_FORECAST", 120, 140), ("HARVEST_ESTIMATE", 115, 135), ("PACKAGED_ACTUAL", 113, 133)):
        status, _, body = _call_app(app, path="/management/supply", query=query, cookie=cookie)
        assert status == "200 OK"
        block = next(block for block in re.findall(r'<form method="post".*?</form>', body, re.S) if f'value="{stage}"' in block)
        values = {name: html.unescape(value) for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', block)}
        status, _, body = _call_app(app, path="/management/supply/revisions", method="POST", cookie=cookie,
            form={**values, "quantity": str(quantity), "reason": "跨日合成核验", "operation": "save", "carryover_confirmed": "true"})
        assert status == "303 See Other", body
        view = app.daily_supply.view(fact_date=target, variety="合成玫瑰甲", grade="A级", unit="扎")
        assert view["reference_quantity"] == expected
    reader.current_total = 35
    state["now"] += timedelta(hours=1)
    run()
    view = app.daily_supply.view(fact_date=target, variety="合成玫瑰甲", grade="A级", unit="扎")
    assert view["reference_quantity"] == 118
    assert closing_service.history(DAY) == (old_source,)
    assert reader.history_calls == 1
    assert _inventory(runtime) == inventory


def test_concurrent_identical_maintenance_submissions_recover_one_handoff(cycle, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    _, repo, _, service, _, state, _ = cycle
    barrier = Barrier(2)
    ensure = service.automation.ensure_run
    def concurrent_ensure(**kwargs):
        barrier.wait(timeout=5)
        return ensure(**kwargs)
    monkeypatch.setattr(service.automation, "ensure_run", concurrent_ensure)
    principal = Principal("admin", frozenset({Capability.SYSTEM_ADMIN}))
    def submit(offset):
        return service.request_maintenance(principal, authorization=PrincipalCapabilityBackend(),
            target=DAY, reason="同一表单并发交接", idempotency_key="same-form", expected_source="",
            now=state["now"] + timedelta(milliseconds=offset))
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = tuple(executor.map(submit, (1, 2)))
    assert first.run_id == second.run_id
    assert len(repo.list_runs(job_id=CLOSING_JOB_ID)) == 1


def test_concurrent_distinct_maintenance_forms_create_only_one_handoff(cycle, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    _, repo, _, service, _, state, _ = cycle
    barrier = Barrier(2)
    ensure = service.automation.ensure_run

    def concurrent_ensure(**kwargs):
        barrier.wait(timeout=5)
        return ensure(**kwargs)

    monkeypatch.setattr(service.automation, "ensure_run", concurrent_ensure)
    principal = Principal("admin", frozenset({Capability.SYSTEM_ADMIN}))

    def submit(key):
        try:
            return service.request_maintenance(principal, authorization=PrincipalCapabilityBackend(),
                target=DAY, reason="两个独立表单同时维护", idempotency_key=key, expected_source="",
                now=state["now"])
        except ValueError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(submit, ("form-a", "form-b")))
    accepted = [result for result in results if not isinstance(result, str)]
    assert len(accepted) == 1
    assert any(isinstance(result, str) and "后台处理" in result for result in results)
    assert len(repo.list_runs(job_id=CLOSING_JOB_ID)) == 1


@pytest.mark.parametrize("paused_job", [CLOSING_JOB_ID, "AUTOMATION-CURRENT-SALES-RECOVERY"])
def test_maintenance_pause_during_submission_creates_no_run_or_event(cycle, monkeypatch, paused_job):
    runtime, repo, _, service, _, state, _ = cycle
    ensure = service.automation.ensure_run

    def pause_then_ensure(**kwargs):
        repo.upsert_job(replace(repo.get_job(paused_job), enabled=False), now=state["now"])
        return ensure(**kwargs)

    monkeypatch.setattr(service.automation, "ensure_run", pause_then_ensure)
    principal = Principal("admin", frozenset({Capability.SYSTEM_ADMIN}))
    with pytest.raises(ValueError, match="已暂停"):
        service.request_maintenance(principal, authorization=PrincipalCapabilityBackend(), target=DAY,
            reason="并发暂停", idempotency_key="pause-race", expected_source="", now=state["now"])
    assert repo.list_runs(job_id=CLOSING_JOB_ID) == []
    with closing(runtime.connect_read()) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM automation_run_events WHERE event_type='DAILY_CLOSING_REQUESTED'"
        ).fetchone()[0] == 0


def test_maintenance_source_published_during_submission_rejects_stale_form(cycle, monkeypatch):
    _, repo, _, service, _, state, run = cycle
    run()
    old = service.history(DAY)[0]["observation_batch_id"]
    principal = Principal("admin", frozenset({Capability.SYSTEM_ADMIN}))
    peer = DailyClosingService(service.runtime)
    ensure = service.automation.ensure_run

    def publish_then_ensure(**kwargs):
        peer.request_maintenance(principal, authorization=PrincipalCapabilityBackend(), target=DAY,
            reason="另一位管理员已维护", idempotency_key="peer-form", expected_source=old, now=state["now"])
        run()
        assert peer.history(DAY)[0]["observation_batch_id"] != old
        return ensure(**kwargs)

    monkeypatch.setattr(service.automation, "ensure_run", publish_then_ensure)
    with pytest.raises(ValueError, match="已更新"):
        service.request_maintenance(principal, authorization=PrincipalCapabilityBackend(), target=DAY,
            reason="提交时历史来源已经更新", idempotency_key="stale-form", expected_source=old, now=state["now"])
    assert len(repo.list_runs(job_id=CLOSING_JOB_ID)) == 2
    assert len(service.history(DAY)) == 2
