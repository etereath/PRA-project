"""Sanitized Jincheng UIA replay with a real worker and isolated Runtime."""

import json
from contextlib import closing, nullcontext
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.adapters.jincheng_products import (
    JinchengProductCapture,
    JinchengProductFrame,
    _parse_frame,
    audit_identities,
    capture_jincheng_products,
    product_tab_counts,
)
from app.adapters.jincheng_uia_write import (
    ACTIONS,
    JinchengWindowsWritePort,
    _card_button,
    parse_edit_form,
    register_jincheng_uia_handlers,
)
from app.adapters.windows_uia_readonly import Node, ReadOnlyDesktop
from app.adapters.jincheng_windows_scans import _product_tokens
from app.automation_models import AutomationRunOutcome
from app.enums import AutomationRunStatus
from app.platform_product_identity import identity_digest
from app.repositories.automation_repository import AutomationRepository
from app.services.automation import (
    CHILD_ONLY,
    FULL_MARKET_SCAN,
    INTERVAL_MINUTES,
    LISTING_STATUS_SCAN,
    ONLINE_PULSE,
    AutomationExecutionContext,
)
from app.services.jincheng_runtime import JinchengRuntime, PLATFORM, import_jincheng_mapping
from app.services.operational_time import OperationalTimeService
from app.services.shadowbot_commit_batch import build_commit_manifest, build_commit_request
from app.services.shadowbot_executor import ShadowBotFileQueueRunner, _build_queue_request_payload
from app.services.shadowbot_listing_action_contract import (
    V5_GATE_SUMMARY_SCHEMA_VERSION,
    build_listing_action_manifest,
    build_listing_action_reconcile_request,
    build_listing_action_request,
)
from app.services.shadowbot_queue import read_checked_queue_json
from app.services.uia_write_worker import UiaActionRegistry, UiaExecutionError, UiaWriteWorker
from tests.test_order_observation import (
    NOW,
    SCHEDULED_FOR,
    _jincheng_capture,
    _job,
    _runtime_with_order_claim,
)
from tests.test_runtime_master_data import _activate_candidate, _import_candidate, _sources

FIXTURES = Path(__file__).parent / "fixtures" / "uia_trees"


def tree(suffix):
    return json.loads((FIXTURES / f"jincheng_product_{suffix}.json").read_text(encoding="utf-8"))


def frame(suffix):
    tokens = _product_tokens(
        [
            n["name"]
            for n in tree(suffix)["nodes"]
            if n["control_type"] == "TextControl"
            and n["rect"][0] < n["rect"][2]
            and n["rect"][1] < n["rect"][3]
        ]
    )
    return JinchengProductFrame(tokens, suffix == "list", False)


def cards():
    return _parse_frame(frame("list"))[1]


def complete(*rows):
    return JinchengProductCapture(
        "COMPLETE",
        "",
        True,
        tuple(rows),
        (
            ("全部", len(rows)),
            ("出售中", sum(r.listing_state == "ONLINE" for r in rows)),
            ("已售罄", sum(r.sold_out_badge for r in rows)),
        ),
    )


def test_captured_trees_and_light_endpoint():
    source = frame("list")
    assert product_tab_counts(source.tokens) == {
        "全部": 33,
        "出售中": 0,
        "已售罄": 23,
        "已下架": 33,
        "待激活": 4,
    }
    assert len(cards()) == 20 and all(r.listing_state == "OFFLINE" for r in cards() if r.sold_out_badge)
    assert capture_jincheng_products([replace(source, scroll_end=True)] * 2, light=True).status == "PARTIAL"
    pending = frame("list_pending")
    # Parse the selected tab's cards without granting it all-tab coverage.
    assert "已经到底了~" in pending.tokens
    end, rows = _parse_frame(replace(pending, full_scope_verified=True, footer_visible=True))
    assert end and all(r.listing_state == "PENDING_ACTIVATION" for r in rows)
    assert not pending.full_scope_verified
    # Synthetic terminal scroll with reconciled counts and the captured card layout.
    replacements = {"全部(33)": "全部(20)", "已售罄(23)": f"已售罄({sum(r.sold_out_badge for r in cards())})"}
    settled = replace(source, tokens=tuple(replacements.get(t, t) for t in source.tokens), scroll_end=True)
    assert capture_jincheng_products([settled] * 2, light=True).status == "COMPLETE"
    assert capture_jincheng_products([replace(settled, scroll_end=False)] * 2, light=True).status == "PARTIAL"
    edit = tree("edit")
    form = parse_edit_form(edit)
    assert any("售价" in n["name"] for n in edit["nodes"])
    assert (form.price_node, form.inventory_node, form.price, form.inventory) == (
        1075,
        1080,
        Decimal("14.00"),
        0,
    )
    assert form.switch == (24, 1, 2, 2, 89, 47)
    nodes = tree("list")["nodes"]
    assert nodes[_card_button(nodes, cards()[0], "上架")]["name"] == "上架"
    assert _card_button(nodes, cards()[0], "编辑") != _card_button(nodes, cards()[1], "编辑")


