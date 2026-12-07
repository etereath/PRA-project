"""Native port navigation and process lifetime risks, without real desktop input."""

import time
import ctypes
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.adapters.mayi_huatuan_windows_uia import (
    SAFE_FAILURE_CODES,
    WindowsMayiHuatuanOrderReader,
    WindowsOrderUiaPort,
    _validated_uri_file,
)
from app.adapters.uia_sales import ReadFailure
from app.uia_process import DESKTOP_MUTEX
from app.adapters.mayi_huatuan_order import MayiHuatuanOrderPageCapture
from app.adapters.mayi_huatuan_uia import (
    MayiHuatuanCurrentSalesUiaReader,
    MayiHuatuanOrderUiaReader,
    UiaReadError,
)
from tests.test_mayi_huatuan_uia import (
    NOW,
    FROZEN_NOW,
    _frozen,
    _card,
    _header,
    _read_request,
    _native_snapshot,
)
from app.services.current_sales_observation import (
    CurrentTradeDaySalesCapture,
    CurrentTradeDaySalesRow,
)


@pytest.mark.parametrize(
    "state,desktop_name",
    [(0, "Default"), (4, "Default"), (5, "Default"), (0, "Winlogon")],
)
def test_input_requires_active_unlocked_windows_desktop(
    monkeypatch, state, desktop_name
):
    from app.adapters import mayi_huatuan_windows_uia as native

    calls = []
    value = ctypes.c_int(state)

    def query(server, session, information, output, size):
        assert session == 0xFFFFFFFF and information == 8
        output._obj.value = ctypes.addressof(value)
        size._obj.value = ctypes.sizeof(value)
        return 1

    def open_desktop(*args):
        calls.append("open")
        return 123

    def name(handle, information, output, size, needed):
        output.value = desktop_name
        return 1

    def free(pointer):
        calls.append("free")

    def close(handle):
        calls.append("close")

    wts = SimpleNamespace(WTSQuerySessionInformationW=query, WTSFreeMemory=free)
    user32 = SimpleNamespace(
        OpenInputDesktop=open_desktop,
        GetUserObjectInformationW=name,
        CloseDesktop=close,
    )
    monkeypatch.setattr(native.sys, "platform", "win32")
    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda library, **kwargs: wts if library == "wtsapi32" else user32,
        raising=False,
    )
    if state == 0 and desktop_name == "Default":
        native.require_interactive_desktop()
    else:
        with pytest.raises(UiaReadError, match="WINDOWS_UIA_DESKTOP_UNAVAILABLE"):
            native.require_interactive_desktop()
    assert "free" in calls
    assert ("open" in calls) == (state == 0)
    assert ("close" in calls) == (state == 0)


class Control:
    def __init__(
        self, sdk, name, kind="TextControl", rect=(180, 200, 500, 220), children=()
    ):
        self.sdk, self.Name, self.ControlTypeName = sdk, name, kind
        self.BoundingRectangle = SimpleNamespace(
            left=rect[0], top=rect[1], right=rect[2], bottom=rect[3]
        )
        self.IsOffscreen = False
        self.NativeWindowHandle = 101
        self.children = children

    def GetChildren(self):
        return self.children

    def GetValuePattern(self):
        if not self.sdk.search_pattern_available:
            raise RuntimeError("private input value must not appear in errors")
        return SimpleNamespace(Value=self.value)

    def SetActive(self, **kwargs):
        self.sdk.actions.append("activate")
        return True

    def Click(self, **kwargs):
        self.sdk.actions.append(self.Name)
        if self.Name == "首页":
            self.sdk.page = "home"
        elif self.Name == "明日备货":
            self.sdk.page = "frozen"
            self.sdk.frozen_index = 0
        elif self.Name == "readonly-back":
            self.sdk.page = "home"
        elif self.Name == "订单管理":
            self.sdk.page, self.sdk.scrolled = "orders", False
        elif self.Name == "选择日期":
            self.sdk.page = "picker"
        elif self.Name == "确认":
            self.sdk.page = "orders"
            self.sdk.selected = date(*self.sdk.picker)
        elif self.sdk.page == "picker" and self.Name == "取消":
            self.sdk.page = "orders"
        elif self.sdk.page == "picker" and self.Name[-1:] in ("年", "月", "日") and self.Name[:-1].isdigit():
            self.sdk.picker[("年", "月", "日").index(self.Name[-1])] = int(self.Name[:-1])


class Desktop:
    MouseEventFlag = SimpleNamespace(Wheel=0x0800)

    def __init__(self, *, empty=True, windows=1, login=False):
        self.page, self.scrolled = "orders", False
        self.selected = date(2026, 10, 6)
        self.picker = [2026, 10, 6]
        self.actions, self.refreshes = [], 0
        self.now, self.elapsed = NOW, 0
        self.empty, self.windows, self.login = empty, windows, login
        self.frozen_quantity, self.frozen_empty = "2", False
        self.frozen_views, self.frozen_index = None, 0
        self.search_query, self.search_pattern_available, self.search_shape = (
            "",
            True,
            2,
        )

    def wait(self, seconds):
        self.elapsed += seconds
        self.now += timedelta(seconds=seconds)

    def GetRootControl(self):
        self.refreshes += 1
        if self.login:
            tokens = ["欢迎使用蚂蚁花团供应商端", "请输入您的密码"]
        elif self.page == "home":
            tokens = ["今日供应", "0", "扎", "明日备货", self.frozen_quantity, "扎"]
        elif self.page == "frozen":
            tokens = (
                self.frozen_views[self.frozen_index]
                if self.frozen_views is not None
                else ["商品名称", "汇总数量", "金额", "暂无信息"]
                if self.frozen_empty
                else _frozen(quantity=self.frozen_quantity)
            )
        elif self.empty:
            tokens = ["订单号搜索", *_header(0, "0", day=self.selected), "暂无订单"]
            tokens[tokens.index("均价:") + 1] = "0.00"
            tokens[tokens.index("买家:") + 1] = "0"
        else:
            tokens = [
                "订单号搜索",
                *_header(2, "8.00", day=self.selected),
                *_card("90001", 1, "4"),
            ]
            if self.scrolled:
                tokens += _card("90002", 1, "4") + ["没有更多了"]
        content = [Control(self, token, rect=(180, 150, 500, 190)) if token == "订单号搜索"
                   else Control(self, token) for token in tokens]
        if self.page == "orders" and not self.login:
            edit = Control(self, "", "EditControl", rect=(180, 150, 500, 190))
            edit.value = self.search_query
            wrapper = Control(
                self,
                "",
                "EditControl",
                rect=(180, 150, 500, 190),
                children=[edit] if self.search_shape == 2 else [],
            )
            wrapper.value = "provider-specific placeholder metadata"
            content.append(wrapper)
        document = Control(self, "Page-Frame", "DocumentControl", children=content)
        children = [document]
        if self.page == "frozen" and not self.login:
            children = [
                Control(
                    self, "readonly-back", "ImageControl", rect=(120, 120, 140, 140)
                ),
                Control(self, "明日备货", rect=(350, 120, 470, 145)),
                document,
            ]
        elif not self.login:
            children += [
                Control(self, "首页", rect=(200, 1050, 250, 1070)),
                Control(self, "订单管理", rect=(400, 1050, 470, 1070)),
            ]
        if self.page == "picker":
            children += [
                Control(self, "选择器", rect=(150, 390, 300, 410)),
                Control(self, "取消", rect=(250, 610, 350, 650)),
                Control(self, "确认", rect=(400, 610, 500, 650)),
            ]
            for column, (number, suffix, width) in enumerate(
                zip(self.picker, ("年", "月", "日"), (4, 2, 2))
            ):
                for offset in range(-2, 3):
                    label = f"{number + offset:0{width}d}{suffix}"
                    x, y = 200 + column * 150, 500 + offset * 55
                    children.append(Control(self, label, rect=(x, y, x + 50, y + 20)))
        window = Control(
            self,
            "蚂蚁花团供应商",
            "WindowControl",
            rect=(100, 100, 700, 1100),
            children=children,
        )
        return Control(self, "desktop", "PaneControl", children=[window] * self.windows)

    def MoveTo(self, x, y, **kwargs):
        self.pointer = (x, y)

    def GetForegroundWindow(self):
        return 101

    def mouse_event(self, flag, x, y, delta, extra):
        assert flag == self.MouseEventFlag.Wheel
        self.actions.append("wheel")
        if self.page == "picker":
            column = round((self.pointer[0] - 225) / 150)
            self.picker[column] += 1 if delta < 0 else -1
        elif self.page == "frozen":
            assert 220 < self.pointer[1] < 1000 and delta < 0
            self.frozen_index = min(self.frozen_index + 1, len(self.frozen_views) - 1)
        else:
            assert self.page == "orders" and 220 < self.pointer[1] < 1050
            self.scrolled = delta < 0

    def reader(self):
        port = WindowsOrderUiaPort(
            self, desktop_check=lambda: None, clock=lambda: self.now, sleeper=self.wait
        )
        return MayiHuatuanOrderUiaReader(
            port,
            clock=lambda: self.now,
            monotonic=lambda: self.elapsed,
            sleeper=self.wait,
        )


