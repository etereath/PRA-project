"""Opt-in Jincheng item handlers for the single Windows UIA worker."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from app.adapters.jincheng_products import JinchengProductCapture, audit_for_runtime
from app.adapters.jincheng_products import JinchengProductFrame, _parse_frame, read_jincheng_products
from app.adapters.jincheng_windows_scans import _product_tokens
from app.adapters.uia_sales import ReadFailure
from app.platform_product_identity import identity_digest
from app.services.jincheng_runtime import reconcile_source_results
from app.services.uia_write_worker import UiaExecutionError


PLATFORM = "锦成"
ACTIONS = ("UPDATE_PRICE", "SET_ONLINE", "SET_OFFLINE", "UPDATE_EXPOSURE", "RECONCILE")
_PRICE_DIFF_MODAL = (
    "温馨提示",
    "您设置的售价与市场均价差异大，请确认无误后再上架！",
    "确认无误",
    "重新修改",
)


def _one(values, code):
    values = list(values)
    if len(values) != 1:
        raise UiaExecutionError(code)
    return values[0]


@dataclass(frozen=True)
class EditForm:
    name: str
    grade: str
    price: Decimal
    inventory: int
    switch: tuple[int, ...]
    price_node: int
    inventory_node: int
    confirm_node: int


def parse_edit_form(tree):
    """Resolve controls within the labelled form, excluding background lists and dialog templates."""
    nodes = tree["nodes"]

    def children(parent, kind=None):
        return [
            i
            for i, n in enumerate(nodes)
            if n["parent"] == parent and (kind is None or n["control_type"] == kind)
        ]

    def text_indices(label):
        return [i for i, n in enumerate(nodes) if n["control_type"] == "TextControl" and n["name"] == label]

    price_label = _one(text_indices("供货价(元)"), "SUPPLY_PRICE_AMBIGUOUS")
    frame = nodes[nodes[price_label]["parent"]]["parent"]
    if nodes[frame]["control_type"] != "DocumentControl" or nodes[frame]["name"] != "Page-Frame":
        raise UiaExecutionError("EDIT_FORM_UNCONFIRMED")
    siblings = children(frame)

    def adjacent(label, kind):
        label_id = _one(
            (i for i in text_indices(label) if nodes[i]["parent"] in siblings), "EDIT_LABEL_AMBIGUOUS"
        )
        left, top, right, bottom = nodes[label_id]["rect"]
        candidates = [
            i
            for i in children(frame, kind)
            if nodes[i]["rect"][0] >= right
            and nodes[i]["rect"][1] <= (top + bottom) / 2 < nodes[i]["rect"][3]
        ]
        i = _one(candidates, "EDIT_CONTROL_AMBIGUOUS")
        if (
            bottom <= top
            or right <= left
            or siblings.index(i) != siblings.index(nodes[label_id]["parent"]) + 1
        ):
            raise UiaExecutionError("EDIT_CONTROL_AMBIGUOUS")
        return i

    def edit(label, pattern):
        i = adjacent(label, "EditControl")
        leaf = _one(children(i, "EditControl"), "EDIT_VALUE_AMBIGUOUS")
        value = nodes[leaf]["value"]
        if (
            not isinstance(value, str)
            or not re.fullmatch(pattern, value)
            or value != nodes[i]["value"]
            or nodes[i]["rect"] != nodes[leaf]["rect"]
            or not nodes[leaf]["is_enabled"]
        ):
            raise UiaExecutionError("EDIT_VALUE_UNCONFIRMED")
        return leaf, value

    def value(label):
        i = adjacent(label, "GroupControl")
        return nodes[_one(children(i, "TextControl"), "EDIT_IDENTITY_AMBIGUOUS")]["name"]

    price_node, price = edit("供货价(元)", r"[0-9]+(?:\.[0-9]{1,2})?")
    inventory_node, inventory = edit("库存", r"[0-9]+")
    track = adjacent("退货转代卖", "GroupControl")
    thumb = _one(children(track), "SWITCH_GEOMETRY_UNCONFIRMED")
    left, top, right, bottom = nodes[track]["rect"]
    x1, y1, x2, y2 = nodes[thumb]["rect"]
    width, height = right - left, bottom - top
    if (
        nodes[thumb]["control_type"] != "GroupControl"
        or not left <= x1 < x2 <= right
        or not top <= y1 < y2 <= bottom
        or x2 - x1 >= width
        or width <= height
    ):
        raise UiaExecutionError("SWITCH_GEOMETRY_UNCONFIRMED")
    confirm = _one(
        (
            i
            for i, n in enumerate(nodes)
            if n["control_type"] == "ButtonControl"
            and n["parent"] in siblings
            and n["name"] == "确认"
            and n["is_enabled"]
        ),
        "EDIT_CONFIRM_AMBIGUOUS",
    )
    return EditForm(
        value("商品名称"),
        value("等级"),
        Decimal(price),
        int(inventory),
        (x1 - left, right - x2, y1 - top, bottom - y2, width, height),
        price_node,
        inventory_node,
        confirm,
    )


class JinchengWritePort(Protocol):
    """Atomic UIA primitives. Bind each interaction to the active window and fresh control.

    A port rejects lost focus, visible modal overlays, stale handles and ambiguous
    cards. Form indices refer only to its last active edit tree. Reading products
    discards any prior page and starts a new unfiltered acquisition.
    """

    runtime_db_path: Path

    def reset_workbench(self) -> None: ...
    def read_products(self) -> JinchengProductCapture: ...
    def open_edit(self, identity: str) -> dict: ...
    def set_edit_value(self, node: int, value: str) -> dict: ...
    def prepare_confirm(self, staged: EditForm): ...
    def prepare_card_action(self, row, label: str): ...


def _card_button(nodes, expected, label, *, loading=False):
    """Match one whole card before selecting its own action, even with identical names."""
    texts = [
        (i, n["name"])
        for i, n in enumerate(nodes)
        if n["control_type"] == "TextControl" and n["rect"][2] > n["rect"][0] and n["rect"][3] > n["rect"][1]
    ]
    tokens = [token for _, token in texts]
    start = tokens.index("全部下架") + 1
    # Action at the end of each card bounds its badges, title and edit button.
    result = []
    for end in range(start, len(texts)):
        if tokens[end] in {"已经到底了~", "已经到底了～", "上拉显示更多", "转入代卖提示"}:
            break
        if tokens[end] not in {"下架", "上架", "激活"}:
            continue
        card = texts[start : end + 1]
        header = ("商品管理", "全部", "全部下架")
        _, rows = _parse_frame(
            JinchengProductFrame(header + _product_tokens([value for _, value in card]), True, False)
        )
        if rows == (expected,):
            result.append(_one((i for i, value in card if value == label), "CARD_ACTION_UNCONFIRMED"))
        start = end + 1
    if loading and not result:
        return None
    return _one(result, "CARD_ACTION_UNCONFIRMED")


def _ancestor_ids(control, root):
    """Return only the lineage of a control proven to belong to this window."""
    root_id = tuple(root.Element.GetRuntimeId())
    ids = set()
    for _ in range(64):
        if control is None:
            break
        key = tuple(control.Element.GetRuntimeId())
        ids.add(key)
        if key == root_id:
            return ids
        control = control.GetParentControl()
    return set()


class JinchengWindowsWritePort:
    """Use an initialized JinchengDesktop inside the owner worker's desktop lease."""

    def __init__(self, desktop, runtime_db_path):
        self.desktop = desktop
        self.runtime_db_path = Path(runtime_db_path)
        self._rows = ()

    def _active_overlay(self, live, frame, descendants):
        left, top, right, bottom = frame.rect
        overlays = {
            tuple(n.control.Element.GetRuntimeId()): i
            for i, n in enumerate(descendants)
            if n.depth == frame.depth + 1
            and n.kind == "GroupControl"
            and n.visible
            and "mask-close" not in str(getattr(n.control, "ClassName", "") or "").split()
            and n.rect[0] <= left
            and n.rect[1] <= top
            and n.rect[2] >= right
            and n.rect[3] >= bottom
        }
        if not overlays:
            return None
        open_masks = [
            i
            for i in overlays.values()
            if "mask-open" in str(getattr(descendants[i].control, "ClassName", "") or "").split()
        ]
        if len(open_masks) > 1:
            raise UiaExecutionError("JINCHENG_MODAL_PRESENT")
        if len(open_masks) == 1:
            return open_masks[0]
        hit = self.desktop.sdk.ControlFromPoint(*map(int, frame.center))
        frame_hosts = _ancestor_ids(frame.control, live[0].control)
        for depth in range(64):
            if hit is None:
                raise UiaExecutionError("JINCHENG_ACTIVE_FRAME_UNCONFIRMED")
            runtime_id = tuple(hit.Element.GetRuntimeId())
            if runtime_id in overlays:
                return overlays[runtime_id]
            if runtime_id == tuple(frame.control.Element.GetRuntimeId()) or (
                depth == 0 and runtime_id in frame_hosts
            ):
                return None
            if runtime_id in frame_hosts:
                raise UiaExecutionError("JINCHENG_ACTIVE_FRAME_UNCONFIRMED")
            hit = hit.GetParentControl()
        raise UiaExecutionError("JINCHENG_ACTIVE_FRAME_UNCONFIRMED")

    def _wait_overlay_closed(self, *, card_confirmation=None, price_diff_action=None):
        transient = {"JINCHENG_MODAL_PRESENT", "JINCHENG_ACTIVE_FRAME_UNCONFIRMED"}
        for attempt in range(8):
            try:
                return self._document(
                    card_confirmation=card_confirmation,
                    price_diff_action=price_diff_action,
                )
            except UiaExecutionError as exc:
                if str(exc) not in transient or attempt == 7:
                    raise
                self.desktop.sleep(0.25)
            except ReadFailure as exc:
                if exc.code not in {"ACTIVE_DOCUMENT_MISSING", "PAGE_LOADING"} or attempt == 7:
                    raise
                self.desktop.sleep(0.25)
        raise UiaExecutionError("JINCHENG_MODAL_PRESENT")

    def _snapshot_document(self):
        """Read-only capture of active Page-Frame and overlay state, retrying stale WMPF handles."""
        for attempt in range(4):
            try:
                live = self.desktop.nodes()
                frame, descendants = self.desktop.document(live)
                if any(n.visible and n.kind == "WindowControl" for n in live[1:]):
                    raise UiaExecutionError("JINCHENG_UNEXPECTED_WINDOW")
                overlay_index = self._active_overlay(live, frame, descendants)
                if overlay_index is not None:
                    modal = []
                    for child in descendants[overlay_index + 1 :]:
                        if child.depth <= descendants[overlay_index].depth:
                            break
                        if child.visible and child.kind in {"TextControl", "ButtonControl"}:
                            modal.append(child)
                    return None, None, modal
                controls = [frame, *descendants]
                edit_page = any(n.kind == "TextControl" and n.name == "供货价(元)" for n in descendants)
                parents = {}
                nodes = []
                for i, control in enumerate(controls):
                    value = None
                    if edit_page and control.kind == "EditControl" and not control.control.IsPassword:
                        pattern = control.control.GetValuePattern()
                        value = pattern.Value if pattern else None
                    nodes.append(
                        dict(
                            parent=parents.get(control.depth - 1),
                            name=control.name,
                            control_type=control.kind,
                            rect=control.rect,
                            value=value,
                            is_enabled=control.control.IsEnabled,
                        )
                    )
                    parents[control.depth] = i
                self.desktop.foreground()
                return controls, {"nodes": nodes}, None
            except Exception as exc:
                if type(exc).__name__ != "COMError" or attempt == 3:
                    raise
                self.desktop.sleep(0.25)
        raise UiaExecutionError("JINCHENG_ACTIVE_FRAME_UNCONFIRMED")

    def _document(self, *, card_confirmation=None, price_diff_action=None):
        # The provider keeps hidden dialog templates in the tree. Check both
        # explicit mask-open classes and central hit-testing before acting.
        controls, tree, modal = self._snapshot_document()
        if modal is not None:
            modal_texts = [n.name for n in modal if n.name not in {"", "\ue7aa"}]
            if price_diff_action in {"确认无误", "重新修改"} and tuple(modal_texts) == _PRICE_DIFF_MODAL:
                self._click(
                    _one((n for n in modal if n.name == price_diff_action), "JINCHENG_MODAL_UNCONFIRMED")
                )
                self._price_diff_clicked = True
                if card_confirmation is not None:
                    self.desktop.sleep(0.35)
                return self._wait_overlay_closed(card_confirmation=card_confirmation)
            if card_confirmation is not None:
                row, action = card_confirmation
                prompt = f"您确定要{action}{row.name}{row.grade.removesuffix('级')}级商品吗？"
                if modal_texts != [prompt, "取消", "确定"]:
                    raise UiaExecutionError("JINCHENG_MODAL_UNCONFIRMED")
                self._click(_one((n for n in modal if n.name == "确定"), "JINCHENG_MODAL_UNCONFIRMED"))
                return self._wait_overlay_closed(
                    price_diff_action="确认无误" if action == "上架" else None
                )
            if price_diff_action is not None:
                raise UiaExecutionError("JINCHENG_MODAL_UNCONFIRMED")
            raise UiaExecutionError("JINCHENG_MODAL_PRESENT")
        return controls, tree

    def _on_target(self, node):
        """A covered or off-viewport control must never receive a mouse click."""
        self.desktop.foreground()
        x, y = (int(v) for v in node.center)
        hit = self.desktop.sdk.ControlFromPoint(x, y)
        if not node.visible or not node.control.IsEnabled or hit is None:
            raise UiaExecutionError("JINCHENG_CONTROL_OCCLUDED")
        hosts = _ancestor_ids(node.control, self.desktop.window)
        if not hosts or (tuple(hit.Element.GetRuntimeId()) not in hosts and
                         tuple(node.control.Element.GetRuntimeId()) not in _ancestor_ids(hit, self.desktop.window)):
            raise UiaExecutionError("JINCHENG_CONTROL_OCCLUDED")
        self.desktop.foreground()

    def _click(self, node):
        self._on_target(node)
        node.control.Click(simulateMove=False, waitTime=0)
        self.desktop.foreground()
        self.desktop.sleep(0.35)

    def _leave_edit(self):
        controls, tree = self._document(price_diff_action="重新修改")
        nodes = tree["nodes"]
        # Clicking '重新修改' on 商品管理's DifferencePop can open the card quick-price
        # popup ('输入新单价：'); dismiss it cleanly via its close icon without saving.
        if any(n["name"] == "输入新单价：" and controls[i].visible for i, n in enumerate(nodes)):
            close_btn = _one(
                (
                    i
                    for i, n in enumerate(nodes)
                    if n["name"] == "\uf056" and n["control_type"] == "TextControl" and controls[i].visible
                ),
                "EDIT_BACK_UNCONFIRMED",
            )
            self._click(controls[close_btn])
            controls, tree = self._document()
            nodes = tree["nodes"]
        if any(n["name"] == "供货价(元)" for n in nodes):
            form = parse_edit_form(tree)
            footer = nodes[form.confirm_node]["parent"]
            back = _one(
                (
                    i
                    for i, n in enumerate(nodes)
                    if n["name"] == "返回"
                    and n["control_type"] == "TextControl"
                    and n["parent"] is not None
                    and nodes[n["parent"]]["parent"] == footer
                ),
                "EDIT_BACK_UNCONFIRMED",
            )
            self._click(controls[back])

    def _refresh_deadline(self):
        if hasattr(self.desktop, "deadline") and hasattr(self.desktop, "seconds"):
            self.desktop.deadline = time.monotonic() + float(self.desktop.seconds)

    def reset_workbench(self):
        self._refresh_deadline()
        self.desktop.activate_once()
        self._leave_edit()
        self.desktop.prepare_workbench()

    def read_products(self):
        self.reset_workbench()
        capture = read_jincheng_products(self.desktop)
        self._rows = capture.rows
        return capture

    def _locate(self, row, label):
        self._refresh_deadline()
        self.desktop._product_scroll(upward=True)
        occluded = 0
        for _ in range(40):
            controls, tree = self._document()
            frame = controls[0]
            names = {n["name"] for n in tree["nodes"] if n["control_type"] == "TextControl"}
            if not {"商品管理", "全部下架"} <= names:
                raise UiaExecutionError("CARD_ACTION_UNCONFIRMED")
            index = _card_button(tree["nodes"], row, label, loading=True)
            node = controls[index] if index is not None else None
            header_bottom = max(
                (
                    controls[i].rect[3]
                    for i, n in enumerate(tree["nodes"])
                    if n["control_type"] == "TextControl"
                    and n["name"] == "全部下架"
                    and controls[i].visible
                ),
                default=frame.rect[1],
            )
            top_safe = max(frame.rect[1] + 40, header_bottom + 20)
            bottom_safe = frame.rect[3] - 40
            if node and node.visible and top_safe <= node.center[1] < bottom_safe:
                try:
                    self._on_target(node)
                    return node
                except UiaExecutionError as exc:
                    if str(exc) != "JINCHENG_CONTROL_OCCLUDED" or occluded >= 3:
                        raise
                    occluded += 1
                    self.desktop.sleep(0.35)
                    continue
            upward = node is not None and node.center[1] < top_safe
            mid = (top_safe + bottom_safe) / 2
            far = node is None or abs(node.center[1] - mid) > 450
            left, top, right, bottom = frame.rect
            self.desktop.scroll_read_only(
                (left + right) / 2,
                top + 0.65 * (bottom - top),
                upward=upward,
                notches=12 if far else 5,
            )
        raise UiaExecutionError("CARD_ACTION_UNCONFIRMED")

    def open_edit(self, identity):
        self._refresh_deadline()
        row = _one(
            (r for r in self._rows if identity_digest(r.identity) == identity), "PRODUCT_IDENTITY_UNPROVEN"
        )
        self._click(self._locate(row, "编辑"))
        for attempt in range(10):
            _, tree = self._document()
            if any(n["name"] == "供货价(元)" for n in tree["nodes"]):
                self._form = parse_edit_form(tree)
                return tree
            if attempt < 9:
                self.desktop.sleep(0.3)
        self._form = parse_edit_form(tree)
        return tree

    def set_edit_value(self, node, value):
        controls, tree = self._document()
        form = parse_edit_form(tree)
        if form != self._form or node not in {form.price_node, form.inventory_node}:
            raise UiaExecutionError("EDIT_FORM_CHANGED")
        self._on_target(controls[node])
        controls[node].control.GetValuePattern().SetValue(value)
        return self._document()[1]

    def prepare_confirm(self, staged):
        controls, tree = self._document()
        if parse_edit_form(tree) != staged:
            raise UiaExecutionError("STAGED_FORM_MISMATCH")
        button = controls[staged.confirm_node]
        self._on_target(button)

        def submit():
            current, tree = self._document()
            if parse_edit_form(tree) != staged:
                raise UiaExecutionError("STAGED_FORM_MISMATCH")
            self._click(current[staged.confirm_node])
            # Wait for the edit page to dismiss; if Jincheng shows its modelled
            # price-deviation DifferencePop modal for the owner-approved price,
            # confirm it once and wait for the save to finish.
            diff_confirmed = False
            for attempt in range(16):
                self._price_diff_clicked = False
                try:
                    _, post = self._document(price_diff_action=None if diff_confirmed else "确认无误")
                except UiaExecutionError as exc:
                    if str(exc) == "JINCHENG_ACTIVE_FRAME_UNCONFIRMED" and attempt < 15:
                        self.desktop.sleep(0.35)
                        continue
                    raise
                except ReadFailure as exc:
                    if exc.code in {"ACTIVE_DOCUMENT_MISSING", "PAGE_LOADING"} and attempt < 15:
                        self.desktop.sleep(0.35)
                        continue
                    raise
                if self._price_diff_clicked:
                    diff_confirmed = True
                if not any(n["name"] == "供货价(元)" for n in post["nodes"]):
                    return
                self.desktop.sleep(0.35)
            raise UiaExecutionError("JINCHENG_SUBMIT_NOT_DISMISSED")

        return submit

    def prepare_card_action(self, row, label):
        if label not in {"上架", "下架"}:
            raise UiaExecutionError("CARD_ACTION_UNCONFIRMED")
        self._locate(row, label)

        def submit():
            self.desktop._product_page()
            controls, tree = self._document()
            self._click(controls[_card_button(tree["nodes"], row, label)])
            self._document(
                card_confirmation=(row, label),
                price_diff_action="确认无误" if label == "上架" else None,
            )
            if label == "上架":
                self.desktop.sleep(0.4)
                self._document(price_diff_action="确认无误")

        return submit


