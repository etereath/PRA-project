from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
import html
import json
import re
import sqlite3
from urllib.parse import urlsplit, urlencode

from openpyxl import load_workbook
import pytest

from app.operations_web.app import create_application
from app.operations_web.auth import Principal
from app.operations_web.composition import OperationsWebPaths, OperationsWebSettings, build_container
from app.enums import AutomationRunStatus
from app.repositories.automation_repository import AutomationRepository
from app.repositories.daily_supply_repository import SupplyConflict
from app.repositories.workbook_repository import save_table_records
from app.services.authoritative_inventory import sqlite_logical_snapshot_sha256
from app.services.operational_time import OperationalTimeService
from app.services.order_observation import OrderObservationImporter
from tests.test_order_observation import NOW, _runtime_with_order_claim, _batch, _importer, _mappings, _success_outcome
from tests.test_operations_web_read_models import _call_app, _login, _write_products


GROUP = ("合成玫瑰甲", "A级", "扎")
DAY = date(2026, 7, 31)


@pytest.fixture
def supply_web(tmp_path):
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    batch = _batch(claim)
    items = tuple(replace(item, order_qty=10) if item.platform_product_name == GROUP[0] else item for item in batch.items)
    _importer(runtime).import_batch(replace(batch, items=items), mappings=_mappings(), claim=claim)
    products = tmp_path / "products.xlsx"
    _write_products(products)
    workbook = load_workbook(products)
    workbook["data"]["B2"] = GROUP[0]
    workbook.save(products)
    workbook.close()
    mappings = tmp_path / "mappings.xlsx"
    save_table_records("platform_mappings", mappings, [])
    settings = OperationsWebSettings(environment="development", public_scheme="http", cookie_secure=False,
        admin_username="admin", admin_password="synthetic-password",
        paths=OperationsWebPaths(runtime.db_path, products, tmp_path / "price.xlsx", tmp_path / "listing.xlsx", tmp_path / "queue", platform_mappings_workbook=mappings))
    container = build_container(settings)
    app = create_application(container, current_sales_expected_cadence=timedelta(minutes=15))
    app.queries.now_provider = lambda: NOW
    cookie = _login(app, container)
    return app, container, runtime, cookie


def _page(app, cookie):
    query = urlencode({"date": DAY.isoformat(), "group": json.dumps(GROUP)})
    status, _, body = _call_app(app, path="/management/supply", query=query, cookie=cookie)
    assert status == "200 OK", body
    return body