class ReplayPort:
    def __init__(self, tmp_path, rows, fault=""):
        self.runtime_db_path = tmp_path / "runtime.sqlite3"
        self.rows = list(rows)
        self.fault = fault
        self.submits = []
        self.staged = []
        self.resets = 0
        self.key = None

    def reset_workbench(self):
        self.resets += 1

    def read_products(self):
        if self.submits and self.fault == "first_readback_lost":
            self.fault = ""
            raise RuntimeError("lost readback")
        self.key = None
        return complete(*self.rows)

    def open_edit(self, key):
        (row,) = [r for r in self.rows if identity_digest(r.identity) == key]
        self.key = key
        self.edit = tree("edit")
        nodes = self.edit["nodes"]
        for node in nodes:
            if node["name"] == "卡布奇诺" and node["control_type"] == "TextControl":
                node["name"] = row.name
        price = row.supply_price + (1 if self.fault == "old_price" else 0)
        qty = row.available_bunches + (1 if self.fault == "old_stock" else 0)
        for i in (1074, 1075):
            nodes[i]["value"] = format(price, ".2f")
        for i in (1079, 1080):
            nodes[i]["value"] = str(qty)
        if self.fault == "missing_switch":
            nodes[1109]["rect"] = [0, 0, 0, 0]
        if self.submits and self.fault == "switch_moved":
            nodes[1109]["rect"] = [1340, 1586, 1404, 1629]
        return self.edit

    def set_edit_value(self, node, value):
        assert node in (1075, 1080)
        self.staged.append(node)
        for i in (node - 1, node):
            self.edit["nodes"][i]["value"] = value
        return self.edit

    def confirm_edit(self, node):
        assert node == 1117
        form = parse_edit_form(self.edit)
        self.submits.append("确认")
        index = next(i for i, r in enumerate(self.rows) if identity_digest(r.identity) == self.key)
        self.rows[index] = replace(
            self.rows[index],
            available_bunches=form.inventory,
            display_price=form.price,
            named_prices=(("供货价", form.price), ("平台售卖价", form.price + 2)),
        )

    def prepare_confirm(self, staged):
        assert staged == parse_edit_form(self.edit)
        return lambda: self.confirm_edit(staged.confirm_node)

    def prepare_card_action(self, row, label):
        return lambda: self.invoke_card_action(identity_digest(row.identity), label)

    def invoke_card_action(self, key, label):
        assert self.key is None and label in {"上架", "下架"}
        index = next(i for i, r in enumerate(self.rows) if identity_digest(r.identity) == key)
        self.rows[index] = replace(self.rows[index], listing_state="ONLINE" if label == "上架" else "OFFLINE")
        self.submits.append(label)


@pytest.mark.parametrize("bulk", [False, True])
def test_only_active_item_confirmation_can_submit(tmp_path, bulk):
    """Replay the retained single-item / whole-list dialog templates on the native port."""
    raw = tree("list")["nodes"]
    row = cards()[0]
    raw[967]["name"] = f"您确定要上架{row.name}{row.grade}级商品吗？"
    hit = 976 if bulk else 967
    clicks = []
    controls = []

    def click(index, **kwargs):
        nonlocal hit
        clicks.append(index)
        hit = 108

    for i, n in enumerate(raw):
        handle = SimpleNamespace(
            Element=SimpleNamespace(GetRuntimeId=lambda i=i: [i]),
            GetParentControl=lambda n=n: controls[n["parent"]].control,
            IsEnabled=True,
            IsPassword=False,
            Click=lambda i=i, **kw: click(i, **kw),
        )
        controls.append(Node(handle, n["depth"], n["name"], n["control_type"], tuple(n["rect"]), True))

    def from_point(x, y):
        if (x, y) == tuple(map(int, controls[971].center)):
            return controls[971].control
        return controls[hit].control

    desktop = SimpleNamespace(
        nodes=lambda: controls,
        window=controls[0].control,
        document=ReadOnlyDesktop.document,
        sdk=SimpleNamespace(ControlFromPoint=from_point),
        foreground=lambda: None,
        sleep=lambda _: None,
    )
    port = JinchengWindowsWritePort(desktop, tmp_path / "runtime.sqlite3")
    if bulk:
        with pytest.raises(UiaExecutionError, match="JINCHENG_MODAL_UNCONFIRMED"):
            port._document(card_confirmation=(row, "上架"))
        assert clicks == []
    else:
        port._document(card_confirmation=(row, "上架"))
        assert clicks == [971]