def _read(port, item, key, *, writing=False):
    capture = port.read_products()
    audit = audit_for_runtime(capture.rows, port.runtime_db_path)
    if not key or capture.status != "COMPLETE" or not capture.end_marker_verified:
        raise UiaExecutionError("PRODUCT_IDENTITY_UNPROVEN")
    row = _one(
        (row for row, (digest, unique) in zip(capture.rows, audit) if unique and digest == key),
        "PRODUCT_IDENTITY_UNPROVEN",
    )
    if row.identity["components"]["platform_product_name"] != item["expected_product_name"] or row.identity[
        "components"
    ]["grade"] != item["expected_grade"].removesuffix("级"):
        raise UiaExecutionError("PRODUCT_IDENTITY_MISMATCH")
    if writing and row.listing_state not in {"ONLINE", "OFFLINE"}:
        raise UiaExecutionError("LISTING_STATUS_MISMATCH")
    form = parse_edit_form(port.open_edit(key))
    if (
        form.name != row.name
        or form.grade.removesuffix("级") != row.grade.removesuffix("级")
        or (form.price, form.inventory) != (row.supply_price, row.available_bunches)
    ):
        raise UiaExecutionError("EDIT_LIST_MISMATCH")
    return row, form


def _facts(row, form):
    return {
        "actual_status": row.listing_state.lower(),
        "actual_price": format(form.price, ".2f"),
        "actual_inventory": form.inventory,
        "switch_geometry": list(form.switch),
    }