@pytest.mark.parametrize(
    "blocker", ["query", "whitespace", "unreadable", "missing_input"]
)
def test_filtered_or_unreadable_search_never_becomes_trusted_zero(blocker):
    sdk = Desktop()
    if blocker == "query":
        sdk.search_query = "private-order-query"
    if blocker == "whitespace":
        sdk.search_query = " "
    if blocker == "unreadable":
        sdk.search_pattern_available = False
    if blocker == "missing_input":
        sdk.search_shape = 1
    reader = MayiHuatuanOrderUiaReader(
        WindowsOrderUiaPort(
            sdk, desktop_check=lambda: None, clock=lambda: sdk.now, sleeper=sdk.wait
        ),
        clock=lambda: sdk.now,
        monotonic=lambda: sdk.elapsed,
        sleeper=sdk.wait,
    )
    with pytest.raises(UiaReadError) as failure:
        reader.read_orders_read_only(_read_request())
    assert "private" not in str(failure.value)
    assert "选择日期" not in sdk.actions


@pytest.mark.parametrize(
    "windows,login,opens", [(0, False, True), (2, False, False), (1, True, False)]
)
def test_uri_fallback_only_opens_a_missing_miniapp_and_reuses_login(
    tmp_path, monkeypatch, windows, login, opens
):
    from app.adapters import mayi_huatuan_windows_uia as native

    sdk = Desktop(windows=windows, login=login)
    uri_file = tmp_path / "private-uri.txt"
    uri_file.write_text(
        "weixin://dl/business/?t=private-launch-token", encoding="utf-8"
    )
    calls = []

    def start(uri):
        assert uri == uri_file.read_text(encoding="utf-8")
        calls.append(True)
        sdk.windows = 1

    monkeypatch.setattr(native.os, "startfile", start, raising=False)
    port = WindowsOrderUiaPort(
        sdk,
        uri_file=uri_file,
        desktop_check=lambda: None,
        clock=lambda: sdk.now,
        sleeper=sdk.wait,
    )
    reader = MayiHuatuanOrderUiaReader(
        port, clock=lambda: sdk.now, monotonic=lambda: sdk.elapsed, sleeper=sdk.wait
    )
    if opens:
        assert reader.read_orders_read_only(
            _read_request()
        ).trusted_empty_marker_visible
    else:
        with pytest.raises(UiaReadError):
            reader.read_orders_read_only(_read_request())
        assert not sdk.actions
    assert bool(calls) == opens


def test_public_port_reopens_orders_selects_actual_date_and_qualifies_empty():
    sdk = Desktop()
    capture = sdk.reader().read_orders_read_only(_read_request())
    assert capture.selected_platform_trade_date == date(2026, 10, 4)
    assert capture.trusted_empty_marker_visible and capture.loading_completed
    assert sdk.actions == [
        "activate",
        "首页",
        "订单管理",
        "选择日期",
        "wheel",
        "04日",
        "确认",
        "wheel",
        "wheel",
    ]
    assert sdk.refreshes > 2 * len(sdk.actions)


def test_next_read_dismisses_leftover_picker_before_selecting_and_verifying_date():
    sdk = Desktop()
    sdk.page = "picker"
    capture = sdk.reader().read_orders_read_only(_read_request())
    assert capture.selected_platform_trade_date == date(2026, 10, 4)
    assert sdk.actions.index("取消") < sdk.actions.index("首页") < sdk.actions.index("04日")
    assert sdk.actions.count("确认") == 1


def test_picker_tap_accepts_date_that_only_updates_on_confirm(monkeypatch):
    sdk = Desktop()
    sdk.picker[2] = 5
    tap = Control.Click
    pending = []
    def click(control, **kwargs):
        if sdk.page == "picker" and control.Name == "04日":
            pending.append(4)
            return
        if control.Name == "确认" and pending:
            sdk.picker[2] = pending[-1]
        tap(control, **kwargs)
    monkeypatch.setattr(Control, "Click", click)
    capture = sdk.reader().read_orders_read_only(_read_request())
    assert pending == [4] and capture.selected_platform_trade_date == date(2026, 10, 4)


def test_stale_current_date_reenters_once_and_reads_requested_date(monkeypatch):
    sdk = Desktop()
    target = date(2026, 10, 4)
    sdk.selected = date(2026, 10, 2)
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, clock=lambda: NOW.replace(day=4, hour=1),
                               sleeper=sdk.wait)
    def reenter():
        sdk.actions.append("重新进入")
        sdk.page, sdk.selected = "home", target
    monkeypatch.setattr(port, "_reenter_miniapp", reenter)
    port.open_order_date_read_only(target)
    assert sdk.actions.count("重新进入") == 1 and sdk.actions.count("订单管理") == 2
    assert port._source_context["selected_date"] == target.isoformat()


@pytest.mark.parametrize("valid", [True, False])
def test_wechat_native_menu_requires_three_aligned_capsule_icons(valid):
    from app.adapters.mayi_huatuan_windows_uia import _Node
    sdk = Desktop()
    def node(depth, kind, rect, name=""):
        return _Node(Control(sdk, name, kind, rect), depth, name, kind, rect, True)
    nodes = [node(0, "WindowControl", (0, 0, 720, 1325)),
             node(12, "TextControl", (180, 640, 540, 675), "松开使用 蚂蚁花团供应商 打开"),
             node(9, "GroupControl", (490, 43, 700, 98))]
    for left in (490, 560, 630):
        nodes.append(node(10, "GroupControl", (left, 43, left + 70, 98)))
        nodes.append(node(11, "ImageControl", (left, 33, left + 70, 108)))
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None)
    if valid:
        assert port._capsule_menu(nodes) is nodes[4].control
    else:
        with pytest.raises(UiaReadError, match="WINDOWS_UIA_MINIAPP_MENU_UNAVAILABLE"):
            port._capsule_menu(nodes[:-1])
    assert not sdk.actions


def test_public_port_scrolls_with_overlap_and_complete_totals():
    sdk = Desktop(empty=False)
    capture = sdk.reader().read_orders_read_only(_read_request())
    assert len(capture.rows) == 2 and sum(row.order_qty for row in capture.rows) == 2
    assert capture.no_more_marker_visible and capture.scroll_progress_verified
    assert sdk.scrolled and sdk.actions[-1] == "wheel"


@pytest.mark.parametrize("empty", [False, True])
def test_native_frozen_navigation_returns_home_and_allows_later_closing(empty):
    sdk = Desktop()
    sdk.now, sdk.frozen_empty = FROZEN_NOW, empty
    sdk.frozen_quantity = "0" if empty else "2"
    original_root = sdk.GetRootControl

    def fresh_root():
        sdk.wait(0.01)  # a fresh native capture consumes time even without input
        return original_root()

    sdk.GetRootControl = fresh_root
    port = WindowsOrderUiaPort(
        sdk, desktop_check=lambda: None, clock=lambda: sdk.now, sleeper=sdk.wait
    )
    reader = MayiHuatuanCurrentSalesUiaReader(
        port, clock=lambda: sdk.now, monotonic=lambda: sdk.elapsed, sleeper=sdk.wait
    )
    capture = reader.read_current_trade_day_sales_read_only(_read_request())
    assert capture.end_marker == ("TRUSTED_EMPTY" if empty else "NO_MORE")
    assert sdk.page == "home" and "readonly-back" in sdk.actions
    assert "订单管理" not in sdk.actions and "wheel" not in sdk.actions
    # Historical Closing always uses order navigation, regardless of source phase.
    assert reader.read_orders_read_only(
        _read_request()
    ).selected_platform_trade_date == date(2026, 10, 4)


def test_native_frozen_scroll_reads_overlapping_rows_inside_detail_table():
    from tests.test_mayi_huatuan_uia import _frozen_second_row

    sdk = Desktop()
    sdk.now, sdk.frozen_quantity = FROZEN_NOW, "3"
    sdk.frozen_views = [
        _frozen(tail=False),
        _frozen(tail=False) + _frozen_second_row()[3:],
    ]
    original_root = sdk.GetRootControl

    def fresh_root():
        sdk.wait(0.01)
        return original_root()

    sdk.GetRootControl = fresh_root
    port = WindowsOrderUiaPort(
        sdk, desktop_check=lambda: None, clock=lambda: sdk.now, sleeper=sdk.wait
    )
    reader = MayiHuatuanCurrentSalesUiaReader(
        port, clock=lambda: sdk.now, monotonic=lambda: sdk.elapsed, sleeper=sdk.wait
    )
    capture = reader.read_current_trade_day_sales_read_only(_read_request())
    assert len(capture.rows) == 2 and sum(row.quantity for row in capture.rows) == 3
    assert sdk.actions.count("wheel") == 1 and sdk.page == "home"