def test_wmpf_hit_must_be_on_target_lineage_inside_jincheng_window(tmp_path):
    nodes = []

    def add(parent, name, kind, rect):
        idx = len(nodes)
        handle = SimpleNamespace(
            Element=SimpleNamespace(GetRuntimeId=lambda: [idx]),
            GetParentControl=lambda: parent.control if parent else None,
            IsEnabled=True,
        )
        node = Node(handle, parent.depth + 1 if parent else 0, name, kind, rect, True)
        nodes.append(node)
        return node

    full = (0, 0, 400, 600)
    root = add(None, "锦成入驻商家", "WindowControl", full)
    host = add(root, "Chrome Legacy Window", "PaneControl", full)
    app = add(host, "AppIndex", "DocumentControl", full)
    frame = add(app, "Page-Frame", "DocumentControl", full)
    target = add(frame, "编辑", "ButtonControl", (20, 100, 100, 150))
    child = add(target, "编辑", "TextControl", target.rect)
    overlay = add(frame, "", "GroupControl", full)
    overlay_text = add(overlay, "提示", "TextControl", target.rect)
    sibling = add(app, "Other frame", "PaneControl", full)
    external = add(None, "AppIndex", "DocumentControl", full)
    desktop = SimpleNamespace(window=root.control, nodes=lambda: nodes[:-1], document=ReadOnlyDesktop.document,
                              foreground=lambda: None, sdk=SimpleNamespace(ControlFromPoint=lambda x, y: hit.control))
    port = JinchengWindowsWritePort(desktop, tmp_path / "isolated.sqlite3")
    for hit in (target, child, frame, app, host, root):
        port._on_target(target)
        port._document()
    for hit in (sibling, external, overlay, overlay_text):
        with pytest.raises(UiaExecutionError, match="JINCHENG_CONTROL_OCCLUDED"):
            port._on_target(target)
        code = "JINCHENG_MODAL_PRESENT" if hit in (overlay, overlay_text) else "JINCHENG_ACTIVE_FRAME_UNCONFIRMED"
        with pytest.raises(UiaExecutionError, match=code):
            port._document()


def request_for(action, rows):
    mapping = {}
    tasks = []
    expires = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    for index, row in enumerate(rows):
        sku = f"SKU-{index:03}"
        mapping[sku] = dict(
            expected_product_name=row.name,
            expected_grade=row.grade,
            platform_product_identity_digest=identity_digest(row.identity),
        )
        task = dict(source_task_id=f"TASK-{index:03}", internal_sku=sku)
        tasks.append(task)
        if action == "UPDATE_PRICE":
            task.update(expected_old_price="14.00", target_price="15.00")
        else:
            status = "offline" if action == "SET_ONLINE" else "online"
            target = {"SET_ONLINE": "online", "SET_OFFLINE": "offline"}.get(action, status)
            task.update(expected_old_status=status, target_status=target, expires_at=expires)
            if action == "SET_ONLINE":
                task.update(target_price="14.00", target_inventory=0)
            if action == "UPDATE_EXPOSURE":
                task.update(expected_old_inventory=0, target_inventory=8)
    common = dict(batch_id="BATCH-JC-001", task_items=tasks, identity_mapping=mapping, platform_name=PLATFORM)
    args = dict(
        execution_attempt_id="ATTEMPT-JC-001",
        batch_task_id="TASK-JC-001",
        execution_profile="production",
        applet_uri="local-replay",
        executor_kind="WINDOWS_UIA",
    )
    if action == "UPDATE_PRICE":
        return build_commit_request(build_commit_manifest(**common), operation_id="OP-JC-001", **args)
    manifest = build_listing_action_manifest(
        **common, action_type=action.lower(), mapping_source_version="sha256:" + "a" * 64
    )
    gate = dict(
        schema_version=V5_GATE_SUMMARY_SCHEMA_VERSION,
        gate_phase="PRE_PUBLISH",
        evaluated_at=datetime.now(UTC).isoformat(),
        items=[
            dict(
                internal_sku=i["internal_sku"],
                operation_id=i["operation_id"],
                decision="EXECUTE",
                lock_status="ACTIVE",
                lock_operation_id=i["operation_id"],
                block_reasons=[],
            )
            for i in manifest["items"]
        ],
    )
    return build_listing_action_request(manifest, gate_summary=gate, batch_operation_id="OP-JC-001", **args)


def run_worker(tmp_path, port, request, *, actions=ACTIONS):
    queue = tmp_path / "queue"
    registry = UiaActionRegistry()
    register_jincheng_uia_handlers(registry, lambda: port, enabled_actions=actions)
    worker = UiaWriteWorker(
        queue,
        registry=registry,
        desktop_lock_factory=lambda: nullcontext(SimpleNamespace(abandoned=True)),
        telemetry_collector=dict,
    )
    ShadowBotFileQueueRunner(queue).start(request)
    assert worker.run(once=True)["processed"] == 1
    return read_checked_queue_json(worker.paths.results / (request["execution_attempt_id"] + ".result.json"))[
        0
    ]


@pytest.mark.parametrize(
    "action,label",
    [("UPDATE_PRICE", "确认"), ("SET_OFFLINE", "下架"), ("SET_ONLINE", "上架"), ("UPDATE_EXPOSURE", "确认")],
)
def test_worker_verified(tmp_path, action, label):
    row = replace(cards()[0], listing_state="OFFLINE" if action == "SET_ONLINE" else "ONLINE")
    assert row.sold_out_badge
    port = ReplayPort(tmp_path, [row])
    request = request_for(action, [row])
    assert UiaActionRegistry().resolve(request) is None
    result = run_worker(tmp_path, port, request)
    assert result["status"] == "VERIFIED", result
    assert port.submits == [label] and port.resets == 1
    actual = result["items"][0]
    assert actual["actual_status"] == ("offline" if action == "SET_OFFLINE" else "online")
    assert actual["actual_inventory"] == (8 if action == "UPDATE_EXPOSURE" else 0)
    assert actual["actual_price"] == ("15.00" if action == "UPDATE_PRICE" else "14.00")
    if action == "UPDATE_PRICE":
        assert dict(port.rows[0].named_prices)["平台售卖价"] == 17
    assert port.staged == {"UPDATE_PRICE": [1075], "UPDATE_EXPOSURE": [1080]}.get(action, [])


