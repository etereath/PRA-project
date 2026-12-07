"""Offline fixture/SQLite/queue acceptance for Xunmeng; no desktop dependency."""
import hashlib
import json
from contextlib import closing, nullcontext
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.adapters.xunmeng_order import parse_today_sales, session_order_batch
from app.adapters.windows_uia_readonly import Node
from app.adapters.xunmeng_products import PLATFORM, Tree, parse_product_list
from app.adapters.xunmeng_uia_write import (
    ACTIONS, LiveXunmengWritePort, _price_input, extract_price_dialog_subtree,
    extract_stock_dialog_subtree, inspect_edit, inspect_stock_dialog,
    inspect_xunmeng_auto_relist_switch, register_xunmeng_uia_handlers,
)
from app.automation_models import AutomationJob, AutomationRunOutcome
from app.enums import AutomationRunStatus
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.automation import CHILD_ONLY, FULL_MARKET_SCAN, INTERVAL_MINUTES, LISTING_STATUS_SCAN, ONLINE_PULSE, ORDER_SCAN
from app.services.order_observation import OrderObservationError, OrderObservationImporter
from app.services.shadowbot_commit_batch import build_commit_manifest, build_commit_request
from app.services.shadowbot_listing_action_contract import (
    V5_GATE_SUMMARY_SCHEMA_VERSION,
    build_listing_action_manifest,
    build_listing_action_reconcile_request,
    build_listing_action_request,
)
from app.services.shadowbot_queue import read_checked_queue_json
from app.services.uia_write_worker import UiaActionRegistry, UiaExecutionError, UiaWriteWorker
from app.services.xunmeng_runtime import XunmengRuntime, import_product_mappings
from tests.test_runtime_master_data import _activate_candidate, _import_candidate, _sources

TREES = Path(__file__).parent / "fixtures" / "uia_trees"
NOW = datetime(2026, 12, 5, 11, tzinfo=UTC)
TARGET = date(2026, 12, 5)


def nodes(page):
    return json.loads((TREES / f"xunmeng_{page}.json").read_text(encoding="utf-8"))["nodes"]


def complete_list():
    result = nodes("product_list")
    assert result[576]["name"] == "加载更多"
    result[576]["name"] = "没有更多了"
    return result


def parse_all(tree):
    return parse_product_list(tree, selected_tab="全部")


class FixtureDesktop:
    """Drive the native port from a capture; record every click and SetValue."""

    activated = True

    def __init__(self, raw):
        self.raw = raw
        self.hit = next(i for i, n in enumerate(raw) if n["name"] == "AppIndex")
        self.sdk = SimpleNamespace(ControlFromPoint=lambda x, y: self.handles[self.hit],
                                   ControlsAreSame=lambda a, b: a is b)
        self.writes = []
        self.handles = []
        for i, n in enumerate(raw):
            left, top, right, bottom = n["rect"]
            n.setdefault("visible", left < right and top < bottom)
            handle = SimpleNamespace(
                ClassName=n["class_name"], IsOffscreen=not n["visible"], IsPassword=False, IsEnabled=n["is_enabled"],
                BoundingRectangle=SimpleNamespace(left=left, top=top, right=right, bottom=bottom),
                Element=SimpleNamespace(GetRuntimeId=lambda i=i: (i,)),
                GetParentControl=lambda n=n: self.handles[n["parent"]] if n["parent"] is not None else None,
                GetValuePattern=lambda n=n, i=i: SimpleNamespace(Value=n["value"], IsReadOnly=False,
                                                                 SetValue=lambda v: self.set_value(i, v)),
                Click=lambda i=i, **kw: self.writes.append(("click", i)))
            self.handles.append(handle)
        self.handles.append(SimpleNamespace(GetParentControl=lambda: None))  # External window.

    def set_value(self, i, text):
        self.raw[i]["value"] = text
        self.writes.append(("set", i, text))

    def nodes(self):
        return [Node(self.handles[i], n["depth"], n["name"], n["control_type"], n["rect"], n["visible"])
                for i, n in enumerate(self.raw)]

    def foreground(self):
        pass

    def sleep(self, seconds):
        pass


def fixture_port(raw):
    port = object.__new__(LiveXunmengWritePort)
    port.desktop = FixtureDesktop(raw)
    port._modal_kind = None
    port._edit = None
    port._price = None
    port._stock_target = port._stock_switch = None
    port._auto_relist_off = True
    port._listing = port._staged = None
    return port


def test_real_card_price_and_stock_modals_replay_offline():
    # 1. Card quick-price modal (from product list card, no edit page required)
    price_raw = nodes("card_price_modal")
    price_port = fixture_port(price_raw)
    price_port._modal_kind = "price"
    modal = price_port.read_price_dialog()
    leaf = _price_input(modal)
    assert modal[leaf]["value"] == "18.5"
    price_port.set_edit_value(modal, leaf, "18.60")
    price_port.check_confirmation("确认")
    assert price_port.desktop.writes == [("set", 742, "18.6")]

    # 2. Card quick-stock modal (UpdatePriceStockModal + embedded keypad InvokePattern)
    stock_raw = nodes("card_stock_modal")
    stock_port = fixture_port(stock_raw)
    stock_port._modal_kind = "stock"
    initial = inspect_stock_dialog(stock_port.read_stock_dialog())
    assert (initial.value, initial.consignment_state) == ("1", "OFF")
    stock_port._stock_switch = initial.consignment_switch
    invoked = []
    val_node = stock_raw[744]

    def make_invoke(key_name):
        def _invoke():
            invoked.append(key_name)
            val_node["name"] = val_node["name"][:-1] if key_name == "\uef11" else val_node["name"] + key_name
        return _invoke

    for i, n in enumerate(stock_raw):
        if n["control_type"] == "ButtonControl" and n["name"] in {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "\uef11"}:
            stock_port.desktop.handles[i].GetInvokePattern = lambda k=n["name"]: SimpleNamespace(Invoke=make_invoke(k))

    stock_port.set_stock_dialog_value(25)
    assert invoked == ["\uef11", "2", "5"]
    assert inspect_stock_dialog(stock_port.read_stock_dialog()).value == "25"
    stock_port.check_confirmation("完成")
    # Tampering the consignment switch inside the stock modal must fail before confirm.
    stock_raw[749]["rect"] = [1233, 935, 1280, 981]
    with pytest.raises(UiaExecutionError, match="XUNMENG_SWITCH_STATE_UNCONFIRMED"):
        stock_port.check_confirmation("完成")


