from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from app.adapters.mayi_huatuan_order import (
    MayiHuatuanOrderReadOnlyAdapter,
    MAYI_HUATUAN_PLATFORM,
    OrderReadOnlyRequest,
)
from app.adapters.mayi_huatuan_uia import (
    MayiHuatuanOrderUiaScan,
    MayiHuatuanOrderUiaReader,
    MayiHuatuanCurrentSalesUiaReader,
    FROZEN_SALES_DATE_SHA256,
    current_sales_uia_phase,
    OrderUiaSnapshot,
    UiaReadError,
    parse_frozen_uia_page,
)
from app.services.operational_time import OperationalTimeService


DAY = date(2026, 10, 4)
NOW = datetime(2026, 10, 4, 12, tzinfo=timezone.utc)


def _tree(tokens, *, background=(), picker=False):
    lines = ["Window: synthetic", "0 窗口", "\t1 文档 AppIndex"]
    if background:
        lines += ["\t\t2 文档 Page-Frame Value: synthetic"]
        lines += [f"\t\t\t{i + 3} 文本 {text}" for i, text in enumerate(background)]
    lines += ["\t\t100 文档 Page-Frame Value: synthetic"]
    lines += [f"\t\t\t{i + 101} 文本 {text}" for i, text in enumerate(tokens)]
    if picker:
        lines += ["\t\t900 文本 选择器"]
    lines += ["Document text: ```", *background, *tokens, "```"]
    return "\n".join(lines)


def _header(qty=3, amount="12.00", day=DAY):
    return [
        "选择日期",
        day.isoformat(),
        "均价:",
        "4.00",
        "买家:",
        "2",
        "位",
        "数量:",
        str(qty),
        "扎",
        "金额:",
        amount,
    ]


def _card(key, qty, amount, *, sequence=2, grade="A级"):
    prefix = [] if sequence is None else ["第", str(sequence), "次购买"]
    return [
        *prefix,
        f"单号：{key}",
        "待质检",
        "货位号：",
        "9999",
        "合成区域",
        grade,
        "合成玫瑰甲",
        "20枝/扎 合成颜色 60cm",
        str(qty),
        "扎",
        "￥4.00",
        "下单时间：2026-10-04 15:00:00",
        "数量",
        str(qty),
        "合计：",
        "￥" + amount,
    ]


def _multi_card(key="90001", *, identical=False):
    card = _card(key, 1, "8" if identical else "12", sequence=7)
    g = card.index("A级")
    card[g + 6 : g + 6] = [
        "A级" if identical else "B级",
        "合成玫瑰甲" if identical else "合成玫瑰乙",
        "20枝/扎 合成颜色 60cm",
        "1" if identical else "2",
        "扎",
        "￥4.00",
    ]
    card[card.index("数量") + 1] = "2" if identical else "3"
    return card


def test_multi_item_order_checks_parent_totals_and_preserves_sequence_per_item():
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(
        _tree(_header() + _multi_card() + ["没有更多了"]), observed_at=NOW
    )
    capture = scan.finish()
    assert [row.order_qty for row in capture.rows] == [1, 2]
    assert [row.order_transaction_amount for row in capture.rows] == [
        Decimal(4),
        Decimal(8),
    ]
    assert {row.purchase_sequence for row in capture.rows} == {7}
    assert len({row.order_created_at for row in capture.rows}) == 1


def test_identical_lines_in_one_order_are_not_deduplicated_into_one_sale():
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(
        _tree(_header(2, "8") + _multi_card(identical=True) + ["没有更多了"]),
        observed_at=NOW,
    )
    capture = scan.finish()

    class Reader:
        def read_orders_read_only(self, request):
            return capture

    batch = MayiHuatuanOrderReadOnlyAdapter(
        Reader(), operational_time=OperationalTimeService()
    ).scan(
        observation_batch_id="synthetic-identical-lines",
        automation_run_id="synthetic-run",
        platform_name=MAYI_HUATUAN_PLATFORM,
        requested_platform_trade_date=DAY,
    )
    assert batch.batch_status == "ACCEPTED" and len(batch.items) == 2
    assert batch.items[0] == batch.items[1]
    assert sum(item.order_qty for item in batch.items) == 2


