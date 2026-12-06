from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from html import unescape
import re
from urllib.parse import urlsplit

import pytest

from app.enums import AutomationRunStatus
from app.operations_web.app import create_application
from app.operations_web.composition import OperationsWebPaths, OperationsWebSettings, build_container
from app.repositories.automation_repository import AutomationRepository
from app.repositories.workbook_repository import save_table_records
from app.services.master_data_management import CUTOVER_CONFIRMATION, MasterDataManagementService
from app.services.multiplatform_portfolio import INVENTORY_SCOPE_NOTE, PLATFORMS
from app.services.operational_time import OperationalTimeService
from tests.test_operations_web_read_models import _call_app, _login
from tests.test_order_observation import NOW, _batch, _importer, _job, _mappings, _runtime_with_order_claim


SKU, FLOWER, GRADE = "SYN-A", "合成玫瑰甲", "A级"


@pytest.fixture
def farm(tmp_path):
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    _importer(runtime).import_batch(_batch(claim), mappings=_mappings(), claim=claim)
    products = save_table_records("products", tmp_path / "products.xlsx", [
        dict(internal_sku=SKU, product_name=FLOWER, grade=GRADE, stem_length="50cm",
             unit="扎", base_cost="3.00", current_stock=9, sale_enabled=True)])
    mappings = save_table_records("platform_mappings", tmp_path / "mappings.xlsx", [
        dict(mapping_id=f"MAP-{i}", mapping_kind="PRODUCT", internal_sku=SKU, grade=GRADE,
             platform_product_id=f"id-{i}", platform_name=p, platform_product_name=FLOWER, mapping_status="VERIFIED")
        for i, p in enumerate(PLATFORMS)])
    master = MasterDataManagementService(runtime)
    source = dict(products_workbook=products, platform_mappings_workbook=mappings,
                  account_id_by_platform={p: f"legacy-{i}" for i, p in enumerate(PLATFORMS)})
    preview = master.preview_workbook_import(**source)
    receipt = master.import_from_workbooks(**source, expected_request_sha256=preview.request_sha256,
                                           actor="owner", idempotency_key="import")
    compared = master.shadow_compare_workbooks(**source, actor="owner", idempotency_key="compare")
    master.activate_runtime_authority(**source, expected_product_snapshot_sha256=receipt.product_snapshot_sha256,
                                      expected_mapping_snapshot_sha256=receipt.mapping_snapshot_sha256,
                                      expected_shadow_compare_receipt_sha256=compared.receipt_sha256,
                                      actor="owner", idempotency_key="activate", confirmation=CUTOVER_CONFIRMATION)
    with closing(runtime.connect_write()) as conn, conn:
        conn.execute("INSERT INTO inventory_balances VALUES (?, 9, 1, 'synthetic-opening', ?)", (SKU, NOW.isoformat()))
    container = build_container(OperationsWebSettings(
        environment="development", public_scheme="http", cookie_secure=False, admin_username="admin",
        admin_password="synthetic-password", executor_kind="WINDOWS_UIA", account_id="legacy-0",
        paths=OperationsWebPaths(runtime.db_path, products, tmp_path / "price.xlsx", tmp_path / "listing.xlsx",
                                 tmp_path / "queue", mappings, tmp_path / "locator.json")))
    app = create_application(container, current_sales_expected_cadence=timedelta(minutes=15))
    app.queries.now_provider = lambda: NOW
    for i, platform in enumerate(PLATFORMS):
        _observe(runtime, platform, NOW, 20 + i, 10 + i)
    return app, runtime, _login(app, container)


def _observe(runtime, platform, at, stock, price):
    runtime.apply_shadowbot_inventory_observation(
        platform_name=platform, variety=FLOWER, grade=GRADE, internal_sku=SKU,
        observed_price=Decimal(price), platform_stock_qty=stock,
        online_status="offline" if platform == "寻梦" else "online",
        observed_at=at, execution_attempt_id="synthetic-observation")


def _form(page, path, marker=""):
    forms = re.findall(r'<form\b[^>]*action="' + re.escape(path) + r'"[^>]*>.*?</form>', page, re.S)
    form = next(f for f in forms if marker in f)
    return {name: unescape(val) for name, val in re.findall(r'<input[^>]*name="([^"]+)" value="([^"]*)"', form)}


def _post(app, cookie, path, form, expected_redirect):
    status, headers, _ = _call_app(app, path=path, cookie=cookie, method="POST", form=form)
    assert status == "303 See Other"
    location = urlsplit(dict(headers)["Location"])
    status, _, body = _call_app(app, path=location.path, query=location.query, cookie=cookie)
    assert status == "200 OK" and location.query.startswith(expected_redirect + "="), body
    return body