def test_real_price_dialog_reindexes_and_writes_only_leaf_then_confirms_once():
    raw = nodes("supply_price_modal")
    port = fixture_port(raw)
    port._edit = inspect_edit(raw)
    port._price_open = True
    modal = port.read_price_dialog()
    assert len(raw) == 592 and modal[0]["parent"] is None and modal[0]["depth"] == 0
    assert tuple(Tree(modal).branch(0)) == tuple(range(len(modal)))
    leaf = _price_input(modal)
    assert modal[leaf]["value"] == "5" and modal[modal[leaf]["parent"]]["control_type"] == "EditControl"
    assert any(n["name"].startswith("排首位") for n in modal)
    assert extract_price_dialog_subtree(raw)[leaf]["rect"] == raw[550]["rect"]
    with pytest.raises(UiaExecutionError, match="XUNMENG_INPUT_CHANGED"):
        port.set_edit_value(modal, leaf-1, "4.30")
    port.set_edit_value(modal, leaf, "4.30")
    port.check_confirmation("确认")
    # Simulate a stuck popup after the click. Waiting must never click a second time.
    with pytest.raises(UiaExecutionError, match="XUNMENG_TRANSITION_UNCONFIRMED"):
        port.submit_once("确认")
    with pytest.raises(UiaExecutionError, match="XUNMENG_CONFIRM_UNCONFIRMED"):
        port.submit_once("确认")
    assert port.desktop.writes == [("set", 550, "4.3"), ("click", 561)]


def test_xunmeng_rejects_sub_jiao_price_before_submit(tmp_path):
    port = Replay()
    result = execute(tmp_path, port, requests(port, "UPDATE_PRICE", target_price="4.31"))
    assert result["status"] == "FAILED" and result["side_effect_state"] == "NOT_STARTED"
    assert result["items"][0]["error_code"] == "XUNMENG_PRICE_STEP_UNSUPPORTED"
    assert not any(a.startswith("提交:") for a in port.actions)


def test_xunmeng_switches_ignore_vertical_scroll_dpi_rounding():
    raw = nodes("product_edit")
    before = inspect_edit(raw)
    scrolled = deepcopy(raw)
    # Shift vertical heights by 1px as observed under Windows DPI scrolling.
    for node in scrolled:
        if node.get("rect") and node["rect"][3] - node["rect"][1] >= 10:
            node["rect"] = [node["rect"][0], node["rect"][1], node["rect"][2], node["rect"][3] - 1]
    after = inspect_edit(scrolled)
    assert after.switches == before.switches
    assert after == before


def test_real_modal_guard_rejects_sibling_bid_and_foreign_window():
    raw = nodes("supply_price_modal")
    port = fixture_port(raw)
    tree = port._capture()
    for port.desktop.hit in (561, 538, 404, 8, 7, 0):
        port._guard_click(tree, 561)
    port.desktop.hit = 550  # Nested EditControl is a descendant of its wrapper.
    port._guard_click(tree, 549)
    for port.desktop.hit in (557, 559, -1):
        with pytest.raises(UiaExecutionError, match="XUNMENG_TARGET_OCCLUDED"):
            port._guard_click(tree, 561)
    assert port.desktop.writes == []


def test_bid_suggestion_cannot_supply_a_replacement_price_input():
    raw = nodes("supply_price_modal")
    raw[549]["control_type"] = raw[550]["control_type"] = "GroupControl"
    raw[558]["control_type"] = "EditControl"
    with pytest.raises(UiaExecutionError, match="XUNMENG_PRICE_DIALOG_UNCONFIRMED"):
        extract_price_dialog_subtree(raw)


def test_off_fold_quantity_uses_value_pattern_and_reveals_save_before_click():
    raw = nodes("supply_price_modal")
    for i in Tree(raw).branch(535):
        raw[i]["visible"] = False
    port = fixture_port(raw)
    port._edit = inspect_edit(raw)
    edit = port.read_edit()
    assert not edit[492]["visible"] and not edit[531]["visible"]
    port.set_edit_value(edit, 492, "15")
    raw[491]["value"] = raw[492]["value"]  # Wrapper exposes the updated leaf value.
    desktop = port.desktop
    scrolls = []

    def scroll(x, y, *, upward, notches):
        scrolls.append(upward)
        for i in Tree(raw).branch(404):
            if i == 404:
                continue
            a, b, c, d = raw[i]["rect"]
            raw[i]["rect"] = [a, b-800, c, d-800]
            raw[i]["visible"] = raw[i]["visible"] or i == 531
            handle = desktop.handles[i]
            handle.BoundingRectangle = SimpleNamespace(left=a, top=b-800, right=c, bottom=d-800)
            handle.IsOffscreen = not raw[i]["visible"]

    def save(**kw):
        desktop.writes.append(("click", 531))
        port.desktop = FixtureDesktop(complete_list())

    desktop.scroll_read_only = scroll
    desktop.handles[531].Click = save
    port.check_confirmation("确认修改")
    port.submit_once("确认修改")
    assert scrolls == [False]
    assert desktop.writes == [("set", 492, "15"), ("click", 531)]