@pytest.mark.parametrize("field", ["quantity", "price", "amount", "layout", "unit"])
def test_multi_item_conflicting_totals_or_layout_cannot_allocate_order_amount(field):
    card = _multi_card()
    if field == "quantity":
        card[card.index("数量") + 1] = "4"
    elif field == "amount":
        card[card.index("合计：") + 1] = "￥13"
    elif field == "price":
        card[card.index("B级") + 5] = "￥5"
    elif field == "layout":
        card.insert(card.index("B级"), "未知列")
    else:
        card[card.index("B级") + 4] = "枝"
    with pytest.raises(UiaReadError):
        MayiHuatuanOrderUiaScan(DAY).add_snapshot(
            _tree(_header() + card + ["没有更多了"]), observed_at=NOW
        )


def test_partial_multi_card_completes_after_scroll_and_is_deduplicated_as_one_order():
    card = _multi_card()
    partial = [x for x in card if not x.startswith("下单时间：")]
    other = _card("90002", 2, "8")
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(_tree(_header(5, "20") + partial + other), observed_at=NOW)
    scan.add_snapshot(
        _tree(_header(5, "20") + card + other + ["没有更多了"]),
        observed_at=NOW + timedelta(seconds=1),
        after_scroll=True,
    )
    capture = scan.finish()
    assert len(capture.rows) == 3 and sum(row.order_qty for row in capture.rows) == 5


def test_scroll_deduplicates_transient_ids_and_reaches_formal_order_adapter():
    scan = MayiHuatuanOrderUiaScan(DAY)
    first, second = _card("90001", 1, "4"), _card("90002", 2, "8", sequence=3)
    scan.add_snapshot(
        _tree(_header() + first, background=_header(999) + _card("88888", 999, "1")),
        observed_at=NOW,
    )
    scan.add_snapshot(
        _tree(_header() + first + second + ["没有更多了"]),
        observed_at=NOW + timedelta(seconds=1),
        after_scroll=True,
    )
    capture = scan.finish()
    assert len(capture.rows) == 2 and capture.scroll_progress_verified
    assert capture.rows[0].observed_at == NOW
    assert [row.purchase_sequence for row in capture.rows] == [2, 3]
    assert "90001" not in json.dumps(asdict(capture), default=str)
    adapter = MayiHuatuanOrderReadOnlyAdapter(
        None, operational_time=OperationalTimeService()
    )
    batch = adapter.from_capture(
        capture,
        observation_batch_id="synthetic-uia",
        automation_run_id="synthetic-run",
        platform_name=MAYI_HUATUAN_PLATFORM,
        requested_platform_trade_date=DAY,
    )
    assert batch.batch_status == "ACCEPTED" and batch.trade_day_status == "CLOSED"
    assert sum(row.order_qty for row in batch.items) == 3
    assert sum(row.order_transaction_amount for row in batch.items) == Decimal("12")


@pytest.mark.parametrize(
    "kind", ["date", "summary", "changed", "changed_multi", "gap", "picker", "unit"]
)
def test_unstable_or_wrong_scope_scan_is_poisoned(kind):
    scan = MayiHuatuanOrderUiaScan(DAY)
    first = _multi_card() if kind == "changed_multi" else _card("90001", 1, "4")
    scan.add_snapshot(_tree(_header() + first), observed_at=NOW)
    tokens = _header() + first + _card("90002", 2, "8") + ["没有更多了"]
    if kind == "date":
        tokens[1] = "2026-10-03"
    if kind == "summary":
        tokens[8] = "4"
    if kind == "changed":
        tokens = _header() + _card("90001", 2, "8") + ["没有更多了"]
    if kind == "changed_multi":
        changed = first.copy()
        changed[changed.index("B级") + 1] = "合成玫瑰丙"
        tokens = _header() + changed + ["没有更多了"]
    if kind == "gap":
        tokens = _header() + _card("90002", 2, "8") + ["没有更多了"]
    if kind == "unit":
        tokens[9] = "枝"
    with pytest.raises(UiaReadError):
        scan.add_snapshot(
            _tree(tokens, picker=kind == "picker"),
            observed_at=NOW + timedelta(seconds=1),
            after_scroll=True,
        )
    with pytest.raises(UiaReadError):
        scan.finish()


