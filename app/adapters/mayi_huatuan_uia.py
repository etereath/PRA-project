"""Read the observed WeChat UIA layout through a trusted read-only UI port.

The UI port owns navigation, fresh captures and scrolling. Only the final
Page-Frame is parsed; concatenated window text is never a business input.
Order identifiers live only inside one scan and are absent from capture DTOs.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from threading import Lock
from typing import Protocol
from zoneinfo import ZoneInfo

from app.adapters.mayi_huatuan_order import (
    MayiHuatuanOrderPageCapture,
    MayiHuatuanOrderPageRow,
    MAYI_HUATUAN_PLATFORM,
    OrderReadOnlyRequest,
)
from app.services.current_sales_observation import (
    CurrentTradeDaySalesCapture,
    CurrentTradeDaySalesRow,
    QUALIFIED_SALES_DATE_BASES,
)


class UiaReadError(ValueError):
    """Layout, navigation or completeness needs a fresh read; never means zero."""

    def __init__(self, code, *, diagnostics=None):
        super().__init__(code)
        self.code = code
        self.diagnostics = safe_read_diagnostics(diagnostics)


UI_STOP_CODES = frozenset({"UIA_PLATFORM_RESTRICTED", "UIA_LOGIN_VERIFICATION_REQUIRED", "UIA_LOGIN_CREDENTIALS_REJECTED"})
UI_RECOVERABLE_CODES = frozenset({"UIA_LOGIN_REQUIRED", "UIA_NETWORK_OR_LOAD_ERROR", "UIA_MINIPROGRAM_BLANK_SCREEN"})
READ_RECOVERY_REASONS = UI_RECOVERABLE_CODES | {"UIA_FROZEN_HEADER_MISMATCH", "UIA_FROZEN_HOME_UNQUALIFIED", "UIA_PRODUCT_LIST_HEADER_MISMATCH", "UIA_FROZEN_ROW_INCOMPLETE", "UIA_PRODUCT_LIST_ROW_INCOMPLETE"}
READ_ABORT_CODES = frozenset({"UIA_READER_TIME_BUDGET_EXCEEDED", "UIA_READER_CLAIM_LOST", "WINDOWS_UIA_STOP_DEADLINE", "WINDOWS_UIA_FOCUS_CHANGED", "UIA_FROZEN_WINDOW_CHANGED"})
# ShadowBot's PRODUCT_LIST_EMPTY_LABEL is also the observed native empty page.
# Keep this product-list vocabulary separate from sales/order empty contracts.
NATIVE_LISTING_EMPTY_MARKERS = frozenset({"暂无商品", "暂无信息", "暂无数据"})


def classify_read_ui(labels):
    """Migrate the old UI-state classification; never return UI text in errors."""
    labels = [str(label).strip() for label in labels if str(label).strip()]
    groups = (
        ("UIA_PLATFORM_RESTRICTED", ("操作过于频繁", "操作频繁", "访问受限", "账号被限制", "帐号被限制", "操作存在风险")),
        ("UIA_LOGIN_CREDENTIALS_REJECTED", ("账号或密码错误", "账号密码错误", "密码错误", "账号不存在")),
        ("UIA_LOGIN_VERIFICATION_REQUIRED", ("验证码", "短信验证", "安全验证")),
        ("UIA_LOGIN_REQUIRED", ("欢迎使用蚂蚁花团供应商端", "欢迎使用蚂蚁花团供应商员工端", "请输入您的密码",
                                "当前登录：供应商主账号", "当前登录：员工账号", "登录供应商端")),
        ("UIA_NETWORK_OR_LOAD_ERROR", ("网络异常", "网络错误", "网络连接失败", "连接失败", "加载失败", "请检查网络", "重新加载", "加载中")),
    )
    for code, markers in groups:
        # The real home announcement repeats the login welcome title. Reuse
        # the existing home readiness markers; a visible password form still
        # takes precedence over that announcement.
        if (code == "UIA_LOGIN_REQUIRED"
                and {"今日供应", "明日备货"}.issubset(labels)
                and not {"请输入您的密码", "登录供应商端", "请输入登录密码"}.intersection(labels)):
            continue
        if any(marker in label for marker in markers for label in labels):
            return code
    chrome = {"蚂蚁花团供应商", "微信", "关闭", "最小化", "更多"}
    if not any(label not in chrome and not re.fullmatch(r"[\ue000-\uf8ff]+", label) for label in labels):
        return "UIA_MINIPROGRAM_BLANK_SCREEN"
    return ""


def safe_read_diagnostics(value):
    """Only fixed stages/codes and bounded counts may cross the worker boundary."""
    if not isinstance(value, dict):
        return {}
    result = {}
    stages = {"ORDERS", "HOME_BEFORE", "FROZEN_DETAIL", "HOME_AFTER", "TODAY", "ONLINE", "WAITING"}
    if value.get("stage") in stages:
        result["stage"] = value["stage"]
    for key in ("last_reason", "recovery_reason"):
        code = value.get(key)
        if isinstance(code, str) and re.fullmatch(r"(?:WINDOWS_)?UIA_[A-Z_]{1,96}", code):
            result[key] = code
    for key, maximum in (("observations", 1000), ("recoveries", 1)):
        count = value.get(key)
        if type(count) is int and 0 <= count <= maximum:
            result[key] = count
    return result


@lru_cache(maxsize=1)
def _windows_filetime_reader():
    """Use Windows' precise UTC clock; this performs no desktop/UI operation."""
    import ctypes

    try:
        get_time = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemTimePreciseAsFileTime
    except (AttributeError, OSError):
        raise UiaReadError("UIA_PRECISE_CLOCK_UNAVAILABLE") from None
    # FILETIME consists of two little-endian DWORDs, a total of 64 bits.
    get_time.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    get_time.restype = None

    def read():
        value = ctypes.c_uint64()
        get_time(ctypes.byref(value))
        return value.value

    return read