def test_filtered_product_list_rejected_before_navigation():
    raw = nodes("product_list")
    modal = nodes("supply_price_modal")
    for i in (20, 21):
        raw[i]["value"] = modal[i]["value"]
    port = fixture_port(raw)
    with pytest.raises(UiaExecutionError, match="XUNMENG_FILTERED_LIST"):
        port.read_all_from_start()
    assert port.desktop.writes == []


def test_live_listing_relocates_card_and_confirms_only_its_prompt():
    raw = complete_list()
    product = parse_all(raw).rows[0]
    port = fixture_port(nodes("product_edit"))
    port._edit = inspect_edit(port.desktop.raw)
    clicks = []

    def page(data):
        port.desktop = FixtureDesktop(data)
        for i, handle in enumerate(port.desktop.handles[:-1]):
            handle.Click = lambda i=i, **kw: click(i)

    def click(index):
        target = port.desktop.raw[index]
        label = target["name"].strip() or target["class_name"]
        clicks.append(label)
        if label == "back":
            page(raw)
        elif label == "上架":
            prompt = list(raw)
            root = len(prompt)
            for kind, name, parent in (("GroupControl", "", 16), ("TextControl", "提示", root),
                                       ("TextControl", "确定要上架艾蒿B级商品吗？", root),
                                       ("ButtonControl", "确定", root)):
                prompt.append(dict(parent=parent, depth=prompt[parent]["depth"]+1, name=name, control_type=kind,
                                   rect=[800, 400, 1200, 600], class_name="u-modal" if not name else "",
                                   value=None, visible=True, is_enabled=True))
            page(prompt)
        elif label == "确定":
            raw[63]["name"] = "出售中"
            page(raw)

    page(port.desktop.raw)
    port.prepare_listing_confirmation(product, "上架")
    port.check_confirmation("上架")
    port.submit_once("上架")
    assert clicks == ["back", "全部", "上架", "确定"]


def test_live_listing_prompt_rejects_wrong_product_and_unmodeled_prompt():
    raw = complete_list()
    product = parse_all(raw).rows[0]
    port = fixture_port(raw)
    root = len(raw)
    for name, kind, parent in (("", "GroupControl", 16), ("提示", "TextControl", root),
                               ("确定要上架另一个商品吗？", "TextControl", root), ("确定", "ButtonControl", root)):
        raw.append(dict(parent=parent, name=name, control_type=kind, visible=True, class_name="u-modal" if not name else ""))
    for prompt in ("确定要上架另一个商品吗？", "确定要下架艾蒿B级商品吗？", "是否批量上架？"):
        raw[-2]["name"] = prompt
        with pytest.raises(UiaExecutionError, match="XUNMENG_MODAL_UNCONFIRMED"):
            port._listing_transition(Tree(raw), product, "上架")
    assert port.desktop.writes == []


def test_live_online_center_box_confirms_exact_product_and_rejects_drift():
    raw = complete_list()
    product = parse_all(raw).rows[0]
    port = fixture_port(raw)
    drawer = len(raw)
    raw.append(dict(parent=16, name="", control_type="GroupControl", visible=True, class_name="u-drawer", rect=[0, 0, 500, 900]))
    box = len(raw)
    raw.append(dict(parent=drawer, name="", control_type="GroupControl", visible=True, class_name="u-mode-center-box", rect=[40, 200, 460, 600]))
    entries = [
        ("确认上架", [80, 220, 200, 260]), ("请核对商品信息", [80, 270, 240, 300]),
        (product.name, [90, 320, 150, 355]), (f"{product.grade}级", [160, 320, 200, 355]),
        ("库存", [90, 370, 140, 400]), (str(product.inventory), [90, 410, 130, 445]), (" 扎", [130, 415, 160, 445]),
        ("售价", [250, 370, 300, 400]), (f"￥{product.price}", [250, 410, 340, 445]), ("/扎", [340, 415, 370, 445]),
        ("取消", [110, 520, 170, 555]), ("确认上架", [290, 520, 390, 555]),
    ]
    for text, rect in entries:
        raw.append(dict(parent=box, name=text, control_type="TextControl", visible=True, class_name="", rect=rect))
    kind, btn, _ = port._listing_transition(Tree(raw), product, "上架")
    assert kind == "prompt" and btn == len(raw) - 1
    raw[-4]["name"] = "￥99.0"
    with pytest.raises(UiaExecutionError, match="XUNMENG_MODAL_UNCONFIRMED"):
        port._listing_transition(Tree(raw), product, "上架")


def test_live_port_requires_windows(monkeypatch, tmp_path):
    monkeypatch.setattr("app.adapters.xunmeng_uia_write.os", SimpleNamespace(name="posix"))
    with pytest.raises(UiaExecutionError, match="XUNMENG_WINDOWS_REQUIRED"):
        LiveXunmengWritePort(tmp_path / "isolated.sqlite3")


