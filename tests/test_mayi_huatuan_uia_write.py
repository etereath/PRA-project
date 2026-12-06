"""Offline Mayi replay. Only the explicitly synthesised transitions change fixture data."""

import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.adapters.mayi_huatuan_uia_write import (
    ACTIONS, PLATFORM, Card, LiveMayiUiaWritePort, Tree, _dialog, _edit_form, _list_cards,
    register_mayi_uia_handlers,
)
from app.services.shadowbot_commit_batch import build_commit_manifest, build_commit_request
from app.services.shadowbot_executor import ShadowBotFileQueueRunner, _build_queue_request_payload
from app.services.shadowbot_listing_action_contract import (
    V5_GATE_SUMMARY_SCHEMA_VERSION, build_listing_action_manifest,
    build_listing_action_reconcile_request, build_listing_action_request,
)
from app.services.shadowbot_queue import ShadowBotResultImporter, read_checked_queue_json
from app.services.uia_write_worker import UiaActionRegistry, UiaExecutionError, UiaWriteWorker

FIXTURES = Path(__file__).parent / "fixtures" / "uia_trees"


def nodes(stem):
    return json.loads((FIXTURES / f"mayi_{stem}.json").read_text(encoding="utf-8"))["nodes"]


def test_original_captures():
    online, waiting = "online", "offline"
    c = Card("艾莎", "C级", "20枝/扎", online, Decimal("23"), 1)
    d = Card("艾莎", "D级", "20枝/扎", online, Decimal("20.58"), 1)
    b = Card("卡布奇诺", "B级", "20枝/扎", waiting, Decimal("18"), 0)
    assert [card for card, _ in _list_cards(Tree(nodes("online_list")), online)] == [c, d]
    for stem in ("online_list_empty", "online_after_offline_cd"):
        assert _list_cards(Tree(nodes(stem)), online) == []
    for stem in ("waiting_list", "waiting_after_offline_c", "waiting_after_offline_cd"):
        with pytest.raises(UiaExecutionError, match="MAYI_LIST_END_UNCONFIRMED"):
            _list_cards(Tree(nodes(stem)), waiting)
    for prefix, card in (("online", c), ("waiting", b)):
        for suffix, op in (("price", "price"), ("stock", "inventory")):
            tree = Tree(nodes(f"{prefix}_{suffix}_modal"))
            fields, confirm = _dialog(tree, card, op, None)
            assert tree.kind(fields[op]) == "EditControl" and tree.name(confirm) == "确认"
        tree = Tree(nodes(prefix + "_edit_modal"))
        fields, confirm = _edit_form(tree, card)
        assert Decimal(tree.nodes[fields["price"]]["value"].strip("￥")) == card.price
        assert not tree.nodes[fields["price"]]["is_enabled"]
        assert int(tree.nodes[fields["inventory"]]["value"]) == card.inventory
        assert tree.nodes[fields["inventory"]]["is_enabled"]
        assert tree.name(confirm) == "确定"
    for stem, card, op in (("offline_confirm_modal", c, "下架"), ("offline_confirm_modal_d", d, "下架"),
                           ("online_confirm_modal", c, "上架")):
        tree = Tree(nodes(stem))
        assert tree.name(_dialog(tree, card, op, None)[1]) == "确认"


def reparent(records):
    parents = []
    for i, n in enumerate(records):
        del parents[n["depth"]:]
        n["parent"] = parents[-1] if parents else None
        parents.append(i)
    return records


