"""Opt-in Xunmeng queue handlers. Ports operate only on the focused supplier window."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Protocol

from app.adapters.uia_sales import WINDOWS, ReadFailure
from app.adapters.windows_uia_readonly import ReadOnlyDesktop
from app.adapters.xunmeng_products import PLATFORM, Product, Tree, _card, parse_product_list
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.uia_write_worker import UiaExecutionError
from app.services.xunmeng_runtime import XunmengRuntime
from app.shadowbot_contract_primitives import sha256_json

SWITCH_UNKNOWN = "XUNMENG_SWITCH_STATE_UNCONFIRMED"
ACTIONS = {"UPDATE_PRICE", "UPDATE_EXPOSURE", "SET_OFFLINE", "SET_ONLINE", "RECONCILE"}


def _format_modal_price(text: str) -> str:
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        raise UiaExecutionError("XUNMENG_PRICE_STEP_UNSUPPORTED") from None
    if (value * 10) % 1 != 0:
        raise UiaExecutionError("XUNMENG_PRICE_STEP_UNSUPPORTED")
    quantized = format(value.quantize(Decimal("0.1")), "f")
    return quantized[:-2] if quantized.endswith(".0") else quantized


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


def _switch(tree, label_name="补货自动上架"):
    label = _label(tree, label_name, SWITCH_UNKNOWN)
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
    # Vertical coordinates jitter by +-1px across Windows DPI scroll offsets;
    # horizontal track width and thumb gaps stay exact and detect any toggle.
    return ("OFF" if a + c < x + right else "ON"), (width, left_gap, right_gap)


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
    x, _, _, _ = _rect(tree.nodes[slot])
    result = []
    for i in tree.branch(slot):
        node = tree.nodes[i]
        a, _, c, _ = _rect(node)
        result.append((node["control_type"], node["class_name"], node["name"], node.get("value"),
                       node.get("toggle_state"), node["depth"] - tree.nodes[slot]["depth"],
                       a-x, c-x))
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
    def open_card_price(self, product: Product) -> None: ...
    def read_price_dialog(self) -> list[dict]:
        """Return the focused price dialog subtree with relative parent indices."""
        ...
    def set_edit_value(self, nodes, index, text: str) -> None:
        """Set only this EditControl, checking that its capture still identifies it."""
        ...
    def open_card_stock(self, product: Product) -> None: ...
    def read_stock_dialog(self) -> list[dict]:
        """Return the focused card stock drawer subtree with relative parent indices."""
        ...
    def set_stock_dialog_value(self, target_inventory: int) -> None:
        """Edit stock via the modal numeric keypad without touching the consignment switch."""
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


def _named(tree, name, kind, indices=None):
    return [i for i in (range(len(tree.nodes)) if indices is None else indices)
            if tree.nodes[i]["control_type"] == kind and tree.nodes[i]["name"].strip() == name]


def _lineage(tree, i):
    while i is not None:
        yield i
        i = tree.nodes[i]["parent"]


def _price_box(tree):
    code = "XUNMENG_PRICE_DIALOG_UNCONFIRMED"
    box = _one((i for i, n in enumerate(tree.nodes) if n["visible"] and
                n["control_type"] == "GroupControl" and tree.has_class(i, "u-mode-center-box")), code)
    parent = tree.nodes[box]["parent"]
    if (parent is None or not tree.has_class(parent, "u-drawer-content") or
            not any(tree.has_class(i, "u-drawer") for i in _lineage(tree, parent))):
        raise UiaExecutionError(code)
    indices = list(tree.branch(box))
    visible = [i for i in indices if tree.nodes[i]["visible"]]
    texts = tree.texts(visible)
    if (not any(re.fullmatch(r"供货价（当前排名：(?:[0-9]+|无)）", s) for s in texts)
            or "元/扎" not in texts or "￥" not in texts):
        raise UiaExecutionError(code)
    confirm = _one(_named(tree, "确认", "ButtonControl", visible), code)
    field = _input_index(tree, indices, code)
    # The editable amount sits on the same horizontal row between its currency
    # and unit labels. A future input inside a bid suggestion row cannot qualify,
    # while an optional clear icon or wrapper beside the input does not break it.
    amount = field
    while tree.nodes[tree.nodes[amount]["parent"]]["control_type"] == "EditControl":
        amount = tree.nodes[amount]["parent"]
    yen = _one(_named(tree, "￥", "TextControl", visible), code)
    unit = _one(_named(tree, "元/扎", "TextControl", visible), code)
    y_rect, a_rect, u_rect = tree.nodes[yen]["rect"], tree.nodes[amount]["rect"], tree.nodes[unit]["rect"]
    y_mid = (y_rect[1] + y_rect[3]) / 2
    u_mid = (u_rect[1] + u_rect[3]) / 2
    if not (
        y_rect[2] <= a_rect[0] + 4
        and a_rect[2] <= u_rect[0] + 4
        and a_rect[1] <= y_mid <= a_rect[3]
        and a_rect[1] <= u_mid <= a_rect[3]
    ):
        raise UiaExecutionError(code)
    if (not tree.has_class(confirm, "u-btn") or not tree.nodes[confirm]["is_enabled"]
            or field not in visible or not tree.nodes[field]["is_enabled"]):
        raise UiaExecutionError(code)
    return box


def extract_price_dialog_subtree(nodes):
    tree = Tree.supplier_window(nodes)
    root = _price_box(tree)
    indices = list(tree.branch(root))
    local = {i: j for j, i in enumerate(indices)}
    return [dict(nodes[i], parent=local.get(nodes[i]["parent"]), depth=nodes[i]["depth"] - nodes[root]["depth"])
            for i in indices]


_KEYPAD_KEYS = frozenset({"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "\uef11"})


@dataclass(frozen=True)
class StockDialog:
    value: str
    consignment_state: str
    consignment_switch: tuple[int, int, int]


def _stock_box(tree):
    code = "XUNMENG_STOCK_DIALOG_UNCONFIRMED"
    box = _one((i for i, n in enumerate(tree.nodes) if n["visible"]
                and n["control_type"] == "GroupControl"
                and tree.has_class(i, "u-drawer-content")
                and tree.has_class(i, "u-drawer-bottom")), code)
    if not any(tree.has_class(i, "u-drawer") for i in _lineage(tree, tree.nodes[box]["parent"])):
        raise UiaExecutionError(code)
    indices = list(tree.branch(box))
    visible = [i for i in indices if tree.nodes[i]["visible"]]
    texts = tree.texts(visible)
    if not {"库存修改", "取消", "完成", "库存", "退货是否转代卖"} <= set(texts):
        raise UiaExecutionError(code)
    _one(_named(tree, "取消", "TextControl", visible), code)
    _one(_named(tree, "完成", "TextControl", visible), code)
    _one((i for i in visible if tree.has_class(i, "content-li-box")), code)
    # Embedded uni-transition numeric keypad exposes enabled ButtonControls even
    # while CSS transform offsets their bounding rects below the viewport.
    for key in _KEYPAD_KEYS:
        btn = _one(_named(tree, key, "ButtonControl", indices), code)
        if not tree.nodes[btn]["is_enabled"]:
            raise UiaExecutionError(code)
    return box


def extract_stock_dialog_subtree(nodes):
    tree = Tree.supplier_window(nodes)
    root = _stock_box(tree)
    indices = list(tree.branch(root))
    local = {i: j for j, i in enumerate(indices)}
    return [dict(nodes[i], parent=local.get(nodes[i]["parent"]), depth=nodes[i]["depth"] - nodes[root]["depth"])
            for i in indices]


def inspect_stock_dialog(nodes):
    code = "XUNMENG_STOCK_DIALOG_UNCONFIRMED"
    tree = Tree(nodes)
    visible = [i for i, n in enumerate(nodes) if n["visible"]]
    if not {"库存修改", "取消", "完成", "库存", "退货是否转代卖"} <= set(tree.texts(visible)):
        raise UiaExecutionError(code)
    value_box = _one((i for i in visible if tree.has_class(i, "content-li-box")), code)
    value = "".join(t for t in tree.texts(tree.branch(value_box)) if t != "|")
    if value and not re.fullmatch(r"[0-9]+", value):
        raise UiaExecutionError(code)
    state, offset = _switch(tree, label_name="退货是否转代卖")
    return StockDialog(value, state, offset)


def _search_empty(tree):
    code = "XUNMENG_SEARCH_UNCONFIRMED"
    label = _one(_named(tree, "搜索", "TextControl"), code)
    action = tree.nodes[label]["parent"]
    siblings = tree.children[tree.nodes[action]["parent"]]
    pos = siblings.index(action)
    if not pos or tree.nodes[siblings[pos-1]]["control_type"] != "EditControl":
        raise UiaExecutionError(code)
    field = _input_index(tree, tree.branch(siblings[pos-1]), code)
    value = tree.nodes[field]["value"]
    if not isinstance(value, str):
        raise UiaExecutionError(code)
    if value != "":
        raise UiaExecutionError("XUNMENG_FILTERED_LIST")


class LiveXunmengWritePort:
    """Native interactions under the queue worker's existing desktop lease."""

    def __init__(self, runtime_db_path):
        if os.name != "nt":
            raise UiaExecutionError("XUNMENG_WINDOWS_REQUIRED")
        import uiautomation as sdk

        sdk.Logger.SetLogFile("")
        self.desktop = ReadOnlyDesktop(sdk, WINDOWS["xunmeng"])
        self.runtime_db_path = runtime_db_path
        self._modal_kind = None
        self._price = None
        self._stock_target = None
        self._stock_switch = None
        self._auto_relist_off = False
        self._edit = None
        self._listing = self._staged = None

    @property
    def _price_open(self):
        return self._modal_kind == "price"

    @_price_open.setter
    def _price_open(self, value):
        self._modal_kind = "price" if value else (None if self._modal_kind == "price" else self._modal_kind)

    def _activate(self):
        if self.desktop.activated:
            self.desktop.foreground()
            return
        root = self.desktop.nodes()[0]
        lft, top, right, bottom = root.rect
        if right <= lft or bottom <= top:
            import ctypes
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(root.control.NativeWindowHandle), 9)
        self.desktop.activate_once()

    def _capture(self):
        for attempt in range(3):
            try:
                self.desktop.foreground()
                live = self.desktop.nodes()
                nodes, parents = [], {}
                for n in live:
                    control = n.control
                    pattern = control.GetValuePattern() if n.kind == "EditControl" and not control.IsPassword else None
                    toggle = control.GetTogglePattern() if hasattr(control, "GetTogglePattern") else None
                    nodes.append(dict(parent=parents.get(n.depth-1), depth=n.depth, name=n.name,
                                      class_name=control.ClassName, control_type=n.kind, visible=n.visible,
                                      rect=n.rect, is_enabled=bool(control.IsEnabled), value=pattern.Value if pattern else None,
                                      toggle_state=toggle.ToggleState if toggle else None,
                                      runtime_id=tuple(control.Element.GetRuntimeId()) if n.kind == "EditControl" else None))
                    parents[n.depth] = len(nodes)-1
                self.desktop.foreground()
                self._live = live
                return Tree.supplier_window(nodes)
            except Exception as exc:
                if (
                    type(exc).__name__ != "COMError"
                    and getattr(exc, "hresult", None) not in {-2147220991, 0x80040201}
                ) or attempt == 2:
                    raise
                self.desktop.sleep(0.15)
        raise UiaExecutionError("XUNMENG_TREE_UNSTABLE")

    @staticmethod
    def _overlays(tree, *, allowed=None):
        """A recognized panel may share its enclosing drawer with its backdrop."""
        permitted = set()
        if allowed is not None:
            permitted.update(_lineage(tree, allowed))
            permitted.update(_named(tree, "提示", "TextControl", tree.branch(allowed)))
            permitted.update(
                i
                for i in tree.branch(allowed)
                if tree.has_class(i, "fluent-modal") or tree.has_class(i, "fluent-modal__content")
            )
            for drawer in (i for i in _lineage(tree, allowed) if tree.has_class(i, "u-drawer")):
                permitted.update(j for j in tree.children[drawer] if tree.has_class(j, "u-mask"))
        classes = {"u-mask", "u-mask-show", "u-drawer", "u-mode-center-box", "u-modal", "u-popup",
                   "weui-mask", "weui-dialog", "van-dialog", "dialog", "modal", "popup",
                   "fluent-modal", "fluent-modal__content"}
        for i, n in enumerate(tree.nodes[1:], 1):
            if not n["visible"]:
                continue
            if n["control_type"] == "WindowControl" or (i not in permitted and (
                    n["control_type"] == "DialogControl" or classes.intersection(n["class_name"].split())
                    or n["name"].strip() == "提示")):
                raise UiaExecutionError("XUNMENG_UNEXPECTED_DIALOG")

    def _clean(self):
        tree = self._capture()
        self._overlays(tree)
        return tree

    @staticmethod
    def _bounds(tree, index, margins):
        left, top, right, bottom = tree.nodes[0]["rect"]
        top += margins[0]
        bottom -= margins[1]
        for i in _lineage(tree, index):
            if tree.has_class(i, "wx-scroll-view"):
                a, b, c, d = tree.nodes[i]["rect"]
                left, top, right, bottom = max(a, left), max(b+2, top), min(c, right), min(d-2, bottom)
        return left, top, right, bottom

    def _guard_click(self, tree, index, margins=(8, 8)):
        self.desktop.foreground()
        node = self._live[index]
        x, y = map(int, node.center)
        a, b, c, d = self._bounds(tree, index, margins)
        rect = node.control.BoundingRectangle
        if (not node.visible or node.control.IsOffscreen or not node.control.IsEnabled
                or (rect.left, rect.top, rect.right, rect.bottom) != tuple(node.rect)
                or not (a < x < c and b <= y <= d)):
            raise UiaExecutionError("XUNMENG_TARGET_UNAVAILABLE")
        sdk = self.desktop.sdk
        hit = sdk.ControlFromPoint(x, y)
        if hit is None:
            raise UiaExecutionError("XUNMENG_TARGET_OCCLUDED")
        if not any(sdk.ControlsAreSame(hit, self._live[i].control) for i in _lineage(tree, index)):
            for _ in range(64):
                hit = hit.GetParentControl()
                if hit is None or sdk.ControlsAreSame(hit, self._live[0].control):
                    raise UiaExecutionError("XUNMENG_TARGET_OCCLUDED")
                if sdk.ControlsAreSame(hit, node.control):
                    break
            else:
                raise UiaExecutionError("XUNMENG_TARGET_OCCLUDED")
        self.desktop.foreground()

    def _click(self, tree, index, margins=(8, 8)):
        self._guard_click(tree, index, margins)
        self._live[index].control.Click(simulateMove=False, waitTime=0)
        self.desktop.foreground()

    def _wait(self, observe):
        """Only observe transitions. Require two equivalent post-action observations."""
        previous = None
        for _ in range(16):
            self.desktop.sleep(0.2)
            tree = self._capture()
            value = observe(tree)
            if value is not None and value == previous:
                return tree
            previous = value
        raise UiaExecutionError("XUNMENG_TRANSITION_UNCONFIRMED")

    @staticmethod
    def _has_box(tree):
        return any(n["visible"] and tree.has_class(i, "u-mode-center-box") for i, n in enumerate(tree.nodes))

    @staticmethod
    def _has_stock_box(tree):
        return any(
            n["visible"] and tree.has_class(i, "u-drawer-content") and tree.has_class(i, "u-drawer-bottom")
            for i, n in enumerate(tree.nodes)
        )

    @staticmethod
    def _active_frame(tree):
        frames = [i for i in _named(tree, "Page-Frame", "DocumentControl") if tree.nodes[i]["visible"]]
        if not frames:
            raise UiaExecutionError("XUNMENG_ACTIVE_FRAME_UNCONFIRMED")
        return frames[-1]

    def _editing(self, tree):
        return bool(_named(tree, "确认修改", "ButtonControl", tree.branch(self._active_frame(tree))))

    def _list_page(self, tree):
        self._overlays(tree)
        if _named(tree, "全部", "TextControl", tree.branch(self._active_frame(tree))):
            _search_empty(tree)
            return parse_product_list(tree.nodes, selected_tab="全部")
        return None

    def _leave_edit(self, tree):
        title = _one(_named(tree, "修改商品", "TextControl"), "XUNMENG_EDIT_UNCONFIRMED")
        nav = _one((j for j in _lineage(tree, title) if tree.has_class(j, "nav_bar")), "XUNMENG_BACK_UNCONFIRMED")
        back = _one((i for i in tree.branch(nav) if tree.has_class(i, "back")), "XUNMENG_BACK_UNCONFIRMED")
        self._click(tree, back)
        return self._wait(self._list_page)

    def _closed_any_box(self, tree):
        if self._has_box(tree):
            box = _one((i for i, n in enumerate(tree.nodes)
                        if n["visible"] and tree.has_class(i, "u-mode-center-box")), "XUNMENG_CLOSE_UNCONFIRMED")
            self._overlays(tree, allowed=box)
            return None
        self._overlays(tree)
        return True

    @staticmethod
    def _has_fluent_modal(tree):
        return any(
            n["visible"] and (tree.has_class(i, "fluent-modal") or tree.has_class(i, "fluent-modal__content"))
            for i, n in enumerate(tree.nodes)
        )

    @staticmethod
    def _fluent_modal_root(tree):
        contents = [
            i for i, n in enumerate(tree.nodes)
            if n["visible"] and tree.has_class(i, "fluent-modal__content")
        ]
        if not contents:
            contents = [
                i for i, n in enumerate(tree.nodes)
                if n["visible"] and tree.has_class(i, "fluent-modal")
            ]
        anchor = _one(contents, "XUNMENG_MODAL_UNCONFIRMED")
        for candidate in _lineage(tree, anchor):
            if tree.nodes[candidate]["control_type"] in {"WindowControl", "DocumentControl"}:
                break
            branch = [i for i in tree.branch(candidate) if tree.nodes[i]["visible"]]
            if any(tree.has_class(i, "product-item") for i in branch):
                break
            labels = {
                tree.nodes[i]["name"].strip()
                for i in branch
                if tree.nodes[i]["control_type"] in {"TextControl", "ButtonControl"}
            }
            if "取消" in labels and ({"确定", "确认"} & labels):
                return candidate
        raise UiaExecutionError("XUNMENG_MODAL_UNCONFIRMED")

    def _closed_fluent_modal(self, tree):
        if self._has_fluent_modal(tree):
            self._overlays(tree, allowed=self._fluent_modal_root(tree))
            return None
        self._overlays(tree)
        return True

    def reset_to_home(self):
        self._activate()
        tree = self._capture()
        if self._has_fluent_modal(tree):
            root = self._fluent_modal_root(tree)
            self._overlays(tree, allowed=root)
            cancel = _one(
                (i for i in tree.branch(root) if tree.nodes[i]["visible"]
                 and tree.nodes[i]["control_type"] in {"TextControl", "ButtonControl"}
                 and tree.nodes[i]["name"].strip() == "取消"),
                "XUNMENG_CLOSE_UNCONFIRMED",
            )
            self._click(tree, cancel)
            tree = self._wait(self._closed_fluent_modal)
        if self._has_stock_box(tree):
            box = _stock_box(tree)
            self._overlays(tree, allowed=box)
            cancel = _one(_named(tree, "取消", "TextControl", tree.branch(box)), "XUNMENG_CLOSE_UNCONFIRMED")
            self._click(tree, cancel)
            tree = self._wait(self._closed_stock)
        if self._has_box(tree):
            box = _one((i for i, n in enumerate(tree.nodes)
                        if n["visible"] and tree.has_class(i, "u-mode-center-box")), "XUNMENG_CLOSE_UNCONFIRMED")
            self._overlays(tree, allowed=box)
            branch = list(tree.branch(box))
            closes = [i for i in branch if tree.has_class(i, "u-close") and tree.nodes[i]["visible"]]
            if not closes:
                closes = [i for i in branch if tree.nodes[i]["visible"]
                          and tree.nodes[i]["control_type"] in {"TextControl", "ButtonControl"}
                          and tree.nodes[i]["name"].strip() == "取消"]
            self._click(tree, _one(closes, "XUNMENG_CLOSE_UNCONFIRMED"))
            tree = self._wait(self._closed_any_box)
        self._overlays(tree)
        if self._editing(tree):
            tree = self._leave_edit(tree)
        self._listing = self._staged = None
        self._modal_kind = None
        self._stock_target = self._stock_switch = None
        self._edit = None
        if self._list_page(tree) is None:
            self._workbench_entry(tree)
        return True

    def _workbench_entry(self, tree):
        frame = list(tree.branch(self._active_frame(tree)))
        if not any(tree.nodes[i]["visible"] and tree.nodes[i]["name"] in {"首页", "工作台"} for i in frame):
            raise UiaExecutionError("XUNMENG_HOME_UNCONFIRMED")
        for name in ("商品管理", "商品"):
            entries = [i for i in _named(tree, name, "TextControl", frame) if tree.nodes[i]["visible"]]
            if entries:
                return _one(entries, "XUNMENG_HOME_UNCONFIRMED")
        raise UiaExecutionError("XUNMENG_HOME_UNCONFIRMED")

    def _scroll(self, tree, upward, notches=3):
        left, top, right, bottom = tree.nodes[0]["rect"]
        self.desktop.scroll_read_only((left+right)/2, (top+bottom)/2, upward=upward, notches=notches)

    def _from_top(self, tree):
        for _ in range(48):
            page = self._list_page(tree)
            if page is None:
                raise UiaExecutionError("XUNMENG_PRODUCT_LIST_UNCONFIRMED")
            if not page.rows:
                return tree
            first = next(i for i in range(len(tree.nodes)) if tree.has_class(i, "product-item"))
            scroll = next(i for i in _lineage(tree, first) if tree.has_class(i, "wx-scroll-view"))
            if tree.nodes[first]["rect"][1] >= tree.nodes[scroll]["rect"][1]:
                return tree
            self._scroll(tree, True, 10)
            tree = self._clean()
        raise UiaExecutionError("XUNMENG_LIST_START_UNCONFIRMED")

    def read_all_from_start(self):
        self.reset_to_home()
        tree = self._clean()
        if self._list_page(tree) is None:
            self._click(tree, self._workbench_entry(tree))
            tree = self._wait(self._list_page)
        tab = _one((i for i in _named(tree, "全部", "TextControl")
                    if tree.has_class(tree.nodes[i]["parent"], "status-head-li-title")), "XUNMENG_ALL_TAB_UNCONFIRMED")
        self._click(tree, tab)
        tree = self._from_top(self._wait(self._list_page))
        for _ in range(80):
            page = self._list_page(tree)
            if page is None:
                raise UiaExecutionError("XUNMENG_PRODUCT_LIST_UNCONFIRMED")
            if page.completeness == "COMPLETE":
                return tree.nodes
            if page.marker == "加载更多":
                marker = _one(_named(tree, page.marker, "TextControl"), "XUNMENG_LIST_INCOMPLETE")
                _, top, _, bottom = self._bounds(tree, marker, (8, 8))
                if tree.nodes[marker]["visible"] and top <= self._live[marker].center[1] <= bottom:
                    self._click(tree, marker)
                    def advanced(t):
                        current = self._list_page(t)
                        return current if current != page else None
                    self._wait(advanced)
                else:
                    self._scroll(tree, False, 6)
            elif page.marker not in {"加载中", "没有商品", ""}:
                break
            else:
                self.desktop.sleep(0.2)
            tree = self._clean()
        raise UiaExecutionError("XUNMENG_LIST_INCOMPLETE")

    def write_mapping_enabled(self, capture, sku, digest):
        runtime = XunmengRuntime(SQLiteRuntimeRepository(self.runtime_db_path), clock=lambda: datetime.now(UTC))
        return runtime.write_mapping_enabled(capture, sku, digest)

    def _card_button(self, tree, product, label):
        page = self._list_page(tree)
        if page is None or page.completeness != "COMPLETE" or product not in page.rows or not product.unique:
            raise UiaExecutionError("XUNMENG_PRODUCT_CHANGED")
        root = _one((i for i in range(len(tree.nodes)) if tree.has_class(i, "product-item")
                     and _card(tree, i).identity == product.identity), "XUNMENG_IDENTITY_NOT_UNIQUE")
        return _one(_named(tree, label, "ButtonControl", tree.branch(root)), "XUNMENG_CARD_ACTION_UNCONFIRMED")

    def _reveal(self, locate, *, bottom=80):
        margins = (120, bottom)
        occluded = 0
        for _ in range(60):
            tree = self._clean()
            index = locate(tree)
            _, top, _, end = self._bounds(tree, index, margins)
            y = self._live[index].center[1]
            if tree.nodes[index]["visible"] and top <= y <= end:
                try:
                    self._guard_click(tree, index, margins)
                    return tree, index
                except UiaExecutionError as exc:
                    if str(exc) != "XUNMENG_TARGET_OCCLUDED" or occluded >= 4:
                        raise
                    occluded += 1
                    self.desktop.sleep(0.25)
                    self._scroll(tree, y < (top + end) / 2, notches=3)
                    continue
            self._scroll(tree, y < top)
        raise UiaExecutionError("XUNMENG_TARGET_UNAVAILABLE")

    def open_edit(self, product):
        self._from_top(self._clean())
        tree, index = self._reveal(lambda t: self._card_button(t, product, "编辑"))
        self._click(tree, index, (120, 80))

        def opened(t):
            self._overlays(t)
            if self._editing(t):
                try:
                    edit = inspect_edit(t.nodes)
                except UiaExecutionError as exc:
                    if str(exc) not in {SWITCH_UNKNOWN, "XUNMENG_EDIT_UNCONFIRMED"}:
                        raise
                    return None
                if (edit.name, edit.grade, edit.price, edit.inventory) == (
                        product.name, product.grade, product.price, product.inventory):
                    return edit
            return None

        tree = self._wait(opened)
        self._edit = inspect_edit(tree.nodes)
        self._auto_relist_off = self._edit.auto_state == "OFF"
        return tree.nodes

    def _edit_page(self, tree, price=False):
        self._overlays(tree, allowed=_price_box(tree) if price else None)
        edit = inspect_edit(tree.nodes)
        if not self._editing(tree) or edit != self._edit:
            raise UiaExecutionError("XUNMENG_EDIT_CHANGED")
        return edit

    def read_edit(self):
        tree = self._capture()
        self._edit_page(tree, self._price_open)
        return tree.nodes

    def _card_field(self, tree, product, cls_name):
        page = self._list_page(tree)
        if page is None or page.completeness != "COMPLETE" or product not in page.rows or not product.unique:
            raise UiaExecutionError("XUNMENG_PRODUCT_CHANGED")
        root = _one((i for i in range(len(tree.nodes)) if tree.has_class(i, "product-item")
                     and _card(tree, i).identity == product.identity), "XUNMENG_IDENTITY_NOT_UNIQUE")
        return _one((i for i in tree.children[root] if tree.has_class(i, cls_name)), "XUNMENG_CARD_ACTION_UNCONFIRMED")

    def _return_to_list(self):
        tree = self._clean()
        if self._editing(tree):
            self._edit_page(tree)
            self._leave_edit(tree)
        self._edit = None
        self.read_all_from_start()

    def open_card_price(self, product):
        self._return_to_list()
        tree, idx = self._reveal(lambda t: self._card_field(t, product, "price"))
        self._click(tree, idx, (120, 80))

        def opened(t):
            if self._has_box(t):
                try:
                    box = _price_box(t)
                    self._overlays(t, allowed=box)
                    return t.nodes[box]["rect"]
                except UiaExecutionError as exc:
                    if str(exc) != "XUNMENG_PRICE_DIALOG_UNCONFIRMED":
                        raise
                    return None
            self._overlays(t)
            return None

        self._wait(opened)
        self._modal_kind = "price"
        self._price = None

    def open_card_stock(self, product):
        self._return_to_list()
        tree, idx = self._reveal(lambda t: self._card_field(t, product, "stock"))
        self._click(tree, idx, (120, 80))

        def opened(t):
            if self._has_stock_box(t):
                try:
                    box = _stock_box(t)
                    self._overlays(t, allowed=box)
                    dialog = inspect_stock_dialog(extract_stock_dialog_subtree(t.nodes))
                    return (t.nodes[box]["rect"], dialog.value, dialog.consignment_switch)
                except UiaExecutionError as exc:
                    if str(exc) not in {"XUNMENG_STOCK_DIALOG_UNCONFIRMED", SWITCH_UNKNOWN}:
                        raise
                    return None
            self._overlays(t)
            return None

        tree = self._wait(opened)
        dialog = inspect_stock_dialog(extract_stock_dialog_subtree(tree.nodes))
        self._modal_kind = "stock"
        self._stock_target = None
        self._stock_switch = dialog.consignment_switch

    def read_price_dialog(self):
        tree = self._capture()
        if self._edit is not None:
            self._edit_page(tree, True)
        else:
            self._overlays(tree, allowed=_price_box(tree))
        return extract_price_dialog_subtree(tree.nodes)

    def read_stock_dialog(self):
        tree = self._capture()
        self._overlays(tree, allowed=_stock_box(tree))
        return extract_stock_dialog_subtree(tree.nodes)

    def _invoke_stock_key(self, key_name):
        tree = self._capture()
        box = _stock_box(tree)
        self._overlays(tree, allowed=box)
        btn = _one(_named(tree, key_name, "ButtonControl", tree.branch(box)), "XUNMENG_STOCK_DIALOG_UNCONFIRMED")
        control = self._live[btn].control
        if not control.IsEnabled:
            raise UiaExecutionError("XUNMENG_STOCK_DIALOG_UNCONFIRMED")
        pattern = control.GetInvokePattern()
        if pattern is None:
            raise UiaExecutionError("XUNMENG_STOCK_DIALOG_UNCONFIRMED")
        self.desktop.foreground()
        pattern.Invoke()
        self.desktop.foreground()
        self.desktop.sleep(0.2)

    def set_stock_dialog_value(self, target_inventory):
        if (self._modal_kind != "stock" or not self._auto_relist_off
                or type(target_inventory) is not int or target_inventory < 0):
            raise UiaExecutionError("XUNMENG_INPUT_CHANGED")
        target_text = str(target_inventory)
        dialog = inspect_stock_dialog(self.read_stock_dialog())
        if dialog.consignment_switch != self._stock_switch:
            raise UiaExecutionError(SWITCH_UNKNOWN)
        for _ in range(len(dialog.value) + 2):
            if not dialog.value:
                break
            self._invoke_stock_key("\uef11")
            dialog = inspect_stock_dialog(self.read_stock_dialog())
            if dialog.consignment_switch != self._stock_switch:
                raise UiaExecutionError(SWITCH_UNKNOWN)
        if dialog.value != "":
            raise UiaExecutionError("XUNMENG_STOCK_INPUT_MISMATCH")
        for ch in target_text:
            self._invoke_stock_key(ch)
        dialog = inspect_stock_dialog(self.read_stock_dialog())
        if dialog.consignment_switch != self._stock_switch:
            raise UiaExecutionError(SWITCH_UNKNOWN)
        if dialog.value != target_text:
            raise UiaExecutionError("XUNMENG_STOCK_INPUT_MISMATCH")
        self._stock_target = target_inventory

    def set_edit_value(self, nodes, index, text):
        tree = self._capture()
        if self._price_open:
            if self._edit is not None:
                self._edit_page(tree, True)
            else:
                self._overlays(tree, allowed=_price_box(tree))
            expected = _price_input(nodes)
            field = _input_index(tree, tree.branch(_price_box(tree)), "XUNMENG_PRICE_DIALOG_UNCONFIRMED")
            self._guard_click(tree, field)
        else:
            self._edit_page(tree, False)
            old = Tree.supplier_window(nodes)
            code = "XUNMENG_INVENTORY_INPUT_UNCONFIRMED"
            expected = _input_index(old, old.branch(_form_row(old, "可售数量")), code)
            field = _input_index(tree, tree.branch(_form_row(tree, "可售数量")), code)
        control = self._live[field].control
        auto_ok = (self._edit.auto_state == "OFF") if self._edit is not None else self._auto_relist_off
        if (expected != index or nodes[index]["runtime_id"] != tree.nodes[field]["runtime_id"]
                or nodes[index]["value"] != tree.nodes[field]["value"]
                or not auto_ok or not control.IsEnabled or control.IsPassword):
            raise UiaExecutionError("XUNMENG_INPUT_CHANGED")
        pattern = control.GetValuePattern()
        if not pattern or pattern.IsReadOnly:
            raise UiaExecutionError("XUNMENG_INPUT_READ_ONLY")
        self.desktop.foreground()
        write_text = _format_modal_price(text) if self._price_open else text
        pattern.SetValue(write_text)
        if self._price_open:
            self._price = Decimal(write_text)
        else:
            self._edit = replace(self._edit, inventory=int(text))

    def prepare_listing_confirmation(self, product, action):
        if action not in {"上架", "下架"}:
            raise UiaExecutionError("XUNMENG_CARD_ACTION_UNCONFIRMED")
        self._return_to_list()
        self._reveal(lambda t: self._card_button(t, product, action))
        self._listing = product, action

    def _confirmation(self, label):
        if label in {"上架", "下架"} and self._listing and self._listing[1] == label:
            return self._reveal(lambda t: self._card_button(t, self._listing[0], label))
        if label == "确认" and self._price_open:
            tree = self._capture()
            if self._edit is not None:
                self._edit_page(tree, True)
            else:
                self._overlays(tree, allowed=_price_box(tree))
            box = _price_box(tree)
            field = _input_index(tree, tree.branch(box), "XUNMENG_PRICE_DIALOG_UNCONFIRMED")
            try:
                cur_val = Decimal(str(tree.nodes[field]["value"]).strip().removeprefix("￥"))
            except InvalidOperation:
                raise UiaExecutionError("XUNMENG_PRICE_INPUT_MISMATCH") from None
            if cur_val != self._price:
                raise UiaExecutionError("XUNMENG_PRICE_INPUT_MISMATCH")
            return tree, _one(_named(tree, label, "ButtonControl", tree.branch(box)), "XUNMENG_CONFIRM_UNCONFIRMED")
        if label == "完成" and self._modal_kind == "stock":
            tree = self._capture()
            box = _stock_box(tree)
            self._overlays(tree, allowed=box)
            dialog = inspect_stock_dialog(extract_stock_dialog_subtree(tree.nodes))
            if dialog.consignment_switch != self._stock_switch:
                raise UiaExecutionError(SWITCH_UNKNOWN)
            if self._stock_target is None or dialog.value != str(self._stock_target):
                raise UiaExecutionError("XUNMENG_STOCK_INPUT_MISMATCH")
            return tree, _one(_named(tree, label, "TextControl", tree.branch(box)), "XUNMENG_CONFIRM_UNCONFIRMED")
        if label == "确认修改" and self._modal_kind is None:
            def save(t):
                self._edit_page(t)
                return _one(_named(t, label, "ButtonControl"), "XUNMENG_CONFIRM_UNCONFIRMED")
            return self._reveal(save, bottom=60)
        raise UiaExecutionError("XUNMENG_CONFIRM_UNCONFIRMED")

    def check_confirmation(self, confirmation):
        tree, index = self._confirmation(confirmation)
        self._guard_click(tree, index)
        self._staged = confirmation

    def _closed_price(self, tree):
        if self._has_box(tree):
            self._overlays(tree, allowed=_price_box(tree))
            return None
        self._overlays(tree)
        return True

    def _closed_price_after_confirm(self, tree):
        if self._has_box(tree):
            box = _price_box(tree)
            self._overlays(tree, allowed=box)
            if "金额最小单位为角" in tree.texts(tree.branch(box)):
                raise UiaExecutionError("XUNMENG_PRICE_STEP_UNSUPPORTED")
            return None
        self._overlays(tree)
        return True

    def _closed_stock(self, tree):
        if self._has_stock_box(tree):
            self._overlays(tree, allowed=_stock_box(tree))
            return None
        self._overlays(tree)
        return True

    def _listing_transition(self, tree, product, action):
        titles = [i for i in _named(tree, "提示", "TextControl") if tree.nodes[i]["visible"]]
        if titles:
            title = _one(titles, "XUNMENG_MODAL_UNCONFIRMED")
            for root in _lineage(tree, title):
                if (any(tree.has_class(root, k) for k in ("u-modal", "weui-dialog", "u-mode-center-box"))
                        or tree.nodes[root]["control_type"] == "DialogControl"):
                    break
            else:
                raise UiaExecutionError("XUNMENG_MODAL_UNCONFIRMED")
            self._overlays(tree, allowed=root)
            indices = [i for i in tree.branch(root) if tree.nodes[i]["visible"]]
            buttons = [i for i in indices if tree.nodes[i]["control_type"] == "ButtonControl"
                       and tree.nodes[i]["name"].strip() in {"确认", "确定"}]
            button = _one(buttons or [i for i in indices if tree.nodes[i]["control_type"] == "TextControl"
                                      and tree.nodes[i]["name"].strip() in {"确认", "确定"}], "XUNMENG_MODAL_UNCONFIRMED")
            prompt = _one((s for s in tree.texts(indices) if s not in {"提示", "取消", "确认", "确定"}),
                          "XUNMENG_MODAL_UNCONFIRMED")
            subject = rf"(?:该商品|此商品|{re.escape(product.name)}(?:{re.escape(product.grade)}级)?(?:商品)?)"
            if not re.fullmatch(rf"(?:您)?(?:确定|确认|是否)(?:要)?{action}{subject}?(?:吗)?[？?]?", prompt):
                raise UiaExecutionError("XUNMENG_MODAL_UNCONFIRMED")
            return "prompt", button, prompt
        if self._has_box(tree):
            box = _one((i for i, n in enumerate(tree.nodes)
                        if n["visible"] and tree.has_class(i, "u-mode-center-box")), "XUNMENG_MODAL_UNCONFIRMED")
            self._overlays(tree, allowed=box)
            indices = [i for i in tree.branch(box) if tree.nodes[i]["visible"]]
            texts = tree.texts(indices)
            confirm_label = f"确认{action}"
            if (action == "上架" and len(texts) == 12
                    and texts[:6] == [confirm_label, "请核对商品信息", product.name, f"{product.grade}级", "库存", str(product.inventory)]
                    and texts[6:8] == ["扎", "售价"]
                    and texts[9:] == ["/扎", "取消", confirm_label]):
                try:
                    shown_price = Decimal(texts[8].lstrip("￥¥"))
                except InvalidOperation:
                    raise UiaExecutionError("XUNMENG_MODAL_UNCONFIRMED") from None
                if shown_price != product.price:
                    raise UiaExecutionError("XUNMENG_MODAL_UNCONFIRMED")
                cancel_idx = _one(_named(tree, "取消", "TextControl", indices), "XUNMENG_MODAL_UNCONFIRMED")
                cancel_y = (tree.nodes[cancel_idx]["rect"][1] + tree.nodes[cancel_idx]["rect"][3]) / 2
                confirm_btn = _one(
                    (i for i in _named(tree, confirm_label, "TextControl", indices)
                     if tree.nodes[i]["rect"][1] <= cancel_y <= tree.nodes[i]["rect"][3]),
                    "XUNMENG_MODAL_UNCONFIRMED",
                )
                return "prompt", confirm_btn, f"{confirm_label}:{product.name}:{product.grade}:{product.inventory}:{shown_price}"
            raise UiaExecutionError("XUNMENG_MODAL_UNCONFIRMED")
        if self._has_fluent_modal(tree):
            root = self._fluent_modal_root(tree)
            self._overlays(tree, allowed=root)
            indices = [i for i in tree.branch(root) if tree.nodes[i]["visible"]]
            buttons = [i for i in indices if tree.nodes[i]["control_type"] == "ButtonControl"
                       and tree.nodes[i]["name"].strip() in {"确认", "确定"}]
            button = _one(buttons or [i for i in indices if tree.nodes[i]["control_type"] == "TextControl"
                                      and tree.nodes[i]["name"].strip() in {"确认", "确定"}], "XUNMENG_MODAL_UNCONFIRMED")
            prompt = _one((s for s in tree.texts(indices) if s not in {"提示", "取消", "确认", "确定"}),
                          "XUNMENG_MODAL_UNCONFIRMED")
            subject = rf"(?:该商品|此商品|{re.escape(product.name)}(?:{re.escape(product.grade)}级)?(?:商品)?)"
            if not re.fullmatch(rf"(?:您)?(?:确定|确认|是否)(?:要)?{action}{subject}?(?:吗)?[？?]?", prompt):
                raise UiaExecutionError("XUNMENG_MODAL_UNCONFIRMED")
            return "prompt", button, prompt
        page = self._list_page(tree)
        if page:
            rows = [r for r in page.rows if r.identity == product.identity]
            target_status = "online" if action == "上架" else "offline"
            if len(rows) == 1 and rows[0].unique and rows[0].status == target_status:
                return "done", rows[0]
            if not rows and page.completeness != "COMPLETE":
                return "done", None
        return None

    def submit_once(self, confirmation):
        if self._staged != confirmation:
            raise UiaExecutionError("XUNMENG_CONFIRM_UNCONFIRMED")
        self._staged = None
        tree, index = self._confirmation(confirmation)
        self._click(tree, index)
        if confirmation == "确认":
            self._wait(self._closed_price_after_confirm)
            self._modal_kind = None
        elif confirmation == "完成":
            self._wait(self._closed_stock)
            self._modal_kind = None
            self._stock_target = self._stock_switch = None
        elif confirmation == "确认修改":
            self._wait(self._list_page)
        else:
            product, action = self._listing
            self._listing = None
            observe = partial(self._listing_transition, product=product, action=action)
            tree = self._wait(observe)
            result = observe(tree)
            if result[0] == "prompt":
                self._click(tree, result[1])

                def confirmed(t):
                    current = observe(t)
                    if current and current[0] == "prompt":
                        if current[2] != result[2]:
                            raise UiaExecutionError("XUNMENG_MODAL_UNCONFIRMED")
                        return None
                    return current

                self._wait(confirmed)