def test_retained_old_order_document_cannot_override_active_home():
    tree = _tree(
        ["明日备货", "1", "扎"],
        background=_header() + _card("90001", 3, "12") + ["没有更多了"],
    )
    scan = MayiHuatuanOrderUiaScan(DAY)
    with pytest.raises(UiaReadError):
        scan.add_snapshot(tree, observed_at=NOW)


def test_partial_tail_missing_order_and_unqualified_empty_never_pass():
    for tokens in (
        _header() + _card("90001", 1, "4") + ["没有更多了"],
        _header() + _card("90001", 3, "12"),
        _header(0, "0") + ["暂无信息", "没有更多了"],
    ):
        scan = MayiHuatuanOrderUiaScan(DAY)
        scan.add_snapshot(_tree(tokens), observed_at=NOW)
        with pytest.raises(UiaReadError):
            scan.finish()


def test_optional_purchase_sequence_missing_in_overlap_keeps_prior_value():
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(_tree(_header() + _card("90001", 1, "4")), observed_at=NOW)
    scan.add_snapshot(
        _tree(
            _header()
            + _card("90001", 1, "4", sequence=None)
            + _card("90002", 2, "8")
            + ["没有更多了"]
        ),
        observed_at=NOW + timedelta(seconds=1),
        after_scroll=True,
    )
    assert scan.finish().rows[0].purchase_sequence == 2


def test_second_observation_without_scroll_cannot_claim_scroll_evidence():
    scan = MayiHuatuanOrderUiaScan(DAY)
    scan.add_snapshot(_tree(_header() + _card("90001", 3, "12")), observed_at=NOW)
    with pytest.raises(UiaReadError):
        scan.add_snapshot(
            _tree(_header() + _card("90001", 3, "12") + ["没有更多了"]),
            observed_at=NOW + timedelta(seconds=1),
        )
    with pytest.raises(UiaReadError):
        scan.finish()


def _frozen(*, quantity="2", tail=True):
    return [
        "商品名称",
        "汇总数量",
        "金额",
        "合成玫瑰甲",
        "（合成颜色）",
        "D",
        "20枝/扎",
        quantity,
        "8.00",
    ] + (["没有更多了"] if tail else [])


def test_frozen_fields_normalize_like_orders_but_date_is_not_inferred():
    page = parse_frozen_uia_page(
        _tree(_frozen(), background=_header()), observed_at=NOW
    )
    assert page.rows[0].platform_product_name == "合成玫瑰甲"
    assert page.rows[0].grade == "D级" and page.rows[0].quantity == 2
    with pytest.raises(UiaReadError, match="DATE_UNQUALIFIED"):
        page.to_capture(
            qualified_trade_date=DAY + timedelta(days=1),
            date_basis="PAGE_TITLE_AND_CLOCK",
            date_evidence_sha256="",
            homepage_quantity=2,
            homepage_unit="扎",
        )
    capture = page.to_capture(
        qualified_trade_date=DAY + timedelta(days=1),
        date_basis="VERIFIED_CUTOFF_RESET",
        date_evidence_sha256="a" * 64,
        homepage_quantity=2,
        homepage_unit="扎",
    )
    assert (
        capture.rows == page.rows
        and capture.page_evidence_sha256 == page.content_sha256
    )
    assert "order_created_at" not in asdict(capture)


@pytest.mark.parametrize(
    "tokens", [_frozen(tail=False), ["商品名称", "汇总数量", "金额", "暂无信息"]]
)
def test_frozen_incomplete_or_empty_is_readable_but_not_admitted(tokens):
    page = parse_frozen_uia_page(_tree(tokens), observed_at=NOW)
    with pytest.raises(UiaReadError, match="COVERAGE_UNQUALIFIED"):
        page.to_capture(
            qualified_trade_date=DAY,
            date_basis="EXPLICIT_PAGE_DATE",
            date_evidence_sha256="a" * 64,
            homepage_quantity=2,
            homepage_unit="扎",
        )