class Replay:
    """One mutable listing, captured UIA controls, and an explicit server-side click log."""

    def __init__(self, *, status="online", name=None, grade=None, price=None, inventory=None):
        self.status = status
        self.name = name or ("艾莎" if status == "online" else "卡布奇诺")
        self.grade = grade or ("C级" if status == "online" else "B级")
        self.price = price or ("23.00" if status == "online" else "18.00")
        self.inventory = (1 if status == "online" else 0) if inventory is None else inventory
        self.page = self.modal = self.operation = None
        self.fault = None
        self.events = []
        self.confirmed = []
        self.edits = {}
        self.phase_path = None
        self.poll_heartbeats = []

    def prepare_home(self, *, abandoned):
        self.events.append("reset home" if abandoned else "home")
        if self.fault == "sms":
            raise UiaExecutionError("UIA_LOGIN_VERIFICATION_REQUIRED")

    def check_home_ready(self):
        phase = json.loads(self.phase_path.read_text(encoding="utf-8"))
        assert phase["phase"] == "LOGIN_VERIFICATION_REQUIRED"
        heartbeat = json.loads(self.heartbeat_path.read_text(encoding="utf-8"))
        assert heartbeat["status"] == "RUNNING"
        self.poll_heartbeats.append(heartbeat["updated_at"])
        self.events.append("poll")
        return self.events.count("poll") == 2

    def open_list(self, status):
        assert self.modal is None
        self.events.append(status)
        self.page = status

    def _list(self):
        # Build a coherent instant from the first captured card. The waiting
        # capture stops before END. Copy the observed tail subtree for success
        # cases; the untouched waiting captures are tested separately above.
        online = nodes("online_list")
        records = online if self.page == "online" else nodes("waiting_list")
        head = records[:74]
        if self.page != self.status or self.fault == "missing":
            body = nodes("online_list_empty")[74:77]
        else:
            end = 111 if self.page == "online" else 112
            row = records[75:end]
            text = [n for n in row if n["control_type"] == "TextControl"]
            pos = next(i for i, n in enumerate(text) if n["name"] in ("C级", "B级"))
            text[pos]["name"], text[pos + 1]["name"] = self.grade, self.name
            pos = next(i for i, n in enumerate(text) if n["name"] == "库存")
            text[pos + 1]["name"] = str(self.inventory)
            text[pos + (4 if self.page == "online" else 3)]["name"] = self.price
            body = [records[74], *row]
            if self.fault == "duplicate":
                body += [dict(n) for n in row]
            if self.fault != "no_tail":
                body += online[147:149]
        footer = next(i for i, n in enumerate(records) if i > 70 and n["parent"] == 16)
        return reparent([*head, *body, *records[footer:]])

    def snapshot(self):
        if self.fault == "unexpected" and self.modal is None:
            return Tree(nodes("online_price_modal"))
        return Tree(self.modal if self.modal is not None else self._list())

    def guard(self, tree, node):
        if self.fault == "focus":
            raise UiaExecutionError("WINDOWS_UIA_FOCUS_CHANGED")
        assert tree.nodes == self.snapshot().nodes

    def click(self, tree, node):
        self.guard(tree, node)
        name = tree.name(node)
        self.events.append(name)
        if name == "取消":
            self.modal = None
            return
        if name in {"确认", "确定"}:
            phase = json.loads(self.phase_path.read_text(encoding="utf-8"))
            self.confirmed.append((self.operation, phase["phase"]))
            if self.fault != "stale":
                for field, value in self.edits.items():
                    setattr(self, field, int(value) if field == "inventory" else f"{Decimal(value):.2f}")
                if self.operation in {"上架", "下架"}:
                    self.status = "online" if self.operation == "上架" else "offline"
                if self.fault == "implicit_offline":
                    self.status = "offline"
            self.modal, self.edits = None, {}
            if self.fault == "crash":
                raise OSError("synthetic transport loss")
            return
        prefix = "online" if self.page == "online" else "waiting"
        if name in {"上架", "下架"}:
            self.operation = name
            self.modal = nodes("online_confirm_modal" if name == "上架" else "offline_confirm_modal")
            for n in self.modal:
                if n["name"].startswith("您确定") and self.fault != "wrong_dialog":
                    n["name"] = f"您确定{name}【{self.grade} {self.name}】吗？"
                elif n["name"].startswith("您确定"):
                    n["name"] = "您确定下架【D级 艾莎】吗？"
        elif name == "编辑":
            self.operation = "edit"
            self.modal = nodes(prefix + "_edit_modal")
        else:
            assert name in (self.price, str(self.inventory))
            self.operation = "price" if name == self.price else "inventory"
            suffix = "price" if self.operation == "price" else "stock"
            self.modal = nodes(f"{prefix}_{suffix}_modal")
            dialog = self.snapshot()
            text = dialog.text_nodes(dialog.children(dialog.dialogs[0]))
            for idx, i in enumerate(text[:-1]):
                fields = {"当前商品:": self.name, "当前等级:": self.grade,
                          "当前价格:": "￥" + self.price, "当前库存:": str(self.inventory)}
                if dialog.name(i) in fields:
                    self.modal[text[idx + 1]]["name"] = fields[dialog.name(i)]

    def fill(self, tree, node, value):
        self.guard(tree, node)
        field = self.operation
        if field == "edit":
            # Full form fields have separate label/value groups in this capture.
            label = next(tree.name(i) for i in range(node - 1, tree.frame, -1)
                         if tree.name(i) in {"供货价格", "商品库存"})
            field = "price" if label == "供货价格" else "inventory"
        assert tree.kind(node) == "EditControl" and tree.nodes[node]["is_enabled"]
        self.edits[field] = value
        self.modal[node]["value"] = value
        self.events.append("fill " + field)