def _reconcile(ctx, item, port_factory):
    """Use the checksummed source result. A later read cannot invent the old switch position."""
    request = ctx.request
    original = None
    facts = {}
    try:
        port = port_factory()
        if ctx.abandoned:
            port.reset_workbench()
        for result in reconcile_source_results(ctx, port.runtime_db_path):
            if result.get("execution_mode") != "COMMIT" or (
                ctx.version == 5 and result["result_id"] != request["source_result_id"]
            ):
                continue
            for output in result.get("items", ()):
                if (
                    output["operation_id"] == request["operation_id"]
                    and output["item_execution_attempt_id"] == request["source_execution_attempt_id"]
                ):
                    if original is not None or (
                        output.get("operation_result") != "NEEDS_RECONCILIATION"
                        and output.get("status") != "UNKNOWN"
                    ):
                        raise UiaExecutionError("RECONCILE_SOURCE_MISMATCH")
                    original = output
        key = item.get("platform_product_identity_digest")
        if original and key and key != original["platform_product_identity_digest"]:
            raise UiaExecutionError("RECONCILE_SOURCE_MISMATCH")
        key = key or (original or {}).get("platform_product_identity_digest")
        row, form = _read(port, item, key)
        facts = _facts(row, form)
        verified = bool(original and facts == original["expected_readback"])
        facts["readback_observed_at"] = ctx.worker.now().isoformat()
    except Exception:
        verified = False
    if ctx.version == 1:
        return dict(
            facts,
            status="VERIFIED" if verified else "SIDE_EFFECT_UNKNOWN",
            side_effect_state="VERIFIED" if verified else "UNKNOWN",
            run_success_flag=True if verified else None,
            business_operation_completed=True if verified else None,
            error_code="" if verified else "READBACK_UNCONFIRMED",
        )
    effect = "VERIFIED" if verified else "UNKNOWN"
    return dict(
        facts,
        operation_result="VERIFIED" if verified else "NEEDS_RECONCILIATION",
        detail_effect_state=effect if request["action_type"] == "update_exposure" else "NOT_STARTED",
        listing_effect_state="NOT_STARTED" if request["action_type"] == "update_exposure" else effect,
    )