def test_frozen_duplicate_dimensions_and_wrong_unit_are_rejected():
    tokens = _frozen(tail=False) + _frozen()[3:]
    with pytest.raises(UiaReadError):
        parse_frozen_uia_page(_tree(tokens), observed_at=NOW)
    tokens = _frozen()
    tokens[6] = "20枝/箱"
    with pytest.raises(UiaReadError):
        parse_frozen_uia_page(_tree(tokens), observed_at=NOW)


class ScriptedOrderPort:
    def __init__(self, views):
        self.views = iter(views)
        self.now = NOW
        self.elapsed = 0
        self.opened = []
        self.scrolls = 0
        self.observations = 0
        self.callback = None

    def set_wait_callback(self, callback):
        self.callback = callback

    def open_order_date_read_only(self, target):
        self.opened.append(target)

    def observe_order_page(self):
        self.observations += 1
        self.advance(0.5)
        return OrderUiaSnapshot(next(self.views), self.now)

    def scroll_orders_read_only(self):
        self.scrolls += 1

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.elapsed += seconds

    def reader(self, **kwargs):
        return MayiHuatuanOrderUiaReader(
            self,
            clock=lambda: self.now,
            monotonic=lambda: self.elapsed,
            sleeper=self.advance,
            **kwargs,
        )


def _read_request(day=DAY):
    return OrderReadOnlyRequest(
        "READ_ONLY", "synthetic-run", "synthetic-batch", MAYI_HUATUAN_PLATFORM, day
    )


FROZEN_NOW = datetime(2026, 10, 3, 12, tzinfo=timezone.utc)  # local 20:00, day 4


class ScriptedCurrentSalesPort(ScriptedOrderPort):
    def __init__(self, *, quantity="2", frozen=None, after=None, now=FROZEN_NOW):
        super().__init__([])
        self.now = now
        home = ["今日供应", "99", "扎", "明日备货", quantity, "扎"]
        final = (
            home if after is None else ["今日供应", "99", "扎", "明日备货", after, "扎"]
        )
        self.home_views = iter([home, home, final, final])
        self.views = iter(frozen or [_tree(_frozen()), _tree(_frozen())])

    def open_home_read_only(self):
        self.opened.append("home")

    def observe_home_page(self):
        self.advance(0.5)
        return OrderUiaSnapshot(_tree(next(self.home_views)), self.now)

    def open_frozen_sales_read_only(self):
        self.opened.append("frozen")

    observe_frozen_sales_page = ScriptedOrderPort.observe_order_page

    def scroll_frozen_sales_read_only(self):
        self.scrolls += 1

    def reader(self, **kwargs):
        return MayiHuatuanCurrentSalesUiaReader(
            self,
            clock=lambda: self.now,
            monotonic=lambda: self.elapsed,
            sleeper=self.advance,
            **kwargs,
        )


@pytest.mark.parametrize(
    "local_hour,local_minute,offset,phase",
    [
        (11, 59, 0, "ORDERS"),
        (12, 0, 0, "ORDERS"),
        (17, 59, 0, "ORDERS"),
        (18, 0, 1, "FROZEN"),
        (23, 59, 1, "FROZEN"),
        (0, 0, 0, "ORDERS"),
    ],
)
def test_current_source_uses_sales_day_and_midnight_order_attempt(
    local_hour, local_minute, offset, phase
):
    observed = datetime(
        2026, 10, 4, local_hour, local_minute, tzinfo=timezone(timedelta(hours=8))
    )
    assert current_sales_uia_phase(observed) == (DAY + timedelta(days=offset), phase)


