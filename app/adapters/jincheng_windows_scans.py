"""Standalone Jincheng read-only workbench rounds on the shared Windows port."""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.adapters.jincheng_products import (
    JinchengProductFrame,
    JinchengProductReadError,
    read_jincheng_products,
)
from app.adapters.uia_sales import (
    JINCHENG_DELIVERY_RANGES,
    WINDOWS,
    ReadFailure,
    _common,
    parse_jincheng,
)
from app.adapters.windows_sales_readers import SalesReader
from app.adapters.windows_uia_readonly import ReadOnlyDesktop


_HOME = frozenset({"今日需送货", "明日需备货"})
_NAVIGATION = frozenset({"工作台", "商品管理", "销售统计", "全部"})
_TAILS = frozenset({"已经到底了", "已经到底了~", "已经到底了～", "没有更多了"})
_DATE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")
_GRADE = re.compile(r"【[A-Z](?:\+)?级】")
_CHANNEL = re.compile(r"(全部|自营|合作社|集花匠)\(([0-9]+)\)")
_ORDER_PRICE = re.compile(r"[¥￥]\s*([0-9]+(?:\.[0-9]{1,2})?)\s*[×x*]\s*([0-9]+)")
_ORDER_AMOUNT = re.compile(r"合计\s*[:：]\s*[¥￥]\s*([0-9]+(?:\.[0-9]{1,2})?)")
_ORDER_TIME = re.compile(
    r"下单时间[:：]\s*(20[0-9]{2}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2})"
)
_ORDER_COUNT = "订单数"
_ORDER_TOTALS = (_ORDER_COUNT, "换货(扎)", "销量(扎)", "总金额(元)")
_TRANSITION = frozenset(
    {"ACTIVE_DOCUMENT_MISSING", "PAGE_LOADING", "JINCHENG_SCOPE_LOADING"}
)


def _texts(nodes):
    return tuple(
        text
        for node in nodes
        if node.kind == "TextControl"
        and (text := node.name.replace("\ufffc", "").strip())
    )


def _laid_out(nodes):
    # The miniapp retains the loaded prefix off viewport. Hidden dialog
    # templates have no layout bounds and must not be parsed as list rows.
    return [
        node
        for node in nodes
        if node.rect[2] > node.rect[0] and node.rect[3] > node.rect[1]
    ]


def _scroll_percent(frame):
    try:
        pattern = frame.control.GetScrollPattern()
        if pattern.VerticallyScrollable:
            return float(pattern.VerticalScrollPercent)
    except Exception:
        pass
    return None


def _all_products_selected(document):
    all_tabs = [
        node
        for node in document
        if node.visible
        and node.kind == "TextControl"
        and re.fullmatch(r"全部\([0-9]+\)", node.name)
    ]
    if len(all_tabs) != 1:
        return False
    tab = all_tabs[0]
    left, top, right, bottom = tab.rect
    return (
        sum(
            node.visible
            and node.kind == "GroupControl"
            and node.depth == tab.depth - 2
            and abs(node.rect[0] - left) <= 2
            and abs(node.rect[2] - right) <= 2
            and bottom < node.rect[1] <= bottom + (bottom - top)
            and 1 <= node.rect[3] - node.rect[1] <= (bottom - top) / 2
            for node in document
        )
        == 1
    )


def _unique(nodes, code):
    if len(nodes) != 1:
        raise ReadFailure(code)
    return nodes[0]


def _product_tokens(tokens):
    result = []
    for token in tokens:
        if _GRADE.fullmatch(token) and result and result[-1].endswith(("｜", "|")):
            result[-1] += token
        elif (
            result
            and re.fullmatch(r".+[｜|]【[A-Z](?:\+)?级】(?:.*[、，])?", result[-1])
            and token not in {"商品评分", "¥", "￥", "库存"}
            and not token.startswith(
                ("销量", "平台补贴", "平台售卖价", "结算价", "供货价")
            )
        ):
            result[-1] += token
        else:
            result.append(token)
    return tuple(result)