@pytest.mark.parametrize(
    "action,fault,error",
    [
        ("UPDATE_PRICE", "old_stock", "EDIT_LIST_MISMATCH"),
        ("UPDATE_EXPOSURE", "old_price", "EDIT_LIST_MISMATCH"),
        ("UPDATE_PRICE", "missing_switch", "SWITCH_GEOMETRY_UNCONFIRMED"),
        ("SET_OFFLINE", "pending", "LISTING_STATUS_MISMATCH"),
        ("UPDATE_PRICE", "pending", "LISTING_STATUS_MISMATCH"),
        ("UPDATE_EXPOSURE", "pending", "LISTING_STATUS_MISMATCH"),
        ("UPDATE_PRICE", "duplicate", "PRODUCT_IDENTITY_UNPROVEN"),
    ],
)
def test_worker_refuses_before_staging(tmp_path, action, fault, error):
    row = replace(cards()[0], listing_state="PENDING_ACTIVATION" if fault == "pending" else "ONLINE")
    port = ReplayPort(tmp_path, [row] * (2 if fault == "duplicate" else 1), fault)
    result = run_worker(tmp_path, port, request_for(action, [row]))
    assert result["items"][0]["error_code"] == error
    assert port.submits == port.staged == []


def test_unknown_stops_batch_and_reconciles_once_without_writing(tmp_path):
    first = replace(cards()[0], listing_state="ONLINE")
    rows = [first, replace(first, name="样品乙")]
    port = ReplayPort(tmp_path, rows, "switch_moved")
    request = request_for("UPDATE_EXPOSURE", rows)
    result = run_worker(tmp_path, port, request)
    assert [i["operation_result"] for i in result["items"]] == ["NEEDS_RECONCILIATION", "NOT_ATTEMPTED"]
    assert result["side_effect_state"] == "UNKNOWN"

    def derive():
        return build_listing_action_reconcile_request(
            request, result, operation_id=request["items"][0]["operation_id"]
        )

    reconcile = derive()
    assert derive()["execution_attempt_id"] == reconcile["execution_attempt_id"]
    readback = run_worker(tmp_path, port, reconcile)
    (item,) = readback["items"]
    assert (
        item["operation_result"],
        item["actual_price"],
        item["actual_inventory"],
        item["actual_status"],
    ) == ("NEEDS_RECONCILIATION", "14.00", 8, "online")
    assert item["switch_geometry"] != result["items"][0]["expected_readback"]["switch_geometry"]
    assert port.submits == ["确认"] and port.staged == [1080]


def test_price_reconcile_recovers_digest_from_original_item(tmp_path):
    row = cards()[0]
    port = ReplayPort(tmp_path, [row], "first_readback_lost")
    original = request_for("UPDATE_PRICE", [row])
    result = run_worker(tmp_path, port, original)
    (item,) = result["items"]
    assert item["status"] == "UNKNOWN"
    request = _build_queue_request_payload(
        operation_id=item["operation_id"],
        task_id=item["source_task_id"],
        execution_attempt_id="RECONCILE-JC-PRICE",
        execution_mode="RECONCILE",
        platform_name=PLATFORM,
        product_identity={"expected_product_name": row.name, "expected_grade": row.grade},
        expected_old_price=row.supply_price,
        target_price=Decimal("15.00"),
        approved_payload_hash=item["item_payload_sha256"],
        approval_id="",
        approval_expires_at=None,
        overrides={
            "source_execution_attempt_id": item["item_execution_attempt_id"],
            "executor_kind": "WINDOWS_UIA",
        },
    )
    readback = run_worker(tmp_path, port, request)
    assert (readback["status"], readback["actual_price"], readback["actual_inventory"]) == (
        "VERIFIED",
        "15.00",
        0,
    )
    assert port.submits == ["确认"] and port.staged == [1075]


def test_registration_defaults_to_disabled(tmp_path):
    row = cards()[0]
    registry = UiaActionRegistry()
    register_jincheng_uia_handlers(registry, lambda: ReplayPort(tmp_path, [row]))
    assert all((PLATFORM, action) in registry.handlers for action in ACTIONS)
    assert not registry.enabled_actions
    assert registry.resolve(request_for("UPDATE_PRICE", [row])) is None


def scan_payload(mode, capture):
    rows = [
        {
            **asdict(r),
            "display_price": str(r.display_price),
            "named_prices": {k: str(v) for k, v in r.named_prices},
        }
        for r in capture.rows
    ]
    return dict(
        mode=mode,
        status="SUCCESS" if capture.status == "COMPLETE" else "PARTIAL",
        scan_started_at=(NOW - timedelta(seconds=10)).isoformat(),
        scan_completed_at=NOW.isoformat(),
        workbench_start=True,
        workbench_end=True,
        sections={"products": {**asdict(capture), "rows": rows, "observed_card_count": len(rows)}},
    )