def test_frozen_reader_brackets_complete_details_and_records_owner_basis():
    port = ScriptedCurrentSalesPort(
        frozen=[_tree(["正在加载"]), _tree(_frozen()), _tree(_frozen())]
    )
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert port.opened == ["home", "frozen", "home"] and port.scrolls == 0
    assert capture.platform_trade_date == DAY and capture.rows[0].quantity == 2
    assert capture.date_basis == "OWNER_CONFIRMED_SALES_DAY"
    assert capture.date_evidence_sha256 == FROZEN_SALES_DATE_SHA256
    assert capture.scan_started_at == FROZEN_NOW < capture.scan_completed_at < port.now


@pytest.mark.parametrize(
    "reason", ["home_changed", "detail_mismatch", "no_tail", "empty_nonzero"]
)
def test_frozen_reader_never_admits_incomplete_or_conflicting_totals(reason):
    kw = {}
    if reason == "home_changed":
        kw["after"] = "3"
    elif reason == "detail_mismatch":
        kw["quantity"] = "3"
    elif reason == "no_tail":
        kw["frozen"] = [_tree(_frozen(tail=False))] * 2
    else:
        kw["frozen"] = [_tree(["商品名称", "汇总数量", "金额", "暂无信息"])] * 2
    with pytest.raises(UiaReadError, match="SUMMARY_CHANGED|COVERAGE_UNQUALIFIED"):
        ScriptedCurrentSalesPort(**kw).reader(
            max_scrolls=0 if reason == "no_tail" else 100
        ).read_current_trade_day_sales_read_only(_read_request())


def _frozen_second_row(*, tail=True):
    return [
        "商品名称",
        "汇总数量",
        "金额",
        "合成玫瑰乙",
        "B",
        "20枝/扎",
        "1",
        "4.00",
    ] + (["没有更多了"] if tail else [])


def test_frozen_multiple_views_share_order_overlap_rules_without_adding_cumulative_rows():
    first = _tree(_frozen(tail=False))
    last = _tree(_frozen(tail=False) + _frozen_second_row()[3:])
    port = ScriptedCurrentSalesPort(quantity="3", frozen=[first, first, last, last])
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert port.scrolls == 1 and sum(row.quantity for row in capture.rows) == 3
    assert len(capture.rows) == 2 and capture.end_marker == "NO_MORE"


@pytest.mark.parametrize("fault", ["gap", "changed", "missing_total"])
def test_frozen_multi_view_rejects_gap_changed_row_or_missing_quantity(fault):
    first = _tree(_frozen(tail=False))
    if fault == "gap":
        last = _tree(_frozen_second_row())
    elif fault == "changed":
        last = _tree(_frozen(quantity="3", tail=False) + _frozen_second_row()[3:])
    else:
        last = _tree(_frozen())
    port = ScriptedCurrentSalesPort(quantity="3", frozen=[first, first, last, last])
    with pytest.raises(UiaReadError, match="OVERLAP|ROW_CHANGED|COVERAGE_UNQUALIFIED"):
        port.reader().read_current_trade_day_sales_read_only(_read_request())


def test_frozen_zero_requires_stable_explicit_empty_and_home_zero():
    port = ScriptedCurrentSalesPort(
        quantity="0", frozen=[_tree(["商品名称", "汇总数量", "金额", "暂无信息"])] * 2
    )
    capture = port.reader().read_current_trade_day_sales_read_only(_read_request())
    assert capture.rows == () and capture.end_marker == "TRUSTED_EMPTY"


def test_frozen_scan_crossing_midnight_order_attempt_boundary_is_rejected():
    port = ScriptedCurrentSalesPort(
        now=datetime(2026, 10, 3, 15, 59, 59, tzinfo=timezone.utc)
    )
    with pytest.raises(UiaReadError, match="WINDOW_CHANGED"):
        port.reader().read_current_trade_day_sales_read_only(_read_request())


def test_midnight_changes_read_attempt_but_not_the_sales_day():
    before = datetime(2026, 10, 3, 15, 59, 59, tzinfo=timezone.utc)
    after = before + timedelta(seconds=1)
    assert current_sales_uia_phase(before) == (DAY, "FROZEN")
    assert current_sales_uia_phase(after) == (DAY, "ORDERS")