def _identity(name, grade, specification):
    specification = unicodedata.normalize("NFKC", specification).replace(
        "枝/扎", "支/扎"
    )
    return (
        name.strip(),
        unicodedata.normalize("NFKC", grade).removesuffix("级"),
        re.sub(r"[\s|、,]+", "", specification),
    )


def _link_light_rows(sales, products):
    online = {}
    for row in products:
        key = _identity(row["name"], row["grade"], row["specification"])
        online[key] = online.get(key, 0) + 1
    links = []
    for view_index, view in enumerate(sales["viewports"]):
        for row_index, row in enumerate(view["rows"]):
            identity = _identity(row["name"], row["grade"], row["specification"])
            linked = (
                row["unit"] == "扎" and bool(identity[2]) and online.get(identity) == 1
            )
            links.append(
                {
                    "sales_viewport": view_index,
                    "sales_row": row_index,
                    "online_product_identity": identity if linked else None,
                    "reason": "" if linked else "NO_UNIQUE_ONLINE_SPEC_MATCH",
                }
            )
    return links


def _order_detail(tokens, group):
    totals = {}
    for label in _ORDER_TOTALS:
        indexes = [i for i, token in enumerate(tokens) if token == label and i]
        if len(indexes) != 1 or not re.fullmatch(
            r"[0-9]+(?:\.[0-9]{1,2})?", tokens[indexes[0] - 1]
        ):
            raise ReadFailure("JINCHENG_ORDER_TOTALS_UNCONFIRMED")
        totals[label] = Decimal(tokens[indexes[0] - 1])
    rows = []
    block = []
    for token in tokens[tokens.index("总金额(元)") + 1 :]:
        block.append(token)
        amount = _ORDER_AMOUNT.fullmatch(token)
        if not amount:
            continue
        times = [match[1] for item in block if (match := _ORDER_TIME.fullmatch(item))]
        prices = [
            match.groups() for item in block if (match := _ORDER_PRICE.fullmatch(item))
        ]
        if (
            len(times) != 1
            or len(prices) != 1
            or group.name not in block
            or group.grade not in block
        ):
            raise ReadFailure("JINCHENG_ORDER_CARD_UNCONFIRMED")
        unit_price, quantity = prices[0]
        quantity = int(quantity)
        amount_value = Decimal(amount[1])
        refunded = "已退款" in block and quantity == 0 and amount_value == 0
        if (quantity == 0 or "已退款" in block) and not refunded:
            raise ReadFailure("JINCHENG_ORDER_REFUND_UNCONFIRMED")
        sequence = [
            int(match[1])
            for item in block
            if (match := re.fullmatch(r"第([1-9][0-9]*)次复购", item))
        ]
        if len(sequence) > 1:
            raise ReadFailure("JINCHENG_ORDER_CARD_UNCONFIRMED")
        rows.append(
            {
                "product": group.name,
                "grade": group.grade,
                "specification": group.specification,
                "channel_marker": next(
                    (marker for marker in ("自", "合", "集") if marker in block), ""
                ),
                "order_created_at": datetime.fromisoformat(times[0])
                .replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                .isoformat(),
                "quantity": quantity,
                "displayed_unit_price": unit_price,
                "displayed_transaction_amount": str(amount_value),
                "displayed_repurchase_sequence": sequence[0] if sequence else None,
                "zero_refund": refunded,
            }
        )
        block = []
    if any(_ORDER_TIME.fullmatch(token) for token in block):
        raise ReadFailure("JINCHENG_ORDER_CARD_UNCONFIRMED")
    matching = (
        totals[_ORDER_COUNT] == len(rows)
        and totals["换货(扎)"] == 0
        and totals["销量(扎)"] == sum(row["quantity"] for row in rows)
        and totals["总金额(元)"]
        == sum(Decimal(row["displayed_transaction_amount"]) for row in rows)
        and group.quantity is not None
        and totals["销量(扎)"] == Decimal(group.quantity)
    )
    return rows, matching


