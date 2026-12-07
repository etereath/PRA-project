"""Independent Windows UIA order reader, using the public uiautomation SDK.

One disposable read process owns COM and desktop navigation. The existing host
retains the claim, renews its lease and can stop a hung provider call. Only the
qualified Capture crosses that process boundary; raw trees stay in memory.
"""

from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import io
import json
import multiprocessing
import os
import re
import sys
import time
import traceback
from dataclasses import dataclass
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from datetime import date, datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from app.adapters.mayi_huatuan_order import (
    MAYI_HUATUAN_PLATFORM,
    MayiHuatuanOrderPageCapture,
    OrderReadOnlyRequest,
)
from app.adapters.mayi_huatuan_uia import (
    MayiHuatuanCurrentSalesUiaReader,
    OrderUiaSnapshot,
    UiaReadError,
    UiaProductScan,
    _tokens,
    parse_product_list,
    uia_utc_now,
    current_sales_uia_phase,
    UI_STOP_CODES,
    READ_ABORT_CODES,
    READ_RECOVERY_REASONS,
    classify_read_ui,
    safe_read_diagnostics,
    NATIVE_LISTING_EMPTY_MARKERS,
)
from app.services.current_sales_observation import CurrentTradeDaySalesCapture
from app.adapters.uia_sales import ReadFailure
from app.uia_process import DESKTOP_MUTEX, ChildJob, Mutex, activate_window_foreground

SAFE_FAILURE_CODES = frozenset(
    {
        "WINDOWS_UIA_DESKTOP_UNAVAILABLE",
        "WINDOWS_UIA_DESKTOP_LOCK_TIMEOUT",
        "WINDOWS_UIA_STOP_DEADLINE",
        "WINDOWS_UIA_LOGIN_REQUIRED",
        "WINDOWS_UIA_LIST_SCOPE_INVALID",
        "WINDOWS_UIA_LIST_FOCUS_UNAVAILABLE",
        "WINDOWS_UIA_LIST_END_NOT_CONFIRMED",
        "WINDOWS_UIA_LIST_TOP_NOT_CONFIRMED",
        "WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE",
        "WINDOWS_UIA_TARGET_WINDOW_AMBIGUOUS",
        "WINDOWS_UIA_ACTIVATION_FAILED",
        "WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED",
        "WINDOWS_UIA_ACTION_TARGET_AMBIGUOUS",
        "WINDOWS_UIA_DATE_COLUMN_UNAVAILABLE",
        "WINDOWS_UIA_DATE_SELECTION_AMBIGUOUS",
        "WINDOWS_UIA_DATE_SELECTION_LIMIT_EXCEEDED",
        "WINDOWS_UIA_URI_CONFIG_INVALID",
        "WINDOWS_UIA_ORDER_SCROLL_SCOPE_INVALID",
        "WINDOWS_UIA_TREE_LIMIT_EXCEEDED",
        "WINDOWS_UIA_TREE_NOT_STABLE",
        "WINDOWS_UIA_FOCUS_CHANGED",
        "WINDOWS_UIA_FILTERED_ORDERS",
        "WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE",
        "UIA_FROZEN_COVERAGE_UNQUALIFIED",
        "UIA_FROZEN_TARGET_DATE_MISMATCH",
        "UIA_FROZEN_WINDOW_CHANGED",
        "UIA_FROZEN_SUMMARY_CHANGED",
        "UIA_FROZEN_PAGE_NOT_STABLE",
        "UIA_SCROLL_OVERLAP_MISSING",
        "UIA_FROZEN_ROW_CHANGED_DURING_SCAN",
        "WINDOWS_UIA_FROZEN_SCROLL_SCOPE_INVALID",
    }
)


def require_interactive_desktop():
    """Read input-desktop metadata; never switch desktops or unlock Windows."""
    if sys.platform != "win32":
        raise UiaReadError("WINDOWS_UIA_PLATFORM_UNSUPPORTED")
    # OpenInputDesktop can still return the future input desktop of a disconnected
    # session. Require the existing Windows session to be active before input.
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    wts.WTSQuerySessionInformationW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    wts.WTSQuerySessionInformationW.restype = ctypes.c_int
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    state, size = ctypes.c_void_p(), ctypes.c_uint32()
    try:
        if (
            not wts.WTSQuerySessionInformationW(
                None, 0xFFFFFFFF, 8, ctypes.byref(state), ctypes.byref(size)
            )
            or not state.value
            or size.value < ctypes.sizeof(ctypes.c_int)
        ):
            raise UiaReadError("WINDOWS_UIA_DESKTOP_UNAVAILABLE")
        if ctypes.cast(state, ctypes.POINTER(ctypes.c_int)).contents.value != 0:
            raise UiaReadError("WINDOWS_UIA_DESKTOP_UNAVAILABLE")
    finally:
        if state.value:
            wts.WTSFreeMemory(state)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.OpenInputDesktop.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    user32.GetUserObjectInformationW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    desktop = user32.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    if not desktop:
        raise UiaReadError("WINDOWS_UIA_DESKTOP_UNAVAILABLE")
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = ctypes.c_uint32()
        if (
            not user32.GetUserObjectInformationW(
                desktop, 2, name, ctypes.sizeof(name), ctypes.byref(needed)
            )
            or name.value.casefold() != "default"
        ):
            raise UiaReadError("WINDOWS_UIA_DESKTOP_UNAVAILABLE")
    finally:
        user32.CloseDesktop(desktop)


def _validated_uri_file(path):
    if path is None:
        return None
    try:
        uri = Path(path).read_text(encoding="utf-8").strip()
        parsed = urlsplit(uri)
        if (
            parsed.scheme != "weixin"
            or not ((parsed.netloc == "dl" and parsed.path in {"/business/", "/launchbusiness/"})
                    or (parsed.netloc == "launchapplet" and parsed.path == "/"))
            or not parsed.query
            or len(uri) > 8192
        ):
            raise ValueError()
        return uri
    except Exception:
        raise UiaReadError("WINDOWS_UIA_URI_CONFIG_INVALID") from None


@dataclass(frozen=True, slots=True)
class _Node:
    control: object
    depth: int
    name: str
    kind: str
    rect: tuple[float, float, float, float]
    visible: bool

    @property
    def center(self):
        left, top, right, bottom = self.rect
        return (left + right) / 2, (top + bottom) / 2