def _execute(ctx, item, action, port_factory):
    try:
        return _execute_inner(ctx, item, action, port_factory)
    except ReadFailure as exc:
        raise UiaExecutionError(f"JINCHENG_{exc.code}") from None


def _execute_inner(ctx, item, action, port_factory):
    if action == "RECONCILE":
        return _reconcile(ctx, item, port_factory)
    port = port_factory()
    if ctx.abandoned:
        port.reset_workbench()
    if ctx.version not in {4, 5}:
        raise UiaExecutionError("JINCHENG_WRITE_CONTRACT_UNSUPPORTED")
    key = item.get("platform_product_identity_digest")
    row, form = _read(port, item, key, writing=True)
    status = row.listing_state.lower()
    facts = _facts(row, form)
    if ctx.version == 5:
        gate = _one(
            (g for g in ctx.request["gate_summary"]["items"] if g["operation_id"] == item["operation_id"]),
            "JINCHENG_GATE_UNCONFIRMED",
        )
        if gate["decision"] == "ALREADY_APPLIED":
            if (
                status != item["target_status"]
                or (item.get("target_inventory") is not None and form.inventory != item["target_inventory"])
                or (item.get("target_price") is not None and form.price != Decimal(item["target_price"]))
            ):
                raise UiaExecutionError("JINCHENG_GATE_READBACK_MISMATCH")
            return dict(
                facts, operation_result="ALREADY_APPLIED", readback_observed_at=ctx.worker.now().isoformat()
            )
    if status not in {"online", "offline"} or status != item.get("expected_old_status", status):
        raise UiaExecutionError("LISTING_STATUS_MISMATCH")
    target = dict(facts, actual_status=item.get("target_status", status))
    detail = action in {"UPDATE_PRICE", "UPDATE_EXPOSURE"}
    if action == "UPDATE_PRICE":
        if ctx.version != 4 or form.price != Decimal(item["expected_old_price"]):
            raise UiaExecutionError("EXPECTED_PRICE_MISMATCH")
        target["actual_price"] = item["target_price"]
        node, value = form.price_node, item["target_price"]
    elif action == "UPDATE_EXPOSURE":
        if form.inventory != item["expected_old_inventory"] or target["actual_status"] != status:
            raise UiaExecutionError("EXPECTED_EXPOSURE_MISMATCH")
        target["actual_inventory"] = item["target_inventory"]
        node, value = form.inventory_node, str(item["target_inventory"])
    elif action == "SET_ONLINE" and (
        form.price != Decimal(item["target_price"]) or form.inventory != item["target_inventory"]
    ):
        raise UiaExecutionError("ONLINE_VALUES_MISMATCH")
    if detail:
        staged = parse_edit_form(port.set_edit_value(node, value))
        if (staged.name, staged.grade, _facts(row, staged)) != (form.name, form.grade, target):
            raise UiaExecutionError("STAGED_FORM_MISMATCH")
        submit = port.prepare_confirm(staged)
    else:
        # Leave the unmodified form. Reconfirm the card before its one allowed action.
        fresh = port.read_products()
        fresh_audit = audit_for_runtime(fresh.rows, port.runtime_db_path)
        if (
            fresh.status != "COMPLETE"
            or not fresh.end_marker_verified
            or [r for r, (k, unique) in zip(fresh.rows, fresh_audit) if k == key and unique] != [row]
        ):
            raise UiaExecutionError("PRODUCT_CHANGED")
        submit = port.prepare_card_action(row, "上架" if action == "SET_ONLINE" else "下架")
    output = ctx.outputs[ctx.index]
    output.update(platform_product_identity_digest=key, expected_readback=target)
    ctx.mark_submit_intent(item_id=item["item_id"], detail_save=action == "UPDATE_EXPOSURE")
    submit()
    clicked = ctx.worker.now().isoformat()
    row, after = _read(port, item, key)
    actual = _facts(row, after)
    if actual != target:
        raise UiaExecutionError("READBACK_MISMATCH")
    actual["readback_observed_at"] = ctx.worker.now().isoformat()
    if ctx.version == 4:
        return dict(
            actual,
            status="VERIFIED",
            submit_attempted=True,
            side_effect_state="VERIFIED",
            submit_clicked_at=clicked,
        )
    return dict(
        actual,
        operation_result="VERIFIED",
        detail_save_clicked=detail,
        observed_price_before_action=facts["actual_price"],
        observed_inventory_before_action=form.inventory,
        detail_save_clicked_at=clicked if detail else None,
        action_clicked_at=None if detail else clicked,
        action_confirm_clicked=not detail,
        detail_effect_state="VERIFIED" if detail else "NOT_STARTED",
        listing_effect_state="NOT_STARTED" if detail else "VERIFIED",
    )


def register_jincheng_uia_handlers(registry, port_factory, *, enabled_actions=()):
    enabled = {action.upper() for action in enabled_actions}
    if enabled.difference(ACTIONS):
        raise ValueError("unsupported Jincheng action")
    for action in ACTIONS:
        registry.register(PLATFORM, action, lambda ctx, item, a=action: _execute(ctx, item, a, port_factory))
        key = PLATFORM, action
        if action in enabled:
            registry.enabled_actions.add(key)
        else:
            registry.enabled_actions.discard(key)
