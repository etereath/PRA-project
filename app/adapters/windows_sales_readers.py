"""Three fixed read paths, returning portable sampling data only."""

from __future__ import annotations

import time
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.adapters.uia_sales import (
    JINCHENG_DELIVERY_RANGES,
    PARSERS,
    RANGES,
    ReadFailure,
    confirm_jincheng_delivery_date,
)


class SalesReader:
    def __init__(self, platform, port, *, max_views=40, sleeper=time.sleep):
        self.platform, self.port = platform, port
        self.max_views, self.sleep = max_views, sleeper

    def _click(self, label):
        allowed = {
            "首页",
            "工作台",
            "销售统计",
            "订单管理",
            "自营",
            *RANGES[self.platform],
        }
        self.port.click_navigation(label, allowed=allowed - {"displayed"})

    def _stable(self):
        previous = None
        repeats = 0
        last_error = ReadFailure("PAGE_UNSTABLE")
        for _ in range(16):
            try:
                page = PARSERS[self.platform](self.port.observe())
                if page == previous:
                    repeats += 1
                else:
                    repeats, previous = 0, page
                # Repeated empty UI alone does not prove a loaded zero. Require
                # a real endpoint AND the bound scope; Jincheng additionally has
                # a displayed zero total. Otherwise retain an unqualified empty.
                if repeats >= (8 if page.empty and not page.endpoint else 2):
                    empty_totals = {"0"} if self.platform == "jincheng" else {None, "0"}
                    if page.empty and page.range_confirmed and page.header_quantity in empty_totals and not page.rows:
                        page.endpoint = page.endpoint or "STABLE_EXPLICIT_EMPTY"
                    return page
            except ReadFailure as exc:
                if exc.code not in {
                    "PAGE_LOADING",
                    "SALES_PAGE_UNCONFIRMED",
                    "ORDER_PAGE_UNCONFIRMED",
                }:
                    raise
                last_error, previous, repeats = exc, None, 0
            self.sleep(0.4)
        raise last_error

    def _open(self, requested):
        companion_date = ""
        relative_jincheng = self.platform == "jincheng" and requested in JINCHENG_DELIVERY_RANGES
        local_day = datetime.now(ZoneInfo("Asia/Shanghai")).date() if relative_jincheng else None
        self.port.activate_once()
        tokens = []
        for _ in range(40):
            try:
                tokens = self.port.observe()
                ready = ({"选择日期", "今日供应"} if self.platform == "mayi" else {"销售统计"})
                if any(label in tokens for label in ready):
                    break
            except ReadFailure as exc:
                if exc.code not in {"ACTIVE_DOCUMENT_MISSING", "PAGE_LOADING"}:
                    raise
            self.sleep(0.25)
        else:
            raise ReadFailure("START_PAGE_UNAVAILABLE")
        try:
            already_sales = PARSERS[self.platform](tokens).range_confirmed
        except ReadFailure as exc:
            if exc.code not in {"SALES_PAGE_UNCONFIRMED", "ORDER_PAGE_UNCONFIRMED"}:
                raise
            already_sales = False
        if self.platform == "mayi":
            if "选择日期" not in tokens:
                self._click("订单管理")
        elif not already_sales:
            if "销售统计" not in tokens:
                self._click("首页" if self.platform == "xunmeng" else "工作台")
            self._click("销售统计")
        # Restore top through bounded read-only scrolls. Failure remains partial.
        self._stable()
        previous = None
        for _ in range(self.max_views):
            current = self.port.observe()
            if current == previous:
                break
            previous = current
            self.port.scroll_sales(upward=True)
        if self.platform == "jincheng":
            self._click("自营")
        if relative_jincheng:
            other = next(label for label in JINCHENG_DELIVERY_RANGES if label != requested)
            self._click(other)
            companion = self._stable()
            if not companion.range_confirmed:
                raise ReadFailure("RANGE_UNCONFIRMED")
            companion_date = companion.range_text
        if requested != "displayed":
            tokens = self.port.observe()
            if self.platform == "xunmeng":
                # Only the already observed time selector may open its menu.
                current = [x for x in tokens if x in RANGES["xunmeng"][:-1]]
                if len(current) != 1:
                    raise ReadFailure("RANGE_SELECTOR_UNCONFIRMED")
                if current[0] != requested:
                    self._click(current[0])
                    self._click(requested)
            else:
                self._click(requested)
        page = self._stable()
        if (
            self.platform == "xunmeng"
            and requested != "displayed"
            and page.range_text != requested
        ):
            raise ReadFailure("REQUESTED_RANGE_MISMATCH")
        if self.platform == "jincheng":
            self.port.require_selected_channel("自营")
            if relative_jincheng:
                confirm_jincheng_delivery_date(requested, page.range_text, companion_date, local_day)
        if not page.range_confirmed:
            raise ReadFailure("RANGE_UNCONFIRMED")
        return page, companion_date

    def read(self, requested):
        if requested not in RANGES[self.platform]:
            raise ReadFailure("RANGE_UNSUPPORTED")
        first, companion_date = self._open(requested)
        views, page, limitations = [], first, list(first.limitations)
        endpoint = ""
        for _ in range(self.max_views):
            if (page.range_text, page.channel) != (first.range_text, first.channel):
                limitations.append("采集中范围变化；保留此前采样")
                break
            value = asdict(page)
            if views and value == views[-1]:
                limitations.append("滚动未产生可辨识进展；没有补造终点")
                break
            views.append(value)
            if page.endpoint or page.empty:
                endpoint = page.endpoint
                break
            try:
                self.port.scroll_sales()
                page = self._stable()
                if self.platform == "jincheng":
                    self.port.require_selected_channel("自营")
            except ReadFailure as exc:
                if exc.stop_round:
                    raise
                limitations.append("后续视口读取失败：" + exc.code)
                break
        else:
            limitations.append("达到本轮视口上限")
        zero_proven = (
            first.empty
            and first.range_confirmed
            and bool(first.endpoint)
            and first.header_quantity in ({"0"} if self.platform == "jincheng" else {None, "0"})
            and not first.rows
        )
        if first.empty and not zero_proven:
            limitations.append("空态尚无加载完成证据；未知而非零")
            for view in views:
                if view["header_quantity"] == "0":
                    view["header_quantity"] = None
                if (
                    view["header_amount"] is not None
                    and Decimal(view["header_amount"]) == 0
                ):
                    view["header_amount"] = None
        usable = any(
            any(row["quantity"] is not None for row in v["rows"])
            or v["header_quantity"] is not None
            or v["header_amount"] is not None
            for v in views
        )
        if not usable and not zero_proven:
            raise ReadFailure("SALES_FIELDS_UNAVAILABLE")
        if zero_proven:
            views[0]["header_quantity"], views[0]["header_unit"] = "0", "扎"
        if len(views) > 1:
            limitations.append(
                "保留各视口原始销售行；跨视口身份未证明，不去重或跨视口合计"
            )
        if any(
            v["header_quantity"] != first.header_quantity
            or v["header_amount"] != first.header_amount
            for v in views
        ):
            limitations.append("采集期间页头变化；不是原子快照")
        partial = (
            not endpoint
            or len(views) > 1
            or any(row["quantity"] is None for v in views for row in v["rows"])
        )
        for view in views:
            totals = {}
            rows = view["rows"]
            if rows and all(
                row["quantity"] is not None and row["unit"] for row in rows
            ):
                for row in rows:
                    unit = row["unit"]
                    totals[unit] = totals.get(unit, Decimal(0)) + Decimal(
                        row["quantity"]
                    )
            view["displayed_rows_totals"] = {
                unit: str(quantity) for unit, quantity in totals.items()
            }
        return {
            "source": first.source,
            "range_text": first.range_text,
            "channel": first.channel,
            "range_confirmed": first.range_confirmed,
            **({"adjacent_delivery_date": companion_date} if companion_date else {}),
            "status": "PARTIAL" if partial else "SUCCESS",
            "endpoint": endpoint,
            "viewports": views,
            "limitations": limitations,
        }