class WindowsOrderUiaPort:
    """The observed miniapp layout; semantic nodes plus fresh UIA geometry.

    Employee login recovery uses only the configured credential provider.
    There is no goods operation or messaging method.
    Every action locates controls again, and every navigation is read back.
    """

    def __init__(
        self,
        sdk,
        *,
        uri_file=None,
        desktop_check=require_interactive_desktop,
        clock=None,
        sleeper=time.sleep,
        credentials=None,
    ):
        self.sdk = sdk
        self.uri_file = uri_file
        self.desktop_check = desktop_check
        self.clock = clock or uia_utc_now
        self.sleeper = sleeper
        self._window = None
        self.failure_code = None
        self.credentials = credentials
        self._login_attempted = False
        self._login_authenticated = False
        self._awaiting_login = False
        self._source_context = None
        self._uri_opened = False
        self._recovering = False
        self._recovery_attempted = False
        self._miniapp_reentered = False

    def _call(self, operation):
        self.failure_code = None
        try:
            return operation()
        except UiaReadError as exc:
            if _safe_failure(exc.code):
                self.failure_code = exc.code
            raise

    def _refresh(self):
        for attempt in range(3):
            try:
                return self._read_nodes()
            except Exception as exc:
                # UIA_E_ELEMENTNOTAVAILABLE: page navigation invalidated the
                # COM element during traversal. Discard the entire partial tree.
                if getattr(exc, "hresult", None) not in {-2147220991, 0x80040201}:
                    raise
                if attempt == 2:
                    raise UiaReadError("WINDOWS_UIA_TREE_NOT_STABLE") from None
                self.sleeper(0.15)
        raise UiaReadError("WINDOWS_UIA_TREE_NOT_STABLE")

    def _read_nodes(self):
        self.desktop_check()
        windows = [
            control
            for control in self.sdk.GetRootControl().GetChildren()
            if control.Name == MAYI_HUATUAN_PLATFORM
            and control.ControlTypeName == "WindowControl"
        ]
        if not windows:
            raise UiaReadError("WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE")
        if len(windows) != 1:
            raise UiaReadError("WINDOWS_UIA_TARGET_WINDOW_AMBIGUOUS")
        self._window = windows[0]
        result, stack = [], [(self._window, 0)]
        while stack:
            control, depth = stack.pop()
            if len(result) >= 7000 or depth > 60:
                raise UiaReadError("WINDOWS_UIA_TREE_LIMIT_EXCEEDED")
            rect = control.BoundingRectangle
            bounds = (rect.left, rect.top, rect.right, rect.bottom)
            result.append(
                _Node(
                    control,
                    depth,
                    control.Name,
                    control.ControlTypeName,
                    bounds,
                    not control.IsOffscreen
                    and rect.right > rect.left
                    and rect.bottom > rect.top,
                )
            )
            stack.extend(
                (child, depth + 1) for child in reversed(control.GetChildren())
            )
        self.desktop_check()
        reason = self._ui_state_reason(result)
        if reason in UI_STOP_CODES and not (reason == "UIA_LOGIN_VERIFICATION_REQUIRED" and self._awaiting_login):
            raise UiaReadError(reason)
        try:
            active_tokens = _tokens(self._tree(result))
        except UiaReadError:
            active_tokens = []
        if {"请输入您的密码", "当前登录：供应商主账号", "当前登录：员工账号"}.intersection(active_tokens) and self.credentials is None:
            raise UiaReadError("WINDOWS_UIA_LOGIN_REQUIRED")
        return result

    @staticmethod
    def _tree(nodes):
        lines = []
        for i, node in enumerate(nodes):
            label = {"DocumentControl": "文档", "TextControl": "文本"}.get(
                node.kind, "组"
            )
            # UIA Value/TextPattern can retain whole pages and URLs: use Name only.
            name = node.name.replace("\r", " ").replace("\n", " ")
            if node.kind == "DocumentControl" and name == "Page-Frame":
                name += " ID: public-uia"
            lines.append("\t" * node.depth + f"{i} {label} {name}")
        return "\n".join(lines)

    def observe_order_page(self):
        return self._call(self._observe_order_page)

    def _observe_order_page(self):
        nodes = self._refresh()
        self._raise_read_ui_state(nodes)
        self._require_unfiltered_orders(nodes)
        return OrderUiaSnapshot(self._tree(nodes), self.clock())

    def observe_home_page(self):
        return self._call(self._observe_page)

    def observe_frozen_sales_page(self):
        return self._call(self._observe_page)

    def _observe_page(self):
        nodes = self._refresh()
        self._raise_read_ui_state(nodes)
        observed = self.clock()
        context = self._source_context
        if context and context.get("page") == "today":
            context = self._supply_context(nodes, context["selected_date"], observed)
        elif context:
            if context.get("page") in {"online", "waiting"}:
                self._require_empty_search(nodes, "商品名称搜索")
            context = {**context, "observed_at": observed.isoformat()}
        return OrderUiaSnapshot(self._tree(nodes), observed, context)

    @staticmethod
    def _active_nodes(nodes):
        frames = [i for i, node in enumerate(nodes) if node.kind == "DocumentControl" and node.name == "Page-Frame"]
        if not frames:
            raise UiaReadError("WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")
        start = frames[-1]
        end = next((i for i in range(start + 1, len(nodes)) if nodes[i].depth <= nodes[start].depth), len(nodes))
        return nodes[start + 1:end]

    def _ui_state_reason(self, nodes, *, ignore_loading=False):
        try:
            active = self._active_nodes(nodes)
        except UiaReadError:
            active = nodes
        labels = [n.name for n in active if n.visible and n.kind == "TextControl"]
        # Native modal/toast text can be outside Page-Frame. Include visible
        # shell text, but never resurrect a retained document's old warnings.
        document_depth = None
        for node in nodes:
            if document_depth is not None and node.depth <= document_depth:
                document_depth = None
            if node.kind == "DocumentControl" and node.name == "Page-Frame":
                document_depth = node.depth
            elif document_depth is None and node.visible and node.kind == "TextControl":
                labels.append(node.name)
        return classify_read_ui(label for label in labels
                                if not (ignore_loading and label.strip().startswith("加载中")))

    def _raise_read_ui_state(self, nodes):
        reason = self._ui_state_reason(nodes)
        if reason:
            raise UiaReadError(reason)

    def _wait(self, predicate):
        reason = ""
        for _ in range(30):
            nodes = self._refresh()
            reason = self._ui_state_reason(nodes)
            if (reason == "UIA_NETWORK_OR_LOAD_ERROR"
                    and self._ui_state_reason(nodes, ignore_loading=True) == reason):
                # A disappearing failed-request toast must not qualify the
                # empty page left behind. Normal loading still only waits.
                raise UiaReadError(reason)
            try:
                if predicate(nodes, _tokens(self._tree(nodes))):
                    return nodes
            except UiaReadError:
                pass
            self.sleeper(0.15)
        raise UiaReadError(reason or "WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")

    def _supply_context(self, nodes, target, observed):
        frames = [i for i, n in enumerate(nodes) if n.kind == "DocumentControl" and n.name == "Page-Frame"]
        candidates = []
        for index, start in enumerate(frames):
            end = frames[index + 1] if index + 1 < len(frames) else len(nodes)
            texts = [n.name for n in nodes[start + 1:end] if n.kind == "TextControl"]
            if "销售量(扎)" in texts and "商品列表" in texts:
                candidates.append(texts)
        texts = self._one(candidates)
        dates = [text for text in texts if re.fullmatch(r"20\d\d-\d\d-\d\d", text)]
        if dates != [target] or texts.count("销售量(扎)") != 1:
            raise UiaReadError("WINDOWS_UIA_DATE_SELECTION_AMBIGUOUS")
        index = texts.index("销售量(扎)")
        quantity = texts[index + 1] if index + 1 < len(texts) else ""
        if not re.fullmatch(r"[0-9]+", quantity):
            raise UiaReadError("UIA_TODAY_SUPPLY_TOTAL_MISMATCH")
        bound = {"selected_date": target, "total_quantity": quantity, "unit": "扎"}
        return {**bound, "page": "today", "layout": "mayi-native-supply-v1", "observed_at": observed.isoformat(),
                "parent_content_sha256": hashlib.sha256(json.dumps(bound, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()}

    def _require_unfiltered_orders(self, nodes):
        try:
            tokens = _tokens(self._tree(nodes))
        except UiaReadError:
            return  # A picker or unfinished document is rejected by the Reader.
        if "选择日期" not in tokens:
            return
        if "订单号搜索" in tokens:
            self._require_empty_search(nodes, "订单号搜索")
            return
        frames = [
            i
            for i, node in enumerate(nodes)
            if node.kind == "DocumentControl" and node.name == "Page-Frame"
        ]
        if not frames:
            raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE")
        start, inputs = frames[-1], []
        for index, node in enumerate(nodes[start + 1 :], start + 1):
            if node.depth <= nodes[start].depth:
                break
            if node.visible and node.kind == "EditControl":
                inputs.append((index, node))
        # Observed native search wrapper contains one editable child in the same
        # rectangle. Its own Value can include provider metadata, not user input.
        if len(inputs) != 2 or tokens.count("订单号搜索") != 1:
            raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE")
        outer_index, outer = inputs[0]
        inner_index, inner = inputs[1]
        if (
            inner_index != outer_index + 1
            or inner.depth != outer.depth + 1
            or inner.rect != outer.rect
        ):
            raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE")
        try:
            value = inner.control.GetValuePattern().Value
        except Exception:
            raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE") from None
        if not isinstance(value, str):
            raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE")
        if value != "":
            raise UiaReadError("WINDOWS_UIA_FILTERED_ORDERS")

    @staticmethod
    def _one(nodes):
        if len(nodes) != 1:
            raise UiaReadError("WINDOWS_UIA_ACTION_TARGET_AMBIGUOUS")
        return nodes[0]

    def _activate(self):
        self._refresh()
        handle = self._window.NativeWindowHandle
        self._window.SetActive(waitTime=0)
        if self.sdk.GetForegroundWindow() != handle:
            self.desktop_check()
            self._window.SwitchToThisWindow(waitTime=0)
        if self.sdk.GetForegroundWindow() != handle:
            self.desktop_check()
            activate_window_foreground(handle)
        for _ in range(10):
            self.desktop_check()
            if self.sdk.GetForegroundWindow() == handle:
                self._refresh()
                if self._window.NativeWindowHandle == handle:
                    self._require_foreground()
                    return
                break
            self.sleeper(0.1)
        raise UiaReadError("WINDOWS_UIA_ACTIVATION_FAILED")

    def _require_foreground(self):
        self.desktop_check()
        if self.sdk.GetForegroundWindow() != self._window.NativeWindowHandle:
            raise UiaReadError("WINDOWS_UIA_FOCUS_CHANGED")

    def _click(self, name, *, footer=False):
        nodes = self._refresh()
        window_rect = nodes[0].rect
        if name == "登录":
            # The observed login button contains another TextControl with the
            # same name. Select the unique real button in the active frame.
            nodes = [node for node in self._active_nodes(nodes) if node.kind == "ButtonControl"]
        if not footer and name not in {"确认", "确定", "员工", "员工登录", "登录"}:
            nodes = self._active_nodes(nodes)
        if not footer and name in {"今日供应", "明日备货"}:
            buttons = [node for node in nodes if node.visible and node.name == name and node.kind == "ButtonControl"]
            if buttons:
                nodes = buttons
        target = self._one(
            [
                node
                for node in nodes
                if node.visible
                and node.name == name
                and (
                    not footer
                    or node.center[1]
                    > window_rect[1] + 0.85 * (window_rect[3] - window_rect[1])
                )
            ]
        )
        self._require_foreground()
        target.control.Click(simulateMove=False, waitTime=0)
        self._refresh()

    def _wait_page(self, *, orders):
        for _ in range(40):
            snapshot = self.observe_order_page()
            try:
                tokens = _tokens(snapshot.tree)
            except UiaReadError:
                tokens = []
            if "请输入您的密码" in tokens:
                raise UiaReadError("WINDOWS_UIA_LOGIN_REQUIRED")
            ready = "选择日期" in tokens if orders else "今日供应" in tokens
            if ready:
                return
            self.sleeper(0.2)
        raise UiaReadError("WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")

    def _picker_value(self, pattern):
        nodes = self._refresh()
        header = self._one([n for n in nodes if n.visible and n.name == "选择器"])
        confirm = self._one([n for n in nodes if n.visible and n.name == "确认"])
        center_y = (header.rect[3] + confirm.rect[1]) / 2
        values = [
            n
            for n in nodes
            if n.visible
            and re.fullmatch(pattern, n.name)
            and header.rect[3] < n.center[1] < confirm.rect[1]
        ]
        if not values:
            raise UiaReadError("WINDOWS_UIA_DATE_COLUMN_UNAVAILABLE")
        values.sort(key=lambda n: abs(n.center[1] - center_y))
        if (
            len(values) > 1
            and abs(
                abs(values[0].center[1] - center_y)
                - abs(values[1].center[1] - center_y)
            )
            < 1
        ):
            raise UiaReadError("WINDOWS_UIA_DATE_SELECTION_AMBIGUOUS")
        return values[0], int(values[0].name[:-1]), center_y, values

    def _select_column(self, wanted, pattern):
        previous = None
        unchanged = 0
        for _ in range(80):
            node, current, center_y, values = self._picker_value(pattern)
            if current == wanted:
                return
            unchanged = unchanged + 1 if current == previous else 0
            if unchanged >= 3:
                raise UiaReadError("WINDOWS_UIA_DATE_SELECTION_NOT_MOVING")
            previous = current
            targets = [n for n in values if int(n.name[:-1]) == wanted
                       and abs(n.center[0] - node.center[0]) < (node.rect[2] - node.rect[0]) / 2]
            if targets:
                target = self._one(targets)
                self._require_foreground()
                target.control.Click(simulateMove=False, waitTime=0)
                self.sleeper(0.35)
                # A tap can select a visible neighbour without recentering the
                # wheel. The authoritative check is the date on the reopened
                # list after Confirm, below in _select_date.
                return
            self._require_foreground()
            self.sdk.MoveTo(int(node.center[0]), int(center_y), moveSpeed=0, waitTime=0)
            self._require_foreground()
            # Public SDK mouse_event wraps Win32; small deltas preserve fine control.
            self.sdk.mouse_event(
                self.sdk.MouseEventFlag.Wheel, 0, 0, -30 if wanted > current else 30, 0
            )
            self.sleeper(0.35)
            self._refresh()
        raise UiaReadError("WINDOWS_UIA_DATE_SELECTION_LIMIT_EXCEEDED")

    def open_order_date_read_only(self, target):
        return self._call(lambda: self._open_order_date_read_only(target))

    def open_home_read_only(self):
        self._source_context = None
        return self._call(self._open_home_read_only)

    def _open_home_read_only(self):
        try:
            self._refresh()
        except UiaReadError as exc:
            if (
                str(exc) != "WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE"
                or self.uri_file is None
                or self._uri_opened or self._recovering
            ):
                raise
            # A configured business URI can only open the miniapp; authentication
            # is reused or explicitly fails. Never print or send this URI to IPC.
            self.desktop_check()
            uri = _validated_uri_file(self.uri_file)
            self._uri_opened = True
            os.startfile(uri)
            # Same bounded launch readiness as the original 20-second flow.
            # This waits for the one launch, never launches again.
            for _ in range(40):
                self.sleeper(0.5)
                try:
                    self._refresh()
                    break
                except UiaReadError as pending:
                    if pending.code != "WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE":
                        raise
            else:
                raise UiaReadError("WINDOWS_UIA_LAUNCH_TIMEOUT") from None
        self._activate()
        nodes = self._refresh()
        labels = {n.name for n in nodes if n.visible}
        if {"选择器", "取消", "确认"}.issubset(labels):
            # A failed prior read may leave the date modal above its retained
            # document. Only dismiss the recognised three-column date picker.
            for pattern in (r"[0-9]{4}年", r"[0-9]{1,2}月", r"[0-9]{1,2}日"):
                self._picker_value(pattern)
            cancel = self._one([n for n in nodes if n.visible and n.name == "取消"])
            self._require_foreground()
            cancel.control.Click(simulateMove=False, waitTime=0)
            self._wait(lambda ns, ts: not any(n.visible and n.name == "选择器" for n in ns))
        self._login()
        for _ in range(4):
            nodes = self._refresh()
            tokens = _tokens(self._tree(nodes))
            if "今日供应" in tokens and "明日备货" in tokens:
                return
            active = self._active_nodes(nodes)
            if (any(n.name == "首页" and n.visible for n in active)
                    or "选择日期" in tokens or "商品名称搜索" in tokens):
                self._click("首页", footer=True)
                self._wait(lambda ns, ts: "今日供应" in ts and "明日备货" in ts)
                return
            frames = [i for i, n in enumerate(nodes) if n.kind == "DocumentControl" and n.name == "Page-Frame"]
            glyphs = [n for n in active if n.visible and n.name in {"返回", "\ue668"}]
            if glyphs:
                back = self._one(glyphs)
            else:
                header = nodes[max(0, frames[-1] - 10):frames[-1]]
                titles = [n for n in header if n.kind == "TextControl" and n.name in {"供应列表", "明日备货", "今日供应"}]
                title = self._one(titles)
                left, top, right, bottom = nodes[0].rect
                back = self._one([n for n in header if n.kind == "ImageControl" and n.visible
                                  and left <= n.center[0] < title.rect[0]
                                  and top <= n.center[1] < top + .2 * (bottom - top)])
            self._require_foreground()
            back.control.Click(simulateMove=False, waitTime=0)
            before = len(frames)
            self._wait(lambda ns, ts: ("今日供应" in ts and "明日备货" in ts) or
                       sum(n.kind == "DocumentControl" and n.name == "Page-Frame" for n in ns) < before)
        raise UiaReadError("WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")

    def recover_read_only_page(self, *, page, target=None, reason, should_continue):
        """One local re-entry, no URI restart, goods action or guessed control."""
        if (self._recovery_attempted or reason not in READ_RECOVERY_REASONS
                or page not in {"home", "frozen", "today", "online", "waiting", "orders"}
                or (page in {"today", "orders"} and type(target) is not date)):
            raise UiaReadError("WINDOWS_UIA_RECOVERY_NOT_ALLOWED")
        self._recovery_attempted = True
        previous_check = self.desktop_check
        def recovery_check():
            previous_check()
            if not should_continue():
                raise UiaReadError("UIA_READER_TIME_BUDGET_EXCEEDED")
        self.desktop_check = recovery_check
        self._recovering = True
        try:
            self.desktop_check()
            self._refresh()  # Terminal UI states fail before any recovery input.
            self._require_foreground()
            if page == "orders":
                return self._call(lambda: self._open_order_date_read_only(target))
            if page == "today":
                return self._call(lambda: self.open_today_supply_read_only(target))
            if page in {"online", "waiting"}:
                self._source_context = None
                return self.open_listing_page_read_only(page)
            self.open_home_read_only()
            if page == "frozen":
                self.open_frozen_sales_read_only()
        finally:
            self._recovering = False
            self.desktop_check = previous_check

    def _login(self):
        nodes = self._refresh()
        texts = _tokens(self._tree(nodes))
        if any(n.visible and n.kind == "ButtonControl" and n.name == "登录供应商端" for n in self._active_nodes(nodes)):
            self._employee_login(nodes)
            return
        if "今日供应" in texts and "明日备货" in texts:
            return
        welcome = {"欢迎使用蚂蚁花团供应商端", "欢迎使用蚂蚁花团供应商员工端"}
        if not welcome.intersection(texts):
            return
        if self._login_attempted or self.credentials is None:
            raise UiaReadError("WINDOWS_UIA_LOGIN_REQUIRED")
        self._login_attempted = True
        if "欢迎使用蚂蚁花团供应商员工端" not in texts:
            nodes = self._active_nodes(nodes)
            label = self._one([n.name for n in nodes if n.name in {"员工", "员工登录"}])
            self._click(label)
            self._wait(lambda ns, ts: "欢迎使用蚂蚁花团供应商员工端" in ts)
        secret = self.credentials()
        try:
            for index, value in enumerate((secret.account, secret.password)):
                field = self._login_fields()[index]
                self._require_foreground()
                field.GetValuePattern().SetValue(value)
                if index == 0 and field.GetValuePattern().Value != value:
                    raise UiaReadError("WINDOWS_UIA_LOGIN_REQUIRED")
            self._click("登录")
            self._wait(lambda ns, ts: "今日供应" in ts and "明日备货" in ts)
            self._login_authenticated = True
        finally:
            # The credential DTO is frozen; discard all references, never log it.
            secret = None

    def _employee_login(self, nodes):
        if self._login_attempted or self.credentials is None:
            raise UiaReadError("WINDOWS_UIA_LOGIN_REQUIRED")
        self._login_attempted = True
        def mode(active):
            return self._one([n.name for n in active if n.visible and n.kind == "TextControl"
                              and n.name in {"当前登录：供应商主账号", "当前登录：员工账号"}])

        def form():
            active = [n for n in self._active_nodes(self._refresh()) if n.visible]
            if mode(active) != "当前登录：员工账号":
                raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
            button = self._one([n.control for n in active if n.kind == "ButtonControl" and n.name == "登录供应商端"])
            return active, button

        def field(active, label, password):
            index = self._one([i for i, n in enumerate(active) if n.kind == "TextControl" and n.name == label])
            depth = active[index].depth
            for pos in range(index - 1, -1, -1):
                node = active[pos]
                if node.depth >= depth:
                    continue
                depth = node.depth
                if node.kind == "EditControl":
                    break
            else:
                raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
            children = [c for c in node.control.GetChildren() if c.ControlTypeName == "EditControl"]
            edit = self._one(children) if children else node.control
            pattern = edit.GetValuePattern()
            if not edit.IsEnabled or bool(edit.IsPassword) != password or pattern is None or pattern.IsReadOnly:
                raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
            return pattern

        if mode(self._active_nodes(nodes)) == "当前登录：供应商主账号":
            self._click("员工账号")
            self._wait(lambda ns, ts: "当前登录：员工账号" in ts)
        active, _ = form()
        field(active, "请输入登录手机号", False)
        field(active, "请输入登录密码", True)
        self._require_foreground()
        secret = self.credentials()
        try:
            for label, private, value in (("请输入登录手机号", False, secret.account), ("请输入登录密码", True, secret.password)):
                active, _ = form()
                pattern = field(active, label, private)
                self._require_foreground()
                if not pattern.SetValue(value):
                    raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
        finally:
            secret = None
        _, button = form()
        self._require_foreground()
        if not button.IsEnabled:
            raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
        button.Click(simulateMove=False, waitTime=0)
        self._awaiting_login = True
        verification = False
        try:
            for _ in range(300):
                try:
                    self._require_foreground()
                except UiaReadError as exc:
                    if not verification or exc.code != "WINDOWS_UIA_FOCUS_CHANGED":
                        raise
                else:
                    nodes = self._refresh()
                    reason = self._ui_state_reason(nodes)
                    verification |= reason == "UIA_LOGIN_VERIFICATION_REQUIRED"
                    if not reason and {"今日供应", "明日备货"}.issubset(_tokens(self._tree(nodes))):
                        self._login_authenticated = True
                        return
                self.sleeper(0.4)
            raise UiaReadError("UIA_LOGIN_VERIFICATION_REQUIRED" if verification else "WINDOWS_UIA_LOGIN_ATTEMPT_FAILED")
        finally:
            self._awaiting_login = False

    def _login_fields(self):
        """Observed employee form, including already-filled placeholder state."""
        active = self._active_nodes(self._refresh())
        title = self._one([n for n in active if n.visible and n.kind == "TextControl"
                           and n.name == "欢迎使用蚂蚁花团供应商员工端"])
        button = self._one([n for n in active if n.visible and n.kind == "ButtonControl" and n.name == "登录"])
        wrappers = []
        for node in active:
            if node.kind != "EditControl" or not node.visible:
                continue
            children = [child for child in node.control.GetChildren() if child.ControlTypeName == "EditControl"]
            if len(children) != 1:
                continue
            rect = children[0].BoundingRectangle
            if ((rect.left, rect.top, rect.right, rect.bottom) != node.rect
                    or not title.rect[3] < node.rect[1] < node.rect[3] < button.rect[1]):
                raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
            wrappers.append((node, children[0]))
        wrappers.sort(key=lambda item: item[0].rect[1])
        if len(wrappers) != 2 or wrappers[0][0].rect[3] >= wrappers[1][0].rect[1]:
            raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
        for (node, field), label in zip(wrappers, ("请输入您的账号", "请输入您的密码")):
            labels = [n for n in active if n.visible and n.kind == "TextControl" and n.name == label]
            if labels and (len(labels) != 1 or not (node.rect[0] <= labels[0].center[0] <= node.rect[2]
                                                  and node.rect[1] <= labels[0].center[1] <= node.rect[3])):
                raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
            if field.GetValuePattern() is None:
                raise UiaReadError("WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE")
        return tuple(field for _, field in wrappers)

    def open_frozen_sales_read_only(self):
        return self._call(self._open_frozen_sales_read_only)

    def _open_frozen_sales_read_only(self):
        tokens = _tokens(self._tree(self._refresh()))
        if "今日供应" not in tokens or "明日备货" not in tokens:
            raise UiaReadError("WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")
        self._click("明日备货")
        reason = ""
        for _ in range(40):
            try:
                nodes = self._refresh()
                reason = self._ui_state_reason(nodes)
                if reason == "UIA_NETWORK_OR_LOAD_ERROR" and self._ui_state_reason(nodes, ignore_loading=True) != reason:
                    # A spinner delays readiness. Never accept the empty table
                    # behind it, or forget an explicit error from this request.
                    self.sleeper(0.2)
                    continue
                if reason:
                    raise UiaReadError(reason)
                tokens = _tokens(self._tree(nodes))
            except UiaReadError as exc:
                # A failed request can leave an apparently valid empty view
                # after its network toast disappears. Require the Reader's
                # existing bounded re-entry, never qualify that failed view.
                if exc.code in UI_STOP_CODES | {"UIA_NETWORK_OR_LOAD_ERROR", "UIA_LOGIN_REQUIRED"}:
                    raise
                reason = exc.code
                tokens = []
            if tokens[:3] == ["商品名称", "汇总数量", "金额"]:
                return
            self.sleeper(0.2)
        raise UiaReadError(reason or "WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")

    def _open_order_date_read_only(self, target):
        # Return through Home to reset the list position. Subsequent observations
        # verify the search is empty rather than assuming navigation cleared it.
        self._open_home_read_only()
        self._open_dated_list(target, orders=True)
        self._wait_page(orders=True)
        self._source_context = {"page": "orders", "selected_date": target.isoformat()}
        previous = None
        for _ in range(20):
            self._scroll_native(to_start=True)
            tokens = _tokens(self._tree(self._refresh()))
            if tokens == previous:
                self._require_unfiltered_orders(self._refresh())
                return
            previous = tokens
        raise UiaReadError("WINDOWS_UIA_ORDER_SCROLL_SCOPE_INVALID")

    def _select_date(self, target):
        tokens = _tokens(self._tree(self._refresh()))
        dates = [text for text in tokens if re.fullmatch(r"20\d\d-\d\d-\d\d", text)]
        if dates == [target.isoformat()]:
            return
        current = self._one(dates)
        self._click("选择日期" if "选择日期" in tokens else current)
        self.sleeper(0.3)
        self._select_column(target.year, r"[0-9]{4}年")
        self._select_column(target.month, r"[0-9]{1,2}月")
        self._select_column(target.day, r"[0-9]{1,2}日")
        self._click("确认")
        self._wait(lambda ns, ts: target.isoformat() in ts)

    def _capsule_menu(self, nodes):
        # The three native capsule icons follow WeChat's drag-to-open label,
        # outside the business Page-Frame. The leftmost is the miniapp menu.
        anchor = self._one([i for i, n in enumerate(nodes)
                            if n.name == f"松开使用 {MAYI_HUATUAN_PLATFORM} 打开"])
        segment = nodes[anchor + 1:anchor + 8]
        if len(segment) != 7 or segment[0].kind != "GroupControl" or not segment[0].visible:
            raise UiaReadError("WINDOWS_UIA_MINIAPP_MENU_UNAVAILABLE")
        capsule, groups, icons = segment[0], segment[1::2], segment[2::2]
        left, top, right, bottom = nodes[0].rect
        if (capsule.rect[0] < (left + right) / 2 or capsule.rect[3] > top + (bottom - top) / 5
                or not all(g.kind == "GroupControl" and g.depth == capsule.depth + 1 for g in groups)
                or not all(n.kind == "ImageControl" and n.visible and n.depth == capsule.depth + 2 for n in icons)
                or not icons[0].center[0] < icons[1].center[0] < icons[2].center[0]
                or max(n.center[1] for n in icons) - min(n.center[1] for n in icons) > 5):
            raise UiaReadError("WINDOWS_UIA_MINIAPP_MENU_UNAVAILABLE")
        return icons[0].control

    def _reenter_miniapp(self):
        button = self._capsule_menu(self._refresh())
        self._require_foreground()
        button.Click(simulateMove=False, waitTime=0)
        menu = self._wait(lambda ns, ts: {"重新进入", "复制链接", "设置"}.issubset(n.name for n in ns if n.visible))
        restart = self._one([n for n in menu if n.visible and n.kind == "TextControl" and n.name == "重新进入"])
        self._require_foreground()
        restart.control.Click(simulateMove=False, waitTime=0)
        for _ in range(40):
            try:
                ns = self._refresh()
                ts = _tokens(self._tree(ns))
                if {"今日供应", "明日备货"}.issubset(ts):
                    self._require_foreground()
                    return
            except UiaReadError as exc:
                if exc.code not in {"UIA_ACTIVE_DOCUMENT_MISSING", "WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE"}:
                    raise
            self.sleeper(0.25)
        raise UiaReadError("WINDOWS_UIA_MINIAPP_REENTRY_UNCONFIRMED")

    def _open_dated_list(self, target, *, orders):
        for _ in range(2):
            self._click("订单管理" if orders else "今日供应", footer=orders)
            if orders:
                self._wait_page(orders=True)
            else:
                self._wait(lambda ns, ts: "商品列表" in ts)
            tokens = _tokens(self._tree(self._refresh()))
            dates = [s for s in tokens if re.fullmatch(r"20\d\d-\d\d-\d\d", s)]
            if (not self._miniapp_reentered and len(dates) == 1 and dates[0] < target.isoformat()
                    and target == self.clock().astimezone(ZoneInfo("Asia/Shanghai")).date()):
                self._miniapp_reentered = True
                self._reenter_miniapp()
                continue
            self._select_date(target)
            return

    def open_today_supply_read_only(self, target):
        self._source_context = None
        self._open_home_read_only()
        self._open_dated_list(target, orders=False)
        self._source_context = self._supply_context(self._refresh(), target.isoformat(), self.clock())
        self._click("商品列表")
        self._wait(lambda ns, ts: ts[:3] == ["花材信息", "合计", "待入位"])

    def observe_today_supply_page(self):
        return self._call(self._observe_page)

    def observe_listing_page(self):
        return self._call(self._observe_page)

    def open_listing_page_read_only(self, page):
        return self._call(lambda: self._open_listing_page_read_only(page))

    def _open_listing_page_read_only(self, page):
        if page not in {"online", "waiting"}:
            raise UiaReadError("UIA_LIST_SCOPE_INVALID")
        # Same v5 tour: refresh on first entry, then change the listing tab.
        # A new worker or a departure from the section still refreshes once.
        previous = self._source_context or {}
        reuse_section = False
        if previous.get("page") in {"online", "waiting"}:
            active = self._active_nodes(self._refresh())
            labels = {node.name for node in active if node.visible}
            reuse_section = {"商品名称搜索", "上架中", "待上架"}.issubset(labels)
        self._source_context = None
        if not reuse_section:
            self._open_home_read_only()
            self._click("商品管理", footer=True)
            self._wait(lambda ns, ts: "上架中" in ts and "待上架" in ts)
        self._click("上架中" if page == "online" else "待上架")
        self.sleeper(1)  # Preserve the original tab-ready wait.
        if self._clear_listing_filter_on_entry(self._refresh()):
            # Re-enter the listing after clearing so cached filtered cards
            # cannot qualify as the result of the unfiltered request.
            self._open_home_read_only()
            self._click("商品管理", footer=True)
            self._wait(lambda ns, ts: "上架中" in ts and "待上架" in ts)
            self._click("上架中" if page == "online" else "待上架")
            self.sleeper(1)
        ready_labels = NATIVE_LISTING_EMPTY_MARKERS | {"下架" if page == "online" else "上架"}
        self._wait(lambda ns, ts: not any(text.startswith("加载中") for text in ts) and
                   any(text in ready_labels for text in ts))
        self._require_empty_search(self._refresh(), "商品名称搜索")
        self._source_context = {"page": page, "layout": "mayi-native-listing-v1", "search_empty": True}
        self._prepare_listing_read(page)

    def _clear_listing_filter_on_entry(self, nodes):
        if self._ui_state_reason(nodes, ignore_loading=True) == "UIA_NETWORK_OR_LOAD_ERROR":
            raise UiaReadError("UIA_NETWORK_OR_LOAD_ERROR")
        visible = [n for n in self._active_nodes(nodes) if n.visible]
        labels = {n.name for n in visible}
        if not {"上架中", "待上架", "筛选"}.issubset(labels):
            return False
        if "商品名称搜索" in labels:
            field = self._search_edit(nodes, "商品名称搜索")
        else:
            # The placeholder disappears while filtered. This listing has
            # exactly one outer/inner Edit pair with identical bounds.
            edits = [n for n in visible if n.kind == "EditControl"]
            if len(edits) != 2 or edits[0].rect != edits[1].rect or edits[1].depth != edits[0].depth + 1:
                raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE")
            field = edits[1].control
        pattern = field.GetValuePattern()
        if pattern is None:
            raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE")
        if pattern.Value == "":
            return False
        if not callable(getattr(pattern, "SetValue", None)) or pattern.IsReadOnly or field.IsPassword:
            raise UiaReadError("WINDOWS_UIA_FILTERED_ORDERS")
        self._require_foreground()
        pattern.SetValue("")
        ready = self._wait(lambda ns, ts: "商品名称搜索" in ts and {"上架中", "待上架"}.issubset(ts))
        self._require_empty_search(ready, "商品名称搜索")
        return True

    def _listing_scope_nodes(self):
        nodes = self._refresh()
        labels = {node.name for node in self._active_nodes(nodes) if node.visible}
        if not {"商品名称搜索", "上架中", "待上架"}.issubset(labels):
            raise UiaReadError("WINDOWS_UIA_LIST_SCOPE_INVALID")
        self._require_empty_search(nodes, "商品名称搜索")
        return nodes

    def _listing_key(self, key):
        # Only the established viewport keys are supported. Recheck immediately
        # before input, including after END if focus or the deadline changed.
        if key not in {"{END}", "{HOME}"}:
            raise UiaReadError("WINDOWS_UIA_LIST_SCOPE_INVALID")
        self._listing_scope_nodes()
        self._require_foreground()
        self.sdk.SendKeys(key, interval=0.05, waitTime=0)

    def _prepare_listing_read(self, page):
        # Migrate _materialize_list_with_end_and_restore, not a wheel tour.
        # END loads the list; no rows are accepted until HOME restores it.
        nodes = self._listing_scope_nodes()
        texts = [node for node in self._active_nodes(nodes) if node.visible and node.kind == "TextControl"]
        grade_index = next((i for i, node in enumerate(texts)
                            if re.fullmatch(r"[ABCDEO]级", node.name.strip())), None)
        if grade_index is None and any(node.name in NATIVE_LISTING_EMPTY_MARKERS for node in texts):
            return
        if grade_index is None or grade_index + 1 >= len(texts):
            raise UiaReadError("WINDOWS_UIA_LIST_FOCUS_UNAVAILABLE")
        # Focus the name immediately after the first visible card's grade.
        # Do not require its price/inventory to be loaded before END. The old
        # flow likewise enumerates those fields only after HOME.
        target = texts[grade_index + 1]
        name = target.name.strip()
        if (not name or name in {"上架", "下架", "编辑", "库存", "价格", "价格：", "售价"} | NATIVE_LISTING_EMPTY_MARKERS
                or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?|[0-9]+枝/扎", name)):
            raise UiaReadError("WINDOWS_UIA_LIST_FOCUS_UNAVAILABLE")
        self._require_foreground()
        target.control.Click(simulateMove=False, waitTime=0)
        self.sleeper(0.1)
        try:
            self._listing_key("{END}")
            self.sleeper(0.8)
            self._listing_scope_nodes()
            if "没有更多了" not in _tokens(self._observe_page().tree):
                raise UiaReadError("WINDOWS_UIA_LIST_END_NOT_CONFIRMED")
        finally:
            self._listing_key("{HOME}")
            self.sleeper(0.1)
        try:
            restored = parse_product_list(self._observe_page(), page=page)
        except UiaReadError:
            raise UiaReadError("WINDOWS_UIA_LIST_TOP_NOT_CONFIRMED") from None
        if not restored.rows or restored.end_marker != "NO_MORE":
            raise UiaReadError("WINDOWS_UIA_LIST_TOP_NOT_CONFIRMED")

    def _require_empty_search(self, nodes, label):
        field = self._search_edit(nodes, label)
        pattern = field.GetValuePattern()
        if pattern is None:
            raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE")
        if pattern.Value != "":
            raise UiaReadError("WINDOWS_UIA_FILTERED_ORDERS")

    def _search_edit(self, nodes, label):
        active = self._active_nodes(nodes)
        labels = [n for n in active if n.name == label and n.visible and n.kind == "TextControl"]
        edits = [n for n in active if n.visible and n.kind == "EditControl"]
        candidates = []
        for edit in edits:
            left, top, right, bottom = edit.rect
            if edit.name != label and not any(left <= n.center[0] <= right and top <= n.center[1] <= bottom for n in labels):
                continue
            children = [child for child in edit.control.GetChildren() if child.ControlTypeName == "EditControl"]
            if len(children) == 1:
                rect = children[0].BoundingRectangle
                if (rect.left, rect.top, rect.right, rect.bottom) != edit.rect:
                    raise UiaReadError("WINDOWS_UIA_SEARCH_SCOPE_UNAVAILABLE")
                candidates.append(children[0])
            elif not children and edit.name == label:
                candidates.append(edit.control)
        return self._one(candidates)

    def _scroll_native(self, *, to_start=False):
        nodes = self._refresh()
        tokens = _tokens(self._tree(nodes))
        page = (self._source_context or {}).get("page")
        if not ((page == "today" and tokens[:3] == ["花材信息", "合计", "待入位"])
                or (page in {"online", "waiting"} and "商品名称搜索" in tokens)
                or (page == "orders" and "选择日期" in tokens and self._source_context["selected_date"] in tokens)):
            raise UiaReadError("WINDOWS_UIA_ORDER_SCROLL_SCOPE_INVALID")
        left, top, right, bottom = nodes[0].rect
        self._require_foreground()
        self.sdk.MoveTo(int((left + right) / 2), int(top + (bottom - top) * .6), moveSpeed=0, waitTime=0)
        self._require_foreground()
        self.sdk.mouse_event(self.sdk.MouseEventFlag.Wheel, 0, 0, 600 if to_start else -120, 0)
        self.sleeper(0.2)

    def scroll_today_supply_read_only(self):
        return self._call(self._scroll_native)

    def scroll_listing_read_only(self):
        return self._call(self._scroll_native)

    def scroll_orders_read_only(self):
        return self._call(self._scroll_orders_read_only)

    def _scroll_orders_read_only(self):
        if (self._source_context or {}).get("page") == "orders":
            return self._scroll_native()
        nodes = self._refresh()
        self._require_unfiltered_orders(nodes)
        tokens = _tokens(self._tree(nodes))
        if "选择日期" not in tokens or "选择器" in [n.name for n in nodes]:
            raise UiaReadError("WINDOWS_UIA_ORDER_SCROLL_SCOPE_INVALID")
        quantity = self._one([n for n in nodes if n.visible and n.name == "数量:"])
        footer = self._one([n for n in nodes if n.visible and n.name == "订单管理"])
        left, _, right, _ = nodes[0].rect
        # Use the list region between the actual header and footer. A small
        # wheel delta leaves adjacent cards overlapping for the existing scan.
        x, y = (left + right) / 2, (quantity.rect[3] + footer.rect[1]) / 2
        self._require_foreground()
        self.sdk.MoveTo(int(x), int(y), moveSpeed=0, waitTime=0)
        self._require_foreground()
        self.sdk.mouse_event(self.sdk.MouseEventFlag.Wheel, 0, 0, -120, 0)
        self.sleeper(0.2)
        self._refresh()

    def scroll_frozen_sales_read_only(self):
        return self._call(self._scroll_frozen_sales_read_only)

    def _scroll_frozen_sales_read_only(self):
        nodes = self._refresh()
        if _tokens(self._tree(nodes))[:3] != ["商品名称", "汇总数量", "金额"]:
            raise UiaReadError("WINDOWS_UIA_FROZEN_SCROLL_SCOPE_INVALID")
        frames = [
            i
            for i, n in enumerate(nodes)
            if n.kind == "DocumentControl" and n.name == "Page-Frame"
        ]
        start = frames[-1]
        active = []
        for node in nodes[start + 1 :]:
            if node.depth <= nodes[start].depth:
                break
            active.append(node)
        header = self._one([n for n in active if n.visible and n.name == "金额"])
        left, top, right, bottom = nodes[0].rect
        if not top < header.rect[3] < top + 0.9 * (bottom - top):
            raise UiaReadError("WINDOWS_UIA_FROZEN_SCROLL_SCOPE_INVALID")
        # Same small, overlapping wheel movement as orders, inside the table.
        x = (left + right) / 2
        y = (header.rect[3] + top + 0.9 * (bottom - top)) / 2
        self._require_foreground()
        self.sdk.MoveTo(int(x), int(y), moveSpeed=0, waitTime=0)
        self._require_foreground()
        self.sdk.mouse_event(self.sdk.MouseEventFlag.Wheel, 0, 0, -120, 0)
        self.sleeper(0.2)
        self._refresh()


def _read_current_sales_worker(connection, request, max_seconds, uri_file, credential_config=None, absolute_deadline=None):
    return _read_worker(connection, request, max_seconds, uri_file, current_sales=True, credential_config=credential_config, absolute_deadline=absolute_deadline)


def _read_light_worker(connection, request, max_seconds, uri_file, credential_config=None, absolute_deadline=None):
    return _read_worker(connection, request, max_seconds, uri_file, scan_mode="light", credential_config=credential_config, absolute_deadline=absolute_deadline)


def _read_listing_worker(connection, request, max_seconds, uri_file, credential_config=None, absolute_deadline=None):
    return _read_worker(connection, request, max_seconds, uri_file, scan_mode="full", credential_config=credential_config, absolute_deadline=absolute_deadline)


def _read_worker(connection, request, max_seconds, uri_file, credential_config=None, absolute_deadline=None, *, current_sales=False, scan_mode=None):
    port = None
    read_deadline = time.monotonic() + max_seconds
    try:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
        def check_desktop():
            if absolute_deadline is not None and uia_utc_now() >= absolute_deadline:
                raise UiaReadError("WINDOWS_UIA_STOP_DEADLINE")
            if time.monotonic() >= read_deadline:
                raise UiaReadError("UIA_READER_TIME_BUDGET_EXCEEDED")
            require_interactive_desktop()
        check_desktop()
        # SDK diagnostics may contain control values. Only bounded, safe failure
        # metadata and the qualified business capture leave this process.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            import uiautomation as sdk
            sdk.Logger.SetLogFile("")
            credentials = None
            if credential_config:
                from scripts.read_uia_login_credential import load_login_credentials
                def credentials():
                    return load_login_credentials(credential_config)
            port = WindowsOrderUiaPort(sdk, uri_file=uri_file, credentials=credentials, desktop_check=check_desktop)
            reader = MayiHuatuanCurrentSalesUiaReader(port, max_seconds=max_seconds)
            method = (reader.read_light_scan_read_only if scan_mode == "light" else
                      reader.read_listing_status_read_only if scan_mode == "full" else
                      reader.read_current_trade_day_sales_read_only if current_sales else
                      reader.read_orders_read_only)
            capture = method(request)
        connection.send(("capture", capture))
    except Exception as exc:
        # SDK exceptions can include private node names, paths, URLs or accounts.
        exception_code = getattr(exc, "code", str(exc))
        code = (exception_code if exception_code in READ_ABORT_CODES | UI_STOP_CODES else
                getattr(port, "failure_code", None) or exception_code)
        diagnostics = safe_read_diagnostics(getattr(exc, "diagnostics", None))
        if port and port._login_attempted and not port._login_authenticated and code not in UI_STOP_CODES:
            code = "WINDOWS_UIA_LOGIN_ATTEMPT_FAILED"
        contexts, locations, hresults = [], [], []
        context_error = exc
        for _ in range(3):
            if context_error is None:
                break
            contexts.append(type(context_error).__name__)
            value = getattr(context_error, "hresult", None)
            if isinstance(value, int):
                hresults.append(value)
            locations.extend(
                f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                for frame in traceback.extract_tb(context_error.__traceback__)[-3:]
            )
            context_error = context_error.__context__
        print(
            json.dumps(
                {
                    "event": "WINDOWS_UIA_READ_FAILED",
                    "exception_types": contexts,
                    "locations": locations,
                    "hresults": hresults,
                    "read_diagnostics": diagnostics,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        value = code if _safe_failure(code) else "WINDOWS_UIA_READ_FAILED"
        connection.send(("error", value, diagnostics) if diagnostics else ("error", value))
    finally:
        connection.close()


def _gated_worker(target, connection, *args):
    # EOF before GO means the parent died or could not bind the job.
    with connection:
        try:
            gate = connection.recv_bytes(3)
        except EOFError:
            return
        if gate == b"GO\n":
            target(connection, *args)


class WindowsMayiHuatuanOrderReader:
    """Process-bounded Reader for the existing trusted host injection point."""

    def __init__(
        self,
        *,
        max_seconds=300,
        uri_file=None,
        context=None,
        worker_target=_read_worker,
        current_sales_worker_target=_read_current_sales_worker,
        light_worker_target=_read_light_worker,
        listing_worker_target=_read_listing_worker,
        credential_config=None,
        monotonic=time.monotonic,
        absolute_deadline=None,
        clock=uia_utc_now,
        desktop_lock_timeout_seconds: float = 30.0,
        desktop_lock_factory=None,
        on_abandoned_reset=None,
    ):
        if not 1 <= max_seconds <= 300:
            raise ValueError("WINDOWS_UIA_READ_TIME_LIMIT_INVALID")
        self.max_seconds = max_seconds
        self.uri_file = None if uri_file is None else str(uri_file)
        self.context = context or multiprocessing.get_context("spawn")
        self._use_child_job = sys.platform == "win32" and isinstance(
            self.context, multiprocessing.context.BaseContext
        )
        self._desktop_lock_factory = desktop_lock_factory
        if desktop_lock_factory is None and self._use_child_job:
            self._desktop_lock_factory = Mutex
        self._desktop_lock_timeout = desktop_lock_timeout_seconds
        self._on_abandoned_reset = on_abandoned_reset
        self.worker_target = worker_target
        self.current_sales_worker_target = current_sales_worker_target
        self.light_worker_target = light_worker_target
        self.listing_worker_target = listing_worker_target
        self.credential_config = None if credential_config is None else str(credential_config)
        self._login_failed = False
        self._blocked_ui_code = None
        self._network_failures = set()
        self.monotonic = monotonic
        if absolute_deadline is not None and (not isinstance(absolute_deadline, datetime) or absolute_deadline.utcoffset() is None):
            raise ValueError("WINDOWS_UIA_STOP_DEADLINE_INVALID")
        self.absolute_deadline = absolute_deadline
        self.clock = clock
        self._wait_callback = None
        self._lock = Lock()

    def _check_deadline(self):
        if self.absolute_deadline is not None and self.clock() >= self.absolute_deadline:
            raise UiaReadError("WINDOWS_UIA_STOP_DEADLINE")

    @property
    def stop_reason(self):
        return self._blocked_ui_code or ("WINDOWS_UIA_LOGIN_ATTEMPT_FAILED" if self._login_failed else "")

    def set_wait_callback(self, callback):
        self._wait_callback = callback

    def _heartbeat(self):
        if not self._heartbeat_allows_continue():
            raise UiaReadError("WINDOWS_UIA_CLAIM_LOST")

    def _heartbeat_allows_continue(self):
        self._check_deadline()
        return self._wait_callback is None or self._wait_callback() is not False

    def read_orders_read_only(self, request):
        return self._read(request, current_sales=False)

    def read_current_trade_day_sales_read_only(self, request):
        return self._read(request, current_sales=True)

    def read_light_scan_read_only(self, request):
        return self._read(request, current_sales=False, scan_mode="light")

    def read_listing_status_read_only(self, request):
        return self._read(request, current_sales=False, scan_mode="full")

    def _read(self, request, *, current_sales, scan_mode=None):
        if (
            not isinstance(request, OrderReadOnlyRequest)
            or request.execution_mode != "READ_ONLY"
            or request.platform_name != MAYI_HUATUAN_PLATFORM
            or type(request.requested_platform_trade_date) is not date
            or not request.automation_run_id
            or not request.observation_batch_id
        ):
            raise UiaReadError("WINDOWS_UIA_REQUEST_SCOPE_INVALID")
        if self._blocked_ui_code is not None:
            raise UiaReadError(self._blocked_ui_code)
        if self._login_failed:
            raise UiaReadError("WINDOWS_UIA_LOGIN_ATTEMPT_FAILED")
        if not self._lock.acquire(blocking=False):
            raise UiaReadError("WINDOWS_UIA_ALREADY_READING")
        try:
            self._heartbeat()
            lock = nullcontext()
            if self._desktop_lock_factory is not None:
                lock = self._desktop_lock_factory(
                    DESKTOP_MUTEX, timeout_seconds=self._desktop_lock_timeout,
                    heartbeat=self._heartbeat_allows_continue, on_abandoned=self._on_abandoned_reset,
                )
            with lock, (ChildJob() if self._use_child_job else nullcontext()) as job:
                return self._read_in_child(request, current_sales, scan_mode, job)
        except ReadFailure as exc:
            code = {
                "RECORDER_BUSY": "WINDOWS_UIA_DESKTOP_LOCK_TIMEOUT",
                "DESKTOP_LOCK_CLAIM_LOST": "WINDOWS_UIA_CLAIM_LOST",
                "PROCESS_BOUNDARY_UNAVAILABLE": "WINDOWS_UIA_PROCESS_BOUNDARY_UNAVAILABLE",
            }.get(exc.code, "WINDOWS_UIA_DESKTOP_UNAVAILABLE")
            raise UiaReadError(code) from None
        finally:
            self._lock.release()

    def _read_in_child(self, request, current_sales, scan_mode, job):
        process = parent = child = None
        try:
            parent, child = self.context.Pipe(duplex=job is not None)
            target = (
                self.light_worker_target if scan_mode == "light" else
                self.listing_worker_target if scan_mode == "full" else
                self.current_sales_worker_target if current_sales else self.worker_target
            )
            args = (child, request, self.max_seconds, self.uri_file)
            if self.absolute_deadline is not None:
                args += (self.credential_config, self.absolute_deadline)
            elif self.credential_config:
                args += (self.credential_config,)
            process = self.context.Process(
                target=_gated_worker if job is not None else target,
                args=(target, *args) if job is not None else args,
                daemon=True,
            )
            deadline = (
                self.monotonic() + self.max_seconds + 5
            )  # includes spawn/COM setup
            process.start()
            child.close()
            if job is not None:
                job.attach(process.pid)
                self._heartbeat()
                try:
                    parent.send_bytes(b"GO\n")
                except OSError:
                    raise UiaReadError("WINDOWS_UIA_WORKER_EXITED") from None
            while self.monotonic() < deadline:
                self._heartbeat()
                if parent.poll(0.2):
                    self._heartbeat()
                    try:
                        message = parent.recv()
                        if not isinstance(message, tuple) or len(message) not in {2, 3}:
                            raise ValueError()
                        kind, value = message[:2]
                        diagnostics = safe_read_diagnostics(message[2]) if len(message) == 3 else {}
                        if len(message) == 3 and (kind != "error" or diagnostics != message[2]):
                            raise ValueError()
                    except (EOFError, ValueError, OSError):
                        raise UiaReadError("WINDOWS_UIA_WORKER_EXITED") from None
                    self._check_deadline()
                    if self.monotonic() >= deadline:
                        raise UiaReadError("WINDOWS_UIA_TIMEOUT")
                    if (
                        kind == "error"
                        and isinstance(value, str)
                        and _safe_failure(value)
                    ):
                        if value == "WINDOWS_UIA_LOGIN_ATTEMPT_FAILED":
                            self._login_failed = True
                        stream = scan_mode or ("current" if current_sales else "orders")
                        if value in UI_STOP_CODES or value in {
                            "WINDOWS_UIA_LOGIN_REQUIRED", "WINDOWS_UIA_FOCUS_CHANGED", "WINDOWS_UIA_ACTIVATION_FAILED",
                            "WINDOWS_UIA_TARGET_WINDOW_AMBIGUOUS", "WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE",
                        } or value.startswith("WINDOWS_UIA_DESKTOP_"):
                            self._blocked_ui_code = value
                        elif value == "UIA_NETWORK_OR_LOAD_ERROR" and stream != "orders":
                            if stream in self._network_failures:
                                self._blocked_ui_code = "UIA_PERSISTENT_NETWORK_OR_LOAD_ERROR"
                            self._network_failures.add(stream)
                        error = UiaReadError(value, diagnostics=diagnostics)
                        if diagnostics:
                            # Persistable, fixed-code context for the existing
                            # Automation error_message, with no raw UI text.
                            details = ", ".join(f"{key}={item}" for key, item in diagnostics.items())
                            error.args = (f"{value} [{details}]",)
                        raise error
                    if scan_mode:
                        qualified = (isinstance(value, UiaProductScan) and value.full == (scan_mode == "full")
                                     and current_sales_uia_phase(value.scan_started_at)[0] == request.requested_platform_trade_date
                                     and current_sales_uia_phase(value.scan_completed_at)[0] == request.requested_platform_trade_date)
                    elif current_sales:
                        qualified = value is None or (
                            isinstance(value, CurrentTradeDaySalesCapture)
                            and value.platform_trade_date
                            == request.requested_platform_trade_date
                        )
                    else:
                        qualified = (
                            isinstance(value, MayiHuatuanOrderPageCapture)
                            and value.selected_platform_trade_date
                            == request.requested_platform_trade_date
                        )
                    if kind != "capture" or not qualified:
                        raise UiaReadError("WINDOWS_UIA_READ_FAILED")
                    self._network_failures.discard(scan_mode or ("current" if current_sales else "orders"))
                    return value
                if not process.is_alive():
                    raise UiaReadError("WINDOWS_UIA_WORKER_EXITED")
            raise UiaReadError("WINDOWS_UIA_TIMEOUT")
        finally:
            if job is not None:
                job.close()
            if process is not None and process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=1)
                if process.is_alive():
                    process.kill()
                    process.join()
            if parent is not None:
                parent.close()
            if child is not None:
                child.close()


def _safe_failure(code):
    return isinstance(code, str) and (code in SAFE_FAILURE_CODES or
           re.fullmatch(r"(?:WINDOWS_UIA|UIA)_[A-Z_]+", code) is not None)


def build_windows_order_reader(*, uri_file=None, sky_port=None, native=False, credential_config=None, max_seconds=120, absolute_deadline=None):
    """Explicit local native composition or the existing injected Sky port.

    Native operation is an Owner-approved standalone adapter, not an automatic
    fallback after a Sky failure. Child lifetime and capture gates are shared.
    """
    if absolute_deadline is not None and not native:
        raise ValueError("WINDOWS_UIA_STOP_DEADLINE_REQUIRES_NATIVE")
    if native:
        if sky_port is not None:
            raise UiaReadError("WINDOWS_UIA_COMPOSITION_INVALID")
        if any(importlib.util.find_spec(name) is None for name in ("uiautomation", "comtypes")):
            raise UiaReadError("WINDOWS_UIA_DEPENDENCY_UNAVAILABLE")
        return WindowsMayiHuatuanOrderReader(max_seconds=max_seconds, uri_file=uri_file, credential_config=credential_config,
                                            absolute_deadline=absolute_deadline)
    if sky_port is None:
        raise UiaReadError("SUPPORTED_SKY_PORT_REQUIRED")
    if uri_file is not None:
        raise UiaReadError("SKY_URI_LAUNCH_NOT_SUPPORTED")
    return MayiHuatuanCurrentSalesUiaReader(sky_port)