def worker_for(queue, replay, *, abandoned=False):
    registry = UiaActionRegistry()
    register_mayi_uia_handlers(registry, lambda: replay, enabled_actions=ACTIONS)
    return UiaWriteWorker(queue, registry=registry, telemetry_collector=dict,
                          desktop_lock_factory=lambda: nullcontext(SimpleNamespace(abandoned=abandoned)))


def consume(worker, replay, request):
    attempt = request["execution_attempt_id"]
    replay.phase_path = worker.paths.working / f"{attempt}.phase.json"
    replay.heartbeat_path = worker.paths.heartbeat
    assert worker.run(once=True)["processed"] == 1
    return read_checked_queue_json(worker.paths.results / f"{attempt}.result.json")[0]


def run(tmp_path, replay, request, *, abandoned=False):
    queue = tmp_path / "queue"
    ShadowBotFileQueueRunner(queue).start(request)
    return consume(worker_for(queue, replay, abandoned=abandoned), replay, request)


def price_request(replay, *, version=1, two=False, mode="COMMIT", old=None):
    identity = dict(expected_product_name=replay.name, expected_grade=replay.grade)
    price = old or replay.price
    if version == 1:
        return _build_queue_request_payload(
            task_id="TASK-MAYI", operation_id="OP-MAYI", execution_attempt_id="ATTEMPT-MAYI",
            execution_mode=mode, platform_name=PLATFORM, product_identity=identity,
            expected_old_price=Decimal(price), target_price=Decimal("27.50"), approved_payload_hash="approved",
            approval_id="REVIEW-MAYI", approval_expires_at=None, overrides={"executor_kind": "WINDOWS_UIA",
                "applet_uri": "wx-applet://synthetic"})
    items = [dict(source_task_id="TASK-FIRST", internal_sku="SKU-FIRST", expected_old_price=price, target_price="27.50")]
    mapping = {"SKU-FIRST": identity}
    if two:
        items.append(dict(items[0], source_task_id="TASK-SECOND", internal_sku="SKU-SECOND"))
        mapping["SKU-SECOND"] = dict(identity, expected_grade="D级")
    manifest = build_commit_manifest(batch_id="BATCH-MAYI", platform_name=PLATFORM, task_items=items,
                                     identity_mapping=mapping)
    return build_commit_request(manifest, execution_profile="production", batch_task_id="TASK-MAYI",
                                operation_id="OP-MAYI-001", execution_attempt_id="ATTEMPT-MAYI",
                                applet_uri="", executor_kind="WINDOWS_UIA")


def listing_request(replay, action, **values):
    now = datetime.now(UTC)
    target = {"set_online": "online", "set_offline": "offline", "update_exposure": replay.status}[action]
    task = dict(source_task_id="TASK-MAYI", internal_sku="SKU-MAYI", expected_old_status=replay.status,
                target_status=target, expires_at=(now + timedelta(hours=1)).isoformat(), **values)
    manifest = build_listing_action_manifest(
        platform_name=PLATFORM, batch_id="BATCH-MAYI", action_type=action, task_items=[task],
        mapping_source_version="sha256:" + "a" * 64,
        identity_mapping={"SKU-MAYI": dict(expected_product_name=replay.name, expected_grade=replay.grade)})
    op = manifest["items"][0]["operation_id"]
    gate = dict(schema_version=V5_GATE_SUMMARY_SCHEMA_VERSION, gate_phase="PRE_PUBLISH",
                evaluated_at=now.isoformat(), items=[dict(internal_sku="SKU-MAYI", operation_id=op,
                decision="EXECUTE", lock_status="ACTIVE", lock_operation_id=op, block_reasons=[])])
    return build_listing_action_request(manifest, execution_profile="production", execution_attempt_id="ATTEMPT-MAYI",
                                        applet_uri="", batch_task_id="TASK-MAYI", batch_operation_id="OP-MAYI-001",
                                        gate_summary=gate, executor_kind="WINDOWS_UIA")