def context(repo, claim):
    return AutomationExecutionContext(
        repository=repo,
        claim=claim,
        operational_time=OperationalTimeService(),
        clock=lambda: NOW,
        lease_seconds=600,
    )


def product_context(repo, kind, suffix):
    def job(name, job_type, child=False):
        return repo.upsert_job(
            _job(
                name + suffix,
                job_type,
                platform=PLATFORM,
                schedule_kind=CHILD_ONLY if child else INTERVAL_MINUTES,
                enabled=not child,
            ),
            now=SCHEDULED_FOR,
        )

    def claim(run):
        return repo.claim_run(run_id=run.run_id, owner_token="jc-owner", now=NOW, lease_seconds=600)

    full = kind == LISTING_STATUS_SCAN
    parent = job("JC-PARENT", FULL_MARKET_SCAN if full else ONLINE_PULSE)
    run, _ = repo.ensure_run(
        job=parent,
        scheduled_for=SCHEDULED_FOR,
        time_context=OperationalTimeService().classify(SCHEDULED_FOR),
        initial_status=AutomationRunStatus.SCHEDULED,
        now=SCHEDULED_FOR,
    )
    active = claim(run)
    if full:
        child, _ = repo.ensure_child_run_fenced(
            active, job("JC-FULL", kind, True), relation_type="LISTING_STATUS_CHILD", now=NOW
        )
        assert repo.finish_run(active, AutomationRunOutcome(AutomationRunStatus.SUCCESS), now=NOW)
        active = claim(child)
    assert active is not None
    return context(repo, active)


def test_runtime_mapping_observations_pending_and_d4_replay(tmp_path):
    target = (NOW - timedelta(days=1)).date()
    runtime, repo, order_claim = _runtime_with_order_claim(
        tmp_path, target_trade_date=target, platform=PLATFORM
    )
    assert isinstance(repo, AutomationRepository)
    books = _sources(tmp_path)
    manager, _, receipt = _import_candidate(runtime, *books)
    _activate_candidate(manager, receipt, *books)
    first = replace(cards()[0], listing_state="ONLINE")
    pending = _parse_frame(replace(frame("list_pending"), full_scope_verified=True))[1][0]
    normal = complete(first, pending)

    def add(capture, row):
        return import_jincheng_mapping(
            runtime,
            capture,
            identity_digest=identity_digest(row.identity),
            internal_sku="SKU-001",
            actor="owner",
            idempotency_key="jc-map-" + row.name,
        )

    locator = add(normal, first)
    assert add(normal, first) == locator
    data = json.loads(locator.read_text(encoding="utf-8"))
    assert data["platform_name"] == PLATFORM and data["mappings"][0][
        "platform_product_identity_digest"
    ] == identity_digest(first.identity)
    duplicate = replace(first, name="全角Ａ", specification="２０枝／扎")
    equivalent = replace(duplicate, name="全角A", specification="20支/扎")
    assert duplicate.identity == equivalent.identity
    assert audit_identities([replace(first, specification="")]) == ((None, False),)
    for capture in (complete(duplicate, equivalent), complete(equivalent)):
        with pytest.raises(ValueError, match="JINCHENG_IDENTITY_UNPROVEN"):
            add(capture, equivalent)
    failed = run_worker(
        tmp_path, ReplayPort(tmp_path, [equivalent]), request_for("UPDATE_PRICE", [equivalent])
    )
    assert failed["items"][0]["error_code"] == "PRODUCT_IDENTITY_UNPROVEN"
    reads = []

    def read(mode):
        reads.append(mode)
        return scan_payload(mode, capture)

    def historical_orders(day):
        history = _jincheng_capture(day)
        (group,) = history["sections"]["orders"]["groups"]
        group["product"] = first.name
        for order in group["rows"]:
            order["product"] = first.name
        return history

    handler = JinchengRuntime(runtime, product_reader=read, order_reader=historical_orders)
    # Replay one complete online/sold-out card from the list, with synthetic
    # matching header counts. Removing the native endpoint invalidates coverage.
    tokens = frame("list").tokens
    labels = {
        "全部(33)": "全部(1)",
        "出售中(0)": "出售中(1)",
        "已售罄(23)": "已售罄(1)",
        "已下架(33)": "已下架(0)",
        "待激活(4)": "待激活(0)",
        "已下架": "出售中",
        "上架": "下架",
    }
    visible = JinchengProductFrame(
        tuple(labels.get(t, t) for t in tokens[: tokens.index("上架") + 1]), True, False, scroll_end=True
    )
    scenarios = [
        (ONLINE_PULSE, capture_jincheng_products([visible] * 2, light=True), "SUCCESS"),
        (
            ONLINE_PULSE,
            capture_jincheng_products([replace(visible, scroll_end=False)] * 2, light=True),
            "PARTIAL",
        ),
        (LISTING_STATUS_SCAN, normal, "SUCCESS"),
        (LISTING_STATUS_SCAN, complete(replace(first, listing_state="PENDING_ACTIVATION")), "PARTIAL"),
    ]
    with closing(runtime.connect_write()) as db, db:
        db.execute(
            "INSERT INTO inventory_balances VALUES ('SKU-001',17,1,'TEST-OPENING',?)", (NOW.isoformat(),)
        )
    closing_ctx = context(repo, order_claim)
    imported = handler.closing(order_claim.run, closing_ctx, target=target)
    assert handler.closing(order_claim.run, closing_ctx, target=target) == imported
    assert repo.finish_run(order_claim, imported, now=NOW)
    for idx, (kind, capture, expected) in enumerate(scenarios):
        ctx = product_context(repo, kind, str(idx))
        result = handler.observe(ctx.claim.run, ctx)
        assert result.status.value == expected
        assert handler.observe(ctx.claim.run, ctx) == result
        assert repo.finish_run(ctx.claim, result, now=NOW)
        if idx == 3:
            assert result.error_code == "JINCHENG_PENDING_ACTIVATION_PRESENT"
    assert reads == ["light", "light", "full", "full"]
    with closing(runtime.connect_read()) as db:
        assert db.execute("SELECT count(*) FROM order_observation_batches").fetchone()[0] == 1
        assert (
            db.execute(
                "SELECT count(*) FROM order_observation_items WHERE internal_sku='SKU-001'"
            ).fetchone()[0]
            == 2
        )
        assert db.execute("SELECT count(*) FROM product_observation_batches").fetchone()[0] == 3
        assert db.execute("SELECT count(*) FROM listing_sync_snapshots").fetchone()[0] == 1
        assert tuple(db.execute("SELECT internal_sku,online_status FROM listing_status").fetchone()) == (
            "SKU-001",
            "online",
        )
        events = db.execute(
            "SELECT payload_json FROM automation_run_events WHERE event_type='JINCHENG_PRODUCT_CAPTURED'"
        )
        captured = [card for (event,) in events for card in json.loads(event)["value"]["products"]["rows"]]
        assert any(
            card["identity"] == pending.identity
            and card["listing_state"] == "PENDING_ACTIVATION"
            and card["supply_price"] == str(pending.supply_price)
            and card["available_bunches"] == pending.available_bunches
            for card in captured
        )
        assert db.execute("SELECT COUNT(*) FROM inventory_transactions").fetchone()[0] == 0
        assert tuple(db.execute("SELECT current_qty,version FROM inventory_balances").fetchone()) == (17, 1)