class JinchengDesktop(ReadOnlyDesktop):
    def __init__(self, sdk, *, seconds, sleeper=time.sleep):
        super().__init__(sdk, WINDOWS["jincheng"], sleeper=sleeper)
        self.deadline = time.monotonic() + seconds

    def activate_once(self):
        if self.activated:
            self.foreground()
        else:
            super().activate_once()

    def wait_read(self, read):
        last_error = None
        for _ in range(8):
            if time.monotonic() >= self.deadline:
                raise ReadFailure("JINCHENG_READ_DEADLINE")
            try:
                return read()
            except ReadFailure as exc:
                if exc.code not in _TRANSITION:
                    raise
                last_error = exc
            self.sleep(0.25)
        raise last_error or ReadFailure("JINCHENG_SCOPE_LOADING")

    def _navigate(self, label):
        self.click_navigation(label, allowed=_NAVIGATION)

    def _is_home(self):
        return _HOME <= set(_texts(self.active(self.nodes())))

    def _confirm_home(self):
        if not self._is_home():
            raise ReadFailure("JINCHENG_SCOPE_LOADING")

    def prepare_workbench(self):
        self.activate_once()
        if not self._is_home():
            deadline = self.deadline
            self.restore_workbench()
            self.deadline = deadline
        self.wait_read(self._confirm_home)

    def _back_from_detail(self, nodes):
        frame, _ = self.document(nodes)
        left, top, right, _ = nodes[0].rect
        labels = [
            node
            for node in nodes
            if node.kind == "TextControl"
            and node.visible
            and node.name.endswith("今日成交明细")
            and node.center[1] < frame.rect[1]
        ]
        _unique(labels, "JINCHENG_DETAIL_TITLE_UNCONFIRMED")
        self.click_read_only(
            _unique(
                [
                    node
                    for node in nodes
                    if node.kind == "ImageControl"
                    and node.visible
                    and left <= node.center[0] < left + (right - left) * 0.17
                    and top < node.center[1] < frame.rect[1]
                ],
                "JINCHENG_DETAIL_BACK_UNCONFIRMED",
            )
        )

    def _picker_action(self, nodes, label):
        if not any(node.visible and node.name == "选择器" for node in nodes):
            raise ReadFailure("JINCHENG_PICKER_UNCONFIRMED")
        self.click_read_only(
            _unique(
                [
                    node
                    for node in nodes
                    if node.visible
                    and node.kind == "TextControl"
                    and node.name == label
                ],
                "JINCHENG_PICKER_ACTION_UNCONFIRMED",
            )
        )

    def _opened_picker(self):
        if not any(node.visible and node.name == "选择器" for node in self.nodes()):
            raise ReadFailure("JINCHENG_SCOPE_LOADING")

    def restore_workbench(self):
        # Give the reserved cleanup interval to page reads, even after the
        # round itself reached its read deadline.
        self.deadline = time.monotonic() + 6
        nodes = self.nodes()
        if any(node.visible and node.name == "选择器" for node in nodes):
            self._picker_action(nodes, "取消")
            nodes = self.nodes()
        if any(node.visible and node.name.endswith("今日成交明细") for node in nodes):
            self._back_from_detail(nodes)
        if not self._is_home():
            self._navigate("工作台")
        self.wait_read(self._confirm_home)

    def _raw_document(self):
        nodes = self.nodes()
        frame, document = self.document(nodes)
        _common(
            _texts(
                node for node in nodes if node.visible and node.kind == "TextControl"
            )
        )
        return frame, document

    def _product_page(self, *, require_all=True):
        frame, document = self._raw_document()
        visible = _texts(node for node in document if node.visible)
        if "商品管理" not in visible or "全部下架" not in visible:
            raise ReadFailure("JINCHENG_SCOPE_LOADING")
        if not {"等级", "分类"} <= set(visible) or "请输入花材名称" not in visible:
            raise ReadFailure("JINCHENG_PRODUCT_FILTER_PRESENT")
        if require_all and not _all_products_selected(document):
            raise ReadFailure("JINCHENG_SCOPE_LOADING")
        return frame, document

    def open_all_products(self):
        self._navigate("商品管理")
        self.wait_read(lambda: self._product_page(require_all=False))
        self._navigate("全部")
        self.wait_read(self._product_page)
        self._product_scroll(upward=True)

    def observe_products(self):
        frame, document = self.wait_read(self._product_page)
        visible = any(
            node.visible
            and node.name.strip() in _TAILS
            and frame.rect[1] <= node.center[1] < frame.rect[3]
            for node in document
        )
        tokens = _product_tokens(_texts(_laid_out(document)))
        return JinchengProductFrame(tokens, True, visible)

    def _product_scroll(self, *, upward=False):
        frame, _ = self.wait_read(self._product_page)
        left, top, right, bottom = frame.rect
        self.scroll_read_only(
            (left + right) / 2,
            top + 0.65 * (bottom - top),
            upward=upward,
            notches=48 if upward else 6,
        )

    def scroll_products(self):
        self._product_scroll()

    def _sales_page(self):
        frame, document = self._raw_document()
        page = parse_jincheng(["销售统计", *_texts(_laid_out(document))])
        if not page.range_confirmed or page.header_quantity is None:
            raise ReadFailure("JINCHENG_SCOPE_LOADING")
        return frame, document, page

    def confirm_sales_end(self, sampled):
        if sampled["status"] == "SUCCESS":
            return sampled

        def qualified_scroll_end():
            frame, _, page = self.wait_read(self._sales_page)
            self.require_selected_channel("自营")
            if (
                page.range_text != sampled["range_text"]
                or _scroll_percent(frame) != 100.0
                or not page.rows
                or any(row.unit != "扎" or row.quantity is None for row in page.rows)
            ):
                return None
            identities = {
                _identity(row.name, row.grade, row.specification) for row in page.rows
            }
            if len(identities) != len(page.rows):
                return None
            if sum(Decimal(row.quantity) for row in page.rows) != Decimal(
                page.header_quantity
            ):
                return None
            return page

        first = qualified_scroll_end()
        if first is None:
            return sampled
        self.sleep(0.25)
        if qualified_scroll_end() != first:
            return sampled
        endpoint = "NATIVE_SCROLL_END_RECONCILED"
        return {
            **sampled,
            "status": "SUCCESS",
            "endpoint": endpoint,
            "viewports": [
                {
                    **asdict(first),
                    "endpoint": endpoint,
                    "displayed_rows_totals": {"扎": first.header_quantity},
                }
            ],
            "limitations": first.limitations,
        }

    def _select_picker_column(self, value, suffix):
        for _ in range(18):
            nodes = self.nodes()
            if not any(node.visible and node.name == "选择器" for node in nodes):
                raise ReadFailure("JINCHENG_PICKER_UNCONFIRMED")
            years = sorted(
                node.center[1]
                for node in nodes
                if node.visible
                and node.kind == "TextControl"
                and re.fullmatch(r"[0-9]{4}年", node.name)
            )
            if len(years) != 5:
                raise ReadFailure("JINCHENG_PICKER_LAYOUT_UNCONFIRMED")
            center = years[2]
            choices = [
                (int(node.name[:-1]), node)
                for node in nodes
                if node.visible
                and node.kind == "TextControl"
                and re.fullmatch(r"[0-9]{1,4}" + suffix, node.name)
            ]
            choices.sort(key=lambda choice: choice[0])
            selected = _unique(
                [
                    choice
                    for choice in choices
                    if abs(choice[1].center[1] - center) < 10
                ],
                "JINCHENG_PICKER_SELECTION_UNCONFIRMED",
            )
            if selected[0] == value:
                return
            target = next((node for number, node in choices if number == value), None)
            if target is None:
                target = choices[0 if value < selected[0] else -1][1]
            self.click_read_only(target)
            self.sleep(0.25)
        raise ReadFailure("JINCHENG_PICKER_TARGET_UNREACHABLE")

    def open_order_date(self, requested):
        self._navigate("销售统计")
        frame, _, _ = self.wait_read(self._sales_page)
        left, top, right, bottom = frame.rect
        self.scroll_read_only(
            (left + right) / 2, top + 0.57 * (bottom - top), upward=True, notches=24
        )
        for attempt in range(2):
            _, document, _ = self.wait_read(self._sales_page)
            self.click_read_only(
                _unique(
                    [
                        node
                        for node in document
                        if node.visible
                        and node.kind == "TextControl"
                        and _DATE.fullmatch(node.name)
                    ],
                    "JINCHENG_DATE_CONTROL_UNCONFIRMED",
                )
            )
            try:
                self.wait_read(self._opened_picker)
                break
            except ReadFailure as exc:
                if exc.code != "JINCHENG_SCOPE_LOADING":
                    raise
                if attempt:
                    raise ReadFailure("JINCHENG_PICKER_UNCONFIRMED") from None
        for value, suffix in (
            (requested.year, "年"),
            (requested.month, "月"),
            (requested.day, "日"),
        ):
            self._select_picker_column(value, suffix)
        self._picker_action(self.nodes(), "确认")
        self.wait_read(lambda: self._expected_sales(requested))
        self._navigate("全部")
        _, _, previous = self.wait_read(lambda: self._expected_sales(requested))
        self.sleep(0.25)
        frame, document, page = self.wait_read(lambda: self._expected_sales(requested))
        if page != previous:
            raise ReadFailure("JINCHENG_ORDER_SCOPE_CHANGED")
        return frame, document, page

    def _expected_sales(self, requested):
        frame, document, page = self._sales_page()
        if page.range_text != requested.isoformat():
            raise ReadFailure("JINCHENG_SCOPE_LOADING")
        channel_totals = {}
        for token in _texts(_laid_out(document)):
            if match := _CHANNEL.fullmatch(token):
                channel_totals[match[1]] = int(match[2])
        if len(channel_totals) != 4 or channel_totals["全部"] != int(
            page.header_quantity
        ):
            raise ReadFailure("JINCHENG_ALL_CHANNEL_SCOPE_UNCONFIRMED")
        if channel_totals["全部"] != sum(
            amount for key, amount in channel_totals.items() if key != "全部"
        ):
            raise ReadFailure("JINCHENG_ALL_CHANNEL_SCOPE_UNCONFIRMED")
        return frame, document, page

    def _detail_snapshot(self, group):
        nodes = self.nodes()
        frame, document = self.document(nodes)
        heading = group.name + group.grade + "今日成交明细"
        if not any(node.visible and node.name == heading for node in nodes):
            raise ReadFailure("JINCHENG_SCOPE_LOADING")
        _common(_texts(node for node in nodes if node.visible))
        rows, matching = _order_detail(_texts(_laid_out(document)), group)
        tail = any(
            node.visible and node.name in _TAILS and node.center[1] < frame.rect[3]
            for node in document
        )
        return frame, rows, matching, tail

    def _order_group_list_endpoint(self, requested, expected):
        previous = None
        for _ in range(12):
            frame, _, page = self.wait_read(lambda: self._expected_sales(requested))
            if page != expected:
                raise ReadFailure("JINCHENG_ORDER_SCOPE_CHANGED")
            if page.endpoint:
                return page.endpoint
            percent = _scroll_percent(frame)
            if percent == 100.0:
                self.sleep(.25)
                frame, _, page = self.wait_read(lambda: self._expected_sales(requested))
                if page != expected:
                    raise ReadFailure("JINCHENG_ORDER_SCOPE_CHANGED")
                if _scroll_percent(frame) == 100.0:
                    return "NATIVE_SCROLL_END_RECONCILED"
            if percent is None or percent == previous:
                break
            previous = percent
            self.scroll_read_only(*frame.center, notches=6)
        return ""

    def read_order_groups(self, requested):
        _, _, first = self.open_order_date(requested)
        if first.empty and first.header_quantity == "0" and not first.rows:
            return {
                "status": "SUCCESS",
                "source_evidence": "EXPLICIT_EMPTY",
                "delivery_date": first.range_text,
                "groups": [],
            }
        if not first.rows:
            raise ReadFailure("JINCHENG_ORDER_GROUPS_UNCONFIRMED")
        groups_reconciled = all(
            row.quantity is not None and row.unit == "扎" for row in first.rows
        ) and sum(Decimal(row.quantity) for row in first.rows) == Decimal(
            first.header_quantity
        )
        snapshots = []
        for index, group in enumerate(first.rows):
            for _ in range(25):
                frame, document, current = self.wait_read(
                    lambda: self._expected_sales(requested)
                )
                if (current.rows, current.header_quantity) != (
                    first.rows,
                    first.header_quantity,
                ):
                    raise ReadFailure("JINCHENG_ORDER_SCOPE_CHANGED")
                details = [
                    node
                    for node in _laid_out(document)
                    if node.kind == "TextControl" and node.name == "详情"
                ]
                if len(details) != len(first.rows):
                    raise ReadFailure("JINCHENG_ORDER_GROUP_LINK_UNCONFIRMED")
                target = details[index]
                if target.visible and frame.rect[1] < target.center[1] < frame.rect[3]:
                    self.click_read_only(target)
                    break
                self.scroll_read_only(
                    *frame.center, upward=target.center[1] <= frame.rect[1], notches=2
                )
            else:
                raise ReadFailure("JINCHENG_ORDER_GROUP_NOT_REACHABLE")
            frame, rows, matching, tail = self.wait_read(
                lambda: self._detail_snapshot(group)
            )
            scroll_percent = _scroll_percent(frame)
            for _ in range(30):
                if tail and matching:
                    break
                self.scroll_read_only(*frame.center, notches=4)
                next_frame, next_rows, next_matching, next_tail = self.wait_read(
                    lambda: self._detail_snapshot(group)
                )
                if next_rows[: len(rows)] != rows:
                    raise ReadFailure("JINCHENG_ORDER_DETAIL_CHANGED")
                unchanged = next_rows == rows
                frame, rows, matching, tail = (
                    next_frame,
                    next_rows,
                    next_matching,
                    next_tail,
                )
                next_percent = _scroll_percent(frame)
                moved = (
                    next_percent is not None
                    and scroll_percent is not None
                    and next_percent > scroll_percent
                )
                scroll_percent = next_percent
                if unchanged and (not moved or scroll_percent == 100.0):
                    break
            snapshots.append(
                {
                    "product": group.name,
                    "grade": group.grade,
                    "rows": rows,
                    "summary_reconciled": matching,
                    "tail_visible": tail,
                    "native_scroll_end": scroll_percent == 100.0,
                }
            )
            self._back_from_detail(self.nodes())
            self.wait_read(lambda: self._expected_sales(requested))
        group_endpoint = (
            self._order_group_list_endpoint(requested, first) if groups_reconciled else ""
        )
        # Qualified platform-wide history also needs a verified frozen window
        # and trade-date mapping. This command preserves delivery-date evidence.
        return {
            "status": "PARTIAL",
            "source_evidence": "HISTORICAL_DATE_NOT_QUALIFIED_FOR_CLOSING",
            "delivery_date": first.range_text,
            "groups": snapshots,
            "group_list_endpoint": group_endpoint,
            "limitations": [
                reason
                for confirmed, reason in (
                    (
                        bool(group_endpoint),
                        "JINCHENG_ORDER_GROUP_LIST_TAIL_UNCONFIRMED",
                    ),
                    (groups_reconciled, "JINCHENG_ORDER_GROUP_TOTALS_MISMATCH"),
                    (
                        all(group["tail_visible"] for group in snapshots),
                        "JINCHENG_ORDER_DETAIL_TAIL_UNCONFIRMED",
                    ),
                    (
                        all(group["summary_reconciled"] for group in snapshots),
                        "JINCHENG_ORDER_TOTALS_MISMATCH",
                    ),
                )
                if not confirmed
            ],
        }