def test_product_and_sales_trees():
    partial = parse_all(nodes("product_list"))
    assert partial.completeness == "PARTIAL"
    a, b = partial.rows[:2]
    assert (a.stems_per_bunch, b.stems_per_bunch, b.name, b.grade) == (10, 20, "o级单头玫瑰卡布", "O")
    assert (b.status, b.video_status, b.inventory, b.cumulative_sold) == ("offline", "视频已过期", 30, 54)
    expired = complete_list()
    expired[113]["name"] = "已过期"
    assert parse_all(expired).rows[1].status == "expired"
    expired[113]["name"], expired[133]["name"] = "已下架", "视频推广中 >"
    assert (parse_all(expired).rows[1].status, parse_all(expired).rows[1].video_status) == ("offline", "视频推广中")
    expired[111]["name"] = "0级"
    assert not parse_all(expired).rows[1].unique
    assert parse_all(complete_list()).completeness == "COMPLETE"
    selling = nodes("product_list_selling")
    first = parse_product_list(selling, selected_tab="出售中")
    assert first.completeness == "PARTIAL" and not first.rows
    first = parse_product_list(selling, selected_tab="出售中", previous_loaded=first, load_completed=True)
    assert first.completeness == "PARTIAL"
    assert parse_product_list(selling, selected_tab="出售中", previous_loaded=first, load_completed=True).completeness == "COMPLETE"
    sales = nodes("today_sales")
    assert parse_today_sales(sales).empty and sales[316]["name"] == "没有数据"
    sales[316]["name"] = "没有更多了"
    # Append cells under the same scroll container before its endpoint (UIA parent indices unchanged).
    sales[314]["name"] = "o级单头玫瑰卡布"
    sales[315]["control_type"] = "TextControl"
    sales[315]["name"] = "O级"
    sales[316]["name"] = "12"
    sales.append(dict(sales[316], parent=308, name="没有更多了"))
    page = parse_today_sales(sales)
    assert (page.range_text, page.endpoint, page.rows[0].quantity, page.rows[0].unit) == ("今日", "没有更多了", "12", "扎")
    tree = nodes("product_edit")
    edit = inspect_edit(tree)
    assert str(edit.price) == "3.5" and edit.inventory == 150 and edit.auto_state == "OFF"
    assert {"否", "是"} <= {node[2] for node in edit.switches[1]}


def schedule(service, kind, *, platform=PLATFORM, parent=None):
    job = AutomationJob("XM-" + kind + platform, kind, kind, not parent, CHILD_ONLY if parent else INTERVAL_MINUTES,
                        "-" if parent else "60", 50, {"platform_name": platform, "catchup_policy": "LATEST_ONLY"})
    repo = service.automation
    job = repo.upsert_job(job, now=NOW)
    if parent:
        relation = "ORDER_SCAN_CHILD" if kind == ORDER_SCAN else "LISTING_STATUS_CHILD"
        run, _ = repo.ensure_child_run_fenced(parent, job, relation_type=relation, now=NOW)
    else:
        run, _ = repo.ensure_run(job=job, scheduled_for=NOW, time_context=service.time.classify(NOW),
                                 initial_status=AutomationRunStatus.SCHEDULED, now=NOW)
    return run


def acquire(service, run):
    claim = service.automation.claim_run(run_id=run.run_id, owner_token="XM-owner", now=NOW, lease_seconds=300)
    assert claim is not None
    return claim


def finish(service, claim):
    assert service.automation.finish_run(claim, outcome=AutomationRunOutcome(AutomationRunStatus.SUCCESS), now=NOW)


def child_runs(service, *kinds, platform=PLATFORM):
    parent = acquire(service, schedule(service, FULL_MARKET_SCAN, platform=platform))
    children = [schedule(service, kind, platform=platform, parent=parent) for kind in kinds]
    finish(service, parent)
    return children


def order_capture():
    base = dict(order_type="普通订单", status="已完成", product_name="艾蒿", grade="B级", quantity=2,
                transaction_amount="7.00", order_created_at="2026-12-05T18:00:09+08:00")
    return dict(selected_session=TARGET.isoformat(), selected_type="普通订单", selected_status="全部状态",
                scan_started_at=NOW.isoformat(), scan_completed_at=NOW.isoformat(), page_count=1,
                from_first_page=True, endpoint="没有更多了",
                rows=[base, dict(base, status="待付款"), dict(base, order_created_at="2026-12-04T20:00:00+08:00"),
                      dict(base, status="已取消"), dict(base, order_type="代卖订单")])


@pytest.fixture
def runtime(tmp_path):
    db = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    db.init_schema()
    return XunmengRuntime(db, clock=lambda: NOW)