@pytest.mark.parametrize("page", ["home", "orders"])
def test_frozen_scroll_refuses_another_page_before_wheel_input(page):
    sdk = Desktop()
    sdk.page = page
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None)
    with pytest.raises(UiaReadError, match="WINDOWS_UIA_FROZEN_SCROLL_SCOPE_INVALID"):
        port.scroll_frozen_sales_read_only()
    assert "wheel" not in sdk.actions


@pytest.mark.parametrize("windows,login", [(0, False), (2, False), (1, True)])
def test_missing_ambiguous_or_login_window_never_receives_input(windows, login):
    sdk = Desktop(windows=windows, login=login)
    with pytest.raises(UiaReadError):
        sdk.reader().read_orders_read_only(_read_request())
    assert not sdk.actions


def test_locked_desktop_stops_before_any_window_read_or_input():
    sdk = Desktop()

    def locked():
        raise UiaReadError("WINDOWS_UIA_DESKTOP_UNAVAILABLE")

    port = WindowsOrderUiaPort(sdk, desktop_check=locked)
    with pytest.raises(UiaReadError, match="DESKTOP_UNAVAILABLE"):
        port.observe_order_page()
    assert sdk.refreshes == 0 and not sdk.actions


@pytest.mark.parametrize("available", [False, True])
def test_scheduler_window_switch_requires_observed_foreground(monkeypatch, available):
    sdk = Desktop()
    foreground = 202
    def switch(window, **kwargs):
        sdk.actions.append("switch")
    def wait(_):
        nonlocal foreground
        if available:
            foreground = 101
    monkeypatch.setattr(Control, "SwitchToThisWindow", switch, raising=False)
    monkeypatch.setattr(sdk, "GetForegroundWindow", lambda: foreground)
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, sleeper=wait)
    if available:
        port._activate()
    else:
        with pytest.raises(UiaReadError, match="WINDOWS_UIA_ACTIVATION_FAILED"):
            port._activate()
    assert sdk.actions == ["activate", "switch"]


def test_activate_uses_win32_foreground_fallback_and_still_verifies_foreground(monkeypatch):
    import app.adapters.mayi_huatuan_windows_uia as mod

    sdk = Desktop()
    foreground = 202
    fallback_handles = []

    def switch(window, **kwargs):
        sdk.actions.append("switch")

    def fake_fallback(handle):
        nonlocal foreground
        fallback_handles.append(handle)
        foreground = handle
        return True

    monkeypatch.setattr(Control, "SwitchToThisWindow", switch, raising=False)
    monkeypatch.setattr(sdk, "GetForegroundWindow", lambda: foreground)
    monkeypatch.setattr(mod, "activate_window_foreground", fake_fallback)
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, sleeper=lambda _: None)
    port._activate()
    assert sdk.actions == ["activate", "switch"]
    assert fallback_handles == [101]


@pytest.mark.parametrize("iconic,expected_show", [(False, 5), (True, 9)])
def test_activate_window_foreground_attaches_and_always_detaches_threads(
    monkeypatch, iconic, expected_show
):
    import app.uia_process as proc_mod

    events = []

    class FakeFn:
        def __init__(self, impl):
            self.impl = impl
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self.impl(*args)

    class FakeUser32:
        IsWindow = FakeFn(lambda hwnd: hwnd == 9001)
        GetForegroundWindow = FakeFn(lambda: 4001)
        GetWindowThreadProcessId = FakeFn(lambda hwnd, _pid: 41 if hwnd == 4001 else 91)
        IsIconic = FakeFn(lambda _hwnd: iconic)
        ShowWindow = FakeFn(lambda hwnd, cmd: events.append(("show", hwnd, cmd)) or True)
        AttachThreadInput = FakeFn(
            lambda cur, other, attach: events.append(("attach", cur, other, attach)) or True
        )
        BringWindowToTop = FakeFn(lambda hwnd: events.append(("top", hwnd)) or True)
        SetForegroundWindow = FakeFn(lambda hwnd: events.append(("fg", hwnd)) or True)

    class FakeKernel32:
        GetCurrentThreadId = FakeFn(lambda: 11)

    monkeypatch.setattr(proc_mod.sys, "platform", "win32")
    monkeypatch.setattr(
        proc_mod.ctypes,
        "WinDLL",
        lambda name, **_kw: FakeUser32() if name == "user32" else FakeKernel32(),
        raising=False,
    )
    assert proc_mod.activate_window_foreground(9001) is True
    assert events == [
        ("attach", 11, 41, True),
        ("attach", 11, 91, True),
        ("show", 9001, expected_show),
        ("top", 9001),
        ("fg", 9001),
        ("attach", 11, 91, False),
        ("attach", 11, 41, False),
    ]
    assert proc_mod.activate_window_foreground(101) is False
    assert proc_mod.activate_window_foreground(0) is False
    assert proc_mod.activate_window_foreground(True) is False


def test_focus_changed_before_input_stops_without_clicking_another_app():
    sdk = Desktop()
    sdk.GetForegroundWindow = lambda: 0
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None)
    with pytest.raises(UiaReadError, match="WINDOWS_UIA_FOCUS_CHANGED"):
        port._click("首页", footer=True)
    assert not sdk.actions


@pytest.mark.parametrize(
    "stale_count,hresult,accepted",
    [(1, -2147220991, True), (3, -2147220991, False), (1, -1, False)],
)
def test_only_navigation_stale_elements_trigger_bounded_whole_tree_retry(
    stale_count, hresult, accepted
):
    sdk = Desktop()
    original = sdk.GetRootControl
    calls = []

    class PublicSdkError(Exception):
        pass

    def root():
        calls.append(True)
        if len(calls) <= stale_count:
            error = PublicSdkError("synthetic-private-field")
            error.hresult = hresult
            raise error
        return original()

    sdk.GetRootControl = root
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, sleeper=sdk.wait)
    if accepted:
        assert "暂无订单" in port.observe_order_page().tree
        assert len(calls) == 2
    else:
        with pytest.raises(Exception):
            port.observe_order_page()
        assert len(calls) == min(stale_count, 3)


@pytest.mark.parametrize("variant", ["hidden_label", "nested_button"])
def test_native_frozen_entry_ignores_hidden_labels_and_selects_unique_button(variant):
    sdk = Desktop()
    sdk.now, sdk.frozen_quantity = FROZEN_NOW, "2"
    original = sdk.GetRootControl

    def root():
        sdk.wait(0.01)
        value = original()
        if sdk.page == "home":
            document = value.GetChildren()[0].GetChildren()[0]
            label = Control(sdk, "明日备货")
            if variant == "hidden_label":
                label.IsOffscreen = True
                document.children.append(label)
            else:
                document.children.append(Control(sdk, "明日备货", "ButtonControl", children=[label]))
        return value

    sdk.GetRootControl = root
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, clock=lambda: sdk.now, sleeper=sdk.wait)
    reader = MayiHuatuanCurrentSalesUiaReader(port, clock=lambda: sdk.now, monotonic=lambda: sdk.elapsed, sleeper=sdk.wait)
    result = reader.read_current_trade_day_sales_read_only(_read_request())
    assert result.end_marker == "NO_MORE" and sdk.page == "home"
    assert sdk.actions.count("明日备货") == 1


def test_native_frozen_entry_rejects_two_visible_buttons_before_click():
    sdk = Desktop()
    sdk.now = FROZEN_NOW
    original = sdk.GetRootControl
    def root():
        value = original()
        document = value.GetChildren()[0].GetChildren()[0]
        document.children.extend([Control(sdk, "明日备货", "ButtonControl"),
                                  Control(sdk, "明日备货", "ButtonControl")])
        return value
    sdk.GetRootControl = root
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, clock=lambda: sdk.now, sleeper=sdk.wait)
    port.open_home_read_only()
    with pytest.raises(UiaReadError):
        port.open_frozen_sales_read_only()
    assert "明日备货" not in sdk.actions


def sleeping_deadline_worker(connection, request, seconds, uri_file, credential_config=None, absolute_deadline=None):
    import time
    time.sleep(5)