def test_sales_subtotal_shared_supply_and_independent_exposures(farm, monkeypatch):
    app, runtime, cookie = farm
    principal = app.container.sessions.get(cookie).principal
    for stage, qty in (("PACKAGED_ACTUAL", 30), ("CARRYOVER_CONFIRMED", 7)):
        app.daily_supply.revise(principal, fact_date=NOW.date(), variety=FLOWER, grade=GRADE, unit="扎",
                                stage=stage, quantity=qty, expected_previous_id=None, reason="合成观测",
                                idempotency_key=stage, carryover_confirmed=True)
    calls = []
    reference = app.daily_supply.reference

    def counted(**kwargs):
        calls.append(kwargs["variety"])
        return reference(**kwargs)

    monkeypatch.setattr(app.daily_supply, "reference", counted)
    portfolio = app.portfolio.read(now=NOW)
    assert calls == [FLOWER]
    assert [s.sales_qty for s in portfolio.platform_sales] == [5, None, None]
    assert portfolio.total_sales_qty is None and portfolio.available_platforms_sales_subtotal == 5
    assert portfolio.included_platforms == PLATFORMS[:1] and portfolio.missing_platforms == PLATFORMS[1:]
    assert [s.source_note for s in portfolio.platform_sales[1:]] == ["当日销量来源尚未接入"] * 2
    product, = portfolio.products
    assert (product.physical_inventory_qty, product.supply_carryover_reference) == (9, 33)
    assert product.inventory_scope_note == INVENTORY_SCOPE_NOTE
    assert [(e.platform_name, e.current_price, e.platform_stock_qty, e.online_status) for e in product.platform_exposures] == [
        (PLATFORMS[0], 10, 20, "online"), ("锦成", 11, 21, "online"), ("寻梦", 12, 22, "offline")]
    for path in ("/today", "/database", "/management"):
        status, _, body = _call_app(app, path=path, cookie=cookie)
        assert status == "200 OK" and INVENTORY_SCOPE_NOTE in body
    assert "已可用平台小计：5 扎" in body and "全场供给与结余参考：33 扎" in body
    assert not runtime.list_tasks()


def test_old_missing_and_failed_platform_facts(farm):
    app, runtime, _ = farm
    later = NOW + timedelta(minutes=40)
    _observe(runtime, "寻梦", later, 45, 13)
    with closing(runtime.connect_write()) as conn, conn:
        conn.execute("DELETE FROM listing_status WHERE platform_name='锦成'")
    portfolio = app.portfolio.read(now=later)
    assert portfolio.platform_sales[0].health_status == "STALE"
    assert portfolio.available_platforms_sales_subtotal is None
    assert all(s.sales_qty is None for s in portfolio.platform_sales)
    rows = portfolio.products[0].platform_exposures
    assert [r.health_status for r in rows] == ["STALE", "UNAVAILABLE", "HEALTHY"]
    assert rows[1].platform_stock_qty is None and rows[2].platform_stock_qty == 45
    automation = AutomationRepository(runtime)
    job = automation.upsert_job(_job("XM-SCAN", "LISTING_STATUS_SCAN", schedule_kind="CHILD_ONLY",
                                     enabled=False, platform="寻梦"), now=later)
    def scan_run(at, status):
        return automation.ensure_run(job=job, scheduled_for=at, time_context=OperationalTimeService().classify(at),
                                     initial_status=status, now=at)[0]

    at = later + timedelta(seconds=1)
    run = scan_run(at, AutomationRunStatus.SUCCESS)
    stamp = at.isoformat()
    with closing(runtime.connect_write()) as conn, conn:
        conn.execute("""INSERT INTO product_observation_batches
            (observation_batch_id, automation_run_id, platform_name, scan_type, batch_status, scan_started_at,
             scan_completed_at, scope_complete, end_marker_verified, content_sha256, time_policy_version, created_at)
            SELECT 'batch', ?, '寻梦', 'LISTING_STATUS_SCAN', 'ACCEPTED', ?, ?, 1, 1, 'synthetic', policy_version, ?
            FROM operational_time_policies LIMIT 1""", (run.run_id, stamp, stamp, stamp))
        conn.execute("""INSERT INTO product_observation_items
            (observation_item_id, observation_batch_id, internal_sku, platform_product_name, grade, observed_price,
             observed_inventory, observed_online, observed_at, platform_trade_date, seller_operation_date,
             seller_phase, page_identity_key, mapping_status)
            VALUES ('item','batch',?,?,?,'15',0,1,?,'2026-07-31','2026-07-31','NORMAL_SALES','key','VERIFIED')""",
                     (SKU, FLOWER, GRADE, stamp))
    portfolio = app.portfolio.read(now=later + timedelta(seconds=2))
    observed = portfolio.products[0].platform_exposures[-1]
    assert (observed.current_price, observed.platform_stock_qty, observed.online_status) == (15, 0, "online")
    assert not portfolio.online_suggestions
    at += timedelta(minutes=1)
    run = scan_run(at, AutomationRunStatus.FAILED)
    with closing(runtime.connect_write()) as conn, conn:
        conn.execute("""INSERT INTO product_observation_batches
            (observation_batch_id, automation_run_id, platform_name, scan_type, batch_status, scan_started_at,
             scan_completed_at, scope_complete, end_marker_verified, content_sha256, time_policy_version, created_at,
             error_code) VALUES ('failed-batch',?,'寻梦','LISTING_STATUS_SCAN','FAILED',?,?,0,0,'synthetic',?,?,
             'PAGE_UNAVAILABLE')""", (run.run_id, at.isoformat(), at.isoformat(), run.time_policy_version, at.isoformat()))
    portfolio = app.portfolio.read(now=at)
    rows = portfolio.products[0].platform_exposures
    assert [r.health_status for r in rows] == ["STALE", "UNAVAILABLE", "UNAVAILABLE"]
    assert rows[2].platform_stock_qty is None and not portfolio.online_suggestions