def test_runtime_mapping_scans_session_replay_and_inventory(runtime, tmp_path):
    db = runtime.runtime
    books = _sources(tmp_path)
    service, _, imported = _import_candidate(db, *books)
    _activate_candidate(service, imported, *books)
    all_nodes = complete_list()
    products = parse_all(all_nodes)
    first = products.rows[0]
    assignments = {first.digest: "SKU-001"}
    import_product_mappings(db, products, assignments, actor="test")
    import_product_mappings(db, products, assignments, actor="test")
    mapped = [r for r in runtime.master.mapping_snapshot().mappings.records if r.platform_name == PLATFORM]
    assert [(r.internal_sku, r.platform_product_identity_digest) for r in mapped] == [("SKU-001", first.digest)]
    assert runtime.write_mapping_enabled(products, "SKU-001", first.digest)
    with closing(db.connect_write()) as conn, conn:
        conn.execute("INSERT INTO inventory_balances VALUES (?, ?, ?, ?, ?)",
                     ("SKU-001", 17, 1, "opening-test", NOW.isoformat()))
    light = schedule(runtime, ONLINE_PULSE)
    full, order = child_runs(runtime, LISTING_STATUS_SCAN, ORDER_SCAN)
    selling = deepcopy(all_nodes)
    for node in selling[53:576]:
        if node["name"] == "已下架":
            node["name"] = "出售中"
        elif node["name"].strip() == "上架":
            node["name"] = "下架"
    online = parse_product_list(selling, selected_tab="出售中")
    assert online.rows and all(r.status == "online" for r in online.rows)
    for run, capture in ((light, online), (full, products)):
        claim = acquire(runtime, run)
        result = runtime.import_products(claim, capture, started=NOW, completed=NOW)
        assert result.item_count == len(capture.rows) and not result.already_imported
        finish(runtime, claim)
        assert runtime.import_products(claim, capture, started=NOW, completed=NOW).already_imported
    order = acquire(runtime, order)
    result = runtime.import_orders(order, order_capture(), target=TARGET)
    assert (result.item_count, result.transaction_amount_total) == (2, 14)
    assert {i.order_created_at.isoformat() for i in result.items} == {
        "2026-12-04T12:00:00+00:00", "2026-12-05T10:00:09+00:00"}
    assert all(i.platform_trade_date == TARGET and i.internal_sku == "SKU-001" for i in result.items)
    finish(runtime, order)
    assert runtime.import_orders(order, order_capture(), target=TARGET).replayed
    with closing(db.connect_read()) as conn:
        assert conn.execute("SELECT current_qty, version FROM inventory_balances WHERE internal_sku='SKU-001'").fetchone()[:] == (17, 1)
        assert conn.execute("SELECT COUNT(*) FROM inventory_transactions WHERE transaction_type='SALES_DEDUCTION'").fetchone()[0] == 0
    # Second card now has exactly the first card's identity on this acquisition.
    for field, source in ((109, 59), (111, 61), (117, 67)):
        all_nodes[field]["name"] = all_nodes[source]["name"]
    duplicated = parse_all(all_nodes)
    assert not any(r.unique for r in duplicated.rows[:2])
    assert not runtime.write_mapping_enabled(duplicated, "SKU-001", first.digest)
    import_product_mappings(db, products, assignments, actor="test")
    assert not runtime.write_mapping_enabled(products, "SKU-001", first.digest)
    assert [r.mapping_status.value for r in runtime.master.mapping_snapshot().mappings.records
            if r.platform_name == PLATFORM] == ["DISABLED"]
    all_nodes[67]["name"] = ""
    assert not parse_all(all_nodes).rows[0].identity


@pytest.mark.parametrize("instant", ["2026-12-03T20:00:00+08:00", "2026-12-06T01:30:00+08:00",
                                      "2026-12-05T19:00:01+08:00"])
def test_outside_xunmeng_session(runtime, instant):
    claim = acquire(runtime, child_runs(runtime, ORDER_SCAN)[0])
    capture = order_capture()
    capture["rows"][0]["order_created_at"] = instant
    batch = session_order_batch(capture, requested_platform_trade_date=TARGET, automation_run_id=claim.run.run_id,
                                observation_batch_id="XM-ORDER-BAD")
    runtime.automation.bind_order_scan_target_trade_date(claim, target_trade_date=TARGET, now=NOW)
    with pytest.raises(OrderObservationError, match="outside selected"):
        OrderObservationImporter(runtime.runtime, operational_time=runtime.time, clock=lambda: NOW).import_batch(
            batch, claim=claim, mappings=runtime.master.repository.compiled_mappings())


def test_mayi_cutoff_unchanged_and_empty_scope(runtime):
    platform = "蚂蚁花团供应商"
    claim = acquire(runtime, child_runs(runtime, ORDER_SCAN, platform=platform)[0])
    capture = order_capture()
    args = dict(requested_platform_trade_date=TARGET, automation_run_id=claim.run.run_id, observation_batch_id="XM-TEST")
    batch = session_order_batch(capture, **args)
    runtime.automation.bind_order_scan_target_trade_date(claim, target_trade_date=TARGET, now=NOW)
    with pytest.raises(OrderObservationError, match="different platform trade date"):
        OrderObservationImporter(runtime.runtime, operational_time=runtime.time, clock=lambda: NOW).import_batch(
            replace(batch, platform_name=platform), claim=claim, mappings=runtime.master.repository.compiled_mappings())
    capture.update(rows=[], endpoint="没有订单", loaded_stable=True)
    assert session_order_batch(capture, **args).end_marker_kind == "TRUSTED_EMPTY"
    for changes in ({"loaded_stable": False}, {"selected_type": "代卖订单"}, {"selected_session": "2026-12-04"}):
        with pytest.raises(OrderObservationError):
            session_order_batch({**capture, **changes}, **args)