@pytest.mark.parametrize("resumed", [False, True])
def test_native_absolute_deadline_blocks_spawn_or_cancels_owned_child(resumed):
    from datetime import timedelta
    import multiprocessing
    base = FROZEN_NOW
    calls = []
    def clock():
        calls.append(True)
        return base if resumed and len(calls) == 1 else base + timedelta(hours=3)
    before = {p.pid for p in multiprocessing.active_children()}
    reader = WindowsMayiHuatuanOrderReader(worker_target=sleeping_deadline_worker,
                absolute_deadline=base + timedelta(minutes=1), clock=clock)
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_STOP_DEADLINE$"):
        reader.read_orders_read_only(_read_request())
    assert len(calls) == (2 if resumed else 1)
    assert {p.pid for p in multiprocessing.active_children()} == before


def test_native_child_deadline_precedes_desktop_and_sdk_access(monkeypatch):
    from app.adapters import mayi_huatuan_windows_uia as native
    messages = []
    connection = SimpleNamespace(send=lambda value: messages.append(value), close=lambda: None)
    monkeypatch.setattr(native, "uia_utc_now", lambda: FROZEN_NOW)
    def forbidden():
        raise AssertionError("desktop must not be touched after deadline")
    monkeypatch.setattr(native, "require_interactive_desktop", forbidden)
    native._read_worker(connection, _read_request(), 55, None, absolute_deadline=FROZEN_NOW)
    assert messages == [("error", "WINDOWS_UIA_STOP_DEADLINE")]


def known_error_worker(connection, request, seconds, uri_file):
    connection.send(("error", "WINDOWS_UIA_LOGIN_REQUIRED"))
    connection.close()


def test_child_fixed_login_reason_survives_without_private_error_text():
    reader = WindowsMayiHuatuanOrderReader(worker_target=known_error_worker)
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_LOGIN_REQUIRED$"):
        reader.read_orders_read_only(_read_request())


def test_uri_config_reads_utf8_and_never_includes_bad_uri_in_error(tmp_path):
    uri = tmp_path / "uri.txt"
    uri.write_text("weixin://dl/business/?t=synthetic-secret\n", encoding="utf-8")
    assert _validated_uri_file(uri).endswith("synthetic-secret")
    uri.write_text("https://example.test/private-secret", encoding="utf-8")
    with pytest.raises(UiaReadError) as error:
        _validated_uri_file(uri)
    assert str(error.value) == "WINDOWS_UIA_URI_CONFIG_INVALID"


def capture_worker(connection, request, seconds, uri_file):
    connection.send(
        (
            "capture",
            MayiHuatuanOrderPageCapture(
                request.requested_platform_trade_date,
                NOW,
                NOW,
                True,
                True,
                False,
                True,
                1,
            ),
        )
    )
    connection.close()


def private_error_worker(connection, request, seconds, uri_file):
    connection.send(("error", "weixin://dl/business/?t=synthetic-private-secret"))
    connection.close()


def hung_worker(connection, request, seconds, uri_file):
    time.sleep(30)


def wrong_date_worker(connection, request, seconds, uri_file):
    connection.send(
        (
            "capture",
            MayiHuatuanOrderPageCapture(
                date(2026, 10, 1), NOW, NOW, True, True, False, True, 1
            ),
        )
    )
    connection.close()


def frozen_capture_worker(connection, request, seconds, uri_file):
    connection.send(
        (
            "capture",
            CurrentTradeDaySalesCapture(
                request.requested_platform_trade_date,
                FROZEN_NOW,
                FROZEN_NOW,
                (CurrentTradeDaySalesRow("合成玫瑰甲", "D级", 2),),
                "扎",
                True,
                "NO_MORE",
                "OWNER_CONFIRMED_SALES_DAY",
                "a" * 64,
                "b" * 64,
            ),
        )
    )
    connection.close()


def order_takeover_worker(connection, request, seconds, uri_file):
    connection.send(("capture", None))
    connection.close()


def product_worker(connection, request, seconds, uri_file, *, full=False):
    from app.adapters.mayi_huatuan_uia import UiaProductList, UiaProductScan
    started = NOW - timedelta(hours=3)  # Shanghai daytime, same requested day.
    def page(name):
        return UiaProductList(name, None, None, 0, (), "TRUSTED_EMPTY", started, started, "a" * 64)
    connection.send(("capture", UiaProductScan(started, started, page("online" if full else "today"),
                                             page("waiting" if full else "online"), full)))
    connection.close()


def full_product_worker(connection, request, seconds, uri_file):
    product_worker(connection, request, seconds, uri_file, full=True)


class ListingControl(Control):
    def Click(self, **kwargs):
        super().Click(**kwargs)
        if self.Name == "商品管理":
            self.sdk.page, self.sdk.listing_page = "listing", "online"
            self.sdk.listing_loaded = False
        elif self.Name in {"上架中", "待上架"}:
            self.sdk.listing_page = "online" if self.Name == "上架中" else "waiting"
            self.sdk.listing_loaded, self.sdk.listing_at_top = False, False


class ListingDesktop(Desktop):
    """Original END/HOME and tab route, with no OS input or real SDK."""

    def __init__(self, *, empty=False):
        super().__init__()
        self.page, self.now = "home", NOW - timedelta(hours=8)
        self.listing_page, self.listing_empty = "online", empty
        self.listing_empty_marker = "暂无信息"
        self.empty_pages, self.grade, self.quantity = set(), "B级", "7"
        self.listing_loaded, self.listing_at_top = False, False
        self.end_missing = self.home_missing = self.focus_after_end = False
        self.initial_fields_loading = self.invalid_focus_name = False
        self.stop_after_end = self.stopped = self.focus_lost = False

    def GetRootControl(self):
        from app.adapters.mayi_huatuan_uia import _tokens

        if self.page != "listing":
            root = super().GetRootControl()
            if self.page == "home":
                root.children[0].children.append(ListingControl(
                    self, "商品管理", rect=(300, 1050, 370, 1070)))
            return root
        self.refreshes += 1
        tokens = ["商品名称搜索", "上架中", "待上架", "筛选", "等级"]
        if self.listing_empty or self.listing_page in self.empty_pages:
            tokens.append(self.listing_empty_marker)
        elif self.home_missing and self.listing_loaded and self.listing_at_top:
            tokens.append("加载中")
        else:
            # Start from a retained middle/bottom position. END loads the list;
            # HOME exposes the complete element tree for the one full read.
            names = ("合成玫瑰甲", "合成玫瑰乙") if self.listing_loaded and self.listing_at_top else ("合成玫瑰乙",)
            for name in names:
                if self.invalid_focus_name:
                    name = "下架"
                values = _tokens(_native_snapshot(self.listing_page, name=name, grade=self.grade,
                                                 qty=self.quantity, tail=False).tree)
                body = values[values.index(self.grade):values.index("首页")]
                if self.initial_fields_loading and not self.listing_loaded:
                    body = body[:3] + ["价格暂缺", "下架" if self.listing_page == "online" else "上架"]
                tokens += body
            if self.listing_loaded:
                tokens.append("没有更多了")
        content = [ListingControl(self, token,
                                  rect=(180, 150, 500, 190) if token == "商品名称搜索" else (180, 200, 500, 220))
                   for token in tokens]
        edit = ListingControl(self, "", "EditControl", rect=(180, 150, 500, 190))
        edit.value = self.search_query
        content.append(ListingControl(self, "", "EditControl", rect=(180, 150, 500, 190), children=[edit]))
        frame = ListingControl(self, "Page-Frame", "DocumentControl", children=content)
        window = ListingControl(self, "蚂蚁花团供应商", "WindowControl", rect=(100, 100, 700, 1100),
                                children=[frame, ListingControl(self, "首页", rect=(200, 1050, 250, 1070)),
                                          ListingControl(self, "商品管理", rect=(300, 1050, 370, 1070))])
        return ListingControl(self, "desktop", "PaneControl", children=[window])

    def SendKeys(self, key, **kwargs):
        assert self.page == "listing" and key in {"{END}", "{HOME}"}
        self.actions.append(key)
        if key == "{END}":
            self.listing_loaded = not self.end_missing
            self.focus_lost = self.focus_after_end
            self.stopped = self.stop_after_end
        else:
            self.listing_at_top = True

    def GetForegroundWindow(self):
        return 202 if self.focus_lost else 101

    def port(self):
        def desktop_check():
            if self.stopped:
                raise UiaReadError("WINDOWS_UIA_STOP_DEADLINE")
        self.last_port = WindowsOrderUiaPort(self, desktop_check=desktop_check, clock=lambda: self.now, sleeper=self.wait)
        return self.last_port

    def listing_reader(self):
        return MayiHuatuanCurrentSalesUiaReader(self.port(), clock=lambda: self.now, sleeper=self.wait,
                                              monotonic=lambda: self.elapsed, poll_seconds=.5, max_seconds=20)


