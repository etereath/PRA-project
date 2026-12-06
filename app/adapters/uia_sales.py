"""Sampling-only sales data and parsers. No Runtime, scheduler or persistence.

Mayi order field ordering is adapted from F2 4c8ce4c, mayi_huatuan_uia.py.
Xunmeng/Jincheng layouts are candidates from discovery 7564542; real CLI
qualification is separate. Unknown layouts preserve partiality, never zero.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

PLATFORMS = {"mayi": "蚂蚁花团供应商", "xunmeng": "寻梦", "jincheng": "锦成"}
WINDOWS = {
    "mayi": "蚂蚁花团供应商",
    "xunmeng": "寻梦供应商",
    "jincheng": "锦成入驻商家",
}
RANGES = {
    "mayi": ("displayed",),
    "xunmeng": ("今日", "昨日", "近7天", "近30天", "近3个月", "displayed"),
    "jincheng": ("今日送货", "明日送货", "displayed"),
}
DEFAULT_RANGES = {"mayi": "displayed", "xunmeng": "今日", "jincheng": "今日送货"}
JINCHENG_DELIVERY_RANGES = ("今日送货", "明日送货")
JINCHENG_EMPTY_LABELS = frozenset({"暂无数据", "暂无数据..."})


class ReadFailure(ValueError):
    """Only fixed, non-private diagnostic codes cross the process boundary."""

    def __init__(self, code: str, *, stop_round: bool = False):
        self.code = code
        self.stop_round = stop_round
        super().__init__(code)


def confirm_jincheng_delivery_date(requested, selected, companion, local_day):
    """Relative tabs identify adjacent page dates, which can lag the calendar."""
    try:
        selected_date = date.fromisoformat(selected)
        companion_date = date.fromisoformat(companion)
    except (ValueError, TypeError):
        raise ReadFailure("REQUESTED_RANGE_MISMATCH") from None
    if (selected_date.isoformat(), companion_date.isoformat()) != (selected, companion):
        raise ReadFailure("REQUESTED_RANGE_MISMATCH")
    today, tomorrow = (
        (selected_date, companion_date)
        if requested == "今日送货"
        else (companion_date, selected_date)
    )
    if today not in {local_day - timedelta(days=1), local_day} or tomorrow != today + timedelta(days=1):
        raise ReadFailure("REQUESTED_RANGE_MISMATCH")
    return selected


@dataclass(frozen=True)
class SalesRow:
    name: str
    grade: str
    specification: str = ""
    quantity: str | None = None
    unit: str | None = None
    amount: str | None = None
    order_status: str | None = None
    raw_fields: tuple[str, ...] = ()


@dataclass
class SalesPage:
    source: str
    range_text: str
    channel: str
    range_confirmed: bool
    rows: list[SalesRow] = field(default_factory=list)
    header_quantity: str | None = None
    header_unit: str | None = None
    header_amount: str | None = None
    endpoint: str = ""
    empty: bool = False
    limitations: list[str] = field(default_factory=list)


def decimal_text(text: str) -> str | None:
    text = text.strip().removeprefix("￥").removeprefix("¥")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text):
        return None
    try:
        return str(Decimal(text))
    except InvalidOperation:
        return None


def _after(tokens, label):
    indices = [i for i, token in enumerate(tokens) if token == label]
    if len(indices) != 1 or indices[0] + 1 >= len(tokens):
        return ""
    return tokens[indices[0] + 1]


def _quantity(tokens):
    found = []
    for i, text in enumerate(tokens):
        match = re.fullmatch(
            r"(?:销量[：:]?\s*)?([0-9]+(?:\.[0-9]+)?)\s*(扎|支|枝)", text
        )
        if match:
            found.append((match[1], match[2]))
        elif (
            decimal_text(text) is not None
            and i + 1 < len(tokens)
            and tokens[i + 1] in {"扎", "支", "枝"}
        ):
            found.append((decimal_text(text), tokens[i + 1]))
    return found[0] if len(found) == 1 else (None, None)


def _common(tokens):
    if "点击查看" in tokens:
        raise ReadFailure("STARTUP_NOTICE_REQUIRES_OPERATOR")
    if any(x in {"加载中", "加载中...", "加载更多", "正在加载"} for x in tokens):
        raise ReadFailure("PAGE_LOADING")
    if any("暂无相关权限" in x or x == "权限不足" for x in tokens):
        raise ReadFailure("PERMISSION_DENIED")
    if any(x in {"请输入您的密码", "请登录", "登录", "验证码登录"} for x in tokens):
        raise ReadFailure("LOGIN_REQUIRED")


def _stat_rows(tokens):
    """Read only bounded name/grade/spec/quantity groups, excluding other text."""
    grades = [i for i, x in enumerate(tokens) if re.fullmatch(r"[A-EＯO](?:\+)?级", x)]
    rows = []
    for n, index in enumerate(grades):
        if index == 0:
            continue
        end = grades[n + 1] - 1 if n + 1 < len(grades) else len(tokens)
        name = tokens[index - 1]
        block = tokens[index + 1 : end]
        if not name or len(name) > 100 or name in {"等级", "花材名称", "销量"}:
            continue
        spec = next((x for x in block if re.search(r"[支枝]/扎|[cC][mM]|厘米", x)), "")
        qty, unit = _quantity(block)
        if qty is None and any(x.startswith("总扎数") for x in tokens):
            stars = [re.fullmatch(r"\*([0-9]+)", x) for x in block]
            stars = [m.group(1) for m in stars if m]
            if len(stars) == 1:
                qty, unit = stars[0], "扎"
        # A table header may supply the unit for otherwise unlabelled cells.
        if qty is None and any(
            x in {"销售数量（扎）", "销售数量(扎)", "销量（扎）", "销量(扎)"}
            for x in tokens
        ):
            numbers = [decimal_text(x) for x in block if decimal_text(x) is not None]
            if len(numbers) == 1:
                qty, unit = numbers[0], "扎"
        # Retain only sales fields; whole pages may contain customer information.
        raw = (
            name,
            tokens[index],
            spec,
            *(
                x
                for x in block
                if re.fullmatch(r"(?:销量[：:]?\s*)?[0-9.]+\s*(?:扎|支|枝)?", x)
            ),
        )
        rows.append(SalesRow(name, tokens[index], spec, qty, unit, raw_fields=raw))
    return rows


def parse_xunmeng(tokens: list[str]) -> SalesPage:
    _common(tokens)
    if "销售统计" not in tokens:
        raise ReadFailure("SALES_PAGE_UNCONFIRMED")
    ranges = [x for x in tokens if x in RANGES["xunmeng"][:-1]]
    selected = ranges[0] if len(ranges) == 1 else ""
    page = SalesPage("销售统计", selected, "页面销售统计", bool(selected))
    page.rows = _stat_rows(tokens)
    page.endpoint = "没有更多了" if "没有更多了" in tokens else ""
    page.empty = any(x in {"暂无数据", "没有数据"} for x in tokens)
    page.limitations = ["今日等范围保留页面原文；场次边界未核验", "本来源无逐笔金额"]
    return page


def parse_jincheng(tokens: list[str]) -> SalesPage:
    _common(tokens)
    if "销售统计" not in tokens or not any(re.fullmatch(r"自营(?:\([0-9]+\))?", x) for x in tokens):
        raise ReadFailure("SALES_PAGE_UNCONFIRMED")
    dates = [x for x in tokens if re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", x)]
    selected = dates[0] if len(dates) == 1 else ""
    page = SalesPage("销售统计/送货日期", selected, "自营", bool(selected))
    # A clicked channel is checked independently by the Windows Reader.
    for i, x in enumerate(tokens):
        if x in {"总扎数", "总扎数：", "总扎数:"} and i + 1 < len(tokens):
            page.header_quantity = decimal_text(tokens[i + 1])
            page.header_unit = "扎" if page.header_quantity is not None else None
        match = re.fullmatch(r"总扎数[：:]?\s*([0-9]+)", x)
        if match:
            page.header_quantity, page.header_unit = match[1], "扎"
    page.rows = _stat_rows(tokens)
    page.endpoint = next((x for x in tokens if x in {"已经到底了～", "没有更多了"}), "")
    page.empty = any(token in JINCHENG_EMPTY_LABELS for token in tokens)
    page.limitations = [
        "日期为送货日；不是下单自然日",
        "未采集单品成交详情或证明全渠道订单完整性",
    ]
    return page


def parse_mayi(tokens: list[str]) -> SalesPage:
    _common(tokens)
    if "选择日期" not in tokens:
        raise ReadFailure("ORDER_PAGE_UNCONFIRMED")
    selected = _after(tokens, "选择日期")
    confirmed = re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", selected) is not None
    first = next(
        (i for i, x in enumerate(tokens) if x.startswith("单号：")), len(tokens)
    )
    header = tokens[:first]
    page = SalesPage("订单管理/页面所选日期", selected, "页面原始订单状态", confirmed)
    page.header_quantity = decimal_text(_after(header, "数量:"))
    qi = header.index("数量:") if "数量:" in header else -1
    if qi >= 0 and qi + 2 < len(header) and header[qi + 2] == "扎":
        page.header_unit = "扎"
    else:
        page.header_quantity = None
    page.header_amount = decimal_text(_after(header, "金额:"))
    positions = [i for i, x in enumerate(tokens) if x.startswith("单号：")]
    for n, start in enumerate(positions):
        end = positions[n + 1] if n + 1 < len(positions) else len(tokens)
        block = tokens[start:end]
        status = (
            block[1]
            if len(block) > 1
            and block[1]
            in {
                "待质检",
                "待发货",
                "待收货",
                "已完成",
                "待付款",
                "已取消",
                "已关闭",
                "已结算",
                "待结算",
                "货架号待生成",
            }
            else "状态未识别"
        )
        for i, text in enumerate(block):
            if not re.fullmatch(r"[A-EＯO](?:\+)?级", text) or i + 5 >= len(block):
                continue
            name, spec, quantity, unit, price = block[i + 1 : i + 6]
            if not re.search(r"[支枝]/扎", spec) or unit != "扎":
                continue
            total = decimal_text(_after(block, "合计："))
            item_count = sum(bool(re.fullmatch(r"[A-EＯO](?:\+)?级", token)) for token in block)
            created = tuple(token for token in block if re.fullmatch(r"下单时间：20[0-9]{2}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", token))
            # Preserve a directly displayed single-item order total; multi-item
            # totals remain raw parent evidence, never allocated or multiplied.
            page.rows.append(
                SalesRow(
                    name,
                    text,
                    spec,
                    decimal_text(quantity),
                    unit,
                    amount=total if item_count == 1 else None,
                    order_status=status,
                    raw_fields=(name, text, spec, quantity, unit, price, status, "订单合计：" + (total or "未知"), *created),
                )
            )
    page.endpoint = "没有更多了" if "没有更多了" in tokens else ""
    page.empty = any(x in {"暂无信息", "暂无数据", "没有订单"} for x in tokens)
    page.limitations = [
        "订单页可能停留旧日；仅记录实际所选日期",
        "页头累计保留平台原值，含何种订单状态未核验",
        "原始订单行不作为有效成交合计；未保存客户资料或编造订单身份",
    ]
    return page


PARSERS = {"mayi": parse_mayi, "xunmeng": parse_xunmeng, "jincheng": parse_jincheng}