class Replay:
    def __init__(self):
        self.cards = complete_list()
        self.edit = nodes("product_edit")
        self.actions = []
        self.failure = ""
        self.pending_price = None
        self.pending_stock = None
        self.price_dialog = [dict(control_type="GroupControl", name="", parent=None)]
        self.price_dialog.extend(dict(control_type=kind, name=label, parent=0, is_enabled=True, value=value)
                                 for kind, label, value in (("TextControl", "元/扎", None),
                                                            ("EditControl", "", "3.5"),
                                                            ("ButtonControl", "排首位", None),
                                                            ("ButtonControl", "有优势", None),
                                                            ("ButtonControl", "确认", None)))
        self.stock_dialog = extract_stock_dialog_subtree(nodes("card_stock_modal"))
        self._set_stock_dialog_text("150")

    def _set_stock_dialog_text(self, text):
        for n in self.stock_dialog:
            if n["control_type"] == "TextControl" and n["name"] not in {"取消", "库存修改", "完成", "库存", "|", "退货是否转代卖", "\uef11"}:
                n["name"] = text
                return

    def reset_to_home(self):
        self.actions.append("首页")
        return True

    def read_all_from_start(self):
        self.actions.append("全部")
        return deepcopy(self.cards)

    def write_mapping_enabled(self, capture, sku, digest):
        return any(r.unique and r.digest == digest for r in capture.rows)

    def open_edit(self, product):
        assert product.name == "艾蒿"
        self.actions.append("编辑")
        return self.read_edit()

    def read_edit(self):
        return deepcopy(self.edit)

    def open_card_price(self, product):
        self.actions.append("卡片价格")
        self.price_dialog[2]["value"] = str(product.price)

    def read_price_dialog(self):
        return deepcopy(self.price_dialog)

    def set_edit_value(self, tree, index, text):
        assert tree[index]["control_type"] == "EditControl" and index == 2
        self.actions.append("元/扎")
        self.pending_price = self.price_dialog[index]["value"] = text

    def open_card_stock(self, product):
        self.actions.append("卡片库存")
        self._set_stock_dialog_text(str(product.inventory))

    def read_stock_dialog(self):
        return deepcopy(self.stock_dialog)

    def set_stock_dialog_value(self, target_inventory):
        self.actions.append("库存键盘")
        self.pending_stock = str(target_inventory)
        self._set_stock_dialog_text(self.pending_stock)

    def prepare_listing_confirmation(self, product, action):
        assert product.digest == parse_all(self.cards).rows[0].digest
        self.actions.append(action)

    def check_confirmation(self, confirmation):
        assert confirmation in {"上架", "下架", "确认", "完成"}
        if self.failure == "focus":
            raise RuntimeError("focus lost")

    def submit_once(self, confirmation):
        self.actions.append("提交:" + confirmation)
        if confirmation == "确认":
            self.cards[78]["name"] = self.edit[692]["name"] = self.pending_price
        elif confirmation == "完成":
            self.cards[74]["name"] = self.edit[702]["value"] = self.edit[703]["value"] = self.pending_stock
        if confirmation in {"上架", "下架"} or self.failure == "relist":
            self.cards[63]["name"] = "已下架" if confirmation == "下架" else "出售中"
        if self.failure == "switch":
            self.edit[740]["rect"] = [1397, 1109, 1444, 1156]
        if self.failure == "radio":
            self.edit[723]["rect"][0] += 2


def requests(port, action, *, count=1, target_price="4.30"):
    batch = "BATCH-" + uuid4().hex
    products = parse_all(port.cards).rows[:count]
    mapping = {f"SKU-{i}": dict(expected_product_name=r.name, expected_grade=r.grade,
                                 platform_product_identity_digest=r.digest) for i, r in enumerate(products)}
    items = []
    for i, row in enumerate(products):
        item = dict(source_task_id=f"TASK-XM-{i}", internal_sku=f"SKU-{i}")
        if action == "UPDATE_PRICE":
            item.update(expected_old_price=str(row.price), target_price=target_price)
        else:
            item.update(expected_old_status=row.status, target_status={"SET_ONLINE": "online", "SET_OFFLINE": "offline"}.get(action, row.status),
                        expires_at=(datetime.now(UTC) + timedelta(minutes=10)).isoformat())
            if action == "UPDATE_EXPOSURE":
                item.update(expected_old_inventory=row.inventory, target_inventory=160)
            if action == "SET_ONLINE":
                item.update(target_price=str(row.price), target_inventory=row.inventory)
        items.append(item)
    shared = dict(batch_id=batch, task_items=items, identity_mapping=mapping, platform_name=PLATFORM)
    opts = dict(execution_profile="production", batch_task_id="TASK-XM-BATCH", execution_attempt_id="ATTEMPT-" + uuid4().hex,
                executor_kind="WINDOWS_UIA", applet_uri="")
    if action == "UPDATE_PRICE":
        return build_commit_request(build_commit_manifest(**shared), operation_id="OP-XM-BATCH", **opts)
    manifest = build_listing_action_manifest(**shared, action_type=action.lower(), mapping_source_version="sha256:" + "a" * 64)
    gate = dict(schema_version=V5_GATE_SUMMARY_SCHEMA_VERSION, gate_phase="PRE_PUBLISH", evaluated_at=datetime.now(UTC).isoformat(),
                items=[dict(internal_sku=i["internal_sku"], operation_id=i["operation_id"], decision="EXECUTE",
                            lock_status="ACTIVE", lock_operation_id=i["operation_id"], block_reasons=[]) for i in manifest["items"]])
    return build_listing_action_request(manifest, batch_operation_id="OP-XM-BATCH", gate_summary=gate, **opts)


def execute(tmp_path, port, request, *, enabled=ACTIONS):
    registry = UiaActionRegistry()
    register_xunmeng_uia_handlers(registry, lambda: port, enabled_actions=enabled)
    worker = UiaWriteWorker(tmp_path / "queue", registry=registry, telemetry_collector=dict,
                            desktop_lock_factory=lambda: nullcontext(SimpleNamespace(abandoned=True)))
    worker.paths.ensure()
    attempt = request["execution_attempt_id"]
    path = worker.paths.inbox / f"{attempt}.ready.json"
    data = json.dumps(request, ensure_ascii=False).encode("utf-8")
    path.write_bytes(data)
    path.with_suffix(".json.sha256").write_text(hashlib.sha256(data).hexdigest(), encoding="ascii")
    assert worker.run(once=True)["processed"] == 1
    return read_checked_queue_json(worker.paths.results / f"{attempt}.result.json")[0]


@pytest.mark.parametrize(("rect", "error"), [
    ([1397, 1109, 1444, 1156], "XUNMENG_AUTO_RELIST_ENABLED"),
    (None, "XUNMENG_SWITCH_STATE_UNCONFIRMED"),
    ([1375, 1109, 1422, 1156], "XUNMENG_SWITCH_STATE_UNCONFIRMED"),
])
def test_switch_prevents_even_staging(tmp_path, rect, error):
    port = Replay()
    port.edit[740]["rect"] = rect
    if error.endswith("ENABLED"):
        assert inspect_xunmeng_auto_relist_switch(port.edit) == "ON"
    result = execute(tmp_path, port, requests(port, "UPDATE_EXPOSURE"))
    assert result["items"][0]["error_code"] == error
    assert result["status"] == "FAILED" and port.actions == ["首页", "全部", "编辑"]


