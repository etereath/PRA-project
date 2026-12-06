"""Mayi's opt-in UIA actions. Node indices are local to one observed tree."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Callable, Protocol

from app.adapters.mayi_huatuan_uia import UiaReadError, classify_read_ui
from app.services.shadowbot_listing_action_contract import validate_exposure_readback
from app.services.uia_write_worker import UiaExecutionError

PLATFORM = "蚂蚁花团供应商"
ACTIONS = ("UPDATE_PRICE", "UPDATE_EXPOSURE", "SET_ONLINE", "SET_OFFLINE", "RECONCILE")
TABS = {"online": "上架中", "offline": "待上架"}
GRADE = re.compile(r"[ABCDEO]级")


def _require(condition, code):
    if not condition:
        raise UiaExecutionError(code)


def _one(values, code="MAYI_CONTROL_AMBIGUOUS"):
    matches = list(values)
    _require(len(matches) == 1, code)
    return matches[0]


def _number(value):
    text = str(value).strip().removeprefix("￥")
    _require(re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", text), "MAYI_INVALID_NUMBER")
    return Decimal(text)


class Tree:
    """The collector's depth-first nodes, including the retained background page."""

    def __init__(self, nodes):
        self.nodes = nodes
        _require(nodes and nodes[0]["name"] == PLATFORM and
                 nodes[0]["control_type"] == "WindowControl", "MAYI_WINDOW_MISMATCH")
        frames = [i for i, n in enumerate(nodes) if n["control_type"] == "DocumentControl"
                  and n["name"] == "Page-Frame"]
        _require(frames, "MAYI_PAGE_MISSING")
        self.frame = frames[-1]
        self.active = self.children(self.frame)
        _require(not any(n["control_type"] in {"WindowControl", "MenuControl", "MenuItemControl"}
                         for n in nodes[1:]), "MAYI_UNEXPECTED_DIALOG")
        self.dialogs = [i for i in self.active if self.has_class(i, "van-dialog")]
        popups = [i for i in self.active if self.has_class(i, "van-popup")]
        _require(popups == self.dialogs and len(popups) <= 1, "MAYI_UNEXPECTED_DIALOG")
        reason = classify_read_ui(self.name(i) for i in self.active if self.kind(i) == "TextControl")
        if reason:
            raise UiaExecutionError(reason)

    def children(self, parent):
        depth = self.nodes[parent]["depth"]
        end = parent + 1
        while end < len(self.nodes) and self.nodes[end]["depth"] > depth:
            end += 1
        return range(parent + 1, end)

    def kind(self, i):
        return self.nodes[i]["control_type"]

    def name(self, i):
        return self.nodes[i]["name"].strip()

    def has_class(self, i, cls):
        return cls in self.nodes[i]["class_name"].split()

    def text_nodes(self, scope):
        return [i for i in scope if self.kind(i) == "TextControl" and self.name(i)]

    def label(self, scope, name, kind="TextControl"):
        return _one(i for i in scope if self.kind(i) == kind and self.name(i) == name)

    def edit(self, scope):
        return _one(i for i in scope if self.kind(i) == "EditControl" and
                    self.kind(self.nodes[i]["parent"]) == "EditControl")


@dataclass(frozen=True)
class Card:
    name: str
    grade: str
    spec: str
    status: str
    price: Decimal
    inventory: int