def uia_utc_now():
    """Match Sky's precise system UTC without relaxing snapshot-time checks.

    Python 3.11's coarse Windows clock can precede a Node timestamp even after
    receiving it. Preserve the actual capture time and use precise UTC on both
    the Reader and its host. Integer conversion rounds down to microseconds.
    """
    if sys.platform == "win32":
        return datetime(1601, 1, 1, tzinfo=UTC) + timedelta(microseconds=_windows_filetime_reader()() // 10)
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class OrderUiaSnapshot:
    tree: str
    observed_at: datetime
    source_context: dict | None = None


class OrderUiaReadOnlyPort(Protocol):
    """Trusted desktop composition, with no product mutation operation.

    open_order_date_read_only must navigate afresh and select the requested
    date. It must not claim success based solely on clicking the date picker.
    observe_order_page returns a newly captured UIA tree and capture time.
    Scroll operates only inside the order list. Long port operations must
    continue the host's wait callback when one is installed.
    """

    def open_order_date_read_only(self, target: date) -> None: ...
    def observe_order_page(self) -> OrderUiaSnapshot: ...
    def scroll_orders_read_only(self) -> None: ...


class CurrentSalesUiaReadOnlyPort(OrderUiaReadOnlyPort, Protocol):
    def open_home_read_only(self) -> None: ...
    def observe_home_page(self) -> OrderUiaSnapshot: ...
    def open_frozen_sales_read_only(self) -> None: ...
    def observe_frozen_sales_page(self) -> OrderUiaSnapshot: ...
    def scroll_frozen_sales_read_only(self) -> None: ...
    def open_today_supply_read_only(self, target: date) -> None: ...
    def observe_today_supply_page(self) -> OrderUiaSnapshot: ...
    def scroll_today_supply_read_only(self) -> None: ...
    def open_listing_page_read_only(self, page: str) -> None: ...
    def observe_listing_page(self) -> OrderUiaSnapshot: ...
    def scroll_listing_read_only(self) -> None: ...


def _tokens(tree):
    if not isinstance(tree, str) or len(tree) > 2_000_000:
        raise UiaReadError("UIA_TREE_INVALID")
    lines = tree.split("\nDocument text:", 1)[0].splitlines()
    nodes = []
    for line in lines:
        match = re.match(r"^(\s*)[0-9]+ (.*)$", line)
        if match:
            nodes.append((len(match[1].expandtabs(4)), match[2]))
    frames = [
        i for i, (_, text) in enumerate(nodes) if text.startswith("文档 Page-Frame ")
    ]
    if not frames:
        raise UiaReadError("UIA_ACTIVE_DOCUMENT_MISSING")
    start = frames[-1]
    depth = nodes[start][0]
    end = next(
        (i for i in range(start + 1, len(nodes)) if nodes[i][0] <= depth), len(nodes)
    )
    # A native picker overlays the retained page rather than replacing it.
    if any(text == "文本 选择器" for _, text in nodes):
        raise UiaReadError("UIA_DATE_PICKER_STILL_OPEN")
    return [
        text.removeprefix("文本 ").strip()
        for _, text in nodes[start + 1 : end]
        if text.startswith("文本 ")
    ]


def _integer(value, *, positive=False):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+", value):
        raise UiaReadError("UIA_QUANTITY_INVALID")
    number = int(value)
    if number > 2**63 - 1 or (positive and number == 0):
        raise UiaReadError("UIA_QUANTITY_INVALID")
    return number


def _order_tokens(tree):
    """Exclude only the observed native order navigation footer, not rows."""
    tokens = _tokens(tree)
    if tokens[:1] != ["订单号搜索"] or not all(
        label in tokens for label in ("选择日期", "数量:", "金额:")
    ):
        return tokens
    if tokens[-4:] == ["首页", "商品管理", "订单管理", "我的收益"]:
        return tokens[:-4]
    if (
        len(tokens) >= 5
        and tokens[-5:-3] == ["首页", "商品管理"]
        and re.fullmatch(r"[0-9]+", tokens[-3])
        and tokens[-2:] == ["订单管理", "我的收益"]
    ):
        return tokens[:-5]
    return tokens


def _money(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[￥¥]?[0-9]+(?:\.[0-9]{1,2})?", value
    ):
        raise UiaReadError("UIA_AMOUNT_INVALID")
    return Decimal(value.lstrip("￥¥"))


def _next(values, label):
    if values.count(label) != 1 or values.index(label) + 1 == len(values):
        raise UiaReadError("UIA_HEADER_OR_ROW_AMBIGUOUS")
    return values[values.index(label) + 1]


def _grade(value):
    match = re.fullmatch(r"([ABCD])级?", value)
    if not match:
        raise UiaReadError("UIA_GRADE_UNSUPPORTED")
    return match[1] + "级"


def _spec(value):
    if not re.fullmatch(r"[1-9][0-9]*枝/扎(?: .+)?", value):
        raise UiaReadError("UIA_PACKAGING_UNIT_UNQUALIFIED")


def _time(value):
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise UiaReadError("UIA_OBSERVATION_TIME_INVALID")
    return value


def _fingerprint(row):
    return (
        row.order_created_at,
        row.platform_product_name,
        row.grade,
        row.order_qty,
        row.order_transaction_amount,
    )


class MayiHuatuanOrderUiaScan:
    """Accumulate one date with stable totals, overlapping pages and a tail."""

    def __init__(self, requested_trade_date: date):
        self.requested_trade_date = requested_trade_date
        self._rows = {}
        self._last_keys = set()
        self._summary = None
        self._started = None
        self._completed = None
        self._pages = 0
        self._tail = False
        self._failed = False

    def add_snapshot(
        self, tree: str, *, observed_at: datetime, after_scroll: bool = False
    ):
        """Add a stable viewport; later views require an actual driver scroll."""
        if self._failed or self._tail:
            raise UiaReadError("UIA_SCAN_ALREADY_ENDED")
        try:
            if type(after_scroll) is not bool or after_scroll != bool(self._pages):
                raise UiaReadError("UIA_SCROLL_ACTION_UNCONFIRMED")
            self._add(tree, _time(observed_at))
        except (ValueError, IndexError, TypeError):
            self._failed = True
            raise UiaReadError("UIA_ORDER_SCAN_REJECTED") from None

    def _add(self, tree, observed_at):
        if self._completed and observed_at < self._completed:
            raise UiaReadError("UIA_OBSERVATION_TIME_REVERSED")
        tokens = _order_tokens(tree)
        selected = _next(tokens, "选择日期")
        if selected != self.requested_trade_date.isoformat():
            raise UiaReadError("UIA_ORDER_DATE_MISMATCH")
        first = next(
            (i for i, text in enumerate(tokens) if text.startswith("单号：")),
            len(tokens),
        )
        header = tokens[:first]
        quantity = _integer(_next(header, "数量:"))
        amount = _money(_next(header, "金额:"))
        if header[header.index("数量:") + 2] != "扎":
            raise UiaReadError("UIA_ORDER_UNIT_MISMATCH")
        summary = (selected, quantity, amount)
        if self._summary is not None and self._summary != summary:
            raise UiaReadError("UIA_ORDER_SUMMARY_CHANGED")
        positions = [i for i, text in enumerate(tokens) if text.startswith("单号：")]
        keys = set()
        for offset, pos in enumerate(positions):
            end = positions[offset + 1] if offset + 1 < len(positions) else len(tokens)
            block = tokens[pos:end]
            key = block[0]
            if not re.fullmatch(r"单号：[0-9]+", key) or key in keys:
                raise UiaReadError("UIA_ORDER_ID_AMBIGUOUS")
            keys.add(key)
            grades = [
                i for i, text in enumerate(block) if re.fullmatch(r"[ABCD]级", text)
            ]
            created = [
                text.removeprefix("下单时间：")
                for text in block
                if text.startswith("下单时间：")
            ]
            if not grades or not created or "合计：" not in block:
                continue  # partial viewport card must appear fully later
            if len(created) != 1:
                raise UiaReadError("UIA_ORDER_TIME_AMBIGUOUS")
            items = []
            for item_index, g in enumerate(grades):
                if item_index and g != grades[item_index - 1] + 6:
                    raise UiaReadError("UIA_ORDER_ITEM_LAYOUT_AMBIGUOUS")
                _spec(block[g + 2])
                qty = _integer(block[g + 3])
                if block[g + 4] != "扎":
                    raise UiaReadError("UIA_ORDER_UNIT_MISMATCH")
                amount = _money(block[g + 5]) * qty
                items.append((block[g + 1], _grade(block[g]), qty, amount))
            if _integer(_next(block, "数量")) != sum(item[2] for item in items):
                raise UiaReadError("UIA_ORDER_ROW_QUANTITY_MISMATCH")
            total = _money(_next(block, "合计："))
            if any(item[2] == 0 for item in items) and (
                "已退款" not in block or total != 0 or any(item[2] != 0 for item in items)
            ):
                raise UiaReadError("UIA_ZERO_REFUND_UNQUALIFIED")
            if len(items) > 1 and sum((item[3] for item in items), Decimal(0)) != total:
                # No allocation of discounts, shipping or an unexplained amount.
                raise UiaReadError("UIA_ORDER_ITEM_AMOUNT_MISMATCH")
            prefix = tokens[max(0, pos - 3) : pos]
            sequence = None
            if len(prefix) == 3 and prefix[0] == "第" and prefix[2] == "次购买":
                sequence = _integer(prefix[1], positive=True)
            elif prefix and re.fullmatch(r"第[0-9]+次购买", prefix[-1]):
                sequence = _integer(prefix[-1][1:-3], positive=True)
            elif any("次购买" in text for text in prefix):
                raise UiaReadError("UIA_PURCHASE_SEQUENCE_INVALID")
            rows = tuple(
                MayiHuatuanOrderPageRow(
                    created[0],
                    name,
                    grade,
                    qty,
                    total if len(items) == 1 else amount,
                    observed_at,
                    sequence,
                )
                for name, grade, qty, amount in items
            )
            old = self._rows.get(key)
            if old and (
                tuple(map(_fingerprint, old)) != tuple(map(_fingerprint, rows))
                or any(
                    item.purchase_sequence is not None
                    and sequence is not None
                    and item.purchase_sequence != sequence
                    for item in old
                )
            ):
                raise UiaReadError("UIA_ORDER_CHANGED_DURING_SCAN")
            if not old:
                self._rows[key] = rows
            elif old[0].purchase_sequence is None and sequence is not None:
                self._rows[key] = tuple(
                    replace(item, purchase_sequence=sequence) for item in old
                )
        if self._pages and not keys.intersection(self._last_keys):
            raise UiaReadError("UIA_SCROLL_OVERLAP_MISSING")
        if sum(map(len, self._rows.values())) > 2000 or self._pages >= 200:
            raise UiaReadError("UIA_SCAN_LIMIT_EXCEEDED")
        self._last_keys, self._summary = keys, summary
        self._started = self._started or observed_at
        self._completed = observed_at
        self._pages += 1
        self._tail = bool(tokens and tokens[-1] == "没有更多了")

    def finish(self) -> MayiHuatuanOrderPageCapture:
        if self._failed or not self._tail or not self._rows:
            raise UiaReadError("UIA_ORDER_SCAN_INCOMPLETE_OR_EMPTY_UNQUALIFIED")
        rows = tuple(item for order in self._rows.values() for item in order)
        if (
            sum(row.order_qty for row in rows),
            sum((row.order_transaction_amount for row in rows), Decimal(0)),
        ) != self._summary[1:]:
            raise UiaReadError("UIA_ORDER_TOTAL_MISMATCH")
        return MayiHuatuanOrderPageCapture(
            self.requested_trade_date,
            self._started,
            self._completed,
            True,
            True,
            True,
            False,
            self._pages,
            max(0, self._pages - 1),
            self._pages > 1,
            tuple(row for row in rows if row.order_qty > 0),
            zero_refund_rows=tuple(row for row in rows if row.order_qty == 0),
        )


class MayiHuatuanOrderUiaReader:
    """Bounded order Reader for the existing Adapter/Automation contract.

    UI navigation belongs to the injected local port. This class never starts
    a desktop helper, opens a URI, logs in or derives a date for frozen sales.
    It owns request scope, fresh/stable observations, scan completeness and
    lease heartbeats; raw trees and transient order IDs remain in memory only.
    """

    def __init__(
        self,
        port: OrderUiaReadOnlyPort,
        *,
        max_seconds: float = 90,
        poll_seconds: float = 0.25,
        max_scrolls: int = 100,
        max_observations: int = 500,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        if not 0.1 <= poll_seconds <= 1 or not poll_seconds < max_seconds <= 300:
            raise ValueError("UIA_READER_TIME_LIMIT_INVALID")
        if type(max_scrolls) is not int or not 0 <= max_scrolls <= 199:
            raise ValueError("UIA_READER_SCROLL_LIMIT_INVALID")
        if type(max_observations) is not int or not 2 <= max_observations <= 1000:
            raise ValueError("UIA_READER_OBSERVATION_LIMIT_INVALID")
        self.port = port
        self.max_seconds = max_seconds
        self.poll_seconds = poll_seconds
        self.max_scrolls = max_scrolls
        self.max_observations = max_observations
        self.clock = clock or uia_utc_now
        self.monotonic = monotonic
        self.sleeper = sleeper
        self._wait_callback = None
        self._read_lock = Lock()
        self._reset_read_recovery()

    def _reset_read_recovery(self):
        self._recovery_used = False
        self._recovery_reason = ""
        self._read_observations = 0
        self._last_read_reason = ""
        self._read_phase = None

    def _read_failure(self, code, stage):
        return UiaReadError(code, diagnostics={"stage": stage, "last_reason": self._last_read_reason or code,
                            "recovery_reason": self._recovery_reason, "observations": min(self._read_observations, 1000),
                            "recoveries": int(self._recovery_used)})

    def _try_read_recovery(self, page, target, reason, deadline):
        recover = getattr(self.port, "recover_read_only_page", None)
        if (reason not in READ_RECOVERY_REASONS or self._recovery_used or not callable(recover)
                or self.monotonic() + self.poll_seconds >= deadline):
            return False
        self._heartbeat()
        self._recovery_used, self._recovery_reason = True, reason
        def should_continue():
            self._heartbeat()
            if self._read_phase is not None and current_sales_uia_phase(self.clock()) != self._read_phase:
                raise UiaReadError("UIA_FROZEN_WINDOW_CHANGED")
            return self.monotonic() < deadline
        self._port_call(lambda: recover(page=page, target=target, reason=reason, should_continue=should_continue))
        self._heartbeat()
        return True

    def _open_read_page(self, operation, page, target, deadline, *, stage=None):
        self._last_read_reason = ""
        try:
            return self._port_call(operation)
        except UiaReadError as exc:
            self._last_read_reason = exc.code
            stage = stage or {"home": "HOME_BEFORE", "frozen": "FROZEN_DETAIL"}.get(page, page.upper())
            try:
                if self._try_read_recovery(page, target, exc.code, deadline):
                    return
            except UiaReadError as recovery_error:
                if recovery_error.code not in READ_ABORT_CODES or not self._last_read_reason:
                    self._last_read_reason = recovery_error.code
                raise self._read_failure(recovery_error.code, stage) from None
            raise self._read_failure(exc.code, stage) from None

    def _read_rejected(self, error, stage, page, target, deadline, failures, *, allow_recovery=True):
        if error.code not in READ_ABORT_CODES or not self._last_read_reason:
            self._last_read_reason = error.code
        if error.code == "UIA_LOGIN_REQUIRED" and not callable(getattr(self.port, "recover_read_only_page", None)):
            raise self._read_failure("UIA_READER_LOGIN_REQUIRED", stage) from None
        if error.code in UI_STOP_CODES | READ_ABORT_CODES or error.code == "UIA_READER_PORT_FAILED":
            raise self._read_failure(error.code, stage) from None
        if allow_recovery and (failures >= 3 or error.code == "UIA_NETWORK_OR_LOAD_ERROR"):
            try:
                if self._try_read_recovery(page, target, error.code, deadline):
                    return True
            except UiaReadError as exc:
                if exc.code not in READ_ABORT_CODES or not self._last_read_reason:
                    self._last_read_reason = exc.code
                raise self._read_failure(exc.code, stage) from None
        if error.code == "UIA_NETWORK_OR_LOAD_ERROR":
            # A later empty document cannot erase a failed request. A fresh
            # bounded local read is required, including after a prior recovery.
            raise self._read_failure(error.code, stage) from None
        return False

    @staticmethod
    def _snapshot_ui_error(snapshot):
        try:
            return classify_read_ui(_tokens(snapshot.tree))
        except UiaReadError:
            return ""  # The actual parser retains its precise layout reason.

    def set_wait_callback(self, callback: Callable[[], bool] | None):
        self._wait_callback = callback
        setter = getattr(self.port, "set_wait_callback", None)
        if callable(setter):
            self._port_call(lambda: setter(callback))

    @staticmethod
    def _port_call(operation):
        try:
            return operation()
        except UiaReadError as exc:
            if exc.code in UI_STOP_CODES | UI_RECOVERABLE_CODES | READ_ABORT_CODES:
                raise
            raise UiaReadError("UIA_READER_PORT_FAILED") from None
        except Exception:
            # UI libraries can include account fields, URIs or raw page text.
            raise UiaReadError("UIA_READER_PORT_FAILED") from None

    def _heartbeat(self):
        if self._wait_callback is not None and self._wait_callback() is False:
            raise UiaReadError("UIA_READER_CLAIM_LOST")

    def read_orders_read_only(self, request: OrderReadOnlyRequest):
        if (
            not isinstance(request, OrderReadOnlyRequest)
            or request.execution_mode != "READ_ONLY"
            or request.platform_name != MAYI_HUATUAN_PLATFORM
            or type(request.requested_platform_trade_date) is not date
            or not request.automation_run_id
            or not request.observation_batch_id
        ):
            raise UiaReadError("UIA_READER_REQUEST_SCOPE_INVALID")
        if not self._read_lock.acquire(blocking=False):
            raise UiaReadError("UIA_READER_ALREADY_READING")
        try:
            self._reset_read_recovery()
            return self._read(request)
        finally:
            self._read_lock.release()

    def _read(self, request):
        started_at = _time(self.clock())
        deadline = self.monotonic() + self.max_seconds
        remaining = [self.max_observations]
        last_observed = [None]
        self._heartbeat()
        self._open_read_page(
            lambda: self.port.open_order_date_read_only(
                request.requested_platform_trade_date
            ), "orders", request.requested_platform_trade_date, deadline,
        )
        scan = MayiHuatuanOrderUiaScan(request.requested_platform_trade_date)
        for scroll_count in range(self.max_scrolls + 1):
            snapshot, tokens = self._stable_order_view(
                request.requested_platform_trade_date,
                started_at,
                deadline,
                remaining,
                last_observed,
                allow_recovery=scroll_count == 0,
            )
            if "暂无订单" in tokens:
                if scroll_count or not self._qualified_empty(tokens):
                    raise UiaReadError("UIA_ORDER_EMPTY_UNQUALIFIED")
                return MayiHuatuanOrderPageCapture(
                    request.requested_platform_trade_date,
                    started_at,
                    snapshot.observed_at,
                    True,
                    True,
                    False,
                    True,
                    1,
                )
            scan.add_snapshot(
                snapshot.tree,
                observed_at=snapshot.observed_at,
                after_scroll=scroll_count > 0,
            )
            if tokens[-1:] == ["没有更多了"]:
                self._heartbeat()
                return replace(scan.finish(), scan_started_at=started_at)
            if scroll_count == self.max_scrolls:
                raise UiaReadError("UIA_ORDER_SCROLL_LIMIT_EXCEEDED")
            self._heartbeat()
            self._port_call(self.port.scroll_orders_read_only)
        raise UiaReadError("UIA_ORDER_SCAN_INCOMPLETE")

    def _stable_order_view(
        self, target, started_at, deadline, remaining, last_observed, *, allow_recovery=True
    ):
        previous = None
        failures = 0
        self._last_read_reason = ""
        while self.monotonic() < deadline and remaining[0] > 0:
            self._heartbeat()
            remaining[0] -= 1
            self._read_observations += 1
            try:
                snapshot = self._port_call(self.port.observe_order_page)
            except UiaReadError as exc:
                failures += 1
                self._read_rejected(exc, "ORDERS", "orders", target, deadline, failures, allow_recovery=allow_recovery)
                self.sleeper(min(self.poll_seconds, max(0, deadline - self.monotonic())))
                continue
            if self.monotonic() >= deadline:
                raise self._read_failure("UIA_READER_TIME_BUDGET_EXCEEDED", "ORDERS")
            if not isinstance(snapshot, OrderUiaSnapshot):
                raise UiaReadError("UIA_READER_SNAPSHOT_INVALID")
            observed = _time(snapshot.observed_at)
            if not started_at <= observed <= _time(self.clock()) or (
                last_observed[0] is not None and observed <= last_observed[0]
            ):
                raise UiaReadError("UIA_READER_SNAPSHOT_STALE")
            last_observed[0] = observed
            try:
                tokens = _order_tokens(snapshot.tree)
                ui_error = classify_read_ui(tokens)
                if ui_error:
                    raise UiaReadError(ui_error)
            except UiaReadError as exc:
                tokens = []
                failures += 1
                self._read_rejected(exc, "ORDERS", "orders", target, deadline, failures, allow_recovery=allow_recovery)
            if "欢迎使用蚂蚁花团供应商端" in tokens and "请输入您的密码" in tokens:
                raise UiaReadError("UIA_READER_LOGIN_REQUIRED")
            try:
                selected = _next(tokens, "选择日期")
            except UiaReadError as exc:
                selected = None
                if not self._last_read_reason:
                    self._last_read_reason = exc.code
            if selected == target.isoformat() and tokens:
                signature = tuple(tokens)
                if previous is not None and signature == previous[0]:
                    if (observed - previous[1]).total_seconds() >= self.poll_seconds:
                        self._heartbeat()
                        return snapshot, tokens
                else:
                    previous = (signature, observed)
                    self._last_read_reason = "UIA_PAGE_CONTENT_NOT_STABLE"
                failures = 0
            else:
                previous = None
                if selected is not None:
                    self._last_read_reason = "UIA_ORDER_DATE_MISMATCH"
            self._heartbeat()
            self.sleeper(min(self.poll_seconds, max(0, deadline - self.monotonic())))
        raise self._read_failure("UIA_READER_PAGE_NOT_STABLE_OR_DATE_UNAVAILABLE", "ORDERS")

    @staticmethod
    def _qualified_empty(tokens):
        if tokens.count("暂无订单") != 1 or tokens[-1:] != ["暂无订单"]:
            return False
        if any(text.startswith("单号：") for text in tokens):
            return False
        try:
            quantity = _integer(_next(tokens, "数量:"))
            unit = tokens[tokens.index("数量:") + 2]
            visible = [
                text for text in tokens if not re.fullmatch(r"[\ue000-\uf8ff]+", text)
            ]
            if visible[:1] == ["订单号搜索"]:
                visible = visible[1:]
            expected = [
                "选择日期",
                _next(tokens, "选择日期"),
                "均价:",
                _next(tokens, "均价:"),
                "买家:",
                "0",
                "位",
                "数量:",
                "0",
                "扎",
                "金额:",
                _next(tokens, "金额:"),
                "暂无订单",
            ]
            return (
                visible == expected
                and quantity == 0
                and unit == "扎"
                and _money(_next(tokens, "金额:")) == 0
                and _integer(_next(tokens, "买家:")) == 0
                and _money(_next(tokens, "均价:")) == 0
            )
        except (UiaReadError, IndexError):
            return False


@dataclass(frozen=True, slots=True)
class FrozenUiaPage:
    rows: tuple[CurrentTradeDaySalesRow, ...]
    end_marker: str
    observed_at: datetime
    content_sha256: str

    def to_capture(
        self,
        *,
        qualified_trade_date: date,
        date_basis: str,
        date_evidence_sha256: str,
        homepage_quantity: int,
        homepage_unit: str,
    ):
        """Only trusted, independently qualified date semantics permit promotion.

        An explicit empty view requires a matching zero homepage summary as well
        as a date; overlapping pages still require complete observed row fields.
        """
        if (
            self.end_marker != ("NO_MORE" if self.rows else "EMPTY_VIEW")
            or homepage_unit != "扎"
            or type(homepage_quantity) is not int
            or homepage_quantity != sum(row.quantity for row in self.rows)
        ):
            raise UiaReadError("UIA_FROZEN_COVERAGE_UNQUALIFIED")
        if date_basis not in QUALIFIED_SALES_DATE_BASES or not re.fullmatch(
            r"[0-9a-f]{64}", date_evidence_sha256
        ):
            raise UiaReadError("UIA_FROZEN_DATE_UNQUALIFIED")
        return CurrentTradeDaySalesCapture(
            qualified_trade_date,
            self.observed_at,
            self.observed_at,
            self.rows,
            "扎",
            True,
            "NO_MORE" if self.rows else "TRUSTED_EMPTY",
            date_basis,
            date_evidence_sha256,
            self.content_sha256,
        )


def parse_frozen_uia_page(tree: str, *, observed_at: datetime) -> FrozenUiaPage:
    """Read diagnostics first; parsing does not establish the page's trade date."""
    tokens = _tokens(tree)
    if tokens[:3] != ["商品名称", "汇总数量", "金额"]:
        raise UiaReadError("UIA_FROZEN_HEADER_MISMATCH")
    body = tokens[3:]
    end = "NO_MORE" if body and body[-1] == "没有更多了" else ""
    if end:
        body = body[:-1]
    if body == ["暂无信息"]:
        body, end = [], "EMPTY_VIEW"  # diagnostics alone still do not admit zero
    rows = []
    seen = set()
    i = 0
    while i < len(body):
        name = body[i]
        i += 1
        if i < len(body) and re.fullmatch(r"[（(].+[）)]", body[i]):
            i += 1  # observed color description is separate from the variety
        if i + 3 >= len(body):
            raise UiaReadError("UIA_FROZEN_ROW_INCOMPLETE")
        grade = _grade(body[i])
        _spec(body[i + 1])
        quantity = _integer(body[i + 2])
        _money(body[i + 3])  # validate the column, never synthesize an order amount
        if not name or len(name) > 200 or (name, grade) in seen:
            raise UiaReadError("UIA_FROZEN_DIMENSIONS_AMBIGUOUS")
        seen.add((name, grade))
        rows.append(CurrentTradeDaySalesRow(name, grade, quantity))
        i += 4
        if len(rows) > 2000:
            raise UiaReadError("UIA_SCAN_LIMIT_EXCEEDED")
    digest = hashlib.sha256(
        json.dumps(tokens, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return FrozenUiaPage(tuple(rows), end, _time(observed_at), digest)


class MayiHuatuanFrozenUiaScan:
    """Bounded overlapping full-row views, using the order scan's scroll rules.

    The Owner accepts the same pagination behavior for the rare frozen table.
    This does not claim a real multi-screen frozen capture has been observed.
    """

    def __init__(self):
        self.rows = {}
        self.last_keys = set()
        self.page_digests = []
        self.observed_at = None
        self.end_marker = ""

    def add(self, page: FrozenUiaPage, *, after_scroll: bool):
        if (
            self.end_marker
            or type(after_scroll) is not bool
            or after_scroll != bool(self.page_digests)
        ):
            raise UiaReadError("UIA_FROZEN_SCROLL_ACTION_UNCONFIRMED")
        if self.observed_at is not None and page.observed_at <= self.observed_at:
            raise UiaReadError("UIA_READER_SNAPSHOT_STALE")
        if page.end_marker == "EMPTY_VIEW" and self.page_digests:
            raise UiaReadError("UIA_FROZEN_COVERAGE_UNQUALIFIED")
        keys = {(row.platform_product_name, row.grade) for row in page.rows}
        if self.page_digests and not keys.intersection(self.last_keys):
            raise UiaReadError("UIA_SCROLL_OVERLAP_MISSING")
        for row in page.rows:
            key = (row.platform_product_name, row.grade)
            if key in self.rows and self.rows[key] != row:
                raise UiaReadError("UIA_FROZEN_ROW_CHANGED_DURING_SCAN")
            self.rows[key] = row
        if len(self.rows) > 2000 or len(self.page_digests) >= 200:
            raise UiaReadError("UIA_SCAN_LIMIT_EXCEEDED")
        self.last_keys = keys
        self.page_digests.append(page.content_sha256)
        self.observed_at, self.end_marker = page.observed_at, page.end_marker

    def finish(self):
        if not self.end_marker:
            raise UiaReadError("UIA_FROZEN_COVERAGE_UNQUALIFIED")
        digest = hashlib.sha256(
            json.dumps(self.page_digests, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return FrozenUiaPage(
            tuple(self.rows.values()), self.end_marker, self.observed_at, digest
        )


# Explicit Owner confirmation, rather than a date inferred from a page title.
# This policy digest records business semantics; it is not a midnight UI trace.
FROZEN_SALES_SEMANTICS = {
    "source": "OWNER_CONFIRMATION",
    "confirmed_on": "2026-10-07",
    "platform_name": MAYI_HUATUAN_PLATFORM,
    "page": "明日备货",
    "timezone": "Asia/Shanghai",
    "sales_day": "previous_date_18:00_to_trade_date_18:00",
}
FROZEN_SALES_DATE_SHA256 = hashlib.sha256(
    json.dumps(
        FROZEN_SALES_SEMANTICS,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()


TODAY_SUPPLY_SALES_SEMANTICS = {
    "source": "OWNER_CONFIRMATION",
    "confirmed_on": "2026-10-11",
    "platform_name": MAYI_HUATUAN_PLATFORM,
    "page": "今日供应",
    "timezone": "Asia/Shanghai",
    "sales_day": "previous_date_18:00_to_trade_date_18:00",
    "takeover_local_time": "00:00",
    "includes_previous_evening": True,
}


def _today_supply_coverage_start(selected_date):
    return datetime.combine(selected_date - timedelta(days=1),
                            datetime.min.time().replace(hour=18), ZoneInfo("Asia/Shanghai"))


def current_sales_uia_phase(observed_at: datetime):
    """Keep the 18:00 sales day; orders are reserved for historical Closing."""
    local = _time(observed_at).astimezone(ZoneInfo("Asia/Shanghai"))
    day = local.date() + timedelta(days=int(local.hour >= 18))
    return day, "TODAY_SUPPLY" if local.hour < 18 else "FROZEN"


def _homepage_frozen_summary(snapshot):
    tokens = _tokens(snapshot.tree)
    if "今日供应" not in tokens or "明日备货" not in tokens:
        raise UiaReadError("UIA_FROZEN_HOME_UNQUALIFIED")
    summaries = [index for index, token in enumerate(tokens) if token == "明日备货"
                 and index + 2 < len(tokens) and tokens[index + 2] == "扎"]
    if len(summaries) != 1:
        raise UiaReadError("UIA_FROZEN_HOME_UNQUALIFIED")
    index = summaries[0]
    return _integer(tokens[index + 1]), tokens[index + 2]


class MayiHuatuanCurrentSalesUiaReader(MayiHuatuanOrderUiaReader):
    """Current cumulative source, with the existing order reader for Closing.

    Evening views use stable homepage/detail/homepage reads. Today-supply
    requires an explicit date, complete rows and separately proven coverage.
    """

    port: CurrentSalesUiaReadOnlyPort

    def read_current_trade_day_sales_read_only(self, request):
        if (
            not isinstance(request, OrderReadOnlyRequest)
            or request.execution_mode != "READ_ONLY"
            or request.platform_name != MAYI_HUATUAN_PLATFORM
            or type(request.requested_platform_trade_date) is not date
            or not request.automation_run_id
            or not request.observation_batch_id
        ):
            raise UiaReadError("UIA_READER_REQUEST_SCOPE_INVALID")
        if not self._read_lock.acquire(blocking=False):
            raise UiaReadError("UIA_READER_ALREADY_READING")
        try:
            self._reset_read_recovery()
            started = _time(self.clock())
            phase = current_sales_uia_phase(started)
            self._read_phase = phase
            if phase[0] != request.requested_platform_trade_date:
                raise UiaReadError("UIA_FROZEN_TARGET_DATE_MISMATCH")
            self._heartbeat()
            if phase[1] == "TODAY_SUPPLY":
                if not callable(getattr(self.port, "open_today_supply_read_only", None)):
                    raise UiaReadError("UIA_TODAY_SUPPLY_READER_NOT_IMPLEMENTED")
                page = self._read_list("today", request.requested_platform_trade_date)
                if current_sales_uia_phase(self.clock()) != phase:
                    raise UiaReadError("UIA_FROZEN_WINDOW_CHANGED")
                return page.sales_capture()
            deadline = self.monotonic() + self.max_seconds
            remaining, last_observed = [self.max_observations], [None]

            def stable(observe, parse, *, stage, page, allow_recovery=True):
                previous = None
                failures = 0
                self._last_read_reason = ""
                while self.monotonic() < deadline and remaining[0] > 0:
                    self._heartbeat()
                    if current_sales_uia_phase(self.clock()) != phase:
                        raise UiaReadError("UIA_FROZEN_WINDOW_CHANGED")
                    remaining[0] -= 1
                    self._read_observations += 1
                    try:
                        snapshot = self._port_call(observe)
                    except UiaReadError as exc:
                        failures += 1
                        self._read_rejected(exc, stage, page, None, deadline, failures, allow_recovery=allow_recovery)
                        self.sleeper(min(self.poll_seconds, max(0, deadline - self.monotonic())))
                        continue
                    if self.monotonic() >= deadline:
                        raise self._read_failure("UIA_READER_TIME_BUDGET_EXCEEDED", stage)
                    if not isinstance(snapshot, OrderUiaSnapshot):
                        raise UiaReadError("UIA_READER_SNAPSHOT_INVALID")
                    observed = _time(snapshot.observed_at)
                    if not started <= observed <= _time(self.clock()) or (
                        last_observed[0] is not None and observed <= last_observed[0]
                    ):
                        raise UiaReadError("UIA_READER_SNAPSHOT_STALE")
                    last_observed[0] = observed
                    if current_sales_uia_phase(observed) != phase:
                        raise UiaReadError("UIA_FROZEN_WINDOW_CHANGED")
                    try:
                        ui_error = self._snapshot_ui_error(snapshot)
                        if ui_error:
                            raise UiaReadError(ui_error)
                        parsed = parse(snapshot)
                    except UiaReadError as exc:
                        previous = None
                        failures += 1
                        self._read_rejected(exc, stage, page, None, deadline, failures, allow_recovery=allow_recovery)
                    else:
                        failures = 0
                        signature = (
                            parsed.content_sha256
                            if isinstance(parsed, FrozenUiaPage)
                            else parsed
                        )
                        if (
                            previous is not None
                            and signature == previous[0]
                            and (observed - previous[1]).total_seconds()
                            >= self.poll_seconds
                        ):
                            self._heartbeat()
                            return parsed
                        previous = (signature, observed)
                        self._last_read_reason = "UIA_PAGE_CONTENT_NOT_STABLE"
                    self.sleeper(
                        min(self.poll_seconds, max(0, deadline - self.monotonic()))
                    )
                raise self._read_failure("UIA_FROZEN_PAGE_NOT_STABLE", stage)

            self._open_read_page(self.port.open_home_read_only, "home", None, deadline)
            before = stable(self.port.observe_home_page, _homepage_frozen_summary, stage="HOME_BEFORE", page="home")
            self._open_read_page(self.port.open_frozen_sales_read_only, "frozen", None, deadline)
            scan = MayiHuatuanFrozenUiaScan()
            for scroll_count in range(self.max_scrolls + 1):
                page = stable(
                    self.port.observe_frozen_sales_page,
                    lambda s: parse_frozen_uia_page(s.tree, observed_at=s.observed_at),
                    stage="FROZEN_DETAIL", page="frozen", allow_recovery=scroll_count == 0,
                )
                scan.add(page, after_scroll=scroll_count > 0)
                if page.end_marker:
                    break
                if scroll_count == self.max_scrolls:
                    raise UiaReadError("UIA_FROZEN_COVERAGE_UNQUALIFIED")
                self._heartbeat()
                self._port_call(self.port.scroll_frozen_sales_read_only)
            page = scan.finish()
            self._open_read_page(self.port.open_home_read_only, "home", None, deadline, stage="HOME_AFTER")
            after = stable(self.port.observe_home_page, _homepage_frozen_summary, stage="HOME_AFTER", page="home")
            if current_sales_uia_phase(self.clock()) != phase:
                raise UiaReadError("UIA_FROZEN_WINDOW_CHANGED")
            if before != after:
                raise UiaReadError("UIA_FROZEN_SUMMARY_CHANGED")
            capture = page.to_capture(
                qualified_trade_date=phase[0],
                date_basis="OWNER_CONFIRMED_SALES_DAY",
                date_evidence_sha256=FROZEN_SALES_DATE_SHA256,
                homepage_quantity=before[0],
                homepage_unit=before[1],
            )
            return replace(capture, scan_started_at=started)
        finally:
            self._read_lock.release()

    def _read_list(self, page, target=None, *, deadline=None):
        started = _time(self.clock())
        deadline = deadline if deadline is not None else self.monotonic() + self.max_seconds
        if page == "today":
            self._open_read_page(lambda: self.port.open_today_supply_read_only(target), page, target, deadline)
            observe = self.port.observe_today_supply_page
            scroll = self.port.scroll_today_supply_read_only
        elif page in {"online", "waiting"}:
            self._open_read_page(lambda: self.port.open_listing_page_read_only(page), page, target, deadline)
            observe = self.port.observe_listing_page
            scroll = self.port.scroll_listing_read_only
        else:
            raise UiaReadError("UIA_LIST_SCOPE_INVALID")
        rows, previous_keys, digests = {}, set(), []
        last_at, metadata = None, None
        observations = 0
        self._last_read_reason = ""
        for scroll_count in range(self.max_scrolls + 1):
            previous = None
            failures = 0
            while self.monotonic() < deadline and observations < self.max_observations:
                self._heartbeat()
                observations += 1
                self._read_observations += 1
                try:
                    snapshot = self._port_call(observe)
                except UiaReadError as exc:
                    failures += 1
                    self._read_rejected(exc, page.upper(), page, target, deadline, failures, allow_recovery=scroll_count == 0)
                    self.sleeper(min(self.poll_seconds, max(0, deadline - self.monotonic())))
                    continue
                if not isinstance(snapshot, OrderUiaSnapshot):
                    raise UiaReadError("UIA_READER_SNAPSHOT_INVALID")
                at = _time(snapshot.observed_at)
                received_at = _time(self.clock())
                if at < started:
                    raise UiaReadError("UIA_READER_SNAPSHOT_STALE_BEFORE_START")
                if at > received_at:
                    raise UiaReadError("UIA_READER_SNAPSHOT_STALE_FUTURE")
                if last_at and at <= last_at:
                    raise UiaReadError("UIA_READER_SNAPSHOT_STALE_REPEATED")
                last_at = at
                if self.monotonic() >= deadline:
                    raise self._read_failure("UIA_READER_TIME_BUDGET_EXCEEDED", page.upper())
                try:
                    ui_error = self._snapshot_ui_error(snapshot)
                    if ui_error:
                        raise UiaReadError(ui_error)
                    view = parse_product_list(snapshot, page=page, target=target)
                except UiaReadError as exc:
                    previous = None
                    failures += 1
                    self._read_rejected(exc, page.upper(), page, target, deadline, failures, allow_recovery=scroll_count == 0)
                else:
                    failures = 0
                    if previous and view.content_sha256 == previous.content_sha256:
                        if (at - previous.scan_completed_at).total_seconds() >= self.poll_seconds:
                            break
                    previous = view
                    self._last_read_reason = "UIA_PAGE_CONTENT_NOT_STABLE"
                self.sleeper(self.poll_seconds)
            else:
                raise self._read_failure("UIA_LIST_NOT_STABLE_OR_DATE_UNAVAILABLE", page.upper())
            current_metadata = (view.selected_date, view.coverage_started_at, view.total_quantity)
            if metadata is not None and metadata != current_metadata:
                raise UiaReadError("UIA_LIST_SUMMARY_CHANGED")
            metadata = current_metadata
            keys = {row.key for row in view.rows}
            if scroll_count and not keys.intersection(previous_keys):
                raise UiaReadError("UIA_SCROLL_OVERLAP_MISSING")
            for row in view.rows:
                if row.key in rows and rows[row.key] != row:
                    raise UiaReadError("UIA_LIST_ROW_CHANGED")
                rows[row.key] = row
            if len(rows) > 2000:
                raise UiaReadError("UIA_SCAN_LIMIT_EXCEEDED")
            previous_keys = keys
            digests.append(view.content_sha256)
            if view.end_marker:
                result = replace(view, rows=tuple(rows.values()), scan_started_at=started,
                                 content_sha256=_uia_digest(digests))
                if page == "today" and result.total_quantity != sum(r.quantity for r in result.rows):
                    raise UiaReadError("UIA_TODAY_SUPPLY_TOTAL_MISMATCH")
                self._heartbeat()
                return result
            if scroll_count == self.max_scrolls:
                raise UiaReadError("UIA_LIST_INCOMPLETE")
            self._port_call(scroll)
        raise UiaReadError("UIA_LIST_INCOMPLETE")

    def read_light_scan_read_only(self, request):
        return self._read_product_scan(request, full=False)

    def read_listing_status_read_only(self, request):
        return self._read_product_scan(request, full=True)

    def _read_product_scan(self, request, *, full):
        if (not isinstance(request, OrderReadOnlyRequest) or request.execution_mode != "READ_ONLY"
                or request.platform_name != MAYI_HUATUAN_PLATFORM
                or type(request.requested_platform_trade_date) is not date
                or not request.automation_run_id or not request.observation_batch_id):
            raise UiaReadError("UIA_READER_REQUEST_SCOPE_INVALID")
        if not self._read_lock.acquire(blocking=False):
            raise UiaReadError("UIA_READER_ALREADY_READING")
        try:
            self._reset_read_recovery()
            started = _time(self.clock())
            deadline = self.monotonic() + self.max_seconds
            # Today's list can legitimately belong to the prior sales day in
            # the evening. It remains evidence, never new-day commitment.
            today = started.astimezone(ZoneInfo("Asia/Shanghai")).date()
            self._read_phase = current_sales_uia_phase(started)
            if current_sales_uia_phase(started)[0] != request.requested_platform_trade_date:
                raise UiaReadError("UIA_FROZEN_TARGET_DATE_MISMATCH")
            first = self._read_list("online" if full else "today", None if full else today, deadline=deadline)
            second = self._read_list("waiting" if full else "online", deadline=deadline)
            # Keep the established one-tour acquisition model for both modes.
            # Each page retains its own stable complete read and as-of interval;
            # identity association does not assert simultaneous values. A later
            # employee change is not grounds for another whole UI tour.
            completed = _time(self.clock())
            if (current_sales_uia_phase(completed)[0] != current_sales_uia_phase(started)[0]
                    or (not full and current_sales_uia_phase(completed) != current_sales_uia_phase(started))):
                raise UiaReadError("UIA_FROZEN_WINDOW_CHANGED")
            return UiaProductScan(started, completed, first, second, full)
        finally:
            self._read_lock.release()


def _uia_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class UiaProductRow:
    name: str
    grade: str
    specification: str
    unit: str
    quantity: int
    price: Decimal | None = None
    # Later tail/other-page reads must not renew an earlier row's freshness.
    observed_at: datetime | None = field(default=None, compare=False)

    @property
    def key(self):
        return self.name, self.grade, self.specification, self.unit


@dataclass(frozen=True, slots=True)
class UiaProductList:
    page: str
    selected_date: date | None
    coverage_started_at: datetime | None
    total_quantity: int | None
    rows: tuple[UiaProductRow, ...]
    end_marker: str
    scan_started_at: datetime
    scan_completed_at: datetime
    content_sha256: str

    @property
    def signature(self):
        return (self.page, self.selected_date, self.coverage_started_at,
                self.total_quantity, self.rows, self.end_marker)

    def sales_capture(self):
        if self.page != "today" or self.selected_date is None or not self.end_marker:
            raise UiaReadError("UIA_TODAY_SUPPLY_INCOMPLETE")
        start = _today_supply_coverage_start(self.selected_date)
        if self.coverage_started_at != start:
            raise UiaReadError("UIA_TODAY_SUPPLY_COVERAGE_UNPROVEN")
        aggregate = {}
        for row in self.rows:
            key = (row.name, row.grade)
            aggregate[key] = aggregate.get(key, 0) + row.quantity
        evidence = _uia_digest({"selected_date": self.selected_date.isoformat(),
                                "coverage_started_at": start.isoformat(), "unit": "扎",
                                "sales_semantics": TODAY_SUPPLY_SALES_SEMANTICS})
        return CurrentTradeDaySalesCapture(
            self.selected_date, self.scan_started_at, self.scan_completed_at,
            tuple(CurrentTradeDaySalesRow(*key, qty) for key, qty in aggregate.items()),
            "扎", True, "NO_MORE" if self.rows else "TRUSTED_EMPTY",
            "OWNER_CONFIRMED_SALES_DAY", evidence, self.content_sha256)


@dataclass(frozen=True, slots=True)
class UiaProductScan:
    scan_started_at: datetime
    scan_completed_at: datetime
    first: UiaProductList
    second: UiaProductList
    full: bool

    def associations(self):
        """Only exact variety/grade/spec/unit joins; missing never means offline."""
        return tuple({"identity": list(row.key),
                      "relation": "MATCHED" if sum(other.key == row.key for other in self.second.rows) == 1 else "MISSING_OR_AMBIGUOUS"}
                     for row in self.first.rows)


def parse_product_list(snapshot: OrderUiaSnapshot, *, page: str, target=None):
    """Strict labelled table contract. Unknown live layouts fail for inspection.

    Owner-confirmed page semantics include the preceding evening. A valid
    selected date is still required; conflicting statistical-start labels fail.
    No sales amount or previous price participates in price qualification.
    """
    tokens = _tokens(snapshot.tree)
    if (tokens[:3] == ["花材信息", "合计", "待入位"]
            or (snapshot.source_context or {}).get("layout") == "mayi-native-listing-v1"):
        return _parse_native_product_list(snapshot, page=page, target=target, tokens=tokens)
    title = {"today": "今日供应商品列表", "online": "上架中", "waiting": "待上架"}.get(page)
    if title is None or tokens[:1] != [title]:
        raise UiaReadError("UIA_PRODUCT_LIST_LAYOUT_UNSUPPORTED")
    body = list(tokens[1:])
    selected, coverage, total = None, None, None
    if page == "today":
        if body[:1] != ["选择日期"] or len(body) < 3:
            raise UiaReadError("UIA_TODAY_SUPPLY_DATE_MISSING")
        try:
            selected = date.fromisoformat(body[1])
        except ValueError:
            raise UiaReadError("UIA_TODAY_SUPPLY_DATE_INVALID") from None
        if selected != target:
            raise UiaReadError("UIA_TODAY_SUPPLY_DATE_MISMATCH")
        del body[:2]
        if body[:1] == ["统计起点"]:
            try:
                coverage = _time(datetime.fromisoformat(body[1]))
            except (ValueError, IndexError):
                raise UiaReadError("UIA_TODAY_SUPPLY_COVERAGE_UNPROVEN") from None
            del body[:2]
        else:
            coverage = _today_supply_coverage_start(selected)
        if body[:1] != ["合计"] or len(body) < 3 or body[2] != "扎":
            raise UiaReadError("UIA_TODAY_SUPPLY_UNIT_UNQUALIFIED")
        total = _integer(body[1])
        del body[:3]
    header = ["商品名称", "等级", "规格", "单位", "销售数量" if page == "today" else "可售量"]
    if page != "today":
        header.append("售价")
    if body[:len(header)] != header:
        raise UiaReadError("UIA_PRODUCT_LIST_HEADER_MISMATCH")
    del body[:len(header)]
    end = "NO_MORE" if body[-1:] == ["没有更多了"] else ""
    if end:
        body.pop()
    if body == ["暂无信息"]:
        body, end = [], "TRUSTED_EMPTY"
    width = len(header)
    if len(body) % width or len(body) > 2000 * width:
        raise UiaReadError("UIA_PRODUCT_LIST_ROW_INCOMPLETE")
    rows, keys = [], set()
    for i in range(0, len(body), width):
        name, grade, spec, unit, quantity = body[i:i+5]
        if not name or len(name) > 200 or unit != "扎":
            raise UiaReadError("UIA_PRODUCT_LIST_IDENTITY_OR_UNIT_INVALID")
        _spec(spec)
        row = UiaProductRow(name, _grade(grade), spec, unit, _integer(quantity),
                            None if page == "today" else _money(body[i+5]), _time(snapshot.observed_at))
        if row.price is not None and row.price <= 0:
            raise UiaReadError("UIA_PRODUCT_LIST_PRICE_INVALID")
        if row.key in keys:
            raise UiaReadError("UIA_PRODUCT_LIST_DUPLICATE_IDENTITY")
        keys.add(row.key)
        rows.append(row)
    if not rows and (end != "TRUSTED_EMPTY" or (page == "today" and total != 0)):
        raise UiaReadError("UIA_PRODUCT_LIST_EMPTY_UNQUALIFIED")
    return UiaProductList(page, selected, coverage, total, tuple(rows), end,
                          _time(snapshot.observed_at), snapshot.observed_at, _uia_digest(tokens))


def _parse_native_product_list(snapshot, *, page, target, tokens):
    """Observed native cards plus freshly bound parent/navigation evidence."""
    context = snapshot.source_context
    if not isinstance(context, dict) or context.get("page") != page:
        raise UiaReadError("UIA_NATIVE_LIST_CONTEXT_MISSING")
    at = _time(snapshot.observed_at)
    try:
        bound_at = _time(datetime.fromisoformat(context["observed_at"]))
    except (KeyError, TypeError, ValueError):
        raise UiaReadError("UIA_NATIVE_LIST_CONTEXT_INVALID") from None
    if bound_at > at or (at - bound_at).total_seconds() > 120:
        raise UiaReadError("UIA_NATIVE_LIST_CONTEXT_STALE")
    selected, total, coverage = None, None, None
    if page == "today":
        if context.get("layout") != "mayi-native-supply-v1" or tokens[:3] != ["花材信息", "合计", "待入位"]:
            raise UiaReadError("UIA_PRODUCT_LIST_LAYOUT_UNSUPPORTED")
        try:
            selected = date.fromisoformat(context["selected_date"])
        except (KeyError, TypeError, ValueError):
            raise UiaReadError("UIA_TODAY_SUPPLY_DATE_INVALID") from None
        if selected != target:
            raise UiaReadError("UIA_TODAY_SUPPLY_DATE_MISMATCH")
        if context.get("unit") != "扎" or not re.fullmatch(r"[0-9a-f]{64}", str(context.get("parent_content_sha256", ""))):
            raise UiaReadError("UIA_TODAY_SUPPLY_UNIT_UNQUALIFIED")
        total = _integer(context.get("total_quantity"))
        bound = {"selected_date": context["selected_date"], "total_quantity": context["total_quantity"], "unit": context["unit"]}
        expected_parent_hash = hashlib.sha256(json.dumps(bound, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        if context["parent_content_sha256"] != expected_parent_hash:
            raise UiaReadError("UIA_NATIVE_LIST_CONTEXT_HASH_MISMATCH")
        # Coverage comes from the Owner-confirmed page contract, while date,
        # unit, parent binding and list completeness still come from the UI.
        coverage = _today_supply_coverage_start(selected)
        body = tokens[3:]
    elif page in {"online", "waiting"}:
        if context.get("layout") != "mayi-native-listing-v1" or context.get("search_empty") is not True:
            raise UiaReadError("UIA_NATIVE_LIST_CONTEXT_INVALID")
        if not all(tokens.count(label) == 1 for label in ["商品名称搜索", "上架中", "待上架", "筛选", "等级"]):
            raise UiaReadError("UIA_PRODUCT_LIST_HEADER_MISMATCH")
        start = next((i for i, value in enumerate(tokens) if re.fullmatch(r"[ABCDEO]级", value)), len(tokens))
        body = tokens[start:]
        if "首页" in body:
            body = body[:body.index("首页")]
    else:
        raise UiaReadError("UIA_LIST_SCOPE_INVALID")
    end = "NO_MORE" if body[-1:] == ["没有更多了"] else ""
    if end:
        body = body[:-1]
    if page != "today" and not body and any(value in NATIVE_LISTING_EMPTY_MARKERS for value in tokens):
        end = "TRUSTED_EMPTY"
    rows, keys = [], set()
    if page == "today":
        if body == ["暂无信息"] and total == 0:
            body, end = [], "TRUSTED_EMPTY"
        if len(body) % 7:
            raise UiaReadError("UIA_PRODUCT_LIST_ROW_INCOMPLETE")
        for i in range(0, len(body), 7):
            grade, name, packaging, maturity, length, quantity, remaining = body[i:i + 7]
            if not re.fullmatch(r"\([0-9]+(?:\.[0-9]+)?度\).+", maturity) or not re.fullmatch(r"[1-9][0-9]*cm", length):
                raise UiaReadError("UIA_PRODUCT_LIST_IDENTITY_OR_UNIT_INVALID")
            _integer(remaining)
            if not re.fullmatch(r"[ABCDEO]级", grade):
                raise UiaReadError("UIA_GRADE_UNSUPPORTED")
            rows.append(UiaProductRow(name, grade, f"{packaging} {maturity} {length}", "扎", _integer(quantity), observed_at=at))
    else:
        positions = [i for i, value in enumerate(body) if re.fullmatch(r"[ABCDEO]级", value)]
        expected_action, opposite_action = ("下架", "上架") if page == "online" else ("上架", "下架")
        for index, start in enumerate(positions):
            block = body[start:positions[index + 1] if index + 1 < len(positions) else len(body)]
            if opposite_action in block:
                raise UiaReadError("UIA_NATIVE_LIST_SCOPE_MISMATCH")
            if expected_action not in block:
                if end:
                    raise UiaReadError("UIA_PRODUCT_LIST_ROW_INCOMPLETE")
                continue
            specs = [value for value in block if re.fullmatch(r"[1-9][0-9]*枝/扎", value)]
            price_labels = [i for i, value in enumerate(block) if value in {"价格", "价格："}]
            if len(block) < 2 or len(specs) != 1 or len(price_labels) != 1:
                raise UiaReadError("UIA_PRODUCT_LIST_ROW_INCOMPLETE")
            quantity = _integer(_next(block, "库存"))
            price_index = price_labels[0] + 1
            if price_index < len(block) and re.fullmatch(r"第[1-9][0-9]*名", block[price_index]):
                price_index += 1
            if price_index >= len(block):
                raise UiaReadError("UIA_PRODUCT_LIST_ROW_INCOMPLETE")
            price = _money(block[price_index])
            rows.append(UiaProductRow(block[1], block[0], specs[0], "扎", quantity, price, at))
    for row in rows:
        _spec(row.specification)
        if not row.name or len(row.name) > 200 or (row.price is not None and row.price <= 0):
            raise UiaReadError("UIA_PRODUCT_LIST_IDENTITY_OR_UNIT_INVALID")
        if row.key in keys:
            raise UiaReadError("UIA_PRODUCT_LIST_DUPLICATE_IDENTITY")
        keys.add(row.key)
    if len(rows) > 2000 or (not rows and end != "TRUSTED_EMPTY"):
        raise UiaReadError("UIA_PRODUCT_LIST_EMPTY_UNQUALIFIED")
    return UiaProductList(page, selected, coverage, total, tuple(rows), end, at, at,
        _uia_digest({"tokens": tokens, "page": page, "selected_date": str(selected), "total_quantity": total,
                     "parent_content_sha256": context.get("parent_content_sha256")}))