def _stage_card_price(port, product, price):
    port.open_card_price(product)
    modal = port.read_price_dialog()
    port.set_edit_value(modal, _price_input(modal), str(price))
    fresh = port.read_price_dialog()
    raw_val = fresh[_price_input(fresh)]["value"]
    try:
        parsed_val = Decimal(str(raw_val).strip().removeprefix("￥"))
    except InvalidOperation:
        raise UiaExecutionError("XUNMENG_PRICE_INPUT_MISMATCH") from None
    if parsed_val != price:
        raise UiaExecutionError("XUNMENG_PRICE_INPUT_MISMATCH")


def _stage_card_stock(port, product, old_inventory, target_inventory):
    port.open_card_stock(product)
    before = inspect_stock_dialog(port.read_stock_dialog())
    if before.value != str(old_inventory):
        raise UiaExecutionError("XUNMENG_EXPECTED_OLD_MISMATCH")
    port.set_stock_dialog_value(target_inventory)
    after = inspect_stock_dialog(port.read_stock_dialog())
    if after.value != str(target_inventory) or after.consignment_switch != before.consignment_switch:
        raise UiaExecutionError("XUNMENG_STAGED_FORM_MISMATCH")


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
                       and proof["target"] == [row.status, format(row.price, ".2f"), row.inventory]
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
    try:
        return _handle_inner(action, port_factory, ctx, item)
    except ReadFailure as exc:
        raise UiaExecutionError(f"XUNMENG_{exc.code}") from None


def _handle_inner(action, port_factory, ctx, item):
    if action == "RECONCILE":
        return _reconcile(port_factory, ctx, item)
    port = _open_port(port_factory, ctx)
    row, edit = _read(port, item, legacy=ctx.version == 1, preflight=True)

    def now():
        return ctx.worker.now().isoformat()

    before = now()
    target = _target(action, item, row)
    if action == "UPDATE_PRICE" and (target[1] * 10) % 1 != 0:
        raise UiaExecutionError("XUNMENG_PRICE_STEP_UNSUPPORTED")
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
        _stage_card_price(port, row, target[1])
        confirmation = "确认"
    elif action == "UPDATE_EXPOSURE":
        _stage_card_stock(port, row, row.inventory, target[2])
        confirmation = "完成"
    else:
        confirmation = "上架" if action == "SET_ONLINE" else "下架"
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