def _list_cards(tree, status):
    _require(not tree.dialogs, "MAYI_UNEXPECTED_DIALOG")
    page = _one(i for i in tree.active if tree.has_class(i, "scroll-page"))
    # An empty sibling is present on the captured page. Any other populated
    # sibling (including an unrecognised overlay) invalidates the list.
    _require(all(i == page or (not tree.children(i) and not tree.name(i))
                 for i in tree.active if tree.nodes[i]["parent"] == tree.frame), "MAYI_UNEXPECTED_DIALOG")
    scope = tree.children(page)
    tab = _one(i for i in scope if tree.has_class(i, "van-tab--active"))
    tree.label(tree.children(tab), TABS[status])
    for label in ("商品名称搜索", "筛选", "等级", "上架中", "待上架"):
        tree.label(scope, label)
    _require(tree.nodes[tree.edit(scope)].get("value") == "", "MAYI_FILTERED_LIST")
    scroll = _one(i for i in scope if tree.has_class(i, "scroll"))
    texts = tree.text_nodes(tree.children(scroll))
    labels = [tree.name(i) for i in texts]
    if labels == ["暂无商品"]:
        return []
    _require(labels[-1:] == ["没有更多了"] and labels.count("没有更多了") == 1
             and "暂无商品" not in labels, "MAYI_LIST_END_UNCONFIRMED")
    starts = [pos for pos, label in enumerate(labels) if GRADE.fullmatch(label)]
    action = "下架" if status == "online" else "上架"
    _require(starts and len(starts) == labels.count(action) and
             ("上架" if status == "online" else "下架") not in labels, "MAYI_LIST_CARD_INVALID")
    cards = []
    for start, stop in zip(starts, starts[1:] + [len(labels) - 1], strict=True):
        block = texts[start:stop]
        grade, name = block[:2]
        _require(tree.nodes[grade]["parent"] == tree.nodes[name]["parent"], "MAYI_LIST_CARD_INVALID")
        spec = _one(tree.name(i) for i in block if re.fullmatch(r"[1-9][0-9]*枝/扎", tree.name(i)))
        stock = block[block.index(tree.label(block, "库存")) + 1]
        price_pos = block.index(_one(i for i in block if tree.name(i) in {"价格：", "价格"})) + 1
        if re.fullmatch(r"第[1-9][0-9]*名", tree.name(block[price_pos])):
            price_pos += 1
        price = block[price_pos]
        _require(re.fullmatch(r"[0-9]+", tree.name(stock)), "MAYI_LIST_CARD_INVALID")
        card = Card(tree.name(name), tree.name(grade), spec, status, _number(tree.name(price)), int(tree.name(stock)))
        cards.append((card, {"price": price, "inventory": stock, "edit": tree.label(block, "编辑"),
                             action: tree.label(block, action)}))
    return cards


class MayiUiaWritePort(Protocol):
    def prepare_home(self, *, abandoned: bool) -> None: ...
    def check_home_ready(self) -> bool: ...
    def open_list(self, status: str) -> None: ...
    def snapshot(self) -> Tree: ...
    def guard(self, tree: Tree, node: int) -> None: ...
    def click(self, tree: Tree, node: int) -> None: ...
    def fill(self, tree: Tree, node: int, value: str) -> None: ...


def _edit_form(tree, card):
    container = tree.nodes[tree.nodes[tree.frame]["parent"]]["parent"]
    header = _one(i for i in tree.children(container) if i < tree.frame and tree.has_class(i, "nav_bar"))
    tree.label(tree.children(header), "编辑商品")
    _require(not tree.dialogs, "MAYI_UNEXPECTED_DIALOG")

    def field(label):
        i = tree.label(tree.active, label)
        while i != tree.frame and not tree.has_class(i, "van-field"):
            i = tree.nodes[i]["parent"]
        _require(i != tree.frame, "MAYI_EDIT_FIELD_MISSING")
        return tree.edit(tree.children(i))

    selected = _one(i for i in tree.active if tree.has_class(i, "activecolor"))
    tree.label(tree.children(selected), card.grade)
    _require(tree.nodes[field("选择商品")]["value"] == card.name, "MAYI_MODAL_IDENTITY_MISMATCH")
    fields = {"price": field("供货价格"), "inventory": field("商品库存")}
    footer = _one(i for i in tree.active if tree.has_class(i, "fixed_button"))
    return fields, tree.label(tree.children(footer), "确定", "ButtonControl")


