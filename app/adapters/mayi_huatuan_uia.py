"""Read the observed WeChat UIA layout through a trusted read-only UI port.

The UI port owns navigation, fresh captures and scrolling. Only the final
Page-Frame is parsed; concatenated window text is never a business input.
Order identifiers live only inside one scan and are absent from capture DTOs.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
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


@dataclass(frozen=True, slots=True)
class OrderUiaSnapshot:
    tree: str
    observed_at: datetime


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
        tokens = _tokens(tree)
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
                qty = _integer(block[g + 3], positive=True)
                if block[g + 4] != "扎":
                    raise UiaReadError("UIA_ORDER_UNIT_MISMATCH")
                amount = _money(block[g + 5]) * qty
                items.append((block[g + 1], _grade(block[g]), qty, amount))
            if _integer(_next(block, "数量")) != sum(item[2] for item in items):
                raise UiaReadError("UIA_ORDER_ROW_QUANTITY_MISMATCH")
            total = _money(_next(block, "合计："))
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
            rows,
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
        self.clock = clock or (lambda: datetime.now(UTC))
        self.monotonic = monotonic
        self.sleeper = sleeper
        self._wait_callback = None
        self._read_lock = Lock()

    def set_wait_callback(self, callback: Callable[[], bool] | None):
        self._wait_callback = callback
        setter = getattr(self.port, "set_wait_callback", None)
        if callable(setter):
            self._port_call(lambda: setter(callback))

    @staticmethod
    def _port_call(operation):
        try:
            return operation()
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
            return self._read(request)
        finally:
            self._read_lock.release()

    def _read(self, request):
        started_at = _time(self.clock())
        deadline = self.monotonic() + self.max_seconds
        remaining = [self.max_observations]
        last_observed = [None]
        self._heartbeat()
        self._port_call(
            lambda: self.port.open_order_date_read_only(
                request.requested_platform_trade_date
            )
        )
        scan = MayiHuatuanOrderUiaScan(request.requested_platform_trade_date)
        for scroll_count in range(self.max_scrolls + 1):
            snapshot, tokens = self._stable_order_view(
                request.requested_platform_trade_date,
                started_at,
                deadline,
                remaining,
                last_observed,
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
        self, target, started_at, deadline, remaining, last_observed
    ):
        previous = None
        while self.monotonic() < deadline and remaining[0] > 0:
            self._heartbeat()
            snapshot = self._port_call(self.port.observe_order_page)
            remaining[0] -= 1
            if self.monotonic() >= deadline:
                raise UiaReadError("UIA_READER_TIME_BUDGET_EXCEEDED")
            if not isinstance(snapshot, OrderUiaSnapshot):
                raise UiaReadError("UIA_READER_SNAPSHOT_INVALID")
            observed = _time(snapshot.observed_at)
            if not started_at <= observed <= _time(self.clock()) or (
                last_observed[0] is not None and observed <= last_observed[0]
            ):
                raise UiaReadError("UIA_READER_SNAPSHOT_STALE")
            last_observed[0] = observed
            try:
                tokens = _tokens(snapshot.tree)
            except UiaReadError:
                tokens = []
            if "欢迎使用蚂蚁花团供应商端" in tokens and "请输入您的密码" in tokens:
                raise UiaReadError("UIA_READER_LOGIN_REQUIRED")
            try:
                selected = _next(tokens, "选择日期")
            except UiaReadError:
                selected = None
            if selected == target.isoformat() and tokens:
                signature = tuple(tokens)
                if previous is not None and signature == previous[0]:
                    if (observed - previous[1]).total_seconds() >= self.poll_seconds:
                        self._heartbeat()
                        return snapshot, tokens
                else:
                    previous = (signature, observed)
            else:
                previous = None
            self._heartbeat()
            self.sleeper(min(self.poll_seconds, max(0, deadline - self.monotonic())))
        raise UiaReadError("UIA_READER_PAGE_NOT_STABLE_OR_DATE_UNAVAILABLE")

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


def current_sales_uia_phase(observed_at: datetime):
    """Choose a read attempt, not assert the platform's precise rollover time.

    Live target-date orders were complete shortly after midnight while frozen
    sales were empty. Do not promote that empty view to zero before noon.
    The order reader must still qualify actual date, scope, summary and tail.
    """
    local = _time(observed_at).astimezone(ZoneInfo("Asia/Shanghai"))
    day = local.date() + timedelta(days=int(local.hour >= 18))
    return day, "ORDERS" if local.hour < 18 else "FROZEN"


def _homepage_frozen_summary(snapshot):
    tokens = _tokens(snapshot.tree)
    if tokens.count("今日供应") != 1 or tokens.count("明日备货") != 1:
        raise UiaReadError("UIA_FROZEN_HOME_UNQUALIFIED")
    index = tokens.index("明日备货")
    if index + 2 >= len(tokens) or tokens[index + 2] != "扎":
        raise UiaReadError("UIA_FROZEN_HOME_UNQUALIFIED")
    return _integer(tokens[index + 1]), tokens[index + 2]


class MayiHuatuanCurrentSalesUiaReader(MayiHuatuanOrderUiaReader):
    """Current cumulative source, with the existing order reader for Closing.

    The Owner-qualified source covers the same 18:00 sales day. Evening views
    use stable homepage/detail/homepage reads. From local midnight the existing
    handler attempts orders and checks the actually selected target date.
    Unavailable or incomplete orders fail closed; frozen empty is no fallback.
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
            started = _time(self.clock())
            phase = current_sales_uia_phase(started)
            if phase[0] != request.requested_platform_trade_date:
                raise UiaReadError("UIA_FROZEN_TARGET_DATE_MISMATCH")
            self._heartbeat()
            if phase[1] == "ORDERS":
                return None  # eligibility time never substitutes for order readback
            deadline = self.monotonic() + self.max_seconds
            remaining, last_observed = [self.max_observations], [None]

            def stable(observe, parse):
                previous = None
                while self.monotonic() < deadline and remaining[0] > 0:
                    self._heartbeat()
                    if current_sales_uia_phase(self.clock()) != phase:
                        raise UiaReadError("UIA_FROZEN_WINDOW_CHANGED")
                    snapshot = self._port_call(observe)
                    remaining[0] -= 1
                    if self.monotonic() >= deadline:
                        raise UiaReadError("UIA_READER_TIME_BUDGET_EXCEEDED")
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
                        parsed = parse(snapshot)
                    except UiaReadError:
                        previous = None
                    else:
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
                    self.sleeper(
                        min(self.poll_seconds, max(0, deadline - self.monotonic()))
                    )
                raise UiaReadError("UIA_FROZEN_PAGE_NOT_STABLE")

            self._port_call(self.port.open_home_read_only)
            before = stable(self.port.observe_home_page, _homepage_frozen_summary)
            self._port_call(self.port.open_frozen_sales_read_only)
            scan = MayiHuatuanFrozenUiaScan()
            for scroll_count in range(self.max_scrolls + 1):
                page = stable(
                    self.port.observe_frozen_sales_page,
                    lambda s: parse_frozen_uia_page(s.tree, observed_at=s.observed_at),
                )
                scan.add(page, after_scroll=scroll_count > 0)
                if page.end_marker:
                    break
                if scroll_count == self.max_scrolls:
                    raise UiaReadError("UIA_FROZEN_COVERAGE_UNQUALIFIED")
                self._heartbeat()
                self._port_call(self.port.scroll_frozen_sales_read_only)
            page = scan.finish()
            self._port_call(self.port.open_home_read_only)
            after = stable(self.port.observe_home_page, _homepage_frozen_summary)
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