@pytest.mark.parametrize("case", ["normal", "empty", "initial_fields_loading"])
def test_native_listing_migrates_one_refresh_tab_switch_and_end_home(case):
    empty = case == "empty"
    sdk = ListingDesktop(empty=empty)
    sdk.initial_fields_loading = case == "initial_fields_loading"
    scan = sdk.listing_reader().read_listing_status_read_only(_read_request())
    assert sdk.actions.count("商品管理") == 1 and "首页" not in sdk.actions
    assert [action for action in sdk.actions if action in {"上架中", "待上架"}] == ["上架中", "待上架"]
    assert sdk.actions.count("{END}") == sdk.actions.count("{HOME}") == (0 if empty else 2)
    assert "wheel" not in sdk.actions
    assert len(scan.first.rows) == len(scan.second.rows) == (0 if empty else 2)
    assert scan.first.end_marker == scan.second.end_marker == ("TRUSTED_EMPTY" if empty else "NO_MORE")


def test_native_listing_departure_from_section_repeats_required_refresh():
    sdk = ListingDesktop()
    port = sdk.port()
    port.open_listing_page_read_only("online")
    sdk.page = "home"  # An external navigation invalidates section reuse.
    port.open_listing_page_read_only("waiting")
    assert sdk.actions.count("商品管理") == 2


@pytest.mark.parametrize("empty_pages", [{"online"}, {"waiting"}, {"online", "waiting"}])
def test_native_listing_original_shadowbot_empty_marker_keeps_single_tour(empty_pages):
    sdk = ListingDesktop()
    sdk.empty_pages, sdk.listing_empty_marker = empty_pages, "暂无商品"
    scan = sdk.listing_reader().read_listing_status_read_only(_read_request())
    assert sdk.actions.count("商品管理") == 1
    assert [a for a in sdk.actions if a in {"上架中", "待上架"}] == ["上架中", "待上架"]
    for page in (scan.first, scan.second):
        assert page.end_marker == ("TRUSTED_EMPTY" if page.page in empty_pages else "NO_MORE")
        assert len(page.rows) == (0 if page.page in empty_pages else 2)
    assert sdk.actions.count("{END}") == sdk.actions.count("{HOME}") == 2-len(empty_pages)
    assert "wheel" not in sdk.actions and "首页" not in sdk.actions
    assert all(a not in sdk.actions for a in ("上架", "下架", "编辑", "添加商品"))


@pytest.mark.parametrize("fault", ["unbound", "filtered", "stale", "header", "missing_marker", "partial_row"])
def test_native_listing_original_empty_marker_keeps_source_qualification(fault):
    from dataclasses import replace
    from app.adapters.mayi_huatuan_uia import parse_product_list
    from tests.test_mayi_huatuan_uia import _tree
    snapshot = _native_snapshot("online")
    context = dict(snapshot.source_context)
    tokens = ["商品名称搜索", "上架中", "待上架", "筛选", "等级", "暂无商品", "首页", "商品管理"]
    if fault == "filtered":
        context["search_empty"] = False
    elif fault == "stale":
        context["observed_at"] = (snapshot.observed_at-timedelta(seconds=121)).isoformat()
    elif fault == "header":
        tokens.remove("等级")
    elif fault == "missing_marker":
        tokens.remove("暂无商品")
    elif fault == "partial_row":
        tokens[6:6] = ["B级", "合成玫瑰甲"]
    with pytest.raises(UiaReadError):
        parse_product_list(replace(snapshot, tree=_tree(tokens), source_context=None if fault == "unbound" else context), page="online")


@pytest.mark.parametrize("warning,code", [("网络异常", "UIA_NETWORK_OR_LOAD_ERROR"), ("操作过于频繁", "UIA_PLATFORM_RESTRICTED"), ("FILTERED", "UIA_READER_PORT_FAILED")])
def test_native_listing_original_empty_marker_does_not_mask_page_failure(monkeypatch, warning, code):
    sdk = ListingDesktop(empty=True)
    sdk.listing_empty_marker = "暂无商品"
    if warning == "FILTERED":
        sdk.search_query = "synthetic filter"
    original = sdk.GetRootControl
    def roots():
        root = original()
        if sdk.page == "listing" and warning != "FILTERED":
            doc = next(c for c in root.children[0].children if c.ControlTypeName == "DocumentControl")
            doc.children.append(ListingControl(sdk, warning))
        return root
    monkeypatch.setattr(sdk, "GetRootControl", roots)
    with pytest.raises(UiaReadError, match=code):
        sdk.listing_reader().read_listing_status_read_only(_read_request())
    assert "{END}" not in sdk.actions and "{HOME}" not in sdk.actions and "wheel" not in sdk.actions
    assert "待上架" not in sdk.actions
    assert sdk.actions.count("商品管理") <= (2 if warning == "网络异常" else 1)


@pytest.mark.parametrize("message,tours", [("网络异常", 2), ("加载中", 1)])
def test_native_listing_empty_after_transient_notice_requires_reentry_only_for_network(monkeypatch, message, tours):
    sdk = ListingDesktop(empty=True)
    sdk.listing_empty_marker = "暂无商品"
    original = sdk.GetRootControl
    listing_reads = 0
    def roots():
        nonlocal listing_reads
        root = original()
        if sdk.page == "listing":
            listing_reads += 1
            # First post-tab readiness observation, then the toast disappears.
            if listing_reads == 5:
                doc = next(c for c in root.children[0].children if c.ControlTypeName == "DocumentControl")
                doc.children.append(ListingControl(sdk, message))
        return root
    monkeypatch.setattr(sdk, "GetRootControl", roots)
    reader = sdk.listing_reader()
    scan = reader.read_listing_status_read_only(_read_request())
    assert scan.first.rows == scan.second.rows == ()
    assert sdk.actions.count("商品管理") == tours
    assert reader._recovery_used == (message == "网络异常")
    assert all(a not in sdk.actions for a in ("{END}", "{HOME}", "wheel"))


@pytest.mark.parametrize("cleared", [True, False])
def test_listing_clears_only_bound_filter_and_rereads_unfiltered_page(monkeypatch, cleared):
    sdk = ListingDesktop(empty=True)
    sdk.search_query = "合成筛选"
    writes = []
    original = sdk.GetRootControl

    def root():
        tree = original()
        if sdk.page != "listing" or not sdk.search_query:
            return tree
        doc = tree.children[0].children[0]
        doc.children = [c for c in doc.children if c.Name != "商品名称搜索"]
        outer = next(c for c in doc.children if c.ControlTypeName == "EditControl")
        edit = outer.children[0]
        def clear(value):
            writes.append(value)
            if cleared:
                sdk.search_query = value
        edit.IsPassword = False
        edit.GetValuePattern = lambda: SimpleNamespace(Value=sdk.search_query, IsReadOnly=False, SetValue=clear)
        return tree
    monkeypatch.setattr(sdk, "GetRootControl", root)
    if cleared:
        scan = sdk.listing_reader().read_listing_status_read_only(_read_request())
        assert scan.full and sdk.actions.count("商品管理") == 2
    else:
        with pytest.raises(UiaReadError):
            sdk.listing_reader().read_listing_status_read_only(_read_request())
        assert "待上架" not in sdk.actions
    assert writes == [""]


def test_native_listing_missing_name_never_focuses_a_product_action():
    sdk = ListingDesktop()
    sdk.invalid_focus_name = True
    with pytest.raises(UiaReadError, match="^UIA_READER_PORT_FAILED$"):
        sdk.listing_reader().read_listing_status_read_only(_read_request())
    assert sdk.last_port.failure_code == "WINDOWS_UIA_LIST_FOCUS_UNAVAILABLE"
    assert all(action not in sdk.actions for action in ("上架", "下架", "编辑", "{END}", "{HOME}"))


@pytest.mark.parametrize("fault,code", [
    ("end_missing", "WINDOWS_UIA_LIST_END_NOT_CONFIRMED"),
    ("home_missing", "WINDOWS_UIA_LIST_TOP_NOT_CONFIRMED"),
    ("focus_after_end", "WINDOWS_UIA_FOCUS_CHANGED"),
    ("stop_after_end", "WINDOWS_UIA_STOP_DEADLINE"),
    ("filtered", "WINDOWS_UIA_FILTERED_ORDERS"),
])
def test_native_listing_failed_loading_or_stopped_input_does_not_start_another_tour(fault, code):
    sdk = ListingDesktop()
    if fault == "filtered":
        sdk.search_query = "synthetic filter"
    else:
        setattr(sdk, fault, True)
    expected = code if fault in {"focus_after_end", "stop_after_end"} else "UIA_READER_PORT_FAILED"
    with pytest.raises(UiaReadError, match=f"^{expected}$"):
        sdk.listing_reader().read_listing_status_read_only(_read_request())
    assert sdk.last_port.failure_code == code
    assert "待上架" not in sdk.actions and sdk.actions.count("商品管理") == 1
    assert sdk.actions.count("{END}") == (0 if fault == "filtered" else 1)
    assert sdk.actions.count("{HOME}") == (1 if fault in {"end_missing", "home_missing"} else 0)