@pytest.mark.parametrize("hour", [16, 4])
def test_after_midnight_returns_order_path_without_touching_frozen_page(hour):
    day = 3 if hour == 16 else 4
    port = ScriptedCurrentSalesPort(
        now=datetime(2026, 10, day, hour, tzinfo=timezone.utc)
    )
    assert port.reader().read_current_trade_day_sales_read_only(_read_request()) is None
    assert port.opened == []
    with pytest.raises(UiaReadError, match="TARGET_DATE_MISMATCH"):
        port.reader().read_current_trade_day_sales_read_only(
            _read_request(DAY - timedelta(days=1))
        )


def test_after_midnight_qualified_orders_replace_frozen_empty_without_false_zero():
    class Port(ScriptedCurrentSalesPort):
        def open_order_date_read_only(self, target):
            self.opened.append(target)
            card = _card("90001", 3, "12")
            card = [
                "下单时间：2026-10-03 21:02:06"
                if token.startswith("下单时间：")
                else token
                for token in card
            ]
            self.views = iter([_tree(_header() + card + ["没有更多了"])] * 2)

    port = Port(
        now=datetime(2026, 10, 3, 16, 30, tzinfo=timezone.utc),
        quantity="0",
        frozen=[_tree(["商品名称", "汇总数量", "金额", "暂无信息"])] * 2,
    )
    reader = port.reader()
    request = _read_request()
    assert reader.read_current_trade_day_sales_read_only(request) is None
    capture = reader.read_orders_read_only(request)
    assert sum(row.order_qty for row in capture.rows) == 3
    assert capture.selected_platform_trade_date == DAY
    assert port.opened == [DAY]  # no frozen empty read or synthetic zero


def test_frozen_reader_claim_loss_and_stale_capture_fail_closed():
    port = ScriptedCurrentSalesPort()
    reader = port.reader()
    reader.set_wait_callback(lambda: False)
    with pytest.raises(UiaReadError, match="CLAIM_LOST"):
        reader.read_current_trade_day_sales_read_only(_read_request())
    assert port.opened == []
    reader.set_wait_callback(None)
    port.observe_home_page = lambda: OrderUiaSnapshot(
        _tree(["今日供应", "0", "扎", "明日备货", "2", "扎"]),
        FROZEN_NOW - timedelta(seconds=1),
    )
    with pytest.raises(UiaReadError, match="SNAPSHOT_STALE"):
        reader.read_current_trade_day_sales_read_only(_read_request())


def test_reader_waits_for_navigation_then_collects_stable_overlapping_views():
    first = _tree(_header() + _card("90001", 1, "4"))
    last = _tree(
        _header() + _card("90001", 1, "4") + _card("90002", 2, "8") + ["没有更多了"]
    )
    port = ScriptedOrderPort([_tree(["正在加载"]), first, first, last, last])
    reader = port.reader()
    heartbeats = []
    reader.set_wait_callback(lambda: heartbeats.append(port.elapsed) or True)
    capture = reader.read_orders_read_only(_read_request())
    assert port.opened == [DAY] and port.scrolls == 1 and port.observations == 5
    assert capture.scan_started_at == NOW and capture.scan_completed_at == port.now
    assert sum(row.order_qty for row in capture.rows) == 3
    assert capture.scroll_progress_verified and len(heartbeats) >= 5
    reader.set_wait_callback(None)
    assert port.callback is None


def _empty_order_tokens():
    tokens = _header(0, "0") + ["暂无订单"]
    tokens[3] = "0.00"
    tokens[5] = "0"
    return tokens


def test_reader_only_qualifies_stable_explicit_date_and_zero_summary_empty():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree, tree])
    capture = port.reader().read_orders_read_only(_read_request())
    assert capture.trusted_empty_marker_visible and not capture.rows
    assert not capture.no_more_marker_visible and port.scrolls == 0
    adapter = MayiHuatuanOrderReadOnlyAdapter(
        None, operational_time=OperationalTimeService()
    )
    batch = adapter.from_capture(
        capture,
        observation_batch_id="empty-uia",
        automation_run_id="synthetic-run",
        platform_name=MAYI_HUATUAN_PLATFORM,
        requested_platform_trade_date=DAY,
    )
    assert batch.batch_status == "ACCEPTED" and batch.end_marker_kind == "TRUSTED_EMPTY"