def _form(app, cookie, stage, quantity, **extra):
    body = _page(app, cookie)
    block = next(block for block in re.findall(r'<form method="post".*?</form>', body, re.S) if f'value="{stage}"' in block)
    values = {name: html.unescape(value) for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', block)}
    return {**values, "quantity": str(quantity), "reason": "合成验收来源", "operation": "save", **extra}


def _post(app, cookie, form):
    return _call_app(app, path="/management/supply/revisions", method="POST", cookie=cookie, form=form)


def _view(app):
    return app.daily_supply.view(fact_date=DAY, variety=GROUP[0], grade=GROUP[1], unit=GROUP[2])


def _inventory(runtime):
    with closing(runtime.connect_read()) as connection:
        names = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'inventory_%'")]
        return {name: tuple(tuple(row) for row in connection.execute(f'SELECT * FROM "{name}"')) for name in names}


@pytest.mark.parametrize("variant", ["stable", "same", "alias", "late", "unit"])
def test_canonical_supply_grade_uses_only_confirmed_whole_range_sku(supply_web, tmp_path, monkeypatch, variant):
    from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
    from app.services import master_data_management
    from app.services.runtime_master_data import RuntimeMasterDataProvider
    from tests import test_runtime_master_data as master_fixture

    app, container, runtime, cookie = supply_web
    initial = app.daily_supply.current_sales.read_all(
        platform_name=MAYI_HUATUAN_PLATFORM, now=NOW, expected_cadence=timedelta(minutes=15))
    start = initial.total.selected.coverage_started_at
    monkeypatch.setattr(master_fixture, "PLATFORM", MAYI_HUATUAN_PLATFORM)
    cutover_time = start + timedelta(seconds=1) if variant == "late" else start - timedelta(hours=1)
    monkeypatch.setattr(master_data_management, "utc_text", lambda: cutover_time.isoformat())
    source_dir = tmp_path / "formal-master"
    source_dir.mkdir()
    products, mappings = master_fixture._sources(source_dir)
    canonical_grade = GROUP[1] if variant == "same" else "A"
    for path, changes in ((products, {"product_name": GROUP[0], "grade": canonical_grade, "unit": "枝" if variant == "unit" else "扎"}),
                          (mappings, {"platform_product_name": GROUP[0]})):
        workbook = load_workbook(path)
        sheet = workbook.active
        headers = [cell.value for cell in sheet[1]]
        for field, value in changes.items():
            sheet.cell(2, headers.index(field) + 1, value)
        if path == mappings and variant == "alias":
            row = [cell.value for cell in sheet[2]]
            for field, value in {"mapping_id": "MAP-ALIAS", "platform_product_id": "platform-product-alias",
                                 "platform_product_name": "合成玫瑰乙", "grade": "B级"}.items():
                row[headers.index(field)] = value
            sheet.append(row)
        workbook.save(path)
        workbook.close()
    service, _, imported = master_fixture._import_candidate(runtime, products, mappings)
    master_fixture._activate_candidate(service, imported, products, mappings)
    app.daily_supply.master_data = RuntimeMasterDataProvider(runtime, configured_account_id=master_fixture.ACCOUNT)
    principal = container.sessions.get(cookie).principal
    unit = "枝" if variant == "unit" else "扎"
    group = dict(fact_date=DAY, variety=GROUP[0], grade=canonical_grade, unit=unit)
    inventory = _inventory(runtime)
    for stage, quantity in (("PRODUCTION_FORECAST", 120), ("CARRYOVER_CONFIRMED", 40)):
        app.daily_supply.revise(principal, **group, stage=stage, quantity=quantity,
                               expected_previous_id=None, reason="合成正式分组验收",
                               idempotency_key=stage, carryover_confirmed=True)
    view = app.daily_supply.view(**group)
    if variant in {"stable", "same"}:
        assert view["reference_quantity"] == 140
        assert view["commitment"].scope.grade == "a级"
        assert view["commitment"].selected.source_ref
    elif variant == "alias":
        assert view["reference_quantity"] == 139
        assert view["commitment"].selected is None
        assert len(view["commitment"].evidence) == 2
    else:
        assert view["reference_quantity"] is None
        assert view["commitment"] is None
    assert _inventory(runtime) == inventory


def test_authenticated_supply_journey_uses_real_f1_and_keeps_inventory(supply_web):
    app, container, runtime, cookie = supply_web
    inventory = _inventory(runtime)
    assert _view(app)["reference_quantity"] is None
    carry = _form(app, cookie, "CARRYOVER_CONFIRMED", 40, carryover_confirmed="true")
    assert _post(app, cookie, carry)[0] == "303 See Other"
    for stage, quantity, expected in (("PRODUCTION_FORECAST", 120, 140), ("HARVEST_ESTIMATE", 115, 135), ("PACKAGED_ACTUAL", 113, 133), ("PRODUCTION_FORECAST", 999, 133)):
        form = _form(app, cookie, stage, quantity)
        status, headers, _ = _post(app, cookie, form)
        assert status == "303 See Other"
        assert _post(app, cookie, form)[0] == status
        target = urlsplit(dict(headers)["Location"])
        status, _, body = _call_app(app, path=target.path, query=target.query, cookie=cookie)
        assert status == "200 OK" and f'<strong>{expected}</strong>' in body
        assert "ORDER-BATCH-1" in body
        assert _view(app)["reference_quantity"] == expected
    before = sqlite_logical_snapshot_sha256(runtime)
    restarted = create_application(container, current_sales_expected_cadence=timedelta(minutes=15))
    restarted.queries.now_provider = lambda: NOW
    assert _view(restarted)["reference_quantity"] == 133
    assert len(_view(restarted)["history"]) == 5
    assert sqlite_logical_snapshot_sha256(runtime) == before
    automation = AutomationRepository(runtime)
    later = NOW + timedelta(minutes=6)
    time_service = OperationalTimeService()
    parent, _ = automation.ensure_run(job=automation.get_job("FULL"), scheduled_for=later,
        time_context=time_service.classify(later), initial_status=AutomationRunStatus.SCHEDULED, now=later)
    parent_claim = automation.claim_run(run_id=parent.run_id, owner_token="later-parent", now=later, lease_seconds=600)
    child, _ = automation.ensure_child_run_fenced(parent_claim, automation.get_job("ORDER"), relation_type="ORDER_SCAN_CHILD", now=later)
    automation.finish_run(parent_claim, _success_outcome(), now=later)
    claim = automation.claim_run(run_id=child.run_id, owner_token="later-order", now=later, lease_seconds=600)
    automation.bind_order_scan_target_trade_date(claim, target_trade_date=DAY, now=later)
    batch = _batch(claim)
    quantities = iter((17, 18))
    items = tuple(replace(item, observed_at=later, order_qty=next(quantities)) if item.platform_product_name == GROUP[0]
                  else replace(item, observed_at=later) for item in batch.items)
    OrderObservationImporter(runtime, operational_time=time_service, clock=lambda: later).import_batch(
        replace(batch, observation_batch_id="LATER-35", scan_started_at=later, scan_completed_at=later, items=items),
        mappings=_mappings(), claim=claim)
    app.queries.now_provider = lambda: later
    assert _view(app)["reference_quantity"] == 118
    assert _inventory(runtime) == inventory


def test_revision_conflict_replay_withdraw_and_immutable_history(supply_web):
    app, _, runtime, cookie = supply_web
    first = _form(app, cookie, "PRODUCTION_FORECAST", 120)
    concurrent = _form(app, cookie, "PRODUCTION_FORECAST", 130)
    assert _post(app, cookie, first)[0] == "303 See Other"
    assert _post(app, cookie, concurrent)[0] == "400 Bad Request"
    assert _post(app, cookie, {**first, "quantity": "121"})[0] == "400 Bad Request"
    packaged = _form(app, cookie, "PACKAGED_ACTUAL", 113)
    assert _post(app, cookie, packaged)[0] == "303 See Other"
    withdraw = _form(app, cookie, "PACKAGED_ACTUAL", "", operation="withdraw")
    assert _post(app, cookie, withdraw)[0] == "303 See Other"
    assert _view(app)["supply"]["quantity"] == 120
    assert len(_view(app)["history"]) == 3
    with closing(runtime.connect_write()) as connection:
        for statement in ("UPDATE daily_supply_revisions SET quantity=1", "DELETE FROM daily_supply_revisions"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                connection.execute(statement)


def test_supply_missing_stale_scope_and_new_trade_day_never_invent_zero(supply_web):
    app, container, _, cookie = supply_web
    for stage in ("PRODUCTION_FORECAST", "CARRYOVER_CONFIRMED"):
        assert _post(app, cookie, _form(app, cookie, stage, 0, carryover_confirmed="true"))[0] == "303 See Other"
    assert _view(app)["reference_quantity"] == -20  # deficit remains visible
    principal = container.sessions.get(cookie).principal
    values = dict(fact_date=DAY, variety=GROUP[0], grade=GROUP[1], unit=GROUP[2],
                  stage="CARRYOVER_CONFIRMED", quantity=1, expected_previous_id=None, reason="检查", idempotency_key="check")
    with pytest.raises(ValueError, match="提前"):
        app.daily_supply.revise(principal, **{**values, "fact_date": DAY + timedelta(days=1)}, carryover_confirmed=True)
    with pytest.raises(ValueError, match="请确认"):
        app.daily_supply.revise(principal, **values)
    for scope in ({"variety": "未映射名称"}, {"unit": "枝"}, {"fact_date": DAY - timedelta(days=1)}):
        model = app.daily_supply.view(**{**dict(fact_date=DAY, variety=GROUP[0], grade=GROUP[1], unit=GROUP[2]), **scope})
        assert model["reference_quantity"] is None
    app.queries.now_provider = lambda: NOW + timedelta(minutes=16)
    assert _view(app)["reference_quantity"] is None
    app.queries.now_provider = lambda: NOW + timedelta(hours=1)
    assert app.daily_supply.trade_date() == DAY + timedelta(days=1)
    assert _view(app)["reference_quantity"] is None
    tomorrow = app.daily_supply.view(fact_date=DAY + timedelta(days=1), variety=GROUP[0], grade=GROUP[1], unit=GROUP[2])
    assert tomorrow["supply"] is None and tomorrow["carryover"] is None


def test_supply_auth_csrf_and_uncertain_commit_can_retry_same_request(supply_web, monkeypatch):
    app, container, runtime, cookie = supply_web
    form = _form(app, cookie, "PRODUCTION_FORECAST", 120)
    before = sqlite_logical_snapshot_sha256(runtime)
    assert _post(app, "", form)[0] == "303 See Other"
    assert _post(app, cookie, {**form, "csrf_token": "wrong"})[0] == "403 Forbidden"
    with pytest.raises(PermissionError):
        app.daily_supply.revise(Principal("reader", frozenset()), fact_date=DAY,
            variety=GROUP[0], grade=GROUP[1], unit=GROUP[2], stage="PRODUCTION_FORECAST",
            quantity=120, expected_previous_id=None, reason="test", idempotency_key="test")
    assert sqlite_logical_snapshot_sha256(runtime) == before
    append = app.daily_supply.repository.append
    def interrupted(*args, **kwargs):
        append(*args, **kwargs)
        raise OSError("synthetic response loss after commit")
    monkeypatch.setattr(app.daily_supply.repository, "append", interrupted)
    status, _, body = _post(app, cookie, form)
    assert status == "503 Service Unavailable" and "无法确认" in body
    monkeypatch.setattr(app.daily_supply.repository, "append", append)
    assert _post(app, cookie, form)[0] == "303 See Other"
    assert len(_view(app)["history"]) == 1
    disabled = create_application(container)
    assert _call_app(disabled, path="/management/supply", cookie=cookie)[0] == "404 Not Found"


def test_concurrent_writers_use_transactional_compare_and_swap(supply_web):
    from concurrent.futures import ThreadPoolExecutor
    app, container, _, cookie = supply_web
    principal = container.sessions.get(cookie).principal
    def write(quantity):
        try:
            return app.daily_supply.revise(principal, fact_date=DAY, variety=GROUP[0], grade=GROUP[1], unit=GROUP[2],
                stage="HARVEST_ESTIMATE", quantity=quantity, expected_previous_id=None,
                reason="合成并发修订", idempotency_key=str(quantity))
        except SupplyConflict:
            return None
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(write, (115, 116)))
    assert sum(result is not None for result in outcomes) == 1
    assert len(_view(app)["history"]) == 1