@pytest.mark.parametrize("full", [False, True])
def test_product_scan_uses_bounded_worker_and_rejects_wrong_mode(full):
    reader = WindowsMayiHuatuanOrderReader(light_worker_target=product_worker,
                                           listing_worker_target=full_product_worker)
    method = reader.read_listing_status_read_only if full else reader.read_light_scan_read_only
    result = method(_read_request())
    assert result.full is full and result.second.end_marker == "TRUSTED_EMPTY"
    if full:
        reader.listing_worker_target = product_worker
    else:
        reader.light_worker_target = full_product_worker
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_READ_FAILED$"):
        method(_read_request())


def failed_login_worker(connection, request, seconds, uri_file):
    connection.send(("error", "WINDOWS_UIA_LOGIN_ATTEMPT_FAILED"))
    connection.close()


@pytest.mark.parametrize("ready_after", [3, None])
def test_native_uri_waits_for_one_launch_and_never_relaunches(tmp_path, monkeypatch, ready_after):
    from app.adapters import mayi_huatuan_windows_uia as native
    sdk = Desktop(windows=0)
    uri = tmp_path / "uri.txt"
    uri.write_text("weixin://launchapplet/?appid=synthetic", encoding="utf-8")
    launches = []
    monkeypatch.setattr(native.os, "startfile", lambda value: launches.append(True), raising=False)
    def wait(seconds):
        sdk.wait(seconds)
        if ready_after is not None and sdk.elapsed >= ready_after:
            sdk.windows = 1
    port = WindowsOrderUiaPort(sdk, uri_file=uri, desktop_check=lambda: None, clock=lambda: sdk.now, sleeper=wait)
    if ready_after is not None:
        port.open_home_read_only()
        assert sdk.page == "home" and sdk.elapsed >= ready_after
    else:
        with pytest.raises(UiaReadError, match="WINDOWS_UIA_LAUNCH_TIMEOUT"):
            port.open_home_read_only()
        with pytest.raises(UiaReadError, match="WINDOWS_UIA_TARGET_WINDOW_UNAVAILABLE"):
            port.open_home_read_only()
        assert sdk.elapsed == 20
    assert launches == [True]


def test_native_uri_deadline_stops_waiting_before_ready(tmp_path, monkeypatch):
    from app.adapters import mayi_huatuan_windows_uia as native
    sdk = Desktop(windows=0)
    uri = tmp_path / "uri.txt"
    uri.write_text("weixin://launchapplet/?appid=synthetic", encoding="utf-8")
    launches = []
    monkeypatch.setattr(native.os, "startfile", lambda value: launches.append(True), raising=False)
    def deadline():
        if sdk.elapsed >= 1:
            raise UiaReadError("WINDOWS_UIA_STOP_DEADLINE")
    port = WindowsOrderUiaPort(sdk, uri_file=uri, desktop_check=deadline, sleeper=sdk.wait)
    with pytest.raises(UiaReadError, match="WINDOWS_UIA_STOP_DEADLINE"):
        port.open_home_read_only()
    assert launches == [True] and sdk.elapsed == 1 and not sdk.actions


@pytest.mark.parametrize("marker", ["操作过于频繁", "请输入验证码", "账号或密码错误"])
def test_native_terminal_ui_blocks_input_and_credential_access(monkeypatch, marker):
    sdk = Desktop()
    original = sdk.GetRootControl
    def roots():
        root = original()
        doc = next(c for c in root.children[0].children if c.ControlTypeName == "DocumentControl")
        doc.children.append(Control(sdk, marker))
        return root
    monkeypatch.setattr(sdk, "GetRootControl", roots)
    def credentials():
        raise AssertionError("terminal UI must precede credential access")
    port = WindowsOrderUiaPort(sdk, credentials=credentials, desktop_check=lambda: None)
    with pytest.raises(UiaReadError, match="UIA_PLATFORM_RESTRICTED|UIA_LOGIN_VERIFICATION_REQUIRED|UIA_LOGIN_CREDENTIALS_REJECTED"):
        port.open_home_read_only()
    assert sdk.actions == []


@pytest.mark.parametrize("placement", ["outside_document", "hidden", "retained_document"])
def test_native_restriction_checks_visible_shell_without_reusing_old_warnings(monkeypatch, placement):
    sdk = Desktop()
    sdk.page = "home"
    original = sdk.GetRootControl
    def roots():
        root = original()
        warning = Control(sdk, "操作过于频繁")
        if placement == "retained_document":
            root.children[0].children.insert(0, Control(sdk, "Page-Frame", "DocumentControl", children=[warning]))
        else:
            warning.IsOffscreen = placement == "hidden"
            root.children[0].children.append(warning)
        return root
    monkeypatch.setattr(sdk, "GetRootControl", roots)
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None)
    if placement == "outside_document":
        with pytest.raises(UiaReadError, match="UIA_PLATFORM_RESTRICTED"):
            port.open_home_read_only()
        assert sdk.actions == []
    else:
        port.open_home_read_only()
        assert sdk.actions == ["activate"]


def test_native_local_network_reentry_uses_existing_home_and_frozen_navigation(monkeypatch):
    sdk = Desktop()
    sdk.now = FROZEN_NOW
    original_root = sdk.GetRootControl
    def roots():
        sdk.wait(0.01)
        root = original_root()
        if sdk.page == "frozen" and sdk.actions.count("明日备货") < 2:
            doc = next(c for c in root.children[0].children if c.ControlTypeName == "DocumentControl")
            doc.children = [Control(sdk, "网络异常")]
        return root
    monkeypatch.setattr(sdk, "GetRootControl", roots)
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, clock=lambda: sdk.now, sleeper=sdk.wait)
    reader = MayiHuatuanCurrentSalesUiaReader(port, clock=lambda: sdk.now, monotonic=lambda: sdk.elapsed, sleeper=sdk.wait)
    capture = reader.read_current_trade_day_sales_read_only(_read_request(date(2026, 10, 4)))
    assert sum(row.quantity for row in capture.rows) == 2
    assert sdk.actions.count("明日备货") == 2
    assert "订单管理" not in sdk.actions and "wheel" not in sdk.actions
    assert reader._recovery_used and port._recovery_attempted


@pytest.mark.parametrize("notice,reject_again", [("网络异常", False), ("网络异常", True), ("加载中", False)])
def test_native_network_error_then_empty_requires_a_new_page_request(monkeypatch, notice, reject_again):
    # Real outage showed an error toast disappearing into an empty view. The
    # zero must not qualify until an explicit, successful local re-entry.
    sdk = Desktop()
    sdk.now, sdk.frozen_quantity, sdk.frozen_empty = FROZEN_NOW, "0", True
    original_root = sdk.GetRootControl
    reads = {}
    def roots():
        sdk.wait(0.01)
        root = original_root()
        if sdk.page == "frozen":
            entry = sdk.actions.count("明日备货")
            reads[entry] = reads.get(entry, 0) + 1
            if (entry == 1 or reject_again) and reads[entry] <= 2:
                doc = next(c for c in root.children[0].children if c.ControlTypeName == "DocumentControl")
                doc.children = [Control(sdk, notice)]
        return root
    monkeypatch.setattr(sdk, "GetRootControl", roots)
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, clock=lambda: sdk.now, sleeper=sdk.wait)
    reader = MayiHuatuanCurrentSalesUiaReader(port, clock=lambda: sdk.now, monotonic=lambda: sdk.elapsed, sleeper=sdk.wait)
    if reject_again:
        with pytest.raises(UiaReadError, match="UIA_NETWORK_OR_LOAD_ERROR") as failure:
            reader.read_current_trade_day_sales_read_only(_read_request(date(2026, 10, 4)))
        assert failure.value.diagnostics["recoveries"] == 1
    else:
        capture = reader.read_current_trade_day_sales_read_only(_read_request(date(2026, 10, 4)))
        assert capture.rows == ()
    assert reader._recovery_used == port._recovery_attempted == (notice == "网络异常")
    assert sdk.actions.count("明日备货") == (2 if notice == "网络异常" else 1)
    assert "订单管理" not in sdk.actions and "wheel" not in sdk.actions