def _dialog(tree, card, operation, port):
    dialog = _one(tree.dialogs, "MAYI_UNEXPECTED_DIALOG")
    scope = tree.children(dialog)
    buttons = [i for i in scope if tree.kind(i) == "ButtonControl"]
    _require([tree.name(i) for i in buttons] == ["取消", "确认"], "MAYI_UNEXPECTED_DIALOG")
    cancel, confirm = buttons
    left, right = tree.nodes[cancel]["rect"], tree.nodes[confirm]["rect"]
    _require(left[0] < right[0] and left[2] < right[2], "MAYI_UNEXPECTED_DIALOG")
    labels = [tree.name(i) for i in tree.text_nodes(scope)]
    if operation in {"上架", "下架"}:
        _require(labels[:1] == ["提示"], "MAYI_UNEXPECTED_DIALOG")
        if labels != ["提示", f"您确定{operation}【{card.grade} {card.name}】吗？", "取消", "确认"]:
            port.click(tree, cancel)
            raise UiaExecutionError("MAYI_MODAL_IDENTITY_MISMATCH")
        return {}, confirm
    title, current = ("修改价格", "当前价格:") if operation == "price" else ("修改库存", "当前库存:")
    _require(labels[:1] == [title], "MAYI_UNEXPECTED_DIALOG")

    def after(label):
        idx = _one(i for i, value in enumerate(labels[:-1]) if value == label)
        return labels[idx + 1]

    _require((after("当前商品:"), after("当前等级:")) == (card.name, card.grade), "MAYI_MODAL_IDENTITY_MISMATCH")
    _require(_number(after(current)) == getattr(card, operation), "MAYI_MODAL_OLD_VALUE_MISMATCH")
    if operation == "price":
        tree.label(scope, "修改后价格：")
    else:
        # The placeholder disappears as soon as a quantity is entered.
        edit = tree.edit(scope)
        _require("请输入库存" in labels or str(tree.nodes[edit]["value"]).isdigit(), "MAYI_EDIT_FIELD_MISSING")
    return {operation: tree.edit(scope)}, confirm


def _matching(tree, status, item):
    raw = str(item["expected_grade"])
    grade = raw if raw.endswith("级") else raw + "级"
    return [(card, controls) for card, controls in _list_cards(tree, status)
            if (card.name, card.grade) == (item["expected_product_name"], grade)]


def _locate(port, item):
    matches = []
    for status in TABS:
        port.open_list(status)
        matches.extend(_matching(port.snapshot(), status, item))
    card, _ = _one(matches, "MAYI_TARGET_NOT_UNIQUE")
    if item.get("spec_verification_required") or item.get("expected_spec"):
        _require(item.get("expected_spec") == card.spec, "MAYI_SPEC_MISMATCH")
    _require(not item.get("platform_sku"), "MAYI_PLATFORM_SKU_UNOBSERVABLE")
    return card


def _submit(ctx, port, item, card, operation, changes, *, detail_save=False):
    port.open_list(card.status)
    tree = port.snapshot()
    fresh, controls = _one(_matching(tree, card.status, item), "MAYI_TARGET_NOT_UNIQUE")
    _require(fresh == card, "MAYI_PREFLIGHT_DRIFT")
    port.click(tree, controls[operation])

    def form():
        tree = port.snapshot()
        if operation == "edit":
            fields, confirm = _edit_form(tree, card)
        else:
            fields, confirm = _dialog(tree, card, operation, port)
        return tree, fields, confirm

    tree, fields, confirm = form()
    if operation == "edit":
        for key, i in fields.items():
            _require(_number(tree.nodes[i]["value"]) == getattr(card, key), "MAYI_MODAL_OLD_VALUE_MISMATCH")
    for key, value in changes.items():
        port.fill(tree, fields[key], str(value))
        tree, fields, confirm = form()
    for key, value in changes.items():
        _require(_number(tree.nodes[fields[key]]["value"]) == value, "MAYI_INPUT_MISMATCH")
    port.guard(tree, confirm)
    if item.get("task_expires_at"):
        _require(datetime.fromisoformat(item["task_expires_at"]) > ctx.worker.now(), "REQUEST_EXPIRED")
    ctx.check_expiry()
    if ctx.worker.stopping():
        raise UiaExecutionError("WORKER_STOPPING")
    if not (detail_save and ctx.intent == "DETAIL_SAVE_INTENT_RECORDED"):
        ctx.mark_submit_intent(item_id=item.get("item_id") if ctx.version != 1 else None, detail_save=detail_save)
    port.click(tree, confirm)
    clicked = ctx.worker.now().isoformat()
    if ctx.version == 5:
        output = ctx.outputs[ctx.index]
        if detail_save:
            output.update(detail_save_clicked=True, detail_save_clicked_at=clicked)
        else:
            output.update(action_confirm_clicked=True, action_clicked_at=clicked)
            ctx.record_phase("ACTION_CLICKED", "SUBMIT_CLICKED", clicked_at=clicked)
    elif ctx.version == 4:
        ctx.outputs[ctx.index].update(submit_attempted=True, submit_clicked_at=clicked)
        ctx.record_phase("SUBMIT_CLICKED", "SUBMIT_CLICKED")