def capture_jincheng_scan(port, mode, *, delivery_range=None, delivery_date=None):
    """Run one independently timed round; publish only after verified cleanup."""
    started = time.perf_counter()
    timings = {}
    sections = {}
    error = None
    home_start = home_end = False
    workbench_started = None
    try:
        port.prepare_workbench()
        home_start = True
        workbench_started = start = time.perf_counter()
        if mode == "light":
            sales = SalesReader("jincheng", port).read(delivery_range)
            sections["sales"] = port.confirm_sales_end(sales)
            timings["sales"] = round(time.perf_counter() - start, 3)
            start = time.perf_counter()
        if mode in {"light", "full"}:
            products = read_jincheng_products(port, max_frames=16)
            payload = asdict(products)
            payload["rows"] = [
                {
                    **row,
                    "display_price": str(row["display_price"]),
                    "named_prices": {
                        label: str(price) for label, price in row["named_prices"]
                    },
                }
                for row in payload["rows"]
                if mode == "full" or row["listing_state"] == "ONLINE"
            ]
            payload["observed_card_count"] = products.row_count
            sections["products"] = payload
            timings["products"] = round(time.perf_counter() - start, 3)
            if mode == "light":
                sections["sales_product_links"] = _link_light_rows(
                    sections["sales"], payload["rows"]
                )
        else:
            sections["orders"] = port.read_order_groups(delivery_date)
            timings["orders"] = round(time.perf_counter() - start, 3)
    except (ReadFailure, JinchengProductReadError) as exc:
        error = exc
    except Exception:
        error = ReadFailure("JINCHENG_UIA_READ_FAILED")
    if home_start and not getattr(error, "stop_round", False):
        start = time.perf_counter()
        try:
            port.restore_workbench()
            home_end = True
        except Exception:
            if error is None:
                error = ReadFailure("JINCHENG_WORKBENCH_RETURN_UNCONFIRMED")
        timings["workbench_return"] = round(time.perf_counter() - start, 3)

    status = "FAILED" if error else "PARTIAL"
    if not error and mode == "full" and sections["products"]["status"] == "COMPLETE":
        status = "SUCCESS"
    if (
        not error
        and mode == "light"
        and (sections["products"]["status"], sections["sales"]["status"])
        == ("COMPLETE", "SUCCESS")
    ):
        status = "SUCCESS"
    if not error and mode == "closing" and sections["orders"]["status"] == "SUCCESS":
        status = "SUCCESS"
    return {
        "mode": mode,
        "status": status,
        "workbench_start": home_start,
        "workbench_end": home_end,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "workbench_elapsed_seconds": (
            round(time.perf_counter() - workbench_started, 3) if home_end else None
        ),
        "section_seconds": timings,
        "sections": sections,
        "qualification": "LOCAL_UI_EVIDENCE_ONLY",
        **({"error": getattr(error, "code", str(error))} if error else {}),
    }


def run_jincheng_scan(mode, *, argument, seconds):
    if mode not in {"light", "full", "closing"}:
        raise ReadFailure("CONFIG_INVALID")
    delivery_date = None
    if mode == "closing":
        try:
            delivery_date = date.fromisoformat(argument)
        except (ValueError, TypeError):
            raise ReadFailure("CONFIG_INVALID") from None
    elif mode == "light" and argument not in JINCHENG_DELIVERY_RANGES:
        raise ReadFailure("CONFIG_INVALID")
    try:
        import uiautomation as sdk
    except ImportError:
        raise ReadFailure("UIA_DEPENDENCY_MISSING") from None
    with sdk.UIAutomationInitializerInThread():
        return capture_jincheng_scan(
            JinchengDesktop(sdk, seconds=seconds),
            mode,
            delivery_range=argument,
            delivery_date=delivery_date,
        )