@pytest.mark.parametrize("blocker", ["budget", "focus"])
def test_native_local_recovery_cannot_bypass_budget_focus_or_launch_uri(monkeypatch, blocker):
    sdk = Desktop()
    if blocker == "focus":
        monkeypatch.setattr(sdk, "GetForegroundWindow", lambda: 999)
    port = WindowsOrderUiaPort(sdk, uri_file="must-not-be-used", desktop_check=lambda: None)
    with pytest.raises(UiaReadError, match="UIA_READER_TIME_BUDGET_EXCEEDED|WINDOWS_UIA_FOCUS_CHANGED"):
        port.recover_read_only_page(page="frozen", reason="UIA_NETWORK_OR_LOAD_ERROR", should_continue=lambda: blocker != "budget")
    assert sdk.actions == [] and not port._uri_opened


def test_native_login_expiry_reuses_the_existing_login_entry_only_once(monkeypatch):
    sdk = Desktop(login=True)
    sdk.page = "frozen"
    port = WindowsOrderUiaPort(sdk, credentials=lambda: None, desktop_check=lambda: None, sleeper=sdk.wait)
    recovered = []
    def existing_login_entry():
        recovered.append(True)
        sdk.login, sdk.page = False, "home"
        port._login_attempted, port._login_authenticated = True, True
    monkeypatch.setattr(port, "_login", existing_login_entry)
    port.recover_read_only_page(page="frozen", reason="UIA_LOGIN_REQUIRED", should_continue=lambda: True)
    assert recovered == [True] and sdk.page == "frozen"
    with pytest.raises(UiaReadError, match="WINDOWS_UIA_RECOVERY_NOT_ALLOWED"):
        port.recover_read_only_page(page="frozen", reason="UIA_LOGIN_REQUIRED", should_continue=lambda: True)
    assert recovered == [True]


def diagnostic_error_worker(connection, request, seconds, uri_file):
    connection.send(("error", "UIA_READER_TIME_BUDGET_EXCEEDED", {
        "stage": "FROZEN_DETAIL", "last_reason": "UIA_FROZEN_HEADER_MISMATCH", "observations": 9, "recoveries": 1,
    }))
    connection.close()


def restricted_worker(connection, request, seconds, uri_file):
    connection.send(("error", "UIA_PLATFORM_RESTRICTED"))
    connection.close()


def network_failure_worker(connection, request, seconds, uri_file):
    connection.send(("error", "UIA_NETWORK_OR_LOAD_ERROR"))
    connection.close()


def test_repeated_network_failure_halts_native_host_only_after_second_read():
    reader = WindowsMayiHuatuanOrderReader(current_sales_worker_target=network_failure_worker)
    for expected in ("", "UIA_PERSISTENT_NETWORK_OR_LOAD_ERROR"):
        with pytest.raises(UiaReadError, match="UIA_NETWORK_OR_LOAD_ERROR"):
            reader.read_current_trade_day_sales_read_only(_read_request())
        assert reader.stop_reason == expected
    with pytest.raises(UiaReadError, match="UIA_PERSISTENT_NETWORK_OR_LOAD_ERROR"):
        reader.read_current_trade_day_sales_read_only(_read_request())


def unsafe_diagnostic_worker(connection, request, seconds, uri_file):
    connection.send(("error", "UIA_READER_TIME_BUDGET_EXCEEDED", {"stage": "FROZEN_DETAIL", "private": "secret-url"}))
    connection.close()


def test_native_failure_context_survives_ipc_and_terminal_state_blocks_another_worker():
    reader = WindowsMayiHuatuanOrderReader(worker_target=diagnostic_error_worker)
    with pytest.raises(UiaReadError, match="FROZEN_DETAIL.*UIA_FROZEN_HEADER_MISMATCH") as failure:
        reader.read_orders_read_only(_read_request())
    assert failure.value.code == "UIA_READER_TIME_BUDGET_EXCEEDED"
    assert failure.value.diagnostics["recoveries"] == 1
    reader = WindowsMayiHuatuanOrderReader(worker_target=restricted_worker)
    with pytest.raises(UiaReadError, match="UIA_PLATFORM_RESTRICTED"):
        reader.read_orders_read_only(_read_request())
    reader.context = SimpleNamespace()
    with pytest.raises(UiaReadError, match="UIA_PLATFORM_RESTRICTED"):
        reader.read_orders_read_only(_read_request())
    with pytest.raises(UiaReadError, match="WINDOWS_UIA_WORKER_EXITED") as failure:
        WindowsMayiHuatuanOrderReader(worker_target=unsafe_diagnostic_worker).read_orders_read_only(_read_request())
    assert "secret" not in str(failure.value)


def test_native_worker_does_not_replace_budget_abort_with_a_prior_network_error(monkeypatch):
    import sys
    from app.adapters import mayi_huatuan_windows_uia as native
    monkeypatch.setattr(native, "require_interactive_desktop", lambda: None)
    monkeypatch.setitem(sys.modules, "uiautomation", SimpleNamespace(Logger=SimpleNamespace(SetLogFile=lambda value: None)))
    monkeypatch.setattr(native, "WindowsOrderUiaPort", lambda *a, **kw: SimpleNamespace(
        failure_code="UIA_NETWORK_OR_LOAD_ERROR", _login_attempted=False, _login_authenticated=False))
    class Reader:
        def __init__(self, *args, **kwargs):
            pass
        def read_orders_read_only(self, request):
            raise UiaReadError("UIA_READER_TIME_BUDGET_EXCEEDED", diagnostics={
                "stage": "FROZEN_DETAIL", "last_reason": "UIA_FROZEN_HEADER_MISMATCH", "recoveries": 1})
    monkeypatch.setattr(native, "MayiHuatuanCurrentSalesUiaReader", Reader)
    messages = []
    connection = SimpleNamespace(send=messages.append, close=lambda: None)
    native._read_worker(connection, _read_request(), 2, None)
    assert messages[0][1] == "UIA_READER_TIME_BUDGET_EXCEEDED"
    assert messages[0][2]["last_reason"] == "UIA_FROZEN_HEADER_MISMATCH"


@pytest.mark.parametrize("extra_field", [False, True])
def test_employee_login_handles_filled_placeholders_and_nested_button_text(monkeypatch, extra_field):
    from app.adapters.mayi_huatuan_windows_uia import _Node
    sdk = Desktop()
    controls = [Control(sdk, "window", "WindowControl", rect=(100, 0, 1500, 1300)),
                Control(sdk, "欢迎使用蚂蚁花团供应商员工端", rect=(200, 200, 1300, 370))]
    fields = []
    for top in ((450, 570, 680) if extra_field else (450, 570)):
        rect = (400, top, 1300, top + 70)
        field = Control(sdk, "", "EditControl", rect=rect)
        field.value = "synthetic-already-filled"
        fields.append(field)
        controls.extend([Control(sdk, "", "EditControl", rect=rect, children=(field,)), field])
    controls.extend([Control(sdk, "登录", "ButtonControl", rect=(300, 750, 1400, 820)),
                     Control(sdk, "登录", rect=(800, 770, 900, 800))])
    nodes = [_Node(c, index, c.Name, c.ControlTypeName,
                   (c.BoundingRectangle.left, c.BoundingRectangle.top, c.BoundingRectangle.right, c.BoundingRectangle.bottom), True)
             for index, c in enumerate(controls)]
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None)
    port._window = controls[0]
    monkeypatch.setattr(port, "_refresh", lambda: nodes)
    monkeypatch.setattr(port, "_active_nodes", lambda ns: ns)
    if extra_field:
        with pytest.raises(UiaReadError, match="^WINDOWS_UIA_LOGIN_FORM_UNAVAILABLE$"):
            port._login_fields()
        assert not sdk.actions
    else:
        assert port._login_fields() == tuple(fields)
        port._click("登录")
        assert sdk.actions == ["登录"]