@pytest.mark.parametrize(
    "field", ["quantity", "amount", "buyers", "unit", "row", "loading", "error"]
)
def test_reader_empty_with_conflicting_summary_or_rows_is_rejected(field):
    tokens = _empty_order_tokens()
    if field == "quantity":
        tokens[8] = "1"
    elif field == "amount":
        tokens[11] = "1.00"
    elif field == "buyers":
        tokens[5] = "1"
    elif field == "unit":
        tokens[9] = "箱"
    elif field == "row":
        tokens = tokens[:-1] + _card("90001", 1, "4") + ["暂无订单"]
    else:
        tokens = ["加载中" if field == "loading" else "请求失败"] + tokens
    tree = _tree(tokens)
    with pytest.raises(UiaReadError, match="EMPTY_UNQUALIFIED"):
        ScriptedOrderPort([tree, tree]).reader().read_orders_read_only(_read_request())


def test_reader_wrong_date_stops_at_budget_without_zero_or_scroll():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree] * 4)
    with pytest.raises(UiaReadError, match="DATE_UNAVAILABLE"):
        port.reader(max_observations=4).read_orders_read_only(
            _read_request(DAY + timedelta(days=1))
        )
    assert port.scrolls == 0 and port.observations == 4


def test_reader_lost_claim_stops_before_navigation_and_can_retry_later():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree, tree])
    reader = port.reader()
    reader.set_wait_callback(lambda: False)
    with pytest.raises(UiaReadError, match="CLAIM_LOST"):
        reader.read_orders_read_only(_read_request())
    assert not port.opened and port.observations == 0
    reader.set_wait_callback(None)
    assert reader.read_orders_read_only(_read_request()).trusted_empty_marker_visible


def test_reader_stale_snapshot_and_login_are_never_admitted():
    port = ScriptedOrderPort([])
    port.observe_order_page = lambda: OrderUiaSnapshot(
        _tree(_empty_order_tokens()), NOW - timedelta(seconds=1)
    )
    with pytest.raises(UiaReadError, match="SNAPSHOT_STALE"):
        port.reader().read_orders_read_only(_read_request())
    login = _tree(["欢迎使用蚂蚁花团供应商端", "请输入您的密码"])
    with pytest.raises(UiaReadError, match="LOGIN_REQUIRED"):
        ScriptedOrderPort([login]).reader().read_orders_read_only(_read_request())


def test_reader_retained_login_document_does_not_override_active_order_page():
    tree = _tree(
        _empty_order_tokens(), background=["欢迎使用蚂蚁花团供应商端", "请输入您的密码"]
    )
    assert (
        ScriptedOrderPort([tree, tree])
        .reader()
        .read_orders_read_only(_read_request())
        .trusted_empty_marker_visible
    )


def test_reader_write_request_and_wrong_platform_never_open_ui():
    from dataclasses import replace

    port = ScriptedOrderPort([])
    for request in (
        replace(_read_request(), execution_mode="WRITE"),
        replace(_read_request(), platform_name="other"),
    ):
        with pytest.raises(UiaReadError, match="REQUEST_SCOPE_INVALID"):
            port.reader().read_orders_read_only(request)
    assert not port.opened


def test_reader_partial_page_and_lost_claim_during_read_stop_before_more_actions():
    tree = _tree(_header() + _card("90001", 3, "12"))
    port = ScriptedOrderPort([tree, tree])
    with pytest.raises(UiaReadError, match="SCROLL_LIMIT"):
        port.reader(max_scrolls=0).read_orders_read_only(_read_request())
    assert port.scrolls == 0
    port = ScriptedOrderPort([tree, tree])
    reader = port.reader()
    reader.set_wait_callback(lambda: port.observations < 1)
    with pytest.raises(UiaReadError, match="CLAIM_LOST"):
        reader.read_orders_read_only(_read_request())
    assert port.observations == 1 and port.scrolls == 0