@pytest.mark.parametrize("action", ["UPDATE_EXPOSURE", "SET_ONLINE"])
def test_manual_preview_create_and_online_authorization(farm, action):
    app, runtime, cookie = farm
    now = datetime.now(UTC)
    app.queries.now_provider = lambda: now
    _observe(runtime, "寻梦", now, 25, 12)
    status, _, page = _call_app(app, path="/management", cookie=cookie)
    assert status == "200 OK" and '<option value="UPDATE_EXPOSURE">' in page
    path = "/management/tasks/preview"
    if action == "SET_ONLINE":
        fields = _form(page, path, "快捷发起人工上架")
        assert (fields["action"], fields["internal_sku"], fields["varieties"], fields["grades"],
                fields["platforms"], Decimal(fields["price_value"]), fields["target_inventory"]) == (
                    action, SKU, FLOWER, GRADE, "寻梦", 12, "25")
    else:
        fields = _form(page, path, "data-task-action")
        fields.update(platforms="寻梦", varieties=FLOWER, grades=GRADE, action=action, target_inventory="31")
    page = _post(app, cookie, path, fields, "task_preview")
    assert not runtime.list_tasks() and "创建 1 个任务" in page
    assert f'平台可售量 {fields["target_inventory"]}' in page
    page = _post(app, cookie, "/management/tasks/create", _form(page, "/management/tasks/create"), "task_receipt")
    task, = runtime.list_tasks()
    assert (task.internal_sku, task.platform_name, task.action_type.value, task.target_inventory) == (
        SKU, "寻梦", action.lower(), int(fields["target_inventory"]))
    prepare = _form(page, "/management/executions/prepare")
    assert prepare["task_ids"] == task.task_id and not app.execution_authorization.continuations.active()
    if action == "SET_ONLINE":
        assert "快捷发起人工上架" not in page
        page = _post(app, cookie, "/management/executions/prepare", prepare, "execution_preview")
        assert "请二次确认" in page and not app.execution_authorization.continuations.active()
        submit = _form(page, "/management/executions/submit")
        _post(app, cookie, "/management/executions/submit", submit, "execution_receipt")
        assert len(app.execution_authorization.continuations.active()) == 1
        assert not list(app.container.settings.paths.queue_root.glob("inbox/*.ready.json"))
    else:
        assert "快捷发起人工上架" in page
        # A lock held by a different action still occupies this platform and SKU.
        stamp = now.isoformat()
        with closing(runtime.connect_write()) as conn, conn:
            conn.execute("INSERT INTO shadowbot_batch_registry VALUES ('batch','update_exposure',5,'寻梦',?)", (stamp,))
            conn.execute("""INSERT INTO shadowbot_operations
                (operation_id, task_id, platform, action_type, expected_old_status, target_status, target_inventory,
                 status, created_at, updated_at) VALUES ('op',?,'寻梦','update_exposure','offline','offline',31,
                 'RUNNING',?,?)""", (task.task_id, stamp, stamp))
            conn.execute("""INSERT INTO shadowbot_execution_attempts
                (execution_attempt_id, operation_id, execution_mode, status, side_effect_state, started_at)
                VALUES ('attempt','op','COMMIT','RUNNING','UNKNOWN',?)""", (stamp,))
            conn.execute("""INSERT INTO shadowbot_write_locks
                (write_identity_key, operation_id, item_execution_attempt_id, batch_id, status, acquired_at, updated_at)
                VALUES (?, 'op', 'attempt', 'batch', 'UNKNOWN', ?, ?)""", (f"寻梦|sku:{SKU}", stamp, stamp))
        assert not app.portfolio.read(now=now).online_suggestions
        with closing(runtime.connect_write()) as conn, conn:
            conn.execute("UPDATE shadowbot_write_locks SET status='RELEASED', released_at=?", (stamp,))
        suggestion, = app.portfolio.read(now=now).online_suggestions
        assert suggestion.sku == SKU