@pytest.mark.parametrize("version", [1, 4])
@pytest.mark.parametrize("status", ["online", "offline"])
def test_price(tmp_path, version, status):
    replay = Replay(status=status)
    result = run(tmp_path, replay, price_request(replay, version=version))
    item = result["items"][0] if version == 4 else result
    assert (item["status"], item["actual_price"]) == ("VERIFIED", "27.50"), result
    assert replay.confirmed == [("price", "SUBMIT_INTENT_RECORDED")]


@pytest.mark.parametrize(("price", "stock", "ops"), [
    ("18.00", 0, ()), ("19.00", 0, ("price",)), ("18.00", 3, ("inventory",)), ("19.00", 3, ("price", "inventory")),
])
def test_set_online(tmp_path, price, stock, ops):
    replay = Replay(status="offline")
    request = listing_request(replay, "set_online", target_price=price, target_inventory=stock)
    result = run(tmp_path, replay, request)
    expected = [(op, "DETAIL_SAVE_INTENT_RECORDED") for op in ops]
    assert replay.confirmed == expected + [("上架", "ACTION_INTENT_RECORDED")], result
    item, = result["items"]
    assert (item["operation_result"], item["actual_status"], item["actual_inventory"], item["actual_price"]) == (
        "VERIFIED", "online", stock, price)


def test_set_offline(tmp_path):
    replay = Replay()
    item, = run(tmp_path, replay, listing_request(replay, "set_offline"))["items"]
    assert replay.confirmed == [("下架", "ACTION_INTENT_RECORDED")]
    assert (item["operation_result"], item["actual_status"]) == ("VERIFIED", "offline")


@pytest.mark.parametrize("status", ["online", "offline"])
def test_exposure(tmp_path, status):
    replay = Replay(status=status)
    request = listing_request(replay, "update_exposure", expected_old_inventory=replay.inventory, target_inventory=8)
    item, = run(tmp_path, replay, request)["items"]
    assert (item["operation_result"], item["actual_status"], item["actual_inventory"]) == ("VERIFIED", status, 8)
    assert replay.confirmed == [("inventory", "ACTION_INTENT_RECORDED")]


@pytest.mark.parametrize(("fault", "code"), [
    ("old_price", "MAYI_OLD_PRICE_MISMATCH"), ("old_status", "MAYI_OLD_STATUS_MISMATCH"),
    ("old_inventory", "MAYI_OLD_INVENTORY_MISMATCH"), ("missing", "MAYI_TARGET_NOT_UNIQUE"),
    ("duplicate", "MAYI_TARGET_NOT_UNIQUE"), ("wrong_dialog", "MAYI_MODAL_IDENTITY_MISMATCH"),
    ("focus", "WINDOWS_UIA_FOCUS_CHANGED"), ("unexpected", "MAYI_UNEXPECTED_DIALOG"),
    ("no_tail", "MAYI_LIST_END_UNCONFIRMED"),
])
def test_zero_write(tmp_path, fault, code):
    replay = Replay()
    replay.fault = fault
    if fault == "old_price":
        req = price_request(replay, old="21.00")
    elif fault == "old_inventory":
        req = listing_request(replay, "update_exposure", expected_old_inventory=0, target_inventory=2)
    else:
        req = listing_request(replay, "set_offline")
    if fault == "old_status":
        replay.status = "offline"
    result = run(tmp_path, replay, req)
    assert result["error_code"] == code, result
    assert not replay.confirmed
    if fault == "wrong_dialog":
        assert replay.events[-1] == "取消"


@pytest.mark.parametrize("fault", ["crash", "stale"])
@pytest.mark.parametrize("version", [1, 4])
def test_post_submit_unknown_stops_batch(tmp_path, fault, version):
    replay = Replay()
    replay.fault = fault
    result = run(tmp_path, replay, price_request(replay, version=version, two=True))
    assert len(replay.confirmed) == 1
    assert result["error_code"] == "SUBMIT_RESULT_UNKNOWN"
    if version == 4:
        assert [i["status"] for i in result["items"]] == ["UNKNOWN", "NOT_ATTEMPTED"]
        assert not result["items"][1]["submit_attempted"]
        assert replay.events.count("home") == 1
    else:
        assert (result["status"], result["side_effect_state"]) == ("SIDE_EFFECT_UNKNOWN", "UNKNOWN")