def test_reader_port_failure_is_sanitized_and_does_not_keep_read_lock():
    port = ScriptedOrderPort([])

    def failed_open(target):
        raise RuntimeError("synthetic-secret-uri")

    port.open_order_date_read_only = failed_open
    reader = port.reader()
    for _ in range(2):
        with pytest.raises(UiaReadError, match="^UIA_READER_PORT_FAILED$"):
            reader.read_orders_read_only(_read_request())


def test_reader_reentrant_call_is_rejected_before_second_navigation():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree, tree])
    reader = port.reader()
    original_open = port.open_order_date_read_only

    def reentrant_open(target):
        with pytest.raises(UiaReadError, match="ALREADY_READING"):
            reader.read_orders_read_only(_read_request())
        original_open(target)

    port.open_order_date_read_only = reentrant_open
    assert reader.read_orders_read_only(_read_request()).trusted_empty_marker_visible
    assert port.opened == [DAY]


def test_reader_port_call_exceeding_deadline_cannot_return_a_qualified_fact():
    tree = _tree(_empty_order_tokens())
    port = ScriptedOrderPort([tree])
    observe = port.observe_order_page

    def slow_observe():
        port.advance(2)
        return observe()

    port.observe_order_page = slow_observe
    with pytest.raises(UiaReadError, match="TIME_BUDGET_EXCEEDED"):
        port.reader(max_seconds=1).read_orders_read_only(_read_request())
    assert port.observations == 1 and port.scrolls == 0


def test_uia_reader_empty_host_persists_zero_and_restarts_without_scanning(tmp_path):
    from app.operations_web.app import create_application
    from app.operations_web.composition import (
        OperationsWebPaths,
        OperationsWebSettings,
        build_container,
    )
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
    from app.services.current_sales_recovery import CurrentSalesRecoveryService
    from tests.test_current_sales import CADENCE, NOW as business_now
    from tests.test_current_sales_recovery import _runtime
    from tests.test_daily_supply import _inventory
    from tests.test_operations_web_read_models import _call_app, _login
    from tests.test_order_observation import _mappings

    runtime, _, service = _runtime(tmp_path)
    inventory = _inventory(runtime)
    tokens = _empty_order_tokens()
    target = OperationalTimeService().classify(business_now).platform_trade_date
    tokens[1] = target.isoformat()
    tree = _tree(tokens)
    port = ScriptedOrderPort([tree, tree])
    port.now = business_now
    reader = port.reader()
    cycle = service.run_cycle(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: port.now,
        owner_token="uia-isolated",
        regular_observation=True,
    )
    assert not cycle.errors and port.opened == [target]
    current = service.current(now=port.now)
    assert current.quantity == 0 and current.quality == "CONFIRMED"
    assert current.selected.provider == "CURRENT_DAY_ORDERS"
    assert service.health(current, now=port.now).level == "S0"
    restarted = CurrentSalesRecoveryService(
        SQLiteRuntimeRepository(runtime.db_path), expected_cadence=CADENCE
    )
    assert restarted.current(now=port.now) == current
    restarted.run_cycle(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: port.now,
        owner_token="uia-isolated",
        regular_observation=True,
    )
    assert port.observations == 2 and _inventory(runtime) == inventory
    container = build_container(
        OperationsWebSettings(
            environment="development",
            public_scheme="http",
            cookie_secure=False,
            admin_username="admin",
            admin_password="synthetic-password",
            paths=OperationsWebPaths(
                runtime.db_path,
                tmp_path / "products.xlsx",
                tmp_path / "price.xlsx",
                tmp_path / "listing.xlsx",
                tmp_path / "queue",
            ),
        )
    )
    app = create_application(container, current_sales_expected_cadence=CADENCE)
    app.queries.now_provider = lambda: port.now
    cookie = _login(app, container)
    for path in ("/today", "/database/quality"):
        status, _, body = _call_app(app, path=path, cookie=cookie)
        assert status == "200 OK" and "可信零销量" in body and "完整订单页" in body