def test_restock_then_separate_online_price_and_offline(tmp_path):
    port = Replay()
    for action, expected in (("UPDATE_EXPOSURE", "offline"), ("SET_ONLINE", "online"),
                             ("UPDATE_PRICE", "online"), ("SET_OFFLINE", "offline")):
        result = execute(tmp_path, port, requests(port, action))
        item, = result["items"]
        assert (item.get("operation_result") or item.get("status")) == "VERIFIED", result
        assert (item["actual_inventory"], item["actual_status"]) == (160, expected)
    assert [s for s in port.actions if s.startswith("提交:")] == ["提交:完成", "提交:上架", "提交:确认", "提交:下架"]
    assert port.actions.count("卡片价格") == 1 and port.actions.count("元/扎") == 1
    assert port.actions.count("卡片库存") == 1 and port.actions.count("库存键盘") == 1
    assert not {"排首位", "有优势"} & set(port.actions)
    assert parse_all(port.cards).rows[0].price == inspect_edit(port.edit).price
    assert str(inspect_edit(port.edit).price) == "4.30"


@pytest.mark.parametrize("failure", ["relist", "switch", "radio"])
def test_post_submit_unknown_stops_batch_and_reconcile_is_readonly(tmp_path, failure):
    port = Replay()
    port.failure = failure
    request = requests(port, "UPDATE_EXPOSURE", count=2)
    result = execute(tmp_path, port, request)
    assert result["status"] == "UNKNOWN"
    assert [i["operation_result"] for i in result["items"]] == ["NEEDS_RECONCILIATION", "NOT_ATTEMPTED"]
    assert port.actions.count("提交:完成") == 1
    reconcile = build_listing_action_reconcile_request(request, result, operation_id=request["items"][0]["operation_id"])
    assert build_listing_action_reconcile_request(request, result, operation_id=request["items"][0]["operation_id"])[
        "execution_attempt_id"] == reconcile["execution_attempt_id"]
    port.actions.clear()
    readback = execute(tmp_path, port, reconcile)
    item, = readback["items"]
    assert port.actions == ["首页", "全部", "编辑"]
    assert not item["action_confirm_clicked"] and not item["detail_save_clicked"]
    assert item["actual_inventory"] == 160 and item["actual_price"] == "3.50"
    assert item["operation_result"] == "NEEDS_RECONCILIATION"
    if failure == "relist":
        assert item["actual_status"] == "online" and item["operation_result"] == "NEEDS_RECONCILIATION"


def test_default_disabled_and_placeholder_inventory(tmp_path):
    port = Replay()
    registry = UiaActionRegistry()
    register_xunmeng_uia_handlers(registry, lambda: port)
    req = requests(port, "UPDATE_PRICE")
    assert registry.resolve(req) is None
    port.edit[702]["value"] = port.edit[703]["value"] = "0"
    result = execute(tmp_path, port, req)
    assert result["items"][0]["error_code"] == "XUNMENG_LIST_EDIT_MISMATCH"
    assert port.actions == ["首页", "全部", "编辑"]


@pytest.mark.parametrize("drift", ["old_price", "old_stock", "old_status", "focus", "missing_thumb"])
def test_drift_stops_before_submit(tmp_path, drift):
    port = Replay()
    request = requests(port, "UPDATE_PRICE" if drift == "old_price" else "UPDATE_EXPOSURE")
    if drift == "old_price":
        port.edit[692]["name"] = port.cards[78]["name"] = "5.60"
    elif drift == "old_stock":
        port.edit[702]["value"] = port.edit[703]["value"] = port.cards[74]["name"] = "80"
    elif drift == "old_status":
        port.cards[63]["name"] = "出售中"
    elif drift == "missing_thumb":
        port.edit[740]["control_type"] = "PaneControl"
    else:
        port.failure = "focus"
    result = execute(tmp_path, port, request)
    assert result["status"] == "FAILED" and result["side_effect_state"] == "NOT_STARTED"
    assert not any(action.startswith("提交:") for action in port.actions)


def test_three_item_price_batch_preserves_verified_prefix(tmp_path):
    class ThreeCards(Replay):
        def open_edit(self, product):
            self.current = parse_all(self.cards).rows.index(product)
            self.edit[631]["name"] = product.name
            self.edit[642]["name"] = product.grade
            self.edit[692]["name"] = str(product.price)
            self.edit[702]["value"] = self.edit[703]["value"] = str(product.inventory)
            return self.read_edit()

        def submit_once(self, confirmation):
            assert confirmation == "确认"
            self.actions.append("提交:" + confirmation)
            self.cards[(78, 128, 180)[self.current]]["name"] = self.pending_price
            if self.current == 1:
                raise RuntimeError("lost confirmation")

    port = ThreeCards()
    result = execute(tmp_path, port, requests(port, "UPDATE_PRICE", count=3))
    assert [i["status"] for i in result["items"]] == ["VERIFIED", "UNKNOWN", "NOT_ATTEMPTED"]
    assert port.actions.count("提交:确认") == 2


def test_transient_post_submit_read_failure_reconciles(tmp_path):
    class LostRead(Replay):
        def read_all_from_start(self):
            if self.failure == "once":
                self.failure = ""
                raise RuntimeError("lost read")
            return super().read_all_from_start()

        def submit_once(self, confirmation):
            super().submit_once(confirmation)
            self.failure = "once"

    port = LostRead()
    request = requests(port, "UPDATE_EXPOSURE")
    result = execute(tmp_path, port, request)
    assert result["status"] == "UNKNOWN"
    reconcile = build_listing_action_reconcile_request(request, result, operation_id=request["items"][0]["operation_id"])
    readback = execute(tmp_path, port, reconcile)["items"][0]
    assert readback["operation_result"] == "VERIFIED" and readback["actual_status"] == "offline"
    assert port.actions.count("提交:完成") == 1