@pytest.mark.parametrize(("stock", "status", "expected"), [
    (8, "online", "VERIFIED"), (1, "online", "NOT_APPLIED"),
    (5, "online", "NEEDS_RECONCILIATION"), (8, "offline", "NEEDS_RECONCILIATION"),
])
def test_listing_reconcile(tmp_path, stock, status, expected):
    replay = Replay()
    req = listing_request(replay, "update_exposure", expected_old_inventory=1, target_inventory=8)
    replay.fault = "implicit_offline"
    result = run(tmp_path, replay, req)
    assert result["items"][0]["operation_result"] == "NEEDS_RECONCILIATION"
    reconcile = build_listing_action_reconcile_request(req, result, operation_id=req["items"][0]["operation_id"])
    replay.fault, replay.inventory, replay.status = None, stock, status
    replay.events.clear()
    item, = run(tmp_path, replay, reconcile)["items"]
    assert (item["operation_result"], item["actual_status"], item["actual_inventory"]) == (expected, status, stock)
    assert replay.events == ["home", "online", "offline"]


def test_sms_and_abandoned_home(tmp_path):
    replay = Replay()
    replay.fault = "sms"
    result = run(tmp_path, replay, price_request(replay), abandoned=True)
    assert result["status"] == "VERIFIED"
    assert replay.events[:5] == ["reset home", "poll", "poll", "online", "offline"]
    assert replay.poll_heartbeats[0] < replay.poll_heartbeats[1]


def test_registry_defaults_closed():
    registry = UiaActionRegistry()
    register_mayi_uia_handlers(registry, Replay)
    assert all((PLATFORM, action) not in registry.enabled_actions for action in ACTIONS)
    register_mayi_uia_handlers(registry, Replay, enabled_actions=["SET_ONLINE"])
    assert registry.enabled_actions == {(PLATFORM, "SET_ONLINE")}


def test_authorized_v4_unknown_and_single_v1_reconcile(tmp_path, monkeypatch):
    from app.operations_web.auth import PrincipalCapabilityBackend
    from app.services.execution_authorization import ExecutionAuthorizationApplicationService
    from app.services.task_execution_coordinator import TaskExecutionCoordinator
    from tests import test_execution_authorization as seed

    monkeypatch.setattr(seed, "NOW", datetime.now(UTC) - timedelta(seconds=1))
    template, repository, _ = seed.execution_setup.__wrapped__(tmp_path)
    service = ExecutionAuthorizationApplicationService(
        repository, products_workbook=template.products_workbook, platform_mappings_workbook=template.platform_mappings_workbook,
        shadowbot_identity_mapping=template.shadowbot_identity_mapping, authorization=PrincipalCapabilityBackend(),
        queue_root=tmp_path / "queue", executor_kind="WINDOWS_UIA", execution_profile="development", applet_uri="",
    )
    tasks = ["TASK-PRICE-A"]
    prepared = service.prepare_execution(seed._admin(), tasks, "replay-price")
    service.submit_execution(seed._admin(), tasks, prepared.confirmation_digest, "replay-price")
    replay = Replay(name="艾莎", grade="A级", price="12.00")
    replay.fault = "crash"
    worker = worker_for(service.queue_root, replay)
    worker.heartbeat()
    importer = ShadowBotResultImporter(repository, ShadowBotFileQueueRunner(service.queue_root), service.queue_root)
    coordinator = TaskExecutionCoordinator(service, executor=importer.executor)
    assert coordinator.run_cycle()[0]["status"] == "TRACKING"
    def pending():
        path, = worker.paths.inbox.glob("*.ready.json")
        return read_checked_queue_json(path)[0]
    commit = pending()
    assert commit["contract_version"] == 4
    assert consume(worker, replay, commit)["items"][0]["status"] == "UNKNOWN"
    assert importer.import_available()[0]["status"] == "IMPORTED"
    reconcile = pending()
    assert reconcile["execution_mode"] == "RECONCILE"
    assert reconcile["operation_id"] == commit["items"][0]["operation_id"]
    replay.events.clear()
    assert consume(worker, replay, reconcile)["status"] == "VERIFIED"
    assert importer.import_available()[0]["status"] == "IMPORTED"
    assert coordinator.run_cycle()[0]["status"] == "COMPLETE"
    assert replay.events == ["home", "online", "offline"] and len(replay.confirmed) == 1
    assert not list(worker.paths.inbox.glob("*.ready.json"))
    assert repository.get_task(tasks[0]).task_status.value == "success"
    assert repository.get_listing_status(PLATFORM, "艾莎", "A级").current_price == Decimal("13")


