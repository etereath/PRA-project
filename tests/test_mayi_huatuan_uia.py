from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from app.adapters.mayi_huatuan_order import (
    MayiHuatuanOrderReadOnlyAdapter,
    MAYI_HUATUAN_PLATFORM,
)
from app.adapters.mayi_huatuan_uia import (
    MayiHuatuanOrderUiaScan,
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
    "kind", ["date", "summary", "changed", "gap", "picker", "unit"]
)
def test_unstable_or_wrong_scope_scan_is_poisoned(kind):
    scan = MayiHuatuanOrderUiaScan(DAY)
    first = _card("90001", 1, "4")
    scan.add_snapshot(_tree(_header() + first), observed_at=NOW)
    tokens = _header() + first + _card("90002", 2, "8") + ["没有更多了"]
    if kind == "date":
        tokens[1] = "2026-10-03"
    if kind == "summary":
        tokens[8] = "4"
    if kind == "changed":
        tokens = _header() + _card("90001", 2, "8") + ["没有更多了"]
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