def test_full_scan_does_not_project_expired_as_offline(runtime, tmp_path):
    db = runtime.runtime
    books = _sources(tmp_path)
    service, _, imported = _import_candidate(db, *books)
    _activate_candidate(service, imported, *books)
    all_nodes = complete_list()
    products = parse_all(all_nodes)
    first = products.rows[0]
    import_product_mappings(db, products, {first.digest: "SKU-001"}, actor="test")

    mapped_expired = complete_list()
    mapped_expired[63]["name"] = "已过期"
    mapped_capture = parse_all(mapped_expired)
    assert mapped_capture.rows[0].status == "expired"
    full_run = acquire(runtime, child_runs(runtime, LISTING_STATUS_SCAN)[0])
    with pytest.raises(ValueError, match="XUNMENG_NON_LISTING_STATE_PRESENT"):
        runtime.import_products(full_run, mapped_capture, started=NOW, completed=NOW)

    unmapped_expired = complete_list()
    unmapped_expired[113]["name"] = "已过期"
    unmapped_capture = parse_all(unmapped_expired)
    assert unmapped_capture.rows[1].status == "expired"
    result = runtime.import_products(full_run, unmapped_capture, started=NOW, completed=NOW)
    assert result.item_count == len(unmapped_capture.rows) - 1
    finish(runtime, full_run)


def test_xunmeng_reveal_scrolls_past_floating_occlusion_and_fails_if_persistent(tmp_path):
    from app.adapters.uia_sales import WINDOWS
    from app.adapters.xunmeng_uia_write import LiveXunmengWritePort, Tree

    port = object.__new__(LiveXunmengWritePort)
    scrolls = []
    sleeps = []
    state = {"y": 1080, "always_occluded": False}

    def clean():
        y = state["y"]
        nodes = [
            {"parent": None, "depth": 0, "name": WINDOWS["xunmeng"], "class_name": "", "control_type": "WindowControl",
             "visible": True, "rect": [0, 0, 700, 1300], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
            {"parent": 0, "depth": 1, "name": "", "class_name": "wx-scroll-view", "control_type": "GroupControl",
             "visible": True, "rect": [0, 300, 700, 1220], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
            {"parent": 1, "depth": 2, "name": "下架", "class_name": "u-btn", "control_type": "ButtonControl",
             "visible": True, "rect": [500, y - 20, 600, y + 20], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
        ]
        port._live = [
            SimpleNamespace(center=(350, 650)),
            SimpleNamespace(center=(350, 760)),
            SimpleNamespace(center=(550, y)),
        ]
        return Tree.supplier_window(nodes)

    def guard_click(tree, index, margins=(8, 8)):
        if state["always_occluded"] or state["y"] >= 950:
            raise UiaExecutionError("XUNMENG_TARGET_OCCLUDED")

    def scroll(tree, upward, notches=3):
        scrolls.append((upward, notches))
        if not upward:
            state["y"] -= 250

    port.desktop = SimpleNamespace(sleep=sleeps.append)
    port._clean = clean
    port._guard_click = guard_click
    port._scroll = scroll

    _, idx = port._reveal(lambda t: 2)
    assert idx == 2 and scrolls == [(False, 3)] and len(sleeps) == 1

    state["always_occluded"] = True
    scrolls.clear()
    with pytest.raises(UiaExecutionError, match="XUNMENG_TARGET_OCCLUDED"):
        port._reveal(lambda t: 2)
    assert len(scrolls) == 4


def test_xunmeng_fluent_modal_offline_confirm_and_cancel():
    from app.adapters.uia_sales import WINDOWS
    from app.adapters.xunmeng_uia_write import LiveXunmengWritePort, Tree

    nodes = [
        {"parent": None, "depth": 0, "name": WINDOWS["xunmeng"], "class_name": "", "control_type": "WindowControl",
         "visible": True, "rect": [0, 0, 700, 1300], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
        {"parent": 0, "depth": 1, "name": "", "class_name": "fluent-modal", "control_type": "GroupControl",
         "visible": True, "rect": [100, 500, 600, 800], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
        {"parent": 1, "depth": 2, "name": "", "class_name": "fluent-modal__content", "control_type": "GroupControl",
         "visible": True, "rect": [120, 580, 580, 630], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
        {"parent": 2, "depth": 3, "name": "确定要下架吗？", "class_name": "", "control_type": "TextControl",
         "visible": True, "rect": [200, 585, 450, 625], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
        {"parent": 1, "depth": 2, "name": "取消", "class_name": "", "control_type": "TextControl",
         "visible": True, "rect": [180, 720, 260, 760], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
        {"parent": 1, "depth": 2, "name": "确定", "class_name": "", "control_type": "TextControl",
         "visible": True, "rect": [420, 720, 500, 760], "is_enabled": True, "value": None, "toggle_state": None, "runtime_id": None},
    ]
    tree = Tree.supplier_window(nodes)
    port = object.__new__(LiveXunmengWritePort)
    with pytest.raises(UiaExecutionError, match="XUNMENG_UNEXPECTED_DIALOG"):
        port._overlays(tree)
    product = parse_all(complete_list()).rows[0]
    kind, confirm_idx, prompt = port._listing_transition(tree, product, "下架")
    assert kind == "prompt" and confirm_idx == 5 and prompt == "确定要下架吗？"
    with pytest.raises(UiaExecutionError, match="XUNMENG_MODAL_UNCONFIRMED"):
        port._listing_transition(tree, product, "上架")

