"""Opt-in Xunmeng queue handlers. Ports operate only on the focused supplier window."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import partial
from typing import Protocol

from app.adapters.xunmeng_products import PLATFORM, Product, Tree, parse_product_list
from app.services.uia_write_worker import UiaExecutionError
from app.shadowbot_contract_primitives import sha256_json

SWITCH_UNKNOWN = "XUNMENG_SWITCH_STATE_UNCONFIRMED"
ACTIONS = {"UPDATE_PRICE", "UPDATE_EXPOSURE", "SET_OFFLINE", "SET_ONLINE", "RECONCILE"}


def _one(values, code):
    values = list(values)
    if len(values) != 1:
        raise UiaExecutionError(code)
    return values[0]


def _label(tree, name, code):
    return _one((i for i, n in enumerate(tree.nodes)
                 if n["control_type"] == "TextControl" and n["name"] == name), code)


def _rect(node):
    rect = node.get("rect")
    if (not isinstance(rect, (list, tuple)) or len(rect) != 4 or any(type(v) is not int for v in rect)
            or rect[2] <= rect[0] or rect[3] <= rect[1]):
        raise UiaExecutionError(SWITCH_UNKNOWN)
    return rect


def _switch(tree):
    label = _label(tree, "补货自动上架", SWITCH_UNKNOWN)
    container = tree.nodes[label]["parent"]
    siblings = tree.children[tree.nodes[container]["parent"]]
    track = _one((i for i in siblings if tree.has_class(i, "u-switch")
                  and tree.nodes[i]["control_type"] == "GroupControl"), SWITCH_UNKNOWN)
    if siblings.index(track) != siblings.index(container) + 1:
        raise UiaExecutionError(SWITCH_UNKNOWN)
    thumb = _one(tree.children[track], SWITCH_UNKNOWN)
    if tree.nodes[thumb]["control_type"] != "GroupControl" or not tree.has_class(thumb, "u-switch__node"):
        raise UiaExecutionError(SWITCH_UNKNOWN)
    x, y, right, bottom = _rect(tree.nodes[track])
    _, label_top, label_right, label_bottom = _rect(tree.nodes[label])
    if label_right > x or not 2 * y <= label_top + label_bottom <= 2 * bottom:
        raise UiaExecutionError(SWITCH_UNKNOWN)
    a, b, c, d = _rect(tree.nodes[thumb])
    width, height = right - x, bottom - y
    left_gap, right_gap = a - x, right - c
    if (not x <= a < c <= right or not y <= b < d <= bottom
            or not 0.8 * height <= c - a <= 1.2 * height or d - b < 0.8 * height):
        raise UiaExecutionError(SWITCH_UNKNOWN)
    if min(left_gap, right_gap) > 0.1 * height or max(left_gap, right_gap) < width * 0.3:
        raise UiaExecutionError(SWITCH_UNKNOWN)
    return ("OFF" if a + c < x + right else "ON"), (width, height, left_gap, b-y, right_gap, bottom-d)


def inspect_xunmeng_auto_relist_switch(nodes):
    return _switch(Tree(nodes))[0]


def _form_row(tree, label):
    i = _label(tree, label, "XUNMENG_EDIT_UNCONFIRMED")
    row = tree.nodes[tree.nodes[i]["parent"]]["parent"]
    if not tree.has_class(row, "u-form-item"):
        raise UiaExecutionError("XUNMENG_EDIT_UNCONFIRMED")
    return row


def _radio_fingerprint(tree):
    row = _form_row(tree, "退货转代卖")
    slot = _one((i for i in tree.children[row] if tree.has_class(i, "u-form-item--right__content__slot")),
                SWITCH_UNKNOWN)
    children = tree.children[slot]
    if (len(children) != 4 or any(not tree.has_class(i, "uicon-checkbox-mark") for i in children[::2])
            or [tree.texts(tree.branch(i)) for i in children[1::2]] != [["否"], ["是"]]):
        raise UiaExecutionError(SWITCH_UNKNOWN)
    x, y, _, _ = _rect(tree.nodes[slot])
    result = []
    for i in tree.branch(slot):
        node = tree.nodes[i]
        a, b, c, d = _rect(node)
        result.append((node["control_type"], node["class_name"], node["name"], node.get("value"),
                       node.get("toggle_state"), node["depth"] - tree.nodes[slot]["depth"],
                       a-x, b-y, c-x, d-y))
    return tuple(result)


@dataclass(frozen=True)
class Edit:
    name: str
    grade: str
    price: Decimal
    inventory: int
    auto_state: str
    switches: tuple


def inspect_edit(nodes):
    tree = Tree.supplier_window(nodes)

    def field(label, group):
        row = _form_row(tree, label)
        slot = _one((i for i in tree.children[row] if tree.has_class(i, group)), "XUNMENG_EDIT_UNCONFIRMED")
        return _one(tree.texts(tree.branch(slot)), "XUNMENG_EDIT_UNCONFIRMED")

    name = field("商品名称", "u-form-item--right__content__slot")
    grade = field("商品等级", "u-form-item--right__content__slot")
    price = field("供货价", "price-display")
    quantity_nodes = list(tree.branch(_form_row(tree, "可售数量")))
    _input_index(tree, quantity_nodes, "XUNMENG_EDIT_UNCONFIRMED")
    inventory = {nodes[i]["value"] for i in quantity_nodes
                 if nodes[i]["control_type"] == "EditControl"}
    qty = _one(inventory, "XUNMENG_EDIT_UNCONFIRMED")
    if not re.fullmatch(r"[0-9]+", str(qty)) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", price):
        raise UiaExecutionError("XUNMENG_EDIT_UNCONFIRMED")
    state, offset = _switch(tree)
    return Edit(name, grade, Decimal(price), int(qty), state, (offset, _radio_fingerprint(tree)))


class XunmengWritePort(Protocol):
    """All reads reacquire UIA elements. Staging never confirms or touches a switch.

    Each operation must check foreground/overlay and fail on an unmodelled dialog.
    read_all_from_start traverses the all-tab to its endpoint. open_edit selects the
    exact card. submit_once checks the prepared control is still in the foreground.
    """

    def reset_to_home(self) -> bool: ...
    def read_all_from_start(self) -> list[dict]: ...
    def write_mapping_enabled(self, capture, sku, digest) -> bool:
        """Delegate to XunmengRuntime.write_mapping_enabled for the current mapping."""
        ...
    def open_edit(self, product: Product) -> list[dict]: ...
    def read_edit(self) -> list[dict]: ...
    def open_supply_price_row(self, nodes, index) -> None: ...
    def read_price_dialog(self) -> list[dict]:
        """Return the focused price dialog subtree with relative parent indices."""
        ...
    def set_edit_value(self, nodes, index, text: str) -> None:
        """Set only this EditControl, checking that its capture still identifies it."""
        ...
    def prepare_listing_confirmation(self, product: Product, action: str) -> None:
        """Leave edit without saving; bind the action prompt to this unique card."""
        ...
    def check_confirmation(self, confirmation: str) -> None:
        """Require one enabled, focused confirmation for the staged action."""
        ...
    def submit_once(self, confirmation: str) -> None: ...


def _input_index(tree, indices, code):
    edits = [i for i in indices if tree.nodes[i]["control_type"] == "EditControl"]
    # WMPF wraps the same input in nested EditControls (e.g. quantity).
    leaves = [i for i in edits if not any(j in edits for j in tree.children[i])]
    return _one(leaves, code)


def _price_input(nodes):
    tree = Tree(nodes)
    _label(tree, "元/扎", "XUNMENG_PRICE_DIALOG_UNCONFIRMED")
    _one((n for n in nodes if n["control_type"] == "ButtonControl" and n["name"].strip() == "确认"
          and n.get("is_enabled") is True), "XUNMENG_PRICE_DIALOG_UNCONFIRMED")
    return _input_index(tree, range(len(nodes)), "XUNMENG_PRICE_DIALOG_UNCONFIRMED")


def _stage_price(port, nodes, price):
    tree = Tree(nodes)
    row = _form_row(tree, "供货价")
    _one((i for i in tree.children[row] if tree.has_class(i, "uicon-arrow-right")),
         "XUNMENG_PRICE_ROW_UNCONFIRMED")
    port.open_supply_price_row(nodes, row)
    modal = port.read_price_dialog()
    port.set_edit_value(modal, _price_input(modal), str(price))
    fresh = port.read_price_dialog()
    if Decimal(fresh[_price_input(fresh)]["value"]) != price:
        raise UiaExecutionError("XUNMENG_PRICE_INPUT_MISMATCH")


def _read(port, item, *, legacy=False, preflight=False):
    capture = parse_product_list(port.read_all_from_start(), selected_tab="全部")
    if preflight and not legacy and not port.write_mapping_enabled(
            capture, item["internal_sku"], item.get("platform_product_identity_digest")):
        raise UiaExecutionError("XUNMENG_MAPPING_DISABLED")
    if capture.completeness != "COMPLETE":
        raise UiaExecutionError("XUNMENG_LIST_INCOMPLETE")
    rows = [r for r in capture.rows if r.name == item["expected_product_name"]
            and r.grade == item["expected_grade"].removesuffix("级")]
    row = _one(rows, "XUNMENG_IDENTITY_NOT_UNIQUE")
    bound = (item.get("expected_spec") == f"{row.stems_per_bunch}枝/扎" if legacy
             else row.digest == item.get("platform_product_identity_digest"))
    if (not row.unique or not bound
            or row.price is None or row.inventory is None or row.status not in {"online", "offline"}):
        raise UiaExecutionError("XUNMENG_PRODUCT_UNCONFIRMED")
    if preflight and legacy and not port.write_mapping_enabled(capture, None, row.digest):
        raise UiaExecutionError("XUNMENG_MAPPING_DISABLED")
    edit = inspect_edit(port.open_edit(row))
    if (edit.name, edit.grade, edit.price, edit.inventory) != (row.name, row.grade, row.price, row.inventory):
        raise UiaExecutionError("XUNMENG_LIST_EDIT_MISMATCH")
    return row, edit


def _target(action, item, row):
    status = item.get("target_status", row.status)
    price = Decimal(item["target_price"]) if action == "UPDATE_PRICE" else row.price
    qty = item["target_inventory"] if action == "UPDATE_EXPOSURE" else row.inventory
    return status, price, qty


def _evidence_path(ctx, operation, attempt):
    key = sha256_json([PLATFORM, operation, attempt], prefixed=False)
    return ctx.worker.paths.evidence / f"xunmeng-{key}.json"


def _open_port(port_factory, ctx):
    port = port_factory()
    if ctx.abandoned and not port.reset_to_home():
        raise UiaExecutionError("XUNMENG_HOME_UNCONFIRMED")
    return port


def _require_auto_relist_off(edit, ctx):
    if edit.auto_state == "ON":
        if ctx.outputs:
            ctx.outputs[ctx.index]["error_message"] = "请在寻梦编辑页手动关闭「补货自动上架」。"
        raise UiaExecutionError("XUNMENG_AUTO_RELIST_ENABLED")


def _reconcile(port_factory, ctx, item):
    # Failure to reacquire facts cannot dispose of a previous unknown effect.
    matched = False
    evidence = {}
    try:
        port = _open_port(port_factory, ctx)
        path = _evidence_path(ctx, item["operation_id"], ctx.request.get("source_execution_attempt_id"))
        proof = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        identity = {**item, "platform_product_identity_digest": proof["identity"]} if ctx.version == 1 and proof else item
        row, edit = _read(port, identity, legacy=ctx.version == 1 and proof is None)
        original = ctx.request["action_type"].upper() if ctx.version == 5 else "UPDATE_PRICE"
        evidence = dict(actual_price=str(row.price), actual_inventory=row.inventory, actual_status=row.status,
                        readback_observed_at=ctx.worker.now().isoformat())
        matched = bool(proof and proof["identity"] == row.digest
                       and (row.status, row.price, row.inventory) == _target(original, item, row)
                       and proof["target"] == [row.status, str(row.price), row.inventory]
                       and proof["switches"] == sha256_json(edit.switches) and edit.auto_state == "OFF")
    except Exception:
        evidence["error_code"] = "XUNMENG_RECONCILE_UNCONFIRMED"
    if ctx.version == 1:
        return dict(**evidence, status="VERIFIED" if matched else "SIDE_EFFECT_UNKNOWN",
                    side_effect_state="VERIFIED" if matched else "UNKNOWN",
                    run_success_flag=True if matched else None, business_operation_completed=True if matched else None)
    return dict(**evidence, operation_result="VERIFIED" if matched else "NEEDS_RECONCILIATION",
                listing_effect_state="VERIFIED" if matched else "UNKNOWN", detail_effect_state="NOT_STARTED")


def _handle(action, port_factory, ctx, item):
    if action == "RECONCILE":
        return _reconcile(port_factory, ctx, item)
    port = _open_port(port_factory, ctx)
    row, edit = _read(port, item, legacy=ctx.version == 1, preflight=True)

    def now():
        return ctx.worker.now().isoformat()

    before = now()
    target = _target(action, item, row)
    _require_auto_relist_off(edit, ctx)
    if ctx.version == 5:
        gate = _one((entry for entry in ctx.request["gate_summary"]["items"]
                     if entry["operation_id"] == item["operation_id"]), "XUNMENG_GATE_UNCONFIRMED")
        if gate["decision"] == "ALREADY_APPLIED":
            if (row.status != target[0] or row.inventory != target[2] or
                    (action == "SET_ONLINE" and (row.inventory != item["target_inventory"]
                                                 or row.price != Decimal(item["target_price"])))):
                raise UiaExecutionError("XUNMENG_GATE_TARGET_DRIFT")
            return dict(operation_result="ALREADY_APPLIED", actual_status=row.status, actual_price=str(row.price),
                        actual_inventory=row.inventory, readback_observed_at=before)
    if (item.get("expected_old_status", row.status) != row.status
            or item.get("expected_old_inventory", row.inventory) != row.inventory
            or (action == "UPDATE_PRICE" and Decimal(item["expected_old_price"]) != row.price)
            or (action == "SET_ONLINE" and (Decimal(item["target_price"]), item["target_inventory"])
                != (row.price, row.inventory))):
        raise UiaExecutionError("XUNMENG_EXPECTED_OLD_MISMATCH")
    if item.get("task_expires_at") and datetime.fromisoformat(item["task_expires_at"]) <= ctx.worker.now():
        raise UiaExecutionError("REQUEST_EXPIRED")
    nodes = port.read_edit()
    refreshed = inspect_edit(nodes)
    _require_auto_relist_off(refreshed, ctx)
    if refreshed != edit:
        raise UiaExecutionError("XUNMENG_EDIT_CHANGED")
    if action == "UPDATE_PRICE":
        _stage_price(port, nodes, target[1])
        confirmation = "确认"
    elif action == "UPDATE_EXPOSURE":
        tree = Tree(nodes)
        index = _input_index(tree, tree.branch(_form_row(tree, "可售数量")), "XUNMENG_INVENTORY_INPUT_UNCONFIRMED")
        port.set_edit_value(nodes, index, str(target[2]))
        confirmation = "确认修改"
    else:
        confirmation = "上架" if action == "SET_ONLINE" else "下架"
    staged = inspect_edit(port.read_edit())
    _require_auto_relist_off(staged, ctx)
    if (staged.name, staged.grade, staged.switches, staged.price, staged.inventory) != (
            edit.name, edit.grade, edit.switches, row.price, target[2]):
        raise UiaExecutionError("XUNMENG_STAGED_FORM_MISMATCH")
    if action in {"SET_OFFLINE", "SET_ONLINE"}:
        port.prepare_listing_confirmation(row, confirmation)
    port.check_confirmation(confirmation)
    if item.get("task_expires_at") and datetime.fromisoformat(item["task_expires_at"]) <= ctx.worker.now():
        raise UiaExecutionError("REQUEST_EXPIRED")
    evidence_path = _evidence_path(ctx, item["operation_id"], item.get("item_execution_attempt_id", ctx.attempt))
    with evidence_path.open("x", encoding="utf-8") as output:
        json.dump({"identity": row.digest, "target": [target[0], format(target[1], ".2f"), target[2]],
                   "switches": sha256_json(edit.switches)}, output)
    ctx.mark_submit_intent(item_id=item.get("item_id"))
    port.submit_once(confirmation)
    clicked = now()
    if ctx.version == 5:
        ctx.outputs[ctx.index].update(action_confirm_clicked=True, action_clicked_at=clicked)
        ctx.record_phase("ACTION_CLICKED", "SUBMIT_CLICKED", clicked_at=clicked)
    elif ctx.version == 4:
        ctx.outputs[ctx.index].update(submit_attempted=True, submit_clicked_at=clicked)
        ctx.record_phase("SUBMIT_CLICKED", "SUBMIT_CLICKED")
    after, readback = _read(port, item, legacy=ctx.version == 1)
    if (after.status, after.price, after.inventory) != target or readback.switches != edit.switches:
        raise UiaExecutionError("XUNMENG_INDEPENDENT_READBACK_MISMATCH")
    evidence = dict(actual_price=str(after.price), actual_inventory=after.inventory, actual_status=after.status,
                    readback_observed_at=now())
    if ctx.version == 5:
        return dict(**evidence, operation_result="VERIFIED", detail_effect_state="NOT_STARTED",
                    listing_effect_state="VERIFIED", action_confirm_clicked=True, action_clicked_at=clicked,
                    observed_price_before_action=str(row.price), observed_inventory_before_action=row.inventory)
    return dict(**evidence, status="VERIFIED", side_effect_state="VERIFIED", submit_attempted=True,
                run_success_flag=True, business_operation_completed=True, submit_clicked_at=clicked,
                preflight_price=str(row.price), preflight_observed_at=before)


def register_xunmeng_uia_handlers(registry, port_factory, *, enabled_actions=()):
    enabled = {a.upper() for a in enabled_actions}
    if enabled - ACTIONS:
        raise ValueError("unsupported Xunmeng action")
    for action in ACTIONS:
        registry.register(PLATFORM, action, partial(_handle, action, port_factory))
        registry.enabled_actions.discard((PLATFORM, action))
    registry.enabled_actions.update((PLATFORM, a) for a in enabled)
