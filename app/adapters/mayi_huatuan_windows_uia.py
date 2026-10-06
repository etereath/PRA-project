"""Independent Windows UIA order reader, using the public uiautomation SDK.

One disposable read process owns COM and desktop navigation. The existing host
retains the claim, renews its lease and can stop a hung provider call. Only the
qualified Capture crosses that process boundary; raw trees stay in memory.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import multiprocessing
import os
import re
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import UTC, date, datetime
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
    _tokens,
)
from app.services.current_sales_observation import CurrentTradeDaySalesCapture

SAFE_FAILURE_CODES = frozenset(
    {
        "WINDOWS_UIA_DESKTOP_UNAVAILABLE",
        "WINDOWS_UIA_LOGIN_REQUIRED",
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
            or parsed.netloc != "dl"
            or parsed.path not in {"/business/", "/launchbusiness/"}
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

    No login entry, credential typing, goods operation or messaging method.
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
    ):
        self.sdk = sdk
        self.uri_file = uri_file
        self.desktop_check = desktop_check
        self.clock = clock or (lambda: datetime.now(UTC))
        self.sleeper = sleeper
        self._window = None
        self.failure_code = None

    def _call(self, operation):
        try:
            return operation()
        except UiaReadError as exc:
            if str(exc) in SAFE_FAILURE_CODES:
                self.failure_code = str(exc)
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
        try:
            active_tokens = _tokens(self._tree(result))
        except UiaReadError:
            active_tokens = []
        if "请输入您的密码" in active_tokens:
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
        self._require_unfiltered_orders(nodes)
        return OrderUiaSnapshot(self._tree(nodes), self.clock())

    def observe_home_page(self):
        return self._call(self._observe_page)

    def observe_frozen_sales_page(self):
        return self._call(self._observe_page)

    def _observe_page(self):
        return OrderUiaSnapshot(self._tree(self._refresh()), self.clock())

    def _require_unfiltered_orders(self, nodes):
        try:
            tokens = _tokens(self._tree(nodes))
        except UiaReadError:
            return  # A picker or unfinished document is rejected by the Reader.
        if "选择日期" not in tokens:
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
        self._window.SetActive(waitTime=0)
        if self.sdk.GetForegroundWindow() != self._window.NativeWindowHandle:
            self._window.SetFocus()
        if self.sdk.GetForegroundWindow() != self._window.NativeWindowHandle:
            raise UiaReadError("WINDOWS_UIA_ACTIVATION_FAILED")
        self._refresh()

    def _require_foreground(self):
        self.desktop_check()
        if self.sdk.GetForegroundWindow() != self._window.NativeWindowHandle:
            raise UiaReadError("WINDOWS_UIA_FOCUS_CHANGED")

    def _click(self, name, *, footer=False):
        nodes = self._refresh()
        window_rect = nodes[0].rect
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
        return values[0], int(values[0].name[:-1]), center_y

    def _select_column(self, wanted, pattern):
        for _ in range(80):
            node, current, center_y = self._picker_value(pattern)
            if current == wanted:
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
        return self._call(self._open_home_read_only)

    def _open_home_read_only(self):
        try:
            self._refresh()
        except UiaReadError as exc:
            if (
                str(exc) != "WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE"
                or self.uri_file is None
            ):
                raise
            # A configured business URI can only open the miniapp; authentication
            # is reused or explicitly fails. Never print or send this URI to IPC.
            self.desktop_check()
            uri = _validated_uri_file(self.uri_file)
            os.startfile(uri)
            self.sleeper(1)
            self._refresh()
        self._activate()
        nodes = self._refresh()
        frames = [
            i
            for i, n in enumerate(nodes)
            if n.kind == "DocumentControl" and n.name == "Page-Frame"
        ]
        if not frames:
            raise UiaReadError("WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")
        start = frames[-1]
        if start >= 2 and nodes[start - 1].name in {"明日备货", "今日供应"}:
            # Observed detail views have no footer. Their unlabeled back image
            # precedes the heading immediately before the active Page-Frame.
            back, heading = nodes[start - 2], nodes[start - 1]
            left, top, right, bottom = nodes[0].rect
            if (
                not back.visible
                or back.kind != "ImageControl"
                or not left <= back.center[0] < heading.rect[0] < right
                or not top <= back.center[1] < top + 0.2 * (bottom - top)
            ):
                raise UiaReadError("WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")
            self._require_foreground()
            back.control.Click(simulateMove=False, waitTime=0)
            self._refresh()
            self._wait_page(orders=False)
        else:
            self._click("首页", footer=True)
            self._wait_page(orders=False)

    def open_frozen_sales_read_only(self):
        return self._call(self._open_frozen_sales_read_only)

    def _open_frozen_sales_read_only(self):
        tokens = _tokens(self._tree(self._refresh()))
        if tokens.count("今日供应") != 1 or tokens.count("明日备货") != 1:
            raise UiaReadError("WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")
        self._click("明日备货")
        for _ in range(40):
            try:
                tokens = _tokens(self.observe_frozen_sales_page().tree)
            except UiaReadError:
                tokens = []
            if tokens[:3] == ["商品名称", "汇总数量", "金额"]:
                return
            self.sleeper(0.2)
        raise UiaReadError("WINDOWS_UIA_NAVIGATION_NOT_CONFIRMED")

    def _open_order_date_read_only(self, target):
        # Return through Home to reset the list position. Subsequent observations
        # verify the search is empty rather than assuming navigation cleared it.
        self._open_home_read_only()
        self._click("订单管理", footer=True)
        self._wait_page(orders=True)
        self._click("选择日期")
        self.sleeper(0.3)
        self._select_column(target.year, r"[0-9]{4}年")
        self._select_column(target.month, r"[0-9]{2}月")
        self._select_column(target.day, r"[0-9]{2}日")
        self._click("确认")
        self.sleeper(0.3)
        self._wait_page(orders=True)

    def scroll_orders_read_only(self):
        return self._call(self._scroll_orders_read_only)

    def _scroll_orders_read_only(self):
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


def _read_current_sales_worker(connection, request, max_seconds, uri_file):
    return _read_worker(connection, request, max_seconds, uri_file, current_sales=True)


def _read_worker(connection, request, max_seconds, uri_file, *, current_sales=False):
    port = None
    try:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
        require_interactive_desktop()
        import uiautomation as sdk

        port = WindowsOrderUiaPort(sdk, uri_file=uri_file)
        reader = MayiHuatuanCurrentSalesUiaReader(port, max_seconds=max_seconds)
        capture = (
            reader.read_current_trade_day_sales_read_only(request)
            if current_sales
            else reader.read_orders_read_only(request)
        )
        connection.send(("capture", capture))
    except Exception as exc:
        # SDK exceptions can include private node names, paths, URLs or accounts.
        code = getattr(port, "failure_code", None) or str(exc)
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
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        connection.send(
            ("error", code if code in SAFE_FAILURE_CODES else "WINDOWS_UIA_READ_FAILED")
        )
    finally:
        connection.close()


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
        monotonic=time.monotonic,
    ):
        if not 1 <= max_seconds <= 300:
            raise ValueError("WINDOWS_UIA_READ_TIME_LIMIT_INVALID")
        self.max_seconds = max_seconds
        self.uri_file = None if uri_file is None else str(uri_file)
        self.context = context or multiprocessing.get_context("spawn")
        self.worker_target = worker_target
        self.current_sales_worker_target = current_sales_worker_target
        self.monotonic = monotonic
        self._wait_callback = None
        self._lock = Lock()

    def set_wait_callback(self, callback):
        self._wait_callback = callback

    def _heartbeat(self):
        if self._wait_callback is not None and self._wait_callback() is False:
            raise UiaReadError("WINDOWS_UIA_CLAIM_LOST")

    def read_orders_read_only(self, request):
        return self._read(request, current_sales=False)

    def read_current_trade_day_sales_read_only(self, request):
        return self._read(request, current_sales=True)

    def _read(self, request, *, current_sales):
        if (
            not isinstance(request, OrderReadOnlyRequest)
            or request.execution_mode != "READ_ONLY"
            or request.platform_name != MAYI_HUATUAN_PLATFORM
            or type(request.requested_platform_trade_date) is not date
            or not request.automation_run_id
            or not request.observation_batch_id
        ):
            raise UiaReadError("WINDOWS_UIA_REQUEST_SCOPE_INVALID")
        if not self._lock.acquire(blocking=False):
            raise UiaReadError("WINDOWS_UIA_ALREADY_READING")
        process = parent = child = None
        try:
            self._heartbeat()
            parent, child = self.context.Pipe(duplex=False)
            process = self.context.Process(
                target=(
                    self.current_sales_worker_target
                    if current_sales
                    else self.worker_target
                ),
                args=(child, request, self.max_seconds, self.uri_file),
                daemon=True,
            )
            deadline = (
                self.monotonic() + self.max_seconds + 5
            )  # includes spawn/COM setup
            process.start()
            child.close()
            while self.monotonic() < deadline:
                self._heartbeat()
                if parent.poll(0.2):
                    self._heartbeat()
                    try:
                        kind, value = parent.recv()
                    except (EOFError, ValueError, OSError):
                        raise UiaReadError("WINDOWS_UIA_WORKER_EXITED") from None
                    if self.monotonic() >= deadline:
                        raise UiaReadError("WINDOWS_UIA_TIMEOUT")
                    if (
                        kind == "error"
                        and isinstance(value, str)
                        and value in SAFE_FAILURE_CODES
                    ):
                        raise UiaReadError(value)
                    if current_sales:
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
                    return value
                if not process.is_alive():
                    raise UiaReadError("WINDOWS_UIA_WORKER_EXITED")
            raise UiaReadError("WINDOWS_UIA_TIMEOUT")
        finally:
            if process is not None and process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=1)
            if parent is not None:
                parent.close()
            if child is not None:
                child.close()
            self._lock.release()


def build_windows_order_reader(*, uri_file=None):
    """Fixed local composition: optional SDK; no arbitrary module loading."""
    if sys.platform != "win32" or importlib.util.find_spec("uiautomation") is None:
        raise UiaReadError("WINDOWS_UIA_DEPENDENCY_UNAVAILABLE")
    _validated_uri_file(uri_file)
    return WindowsMayiHuatuanOrderReader(uri_file=uri_file)
