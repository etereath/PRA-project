"""Xunmeng sales statistics and selected-session ordinary order observations."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app.adapters.uia_sales import ReadFailure, parse_xunmeng
from app.adapters.xunmeng_products import PLATFORM, Tree
from app.services.order_observation import (
    OrderObservationBatchInput,
    OrderObservationError,
    OrderObservationInput,
    normalize_order_observation_batch,
)


def parse_today_sales(nodes):
    tree = Tree.supplier_window(nodes)
    headers = [i for i, n in enumerate(nodes)
               if n["control_type"] == "TextControl" and n["name"] == "品种&等级"]
    if len(headers) != 1:
        raise ReadFailure("XUNMENG_SALES_HEADER_UNCONFIRMED")
    doc = headers[0]
    while nodes[doc]["control_type"] != "DocumentControl":
        doc = nodes[doc]["parent"]
        if doc is None:
            raise ReadFailure("XUNMENG_SALES_HEADER_UNCONFIRMED")
    indices = list(tree.branch(doc))
    selectors = [i for i in indices if tree.has_class(i, "u-input__right-icon--select")]
    if len(selectors) != 1:
        raise ReadFailure("XUNMENG_TODAY_RANGE_UNCONFIRMED")
    ranges = {nodes[i]["value"] for i in tree.branch(nodes[selectors[0]]["parent"])
              if nodes[i]["control_type"] == "EditControl"}
    tokens = tree.texts(indices)
    if ranges != {"今日"} or tokens.count("销售数量(扎)") != 1:
        raise ReadFailure("XUNMENG_TODAY_RANGE_UNCONFIRMED")
    # The navigation title is outside the content document on WMPF.
    if not any(n["name"] == "销售统计" for n in nodes):
        raise ReadFailure("SALES_PAGE_UNCONFIRMED")
    body = tokens[tokens.index("销售数量(扎)") + 1:]
    page = parse_xunmeng(["销售统计", "今日", "品种&等级", "销售数量(扎)", *body])
    if (any(r.quantity is None or r.unit != "扎" for r in page.rows)
            or (page.empty and page.rows) or (not page.empty and (not page.endpoint or not page.rows))):
        raise ReadFailure("XUNMENG_SALES_INCOMPLETE")
    # Unparsed table text must not disappear behind a partial row or an empty marker.
    visible = [s for s in body if not (len(s) == 1 and 0xE000 <= ord(s) <= 0xF8FF)]
    if page.empty and visible != ["没有数据"]:
        raise ReadFailure("XUNMENG_SALES_INCOMPLETE")
    if not page.empty and (visible[-1:] != ["没有更多了"] or
                           visible[:-1] != [s for row in page.rows for s in
                                            (row.name, row.grade, row.specification, row.quantity) if s]):
        raise ReadFailure("XUNMENG_SALES_INCOMPLETE")
    return page


def session_order_batch(capture, *, requested_platform_trade_date, automation_run_id, observation_batch_id):
    """Consume scoped page evidence; retain duplicate lines and original order instants."""
    if (capture["selected_session"] != requested_platform_trade_date.isoformat()
            or capture["selected_type"] != "普通订单" or capture["selected_status"] != "全部状态"):
        raise OrderObservationError("XUNMENG_ORDER_SCOPE_UNCONFIRMED")
    rows = capture["rows"]
    endpoint = capture["endpoint"]
    if (not isinstance(rows, (list, tuple)) or capture["from_first_page"] is not True
            or not ((rows and endpoint == "没有更多了") or
                    (not rows and endpoint in {"没有订单", "没有数据"} and capture.get("loaded_stable") is True))):
        raise OrderObservationError("XUNMENG_ORDER_ENDPOINT_UNCONFIRMED")
    completed = datetime.fromisoformat(capture["scan_completed_at"])
    items = []
    for row in rows:
        if row["order_type"] == "代卖订单":
            continue
        if row["order_type"] != "普通订单":
            raise OrderObservationError("XUNMENG_ORDER_TYPE_UNKNOWN")
        if row["status"] in {"待付款", "已取消"}:
            continue
        if row["status"] not in {"待发货", "待收货", "已完成"}:
            raise OrderObservationError("XUNMENG_ORDER_STATUS_UNKNOWN")
        if type(row["quantity"]) is not int or row["quantity"] <= 0:
            raise OrderObservationError("XUNMENG_ORDER_QUANTITY_INVALID")
        items.append(OrderObservationInput(
            order_created_at=datetime.fromisoformat(row["order_created_at"]),
            platform_product_name=row["product_name"], grade=row["grade"].removesuffix("级"),
            order_qty=row["quantity"], order_transaction_amount=Decimal(row["transaction_amount"]),
            observed_at=completed,
        ))
    return normalize_order_observation_batch(OrderObservationBatchInput(
        observation_batch_id, automation_run_id, PLATFORM, requested_platform_trade_date,
        "CLOSED", "SUCCEEDED", "ACCEPTED", datetime.fromisoformat(capture["scan_started_at"]),
        completed, True, True, "NO_MORE" if items else "TRUSTED_EMPTY", capture["page_count"],
        {"supports_order_scan": True, "supports_historical_trade_day": True}, tuple(items),
    ))
