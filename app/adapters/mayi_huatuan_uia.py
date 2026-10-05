"""Parse the observed WeChat UIA layout without controlling the desktop.

The driver owns navigation, stable observations and scrolling. Only the final
Page-Frame is parsed; concatenated window text is never a business input.
Order identifiers live only inside one scan and are absent from capture DTOs.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from app.adapters.mayi_huatuan_order import (
    MayiHuatuanOrderPageCapture,
    MayiHuatuanOrderPageRow,
)
from app.services.current_sales_observation import (
    CurrentTradeDaySalesCapture,
    CurrentTradeDaySalesRow,
)


class UiaReadError(ValueError):
    """Layout, navigation or completeness needs a fresh read; never means zero."""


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
            if len(grades) != 1 or len(created) != 1:
                raise UiaReadError("UIA_MULTIPLE_ITEMS_UNSUPPORTED")
            g = grades[0]
            _spec(block[g + 2])
            qty = _integer(block[g + 3], positive=True)
            if block[g + 4] != "扎" or _integer(_next(block, "数量")) != qty:
                raise UiaReadError("UIA_ORDER_ROW_QUANTITY_MISMATCH")
            _money(block[g + 5])
            total = _money(_next(block, "合计："))
            prefix = tokens[max(0, pos - 3) : pos]
            sequence = None
            if len(prefix) == 3 and prefix[0] == "第" and prefix[2] == "次购买":
                sequence = _integer(prefix[1], positive=True)
            elif prefix and re.fullmatch(r"第[0-9]+次购买", prefix[-1]):
                sequence = _integer(prefix[-1][1:-3], positive=True)
            elif any("次购买" in text for text in prefix):
                raise UiaReadError("UIA_PURCHASE_SEQUENCE_INVALID")
            row = MayiHuatuanOrderPageRow(
                created[0],
                block[g + 1],
                _grade(block[g]),
                qty,
                total,
                observed_at,
                sequence,
            )
            old = self._rows.get(key)
            if old and (
                _fingerprint(old) != _fingerprint(row)
                or (
                    old.purchase_sequence is not None
                    and sequence is not None
                    and old.purchase_sequence != sequence
                )
            ):
                raise UiaReadError("UIA_ORDER_CHANGED_DURING_SCAN")
            if not old:
                self._rows[key] = row
            elif old.purchase_sequence is None and sequence is not None:
                self._rows[key] = replace(old, purchase_sequence=sequence)
        if self._pages and not keys.intersection(self._last_keys):
            raise UiaReadError("UIA_SCROLL_OVERLAP_MISSING")
        if len(self._rows) > 2000 or self._pages >= 200:
            raise UiaReadError("UIA_SCAN_LIMIT_EXCEEDED")
        self._last_keys, self._summary = keys, summary
        self._started = self._started or observed_at
        self._completed = observed_at
        self._pages += 1
        self._tail = bool(tokens and tokens[-1] == "没有更多了")

    def finish(self) -> MayiHuatuanOrderPageCapture:
        if self._failed or not self._tail or not self._rows:
            raise UiaReadError("UIA_ORDER_SCAN_INCOMPLETE_OR_EMPTY_UNQUALIFIED")
        rows = tuple(self._rows.values())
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

        This observed single-screen layout is intentionally bounded. Multi-screen
        frozen pages and empty states still require field evidence and support.
        """
        if (
            not self.rows
            or self.end_marker != "NO_MORE"
            or homepage_unit != "扎"
            or type(homepage_quantity) is not int
            or homepage_quantity != sum(row.quantity for row in self.rows)
        ):
            raise UiaReadError("UIA_FROZEN_COVERAGE_UNQUALIFIED")
        if date_basis not in {
            "EXPLICIT_PAGE_DATE",
            "VERIFIED_CUTOFF_RESET",
        } or not re.fullmatch(r"[0-9a-f]{64}", date_evidence_sha256):
            raise UiaReadError("UIA_FROZEN_DATE_UNQUALIFIED")
        return CurrentTradeDaySalesCapture(
            qualified_trade_date,
            self.observed_at,
            self.observed_at,
            self.rows,
            "扎",
            True,
            "NO_MORE",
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
        body = []  # readable empty state, deliberately NOT trusted zero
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