def test_jincheng_all_tab_underline_tolerates_minor_width_inset():
    from app.adapters.jincheng_windows_scans import _all_products_selected

    tab = SimpleNamespace(visible=True, kind="TextControl", depth=21, name="全部(33)", rect=(1288, 295, 1391, 328))
    inset_line = SimpleNamespace(visible=True, kind="GroupControl", depth=19, name="", rect=(1288, 340, 1387, 345))
    other_tab_line = SimpleNamespace(visible=True, kind="GroupControl", depth=19, name="", rect=(1414, 340, 1522, 345))
    assert _all_products_selected([tab, inset_line])
    assert not _all_products_selected([tab, other_tab_line])


@pytest.mark.parametrize(("action", "expected_click", "modal_msg"), [
    ("确认无误", "确认无误", "您设置的售价与市场均价差异大，请确认无误后再上架！"),
    ("重新修改", "重新修改", "您设置的售价与市场均价差异大，请确认无误后再上架！"),
    ("确认无误", None, "您的商品图片未进行更新上传，请上传最新商品图片！"),
])
def test_jincheng_price_diff_modal_handled_only_on_exact_match(tmp_path, action, expected_click, modal_msg):
    nodes = []
    clicks = []
    open_flag = {"open": True}

    def add(parent, name, kind, rect, *, cls=""):
        idx = len(nodes)
        handle = SimpleNamespace(
            ClassName=cls,
            Element=SimpleNamespace(GetRuntimeId=lambda idx=idx: [idx]),
            GetParentControl=lambda parent=parent: parent.control if parent else None,
            IsEnabled=True,
            IsPassword=False,
            Click=lambda name=name, **kw: (clicks.append(name), open_flag.update(open=False)),
        )
        node = Node(handle, parent.depth + 1 if parent else 0, name, kind, rect, True)
        nodes.append(node)
        return node

    full = (0, 0, 400, 600)
    root = add(None, "锦成入驻商家", "WindowControl", full)
    app = add(root, "AppIndex", "DocumentControl", full)
    frame = add(app, "Page-Frame", "DocumentControl", full)
    overlay = add(frame, "", "GroupControl", full, cls="mask mask-open")
    add(overlay, "温馨提示", "TextControl", (100, 200, 300, 230))
    add(overlay, modal_msg, "TextControl", (80, 240, 320, 290))
    add(overlay, "确认无误", "TextControl", (100, 320, 180, 350))
    add(overlay, "重新修改", "TextControl", (220, 320, 300, 350))

    def live_nodes():
        overlay.control.ClassName = "mask mask-open" if open_flag["open"] else "mask mask-close"
        return nodes

    desktop = SimpleNamespace(
        window=root.control,
        nodes=live_nodes,
        document=ReadOnlyDesktop.document,
        foreground=lambda: None,
        sleep=lambda _: None,
        sdk=SimpleNamespace(ControlFromPoint=lambda x, y: frame.control),
    )
    port = JinchengWindowsWritePort(desktop, tmp_path / "isolated.sqlite3")
    if expected_click is None:
        with pytest.raises(UiaExecutionError, match="JINCHENG_MODAL_UNCONFIRMED"):
            port._document(price_diff_action=action)
        assert clicks == []
    else:
        port._document(price_diff_action=action)
        assert clicks == [expected_click]