def _evidence(ctx, card):
    return dict(actual_price=format(card.price, ".2f"), actual_inventory=card.inventory,
                actual_status=card.status, readback_observed_at=ctx.worker.now().isoformat())


def _price_result(outcome):
    known = outcome != "SIDE_EFFECT_UNKNOWN"
    return dict(status=outcome, side_effect_state=outcome if known else "UNKNOWN",
                run_success_flag=True if known else None,
                business_operation_completed=(outcome == "VERIFIED") if known else None)


def _at_target(item, card):
    return (card.status == item["target_status"]
            and (item.get("target_inventory") is None or card.inventory == item["target_inventory"])
            and (item.get("target_price") is None or card.price == _number(item["target_price"])))


def _reconcile(ctx, item, card):
    evidence = _evidence(ctx, card)
    if ctx.version != 5:
        result = "SIDE_EFFECT_UNKNOWN"
        if card.price == _number(item["target_price"]):
            result = "VERIFIED"
        elif card.price == _number(item["expected_old_price"]):
            result = "NOT_APPLIED"
        return {**_price_result(result), **evidence}

    action = item["action_type"]
    if _at_target(item, card):
        outcome = "VERIFIED"
    elif (card.status == item["expected_old_status"] and action != "set_online"
          and (item.get("expected_old_inventory") is None or card.inventory == item["expected_old_inventory"])):
        outcome = "NOT_APPLIED"
    else:
        # SET_ONLINE can have a saved detail edit without a listing change.
        # The signed reconcile item contains no pre-edit price or inventory.
        outcome = "NEEDS_RECONCILIATION"
    effect = "UNKNOWN" if outcome == "NEEDS_RECONCILIATION" else outcome
    return dict(operation_result=outcome, detail_effect_state=effect if action != "set_offline" else "NOT_STARTED",
                listing_effect_state=effect, **evidence)