@pytest.mark.parametrize("drift", [False, True])
def test_native_new_employee_login_and_manual_verification(monkeypatch, drift):
    sdk = Desktop()
    sdk.page = "home"
    original = sdk.GetRootControl
    stage = "main"
    actions = []
    wait_count = 0
    def switch(*args, **kwargs):
        nonlocal stage
        stage = "employee"
        actions.append("switch")
    def submit(*args, **kwargs):
        nonlocal stage
        stage = "otp"
        actions.append("submit")
    def roots():
        tree = original()
        if stage == "home":
            return tree
        window = tree.children[0]
        nodes = []
        if stage == "otp":
            nodes.append(Control(sdk, "请输入验证码"))
        else:
            nodes.append(Control(sdk, "当前登录：员工账号" if stage == "employee" else "当前登录：供应商主账号"))
            tab = Control(sdk, "员工账号")
            tab.Click = switch
            nodes.append(tab)
            for label, private in (("请输入登录手机号", False), ("请输入登录密码", True)):
                edit = Control(sdk, "", "EditControl")
                edit.IsEnabled, edit.IsPassword = True, private and not drift
                edit.GetValuePattern = lambda p=private: SimpleNamespace(
                    IsReadOnly=False, SetValue=lambda value: actions.append("password" if p else "phone") is None)
                group = Control(sdk, "", "GroupControl", children=[Control(sdk, label)])
                nodes.append(Control(sdk, "", "EditControl", children=[group, edit]))
            button = Control(sdk, "登录供应商端", "ButtonControl")
            button.IsEnabled, button.Click = True, submit
            nodes.append(button)
        window.children = [Control(sdk, "Page-Frame", "DocumentControl", children=nodes)]
        return tree
    def wait(_):
        nonlocal stage, wait_count
        if stage == "otp":
            wait_count += 1
            if wait_count == 2:
                stage = "home"
    def credentials():
        actions.append("credentials")
        return SimpleNamespace(account="synthetic", password="synthetic")
    monkeypatch.setattr(sdk, "GetRootControl", roots)
    monkeypatch.setattr(sdk, "GetForegroundWindow", lambda: 202 if stage == "otp" and wait_count == 1 else 101)
    port = WindowsOrderUiaPort(sdk, desktop_check=lambda: None, sleeper=wait, credentials=credentials)
    if drift:
        with pytest.raises(UiaReadError):
            port.open_home_read_only()
        assert actions == ["switch"]
    else:
        port.open_home_read_only()
        assert actions == ["switch", "credentials", "phone", "password", "submit"]
        assert port._login_authenticated and wait_count == 2


def test_failed_login_is_not_repeated_in_the_same_host():
    reader = WindowsMayiHuatuanOrderReader(worker_target=failed_login_worker)
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_LOGIN_ATTEMPT_FAILED$"):
        reader.read_orders_read_only(_read_request())
    reader.context = SimpleNamespace()  # A second process must never be created.
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_LOGIN_ATTEMPT_FAILED$"):
        reader.read_orders_read_only(_read_request())


def test_native_factory_requires_explicit_opt_in_and_available_dependency(monkeypatch):
    from app.adapters import mayi_huatuan_windows_uia as native
    with pytest.raises(UiaReadError, match="^SUPPORTED_SKY_PORT_REQUIRED$"):
        native.build_windows_order_reader()
    monkeypatch.setattr(native.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_DEPENDENCY_UNAVAILABLE$"):
        native.build_windows_order_reader(native=True)
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_COMPOSITION_INVALID$"):
        native.build_windows_order_reader(native=True, sky_port=object())


@pytest.mark.parametrize("worker", [frozen_capture_worker, order_takeover_worker])
def test_current_sales_uses_bounded_worker_and_leaves_historical_contract_intact(
    worker,
):
    reader = WindowsMayiHuatuanOrderReader(
        current_sales_worker_target=worker, worker_target=capture_worker
    )
    result = reader.read_current_trade_day_sales_read_only(_read_request())
    assert (
        result is None
        if worker == order_takeover_worker
        else isinstance(result, CurrentTradeDaySalesCapture)
    )
    assert isinstance(
        reader.read_orders_read_only(_read_request()), MayiHuatuanOrderPageCapture
    )


def test_disposable_process_returns_capture_and_maintains_host_heartbeat():
    reader = WindowsMayiHuatuanOrderReader(worker_target=capture_worker)
    pulses = []
    reader.set_wait_callback(lambda: pulses.append(True) or True)
    capture = reader.read_orders_read_only(_read_request())
    assert capture.trusted_empty_marker_visible and len(pulses) >= 2


def test_desktop_lock_timeout_precedes_child_creation():
    def busy(name, *, timeout_seconds, heartbeat, on_abandoned):
        assert name == DESKTOP_MUTEX and timeout_seconds == 0.25
        assert heartbeat() and on_abandoned is None
        raise ReadFailure("RECORDER_BUSY", stop_round=True)

    reader = WindowsMayiHuatuanOrderReader(
        context=SimpleNamespace(), desktop_lock_factory=busy, desktop_lock_timeout_seconds=0.25,
    )
    assert "WINDOWS_UIA_DESKTOP_LOCK_TIMEOUT" in SAFE_FAILURE_CODES
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_DESKTOP_LOCK_TIMEOUT$"):
        reader.read_orders_read_only(_read_request())
    assert not reader.stop_reason


def test_desktop_lock_wait_renews_sqlite_claim_and_detects_expiry(tmp_path):
    from app.repositories.automation_repository import AutomationRepository
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
    from app.services.automation import AutomationExecutionContext
    from app.services.operational_time import OperationalTimeService
    from tests.test_automation_service import _ensure_run, _job

    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    runtime.init_schema()
    repo = AutomationRepository(runtime)
    now = NOW
    job = repo.upsert_job(_job(job_id="test-orders", job_type="ORDER_SCAN"), now=now)
    run = _ensure_run(repo, job, scheduled_for=now)
    claim = repo.claim_run(run_id=run.run_id, owner_token="owner", now=now, lease_seconds=10)
    assert claim is not None
    context = AutomationExecutionContext(
        claim=claim, repository=repo, operational_time=OperationalTimeService(),
        clock=lambda: now, lease_seconds=10,
    )

    def wait_for_lock(name, *, heartbeat, **kwargs):
        nonlocal now
        now += timedelta(seconds=5)
        assert heartbeat()
        assert repo.get_run(run.run_id).lease_expires_at == now + timedelta(seconds=10)
        now += timedelta(seconds=11)
        assert heartbeat() is False
        raise ReadFailure("DESKTOP_LOCK_CLAIM_LOST", stop_round=True)

    reader = WindowsMayiHuatuanOrderReader(context=SimpleNamespace(), desktop_lock_factory=wait_for_lock)
    reader.set_wait_callback(context.heartbeat)
    with pytest.raises(UiaReadError, match="^WINDOWS_UIA_CLAIM_LOST$"):
        reader.read_orders_read_only(replace(_read_request(), automation_run_id=run.run_id))


def test_abandoned_desktop_lock_resets_before_worker_and_releases_after_exit():
    from unittest.mock import Mock

    events = []
    process = Mock(pid=42)
    process.is_alive.return_value = False
    parent = Mock()
    parent.poll.return_value = True
    parent.recv.return_value = ("capture", None)
    context = SimpleNamespace(Pipe=Mock(return_value=(parent, Mock())), Process=Mock(return_value=process))

    def reset():
        context.Process.assert_not_called()
        events.append("reset")

    @contextmanager
    def abandoned(name, *, on_abandoned, **kwargs):
        assert name == DESKTOP_MUTEX
        on_abandoned()
        yield
        process.start.assert_called_once_with()
        process.join.assert_called_once_with(timeout=1)
        events.append("released")

    reader = WindowsMayiHuatuanOrderReader(
        context=context, desktop_lock_factory=abandoned, on_abandoned_reset=reset,
    )
    assert reader.read_current_trade_day_sales_read_only(_read_request()) is None
    assert events == ["reset", "released"]


@pytest.mark.parametrize("worker", [private_error_worker, wrong_date_worker])
def test_bad_child_result_is_rejected_without_private_error_or_wrong_scope(worker):
    reader = WindowsMayiHuatuanOrderReader(worker_target=worker)
    with pytest.raises(UiaReadError) as error:
        reader.read_orders_read_only(_read_request())
    assert str(error.value) == "WINDOWS_UIA_READ_FAILED"


def test_process_timeout_kills_owned_worker_and_releases_reader_for_retry():
    reader = WindowsMayiHuatuanOrderReader(worker_target=hung_worker, max_seconds=1)
    before = time.monotonic()
    with pytest.raises(UiaReadError, match="WINDOWS_UIA_TIMEOUT"):
        reader.read_orders_read_only(_read_request())
    assert time.monotonic() - before < 9
    reader.worker_target = capture_worker
    assert reader.read_orders_read_only(_read_request()).trusted_empty_marker_visible


def test_claim_loss_stops_owned_worker_and_rejects_result():
    reader = WindowsMayiHuatuanOrderReader(worker_target=hung_worker)
    pulses = iter([True, True, False])
    reader.set_wait_callback(lambda: next(pulses))
    with pytest.raises(UiaReadError, match="WINDOWS_UIA_CLAIM_LOST"):
        reader.read_orders_read_only(_read_request())
    reader.set_wait_callback(None)
    reader.worker_target = capture_worker
    assert reader.read_orders_read_only(_read_request()).trusted_empty_marker_visible


@pytest.mark.parametrize(
    "payload",
    [
        replace(_read_request(), execution_mode="WRITE"),
        replace(_read_request(), platform_name="other"),
    ],
)
def test_invalid_scope_fails_before_child_creation(payload):
    reader = WindowsMayiHuatuanOrderReader(context=SimpleNamespace())
    with pytest.raises(UiaReadError, match="WINDOWS_UIA_REQUEST_SCOPE_INVALID"):
        reader.read_orders_read_only(payload)
