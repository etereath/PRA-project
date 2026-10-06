"""Native port navigation and process lifetime risks, without real desktop input."""

import time
import ctypes
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.adapters.mayi_huatuan_windows_uia import (
    WindowsMayiHuatuanOrderReader,
    WindowsOrderUiaPort,
    _validated_uri_file,
)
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
        content = [Control(self, token) for token in tokens]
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
            self.scrolled = True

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
        "wheel",
        "确认",
    ]
    assert sdk.refreshes > 2 * len(sdk.actions)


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