class MayiUiaWriteExecutor:
    def __init__(self, port_factory: Callable[[], MayiUiaWritePort]):
        self.port_factory = port_factory

    def __call__(self, ctx, item):
        reconcile = ctx.request["execution_mode"] == "RECONCILE"
        try:
            port = self.port_factory()
            try:
                # A fresh home anchor also resets a WAIT_ABANDONED desktop.
                port.prepare_home(abandoned=ctx.abandoned)
                return self._run(ctx, item, port, reconcile)
            except (UiaReadError, UiaExecutionError) as exc:
                if str(exc) != "UIA_LOGIN_VERIFICATION_REQUIRED" or ctx.intent:
                    raise
                ctx.wait_for_login_verification(port.check_home_ready)
                return self._run(ctx, item, port, reconcile)
        except Exception as exc:
            code = str(exc) if isinstance(exc, (UiaReadError, UiaExecutionError)) else "MAYI_UI_UNAVAILABLE"
            if not reconcile:
                raise UiaExecutionError(code) from None
            if ctx.version == 5:
                return dict(operation_result="NEEDS_RECONCILIATION", detail_effect_state="UNKNOWN",
                            listing_effect_state="UNKNOWN", error_code=code)
            return dict(**_price_result("SIDE_EFFECT_UNKNOWN"), error_code=code)

    def _run(self, ctx, item, port, reconcile):
        card = _locate(port, item)
        if reconcile:
            return _reconcile(ctx, item, card)
        if ctx.version != 5:
            target = _number(item["target_price"])
            _require(target > 0, "MAYI_INVALID_PRICE")
            _require(card.price == _number(item["expected_old_price"]) and card.price != target,
                     "MAYI_OLD_PRICE_MISMATCH")
            if ctx.version == 4:
                ctx.outputs[ctx.index].update(preflight_price=format(card.price, ".2f"),
                                              preflight_observed_at=ctx.worker.now().isoformat(),
                                              execution_ordinal=ctx.index + 1)
            _submit(ctx, port, item, card, "price", {"price": target})
            after = _locate(port, item)
            _require(after.price == target and after.status == card.status, "MAYI_PRICE_READBACK_MISMATCH")
            return {**_price_result("VERIFIED"), **_evidence(ctx, after)}

        action = item["action_type"]
        gate = _one(g for g in ctx.request["gate_summary"]["items"] if g["operation_id"] == item["operation_id"])
        if gate["decision"] == "ALREADY_APPLIED":
            _require(_at_target(item, card), "MAYI_GATE_DRIFT")
            return dict(operation_result="ALREADY_APPLIED", **_evidence(ctx, card))
        _require(not ctx.request.get("emergency_authorization"), "MAYI_EMERGENCY_FENCE_REQUIRED")
        _require(card.status == item["expected_old_status"], "MAYI_OLD_STATUS_MISMATCH")
        if item.get("expected_old_inventory") is not None:
            _require(card.inventory == item["expected_old_inventory"], "MAYI_OLD_INVENTORY_MISMATCH")
        if action == "update_exposure" and _at_target(item, card):
            return dict(operation_result="ALREADY_APPLIED", **_evidence(ctx, card))
        output = ctx.outputs[ctx.index]
        output.update(observed_price_before_action=format(card.price, ".2f"), observed_inventory_before_action=card.inventory)
        if action == "set_online":
            changes = []
            if item.get("target_price") is not None and _number(item["target_price"]) != card.price:
                changes.append(("price", _number(item["target_price"])))
            if item.get("target_inventory") is not None and item["target_inventory"] != card.inventory:
                changes.append(("inventory", item["target_inventory"]))
            if changes:
                # Mayi's full '编辑商品' form disables the supply-price EditControl (chevron sub-flow),
                # so dual-field detail updates apply the verified card dialogs sequentially under one
                # durable DETAIL_SAVE_INTENT_RECORDED boundary without ever opening '上架' on partial drift.
                for operation, target_value in changes:
                    _submit(ctx, port, item, card, operation, {operation: target_value}, detail_save=True)
                    after = _locate(port, item)
                    expected_price = target_value if operation == "price" else card.price
                    expected_inventory = target_value if operation == "inventory" else card.inventory
                    _require(
                        after.status == "offline"
                        and after.price == expected_price
                        and after.inventory == expected_inventory,
                        "MAYI_DETAIL_READBACK_MISMATCH",
                    )
                    card = after
                output.update(
                    detail_effect_state="VERIFIED",
                    observed_price_after_detail_save=format(card.price, ".2f"),
                    observed_inventory_after_detail_save=card.inventory,
                )
        if action == "update_exposure":
            _submit(ctx, port, item, card, "inventory", {"inventory": item["target_inventory"]})
        else:
            _submit(ctx, port, item, card, "上架" if action == "set_online" else "下架", {})
        after = _locate(port, item)
        _require(_at_target(item, after), "MAYI_ACTION_READBACK_MISMATCH")
        result = dict(operation_result="VERIFIED", listing_effect_state="VERIFIED", **_evidence(ctx, after))
        if action == "update_exposure":
            validate_exposure_readback(item, result)
            result["detail_effect_state"] = "VERIFIED"
        return result


def register_mayi_uia_handlers(registry, port_factory, *, enabled_actions=()):
    enabled = {action.upper() for action in enabled_actions}
    _require(enabled.issubset(ACTIONS), "MAYI_UNSUPPORTED_ACTION")
    handler = MayiUiaWriteExecutor(port_factory)
    for action in ACTIONS:
        registry.register(PLATFORM, action, handler)
        key = PLATFORM, action
        if action in enabled:
            registry.enabled_actions.add(key)
        else:
            registry.enabled_actions.discard(key)