@pytest.mark.parametrize(("actual", "outcome"), [
    ("27.50", "VERIFIED"), ("23.00", "NOT_APPLIED"), ("25.00", "SIDE_EFFECT_UNKNOWN"),
])
def test_price_reconcile_readback(tmp_path, actual, outcome):
    replay = Replay()
    request = price_request(replay, mode="RECONCILE")
    replay.price = actual
    result = run(tmp_path, replay, request)
    assert (result["status"], result["actual_price"]) == (outcome, actual)
    assert replay.events == ["home", "online", "offline"]


@pytest.mark.parametrize("action", ["set_offline", "set_online"])
def test_reconcile_listing_move(tmp_path, action):
    replay = Replay(status="online" if action == "set_offline" else "offline")
    changes = {} if action == "set_offline" else dict(target_price=replay.price, target_inventory=replay.inventory)
    request = listing_request(replay, action, **changes)
    replay.fault = "crash"
    result = run(tmp_path, replay, request)
    assert result["items"][0]["operation_result"] == "NEEDS_RECONCILIATION"
    reconcile = build_listing_action_reconcile_request(request, result, operation_id=request["items"][0]["operation_id"])
    replay.events.clear()
    item, = run(tmp_path, replay, reconcile)["items"]
    assert item["operation_result"] == "VERIFIED"
    assert replay.events == ["home", "online", "offline"]


def test_detail_save_readback_failure_never_opens_online_dialog(tmp_path):
    replay = Replay(status="offline")
    replay.fault = "stale"
    request = listing_request(replay, "set_online", target_price="20.00", target_inventory=8)
    item, = run(tmp_path, replay, request)["items"]
    assert (item["operation_result"], item["detail_effect_state"], item["listing_effect_state"]) == (
        "NEEDS_RECONCILIATION", "UNKNOWN", "NOT_STARTED")
    assert replay.confirmed == [("price", "DETAIL_SAVE_INTENT_RECORDED")]
    assert "上架" not in replay.events


def test_dual_detail_second_dialog_failure_marks_detail_unknown_and_never_opens_online(tmp_path):
    class SecondStepFailReplay(Replay):
        def guard(self, tree, node):
            if self.operation == "inventory" and tree.name(node) == "确认":
                raise UiaExecutionError("WINDOWS_UIA_FOCUS_CHANGED")
            super().guard(tree, node)

    replay = SecondStepFailReplay(status="offline")
    request = listing_request(replay, "set_online", target_price="20.00", target_inventory=8)
    item, = run(tmp_path, replay, request)["items"]
    assert (item["operation_result"], item["detail_effect_state"], item["listing_effect_state"]) == (
        "NEEDS_RECONCILIATION", "UNKNOWN", "NOT_STARTED")
    assert replay.confirmed == [("price", "DETAIL_SAVE_INTENT_RECORDED")]
    assert "上架" not in replay.events


@pytest.mark.parametrize("abandoned", [True, False])
def test_live_port_refuses_unknown_dialog_before_reentry(abandoned):
    from unittest.mock import Mock

    records = nodes("offline_confirm_modal")
    next(n for n in records if n["name"] == "提示")["name"] = "未建模弹窗"
    port = object.__new__(LiveMayiUiaWritePort)
    port.driver = Mock()
    port.driver._active_nodes.return_value = [
        SimpleNamespace(name=n["name"], control=SimpleNamespace(ClassName=n["class_name"])) for n in records
    ]
    port.snapshot = lambda: Tree(records)
    with pytest.raises(UiaExecutionError, match="MAYI_UNEXPECTED_DIALOG"):
        port.prepare_home(abandoned=abandoned)
    port.driver._reenter_miniapp.assert_not_called()
    port.driver.open_home_read_only.assert_not_called()