def test_jincheng_desktop_preserves_seconds_and_ignores_mask_close(tmp_path):
    from app.adapters.jincheng_windows_scans import JinchengDesktop

    desktop = JinchengDesktop(SimpleNamespace(), seconds=75)
    assert desktop.seconds == 75.0
    desktop.deadline = 0.0
    port = JinchengWindowsWritePort(desktop, tmp_path / "isolated.sqlite3")
    port._refresh_deadline()
    assert desktop.deadline > 10.0

    nodes = []

    def add(parent, name, kind, rect, *, cls=""):
        idx = len(nodes)
        handle = SimpleNamespace(
            ClassName=cls,
            Element=SimpleNamespace(GetRuntimeId=lambda idx=idx: [idx]),
            GetParentControl=lambda parent=parent: parent.control if parent else None,
            IsEnabled=True,
            IsPassword=False,
        )
        node = Node(handle, parent.depth + 1 if parent else 0, name, kind, rect, True)
        nodes.append(node)
        return node

    full = (0, 0, 400, 600)
    root = add(None, "锦成入驻商家", "WindowControl", full)
    frame = add(root, "Page-Frame", "DocumentControl", full)
    closed = add(frame, "", "GroupControl", full, cls="mask ConfirmPop-index--mask mask-close")
    add(closed, "您确定要下架全部商品？", "TextControl", (80, 200, 320, 260))
    mock_desktop = SimpleNamespace(
        window=root.control,
        nodes=lambda: nodes,
        document=ReadOnlyDesktop.document,
        foreground=lambda: None,
        sleep=lambda _: None,
        sdk=SimpleNamespace(ControlFromPoint=lambda x, y: closed.control),
    )
    JinchengWindowsWritePort(mock_desktop, tmp_path / "isolated.sqlite3")._document()

    class COMError(Exception):
        pass

    calls = {"n": 0}

    def flaky_nodes():
        calls["n"] += 1
        if calls["n"] == 1:
            raise COMError("stale WMPF frame")
        return nodes

    flaky_desktop = SimpleNamespace(**{**mock_desktop.__dict__, "nodes": flaky_nodes})
    JinchengWindowsWritePort(flaky_desktop, tmp_path / "isolated.sqlite3")._document()
    assert calls["n"] == 2


def test_jincheng_set_online_handles_price_diff_before_card_confirmation(tmp_path):
    row = cards()[0]
    nodes = []
    clicks = []
    stage = {"s": 0}

    def add(parent, name, kind, rect, *, cls=""):
        idx = len(nodes)
        handle = SimpleNamespace(
            ClassName=cls,
            Element=SimpleNamespace(GetRuntimeId=lambda idx=idx: [idx]),
            GetParentControl=lambda parent=parent: parent.control if parent else None,
            IsEnabled=True,
            IsPassword=False,
            Click=lambda name=name, **kw: (clicks.append(name), stage.update(s=stage["s"] + 1)),
        )
        node = Node(handle, parent.depth + 1 if parent else 0, name, kind, rect, True)
        nodes.append(node)
        return node

    full = (0, 0, 400, 600)
    root = add(None, "锦成入驻商家", "WindowControl", full)
    frame = add(root, "Page-Frame", "DocumentControl", full)
    diff = add(frame, "", "GroupControl", full, cls="mask mask-open")
    add(diff, "温馨提示", "TextControl", (100, 200, 300, 230))
    add(diff, "您设置的售价与市场均价差异大，请确认无误后再上架！", "TextControl", (80, 240, 320, 290))
    add(diff, "确认无误", "TextControl", (100, 320, 180, 350))
    add(diff, "重新修改", "TextControl", (220, 320, 300, 350))
    confirm = add(frame, "", "GroupControl", full, cls="mask mask-close")
    add(confirm, f"您确定要上架{row.name}{row.grade.removesuffix('级')}级商品吗？", "TextControl", (80, 240, 320, 290))
    add(confirm, "取消", "TextControl", (100, 320, 180, 350))
    add(confirm, "确定", "TextControl", (220, 320, 300, 350))

    def live_nodes():
        diff.control.ClassName = "mask mask-open" if stage["s"] == 0 else "mask mask-close"
        confirm.control.ClassName = "mask mask-open" if stage["s"] == 1 else "mask mask-close"
        return nodes

    desktop = SimpleNamespace(
        window=root.control,
        nodes=live_nodes,
        document=ReadOnlyDesktop.document,
        foreground=lambda: None,
        sleep=lambda _: None,
        sdk=SimpleNamespace(ControlFromPoint=lambda x, y: frame.control),
    )
    JinchengWindowsWritePort(desktop, tmp_path / "isolated.sqlite3")._document(
        card_confirmation=(row, "上架"), price_diff_action="确认无误"
    )
    assert clicks == ["确认无误", "确定"]