class LiveMayiUiaWritePort:
    """Windows-only port. The Worker owns the desktop mutex for its lifetime."""

    def __init__(self, *, uri_file=None, credentials=None):
        _require(os.name == "nt", "MAYI_WINDOWS_REQUIRED")
        import uiautomation as sdk
        from app.adapters.mayi_huatuan_windows_uia import WindowsOrderUiaPort

        class EmployeePort(WindowsOrderUiaPort):
            def _ui_state_reason(self, nodes, *, ignore_loading=False):
                reason = super()._ui_state_reason(nodes, ignore_loading=ignore_loading)
                if self._awaiting_login and reason == "UIA_LOGIN_VERIFICATION_REQUIRED":
                    # Transfer polling to the Worker's durable login phase immediately.
                    raise UiaReadError(reason)
                return reason

        sdk.Logger.SetLogFile("")
        self.driver = EmployeePort(sdk, uri_file=uri_file, credentials=credentials)
        self._controls = []

    def prepare_home(self, *, abandoned):
        driver = self.driver
        try:
            nodes = driver._refresh()
        except UiaReadError as exc:
            if exc.code != "WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE":
                raise
        else:
            # Re-enter through the native capsule if a crashed or cleanly aborted
            # writer left a recognised Mayi write dialog or the edit form open over
            # the footer. Any unmodeled dialog still fails with MAYI_UNEXPECTED_DIALOG.
            active = driver._active_nodes(nodes)
            dialog = any("van-dialog" in n.control.ClassName.split() for n in active)
            if dialog:
                driver._activate()
                view = self.snapshot()
                body = view.children(_one(view.dialogs))
                labels = [view.name(i) for i in view.text_nodes(body)]
                recognised = (
                    labels[:1] in (["修改价格"], ["修改库存"])
                    and {"当前商品:", "当前等级:"}.issubset(labels)
                )
                recognised |= (
                    len(labels) == 4
                    and labels[0] == "提示"
                    and bool(re.fullmatch(r"您确定[上下]架【[ABCDEO]级 [^【】]+】吗？", labels[1]))
                )
                _require(recognised and labels[-2:] == ["取消", "确认"], "MAYI_UNEXPECTED_DIALOG")
            on_edit_page = (
                any(n.name == "编辑商品" for n in nodes)
                and {"供货价格", "商品库存", "选择商品"}.issubset(n.name for n in active)
            )
            if dialog or on_edit_page:
                driver._activate()
                driver._reenter_miniapp()
                nodes = driver._refresh()
            elif abandoned:
                driver._activate()
            self._no_popup(nodes)
        driver.open_home_read_only()
        _require(self.check_home_ready(), "MAYI_HOME_UNCONFIRMED")

    def check_home_ready(self):
        driver = self.driver
        try:
            nodes = driver._refresh()
            driver._require_foreground()
            self._no_popup(nodes)
            labels = {n.name for n in driver._active_nodes(nodes) if n.visible}
            return not driver._ui_state_reason(nodes) and {"今日供应", "明日备货"} <= labels
        except UiaReadError as exc:
            if exc.code in {"UIA_LOGIN_VERIFICATION_REQUIRED", "WINDOWS_UIA_FOCUS_CHANGED"}:
                return False
            raise

    def _no_popup(self, nodes):
        for n in self.driver._active_nodes(nodes):
            if n.visible:
                _require(n.kind not in {"WindowControl", "MenuControl"} and
                         not {"van-popup", "van-overlay", "van-dialog"}.intersection(n.control.ClassName.split()),
                         "MAYI_UNEXPECTED_DIALOG")

    def open_list(self, status):
        self.driver._require_foreground()
        self._no_popup(self.driver._refresh())
        self.driver.open_listing_page_read_only("online" if status == "online" else "waiting")

    def snapshot(self):
        driver = self.driver
        nodes = driver._refresh()
        driver._require_foreground()
        driver._raise_read_ui_state(nodes)
        active = {id(node) for node in driver._active_nodes(nodes)}
        records, parents = [], []
        for node in nodes:
            del parents[node.depth:]
            value = None
            if id(node) in active and node.kind == "EditControl" and not node.control.IsPassword:
                pattern = node.control.GetValuePattern()
                value = pattern.Value if pattern else None
            records.append(dict(depth=node.depth, parent=parents[-1] if parents else None,
                                control_type=node.kind, class_name=node.control.ClassName, name=node.name,
                                rect=list(node.rect), value=value, is_enabled=node.control.IsEnabled))
            parents.append(len(records) - 1)
        self._controls = nodes
        return Tree(records)

    @staticmethod
    def _active_signature(view):
        return [
            (n["control_type"], n["name"], n["class_name"], n["value"], n["is_enabled"])
            for i in view.active
            for n in (view.nodes[i],)
            if n["control_type"] in {"TextControl", "EditControl", "ButtonControl"}
            or "van-dialog" in n["class_name"].split()
            or "van-popup" in n["class_name"].split()
        ]

    @staticmethod
    def _target_key(view, node):
        n = view.nodes[node]
        return (n["control_type"], n["class_name"], n["name"], n["value"], n["is_enabled"])

    @staticmethod
    def _rebind_node(view, key, ordinal, expected_count):
        matches = [
            i for i in view.active
            if (view.nodes[i]["control_type"], view.nodes[i]["class_name"], view.nodes[i]["name"]) == key
        ]
        _require(len(matches) == expected_count, "MAYI_UI_CHANGED")
        return matches[ordinal]

    def _settle_target(self, tree, node, key, ordinal, expected_count, original):
        prev_rect = tree.nodes[node]["rect"]
        for _ in range(6):
            self.driver.sleeper(0.15)
            fresh = self.snapshot()
            _require(self._active_signature(fresh) == original, "MAYI_UI_CHANGED")
            node = self._rebind_node(fresh, key, ordinal, expected_count)
            rect = fresh.nodes[node]["rect"]
            if rect == prev_rect:
                return fresh, node
            prev_rect = rect
            tree = fresh
        raise UiaExecutionError("MAYI_UI_CHANGED")

    def _settle_transition(self):
        def layout(view):
            return [
                (n["control_type"], n["name"], n["class_name"], n["rect"])
                for i in view.active
                for n in (view.nodes[i],)
                if n["control_type"] in {"ButtonControl", "EditControl"}
            ]

        prev = self.snapshot()
        prev_sig, prev_layout = self._active_signature(prev), layout(prev)
        for _ in range(8):
            self.driver.sleeper(0.15)
            fresh = self.snapshot()
            sig, cur_layout = self._active_signature(fresh), layout(fresh)
            if sig == prev_sig and cur_layout == prev_layout:
                return
            prev_sig, prev_layout = sig, cur_layout

    def guard(self, tree, node):
        # Reject a semantically changed active page, moved/disabled/occluded
        # target, or lost foreground window. Ignore inactive background frames
        # and lazy-loaded image jitter outside the target control.
        fresh = self.snapshot()
        _require(self._active_signature(fresh) == self._active_signature(tree), "MAYI_UI_CHANGED")
        _require(node < len(fresh.nodes), "MAYI_UI_CHANGED")
        _require(
            self._target_key(fresh, node) == self._target_key(tree, node)
            and fresh.nodes[node]["rect"] == tree.nodes[node]["rect"],
            "MAYI_UI_CHANGED",
        )
        target = self._controls[node]
        _require(target.visible and target.control.IsEnabled, "MAYI_TARGET_UNAVAILABLE")
        x, y = map(int, target.center)
        sdk = self.driver.sdk
        hit = sdk.ControlFromPoint(x, y)
        _require(hit is not None, "MAYI_TARGET_OCCLUDED")
        # In WeChat WMPF, ControlFromPoint commonly resolves to an ancestor host
        # container (e.g. DocumentControl 'AppIndex' above Page-Frame) inside the
        # Mayi window. Walk all ancestors up to fresh.nodes[0] (the Mayi window);
        # external windows and sibling overlays inside Mayi still fail occlusion.
        ancestors = []
        idx = node
        while idx is not None:
            ancestors.append(self._controls[idx].control)
            idx = fresh.nodes[idx]["parent"]
        matched = any(sdk.ControlsAreSame(hit, anc) for anc in ancestors)
        if not matched:
            cursor = hit
            for _ in range(20):
                cursor = cursor.GetParentControl()
                if cursor is None:
                    break
                if sdk.ControlsAreSame(cursor, target.control):
                    matched = True
                    break
        _require(matched, "MAYI_TARGET_OCCLUDED")
        self.driver._require_foreground()

    def click(self, tree, node):
        if not tree.dialogs and tree.kind(node) == "TextControl":
            tree, node = self._reveal_card_control(tree, node)
        self.guard(tree, node)
        self._controls[node].control.Click(simulateMove=False, waitTime=0)
        # Transitions are asynchronous. Observe only, never repeat the click.
        closing = tree.name(node) in {"确认", "确定", "取消"}
        for _ in range(50):
            nodes = self.driver._refresh()
            self.driver._require_foreground()
            active = self.driver._active_nodes(nodes)
            modal = any("van-dialog" in n.control.ClassName.split() for n in active)
            editing = any(n.name == "供货价格" for n in active)
            if closing and not modal and not editing and any(n.name == "商品名称搜索" for n in active):
                self._settle_transition()
                return
            if not closing and (modal or editing):
                self._settle_transition()
                return
            self.driver.sleeper(0.1)
        raise UiaExecutionError("MAYI_TRANSITION_UNCONFIRMED")

    def _reveal_card_control(self, tree, node):
        # Materialising the list restores HOME. A unique target may still be
        # below the viewport. Scroll while active semantic controls stay stable,
        # then wait for smooth-scroll deceleration to settle before guard().
        scroll = _one(i for i in tree.active if tree.has_class(i, "scroll"))
        original = self._active_signature(tree)
        key = (tree.nodes[node]["control_type"], tree.nodes[node]["class_name"], tree.nodes[node]["name"])
        matches = [
            i for i in tree.active
            if (tree.nodes[i]["control_type"], tree.nodes[i]["class_name"], tree.nodes[i]["name"]) == key
        ]
        _require(node in matches, "MAYI_UI_CHANGED")
        ordinal, expected_count = matches.index(node), len(matches)
        prev_top = None
        for _ in range(60):
            rect = tree.nodes[node]["rect"]
            viewport = tree.nodes[scroll]["rect"]
            win_bottom = min(viewport[3], tree.nodes[0]["rect"][3])
            comfortably_visible = viewport[1] + 40 <= rect[1] and rect[3] <= win_bottom - 60
            fully_inside = viewport[1] + 4 <= rect[1] and rect[3] <= win_bottom - 8
            at_scroll_end = prev_top is not None and rect[1] == prev_top
            if comfortably_visible or (fully_inside and at_scroll_end):
                return self._settle_target(tree, node, key, ordinal, expected_count, original)
            prev_top = rect[1]
            self.driver.scroll_listing_read_only()
            tree = self.snapshot()
            _require(self._active_signature(tree) == original, "MAYI_UI_CHANGED")
            node = self._rebind_node(tree, key, ordinal, expected_count)
            scroll = _one(i for i in tree.active if tree.has_class(i, "scroll"))
        raise UiaExecutionError("MAYI_TARGET_UNAVAILABLE")

    def fill(self, tree, node, value):
        # ValuePattern addresses the verified edit directly, including fields
        # below the fold in the full edit form. No keyboard or clipboard input.
        fresh = self.snapshot()
        _require(self._active_signature(fresh) == self._active_signature(tree), "MAYI_UI_CHANGED")
        _require(node < len(fresh.nodes) and self._target_key(fresh, node) == self._target_key(tree, node),
                 "MAYI_UI_CHANGED")
        control = self._controls[node].control
        _require(control.ControlTypeName == "EditControl" and control.IsEnabled and not control.IsPassword,
                 "MAYI_INPUT_UNAVAILABLE")
        pattern = control.GetValuePattern()
        _require(pattern and not pattern.IsReadOnly, "MAYI_INPUT_UNAVAILABLE")
        self.driver._require_foreground()
        _require(pattern.SetValue(value), "MAYI_INPUT_UNAVAILABLE")