@pytest.mark.parametrize("fixture", ["waiting_edit_modal", "waiting_price_modal"])
def test_live_port_resets_recognised_leftover_screen_even_when_not_abandoned(fixture):
    from unittest.mock import Mock

    records = nodes(fixture)
    clean = [SimpleNamespace(name="今日供应", visible=True, kind="TextControl", control=SimpleNamespace(ClassName=""))]
    leftover = [
        SimpleNamespace(name=n["name"], visible=True, kind=n["control_type"], control=SimpleNamespace(ClassName=n["class_name"]))
        for n in records
    ]
    port = object.__new__(LiveMayiUiaWritePort)
    port.driver = Mock()
    port.driver._refresh.side_effect = [leftover, clean]
    port.driver._active_nodes.side_effect = lambda ns: ns
    port.snapshot = lambda: Tree(records)
    port.check_home_ready = lambda: True
    port.prepare_home(abandoned=False)
    port.driver._reenter_miniapp.assert_called_once()
    port.driver.open_home_read_only.assert_called_once()


def test_live_port_guard_and_reveal_settle_ignore_non_semantic_jitter():
    from copy import deepcopy
    from unittest.mock import Mock

    base = nodes("online_list")
    tree = Tree(base)
    card_price = _list_cards(tree, "online")[0][1]["price"]

    # 1. guard() ignores off-target ImageControl name jitter when active semantics & target rect hold,
    #    and accepts WMPF ControlFromPoint hitting target ancestors up to the Mayi window (including
    #    DocumentControl 'AppIndex' above Page-Frame) while rejecting siblings and external windows.
    jitter = deepcopy(base)
    img_idx = next(i for i in tree.active if jitter[i]["control_type"] == "ImageControl")
    jitter[img_idx]["name"] = "要获取缺失的图片说明，请打开上下文菜单。"
    port = object.__new__(LiveMayiUiaWritePort)
    port.driver = Mock()
    port._controls = [
        SimpleNamespace(
            visible=True,
            center=(10, 10),
            control=SimpleNamespace(IsEnabled=True, idx=i, GetParentControl=lambda: None),
        )
        for i in range(len(jitter))
    ]
    parent_ctrl = port._controls[tree.nodes[card_price]["parent"]].control
    app_index_idx = next(i for i, n in enumerate(jitter) if n["control_type"] == "DocumentControl" and n["name"] == "AppIndex")
    port.driver.sdk.ControlsAreSame.side_effect = lambda a, b: a is b
    port.snapshot = lambda: Tree(jitter)
    for anc_ctrl in (parent_ctrl, port._controls[app_index_idx].control):
        port.driver.sdk.ControlFromPoint.return_value = anc_ctrl
        port.guard(tree, card_price)

    sibling_idx = next(i for i in tree.active if i != card_price and tree.kind(i) == "TextControl")
    for bad_hit in (
        SimpleNamespace(GetParentControl=lambda: None),
        port._controls[sibling_idx].control,
    ):
        port.driver.sdk.ControlFromPoint.return_value = bad_hit
        with pytest.raises(UiaExecutionError, match="MAYI_TARGET_OCCLUDED"):
            port.guard(tree, card_price)
    port.driver.sdk.ControlFromPoint.return_value = port._controls[card_price].control

    # 2. guard() still rejects target rect movement or semantic text change with MAYI_UI_CHANGED.
    moved = deepcopy(base)
    moved[card_price]["rect"] = [r + 5 for r in moved[card_price]["rect"]]
    port.snapshot = lambda: Tree(moved)
    with pytest.raises(UiaExecutionError, match="MAYI_UI_CHANGED"):
        port.guard(tree, card_price)

    # 3. _reveal_card_control settles smooth-scroll deceleration until 2 consecutive identical rects.
    scrolling = deepcopy(base)
    settled = deepcopy(base)
    scrolling[card_price]["rect"] = [r + 20 for r in base[card_price]["rect"]]
    snaps = iter([Tree(scrolling), Tree(settled), Tree(settled)])
    port.snapshot = lambda: next(snaps)
    settled_tree, settled_node = port._reveal_card_control(tree, card_price)
    assert settled_node == card_price and settled_tree.nodes[settled_node]["rect"] == settled[card_price]["rect"]