def read_sales(platform, requested, *, wait_open=False):
    # SDK/COM live only inside the bounded Windows child process.
    try:
        import uiautomation as sdk
    except ImportError:
        raise ReadFailure("UIA_DEPENDENCY_MISSING") from None
    from app.adapters.uia_sales import WINDOWS
    from app.adapters.windows_uia_readonly import ReadOnlyDesktop

    with sdk.UIAutomationInitializerInThread():
        if platform == "jincheng":
            if requested not in JINCHENG_DELIVERY_RANGES:
                raise ReadFailure("JINCHENG_EXPLICIT_RANGE_REQUIRED")
            from app.adapters.jincheng_windows_scans import JinchengDesktop

            port = JinchengDesktop(sdk, seconds=60)
        else:
            port = ReadOnlyDesktop(sdk, WINDOWS[platform])
        if wait_open:
            for _ in range(40):
                try:
                    port.nodes()
                    break
                except ReadFailure as exc:
                    if exc.code != "WINDOW_MISSING":
                        raise
                    time.sleep(0.25)
        reader = SalesReader(platform, port)
        if platform != "jincheng":
            return reader.read(requested)
        port.prepare_workbench()
        try:
            result = port.confirm_sales_end(reader.read(requested))
        except Exception as exc:
            if not getattr(exc, "stop_round", False):
                port.restore_workbench()
            raise
        port.restore_workbench()
        return {**result, "workbench_start": True, "workbench_end": True}