def test_jincheng_leave_edit_dismisses_quick_price_popup(tmp_path):
    nodes = []
    clicks = []
    open_flag = {"open": True}

    def add(parent, name, kind, rect):
        idx = len(nodes)
        handle = SimpleNamespace(
            ClassName="",
            Element=SimpleNamespace(GetRuntimeId=lambda idx=idx: [idx]),
            GetParentControl=lambda parent=parent: parent.control if parent else None,
            IsEnabled=True,
            IsPassword=False,
            Click=lambda name=name, **kw: (clicks.append(name), open_flag.update(open=False)),
        )
        node = Node(handle, parent.depth + 1 if parent else 0, name, kind, rect, True)
        nodes.append(node)
        return node

    full = (0, 0, 400, 600)
    root = add(None, "锦成入驻商家", "WindowControl", full)
    frame = add(root, "Page-Frame", "DocumentControl", full)
    add(frame, "输入新单价：", "TextControl", (40, 200, 180, 230))
    add(frame, "\uf056", "TextControl", (340, 120, 370, 150))

    desktop = SimpleNamespace(
        window=root.control,
        nodes=lambda: nodes if open_flag["open"] else nodes[:2],
        document=ReadOnlyDesktop.document,
        foreground=lambda: None,
        sleep=lambda _: None,
        sdk=SimpleNamespace(ControlFromPoint=lambda x, y: frame.control),
    )
    JinchengWindowsWritePort(desktop, tmp_path / "isolated.sqlite3")._leave_edit()
    assert clicks == ["\uf056"]


def test_jincheng_locate_scrolls_up_when_card_hidden_under_sticky_header(tmp_path):
    row = replace(cards()[0], listing_state="ONLINE", sold_out_badge=False, available_bunches=1)
    scrolls = []
    state = {"y": 113, "visible": False}

    def build_nodes():
        nodes = []

        def add(parent, name, kind, rect, visible=True):
            idx = len(nodes)
            handle = SimpleNamespace(
                ClassName="",
                Element=SimpleNamespace(GetRuntimeId=lambda idx=idx: [idx]),
                GetParentControl=lambda parent=parent: parent.control if parent else None,
                IsEnabled=True,
                IsPassword=False,
            )
            node = Node(handle, parent.depth + 1 if parent else 0, name, kind, rect, visible)
            nodes.append(node)
            return node

        root = add(None, "锦成入驻商家", "WindowControl", (0, 33, 700, 1259))
        frame = add(root, "Page-Frame", "DocumentControl", (0, 33, 700, 1259))
        add(frame, "商品管理", "TextControl", (20, 84, 140, 124))
        add(frame, "全部(1)", "TextControl", (20, 295, 120, 328))
        add(frame, "全部下架", "TextControl", (580, 360, 675, 391))
        y = state["y"]
        vis = state["visible"]
        for name in (
            "出售中",
            f"{row.name}｜",
            f"【{row.grade}级】",
            row.specification,
            "¥",
            str(int(row.display_price)),
            ".00",
            "1",
            "库存",
            "编辑",
            "下架",
        ):
            add(frame, name, "TextControl", (500, y - 14, 560, y + 14), visible=vis)
        return nodes

    def scroll_read_only(x, y, *, upward=False, notches=5):
        scrolls.append(upward)
        if upward:
            state["y"] = 600
            state["visible"] = True

    desktop = SimpleNamespace(
        window=None,
        nodes=build_nodes,
        document=ReadOnlyDesktop.document,
        foreground=lambda: None,
        sleep=lambda _: None,
        _product_scroll=lambda *, upward=False: None,
        scroll_read_only=scroll_read_only,
        sdk=None,
    )

    def live_nodes():
        ns = build_nodes()
        desktop.window = ns[0].control
        desktop.sdk = SimpleNamespace(ControlFromPoint=lambda x, y, n=ns[-2]: n.control)
        return ns

    desktop.nodes = live_nodes
    port = JinchengWindowsWritePort(desktop, tmp_path / "isolated.sqlite3")
    located = port._locate(row, "编辑")
    assert located.name == "编辑" and scrolls == [True]

    # Transient occlusion while scroll settles should retry once cleanly.
    hits = {"n": 0}

    def flaky_hit(x, y):
        hits["n"] += 1
        return desktop._other_ctrl if hits["n"] == 1 else desktop._last_edit_ctrl

    def live_nodes_flaky():
        ns = build_nodes()
        desktop.window = ns[0].control
        desktop._other_ctrl = ns[2].control
        desktop._last_edit_ctrl = ns[-2].control
        desktop.sdk = SimpleNamespace(ControlFromPoint=flaky_hit)
        return ns

    desktop.nodes = live_nodes_flaky
    located2 = port._locate(row, "编辑")
    assert located2.name == "编辑" and hits["n"] == 2
