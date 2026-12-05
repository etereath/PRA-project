"""Adapt verified Jincheng delivery-day reads to the existing ORDER_SCAN contract."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.services.operational_time import OperationalTimeService
from app.services.order_observation import (
    JINCHENG_ORDER_PLATFORM,
    JINCHENG_RECONCILED,
    JinchengOrderGroupTotals,
    JinchengOrderReconciliation,
    OrderObservationBatchInput,
    OrderObservationError,
    OrderObservationInput,
    normalize_order_observation_batch,
)


class JinchengOrderReadOnlyAdapter:
    def __init__(
        self,
        reader: Callable[[date], dict[str, Any]] | None = None,
        *,
        operational_time: OperationalTimeService,
    ) -> None:
        self.reader = reader if reader is not None else _read_windows_closing
        self.operational_time = operational_time

    def scan(
        self,
        *,
        observation_batch_id: str,
        automation_run_id: str,
        platform_name: str,
        requested_platform_trade_date: date,
    ) -> OrderObservationBatchInput:
        if platform_name != JINCHENG_ORDER_PLATFORM:
            raise OrderObservationError(
                "Jincheng reader requires the Jincheng platform"
            )
        target = requested_platform_trade_date
        capture = self.reader(target)
        try:
            orders = capture["sections"]["orders"]
            evidence = orders["reconciliation"]
            if (
                capture["mode"] != "closing"
                or capture["status"] != "SUCCESS"
                or capture["workbench_start"] is not True
                or capture["workbench_end"] is not True
                or orders["status"] != "SUCCESS"
                or orders["delivery_date"] != target.isoformat()
                or orders["source_evidence"]
                not in {JINCHENG_RECONCILED, "EXPLICIT_EMPTY"}
            ):
                raise OrderObservationError("Jincheng capture scope is unqualified")
            started = datetime.fromisoformat(capture["scan_started_at"])
            completed = datetime.fromisoformat(capture["scan_completed_at"])
            started_day = self.operational_time.classify(started).platform_trade_date
            completed_day = self.operational_time.classify(
                completed
            ).platform_trade_date
            if started_day != completed_day or target >= started_day:
                raise OrderObservationError(
                    "Jincheng request did not remain historical"
                )

            groups = []
            items = []
            for group in orders["groups"]:
                summary = group["reconciled_summary"]
                name = group["product"]
                grade = group["grade"]
                groups.append(
                    JinchengOrderGroupTotals(
                        name,
                        grade,
                        summary["quantity"],
                        summary["card_count"],
                        Decimal(summary["transaction_amount"]),
                    )
                )
                for row in group["rows"]:
                    created_at = datetime.fromisoformat(row["order_created_at"])
                    if (
                        row["product"] != name
                        or row["grade"] != grade
                        or row["zero_refund"] is not False
                        or self.operational_time.classify(
                            created_at
                        ).platform_trade_date
                        != target
                    ):
                        raise OrderObservationError(
                            "Jincheng row did not bind to the requested trade day and group"
                        )
                    items.append(
                        OrderObservationInput(
                            order_created_at=created_at,
                            platform_product_name=name,
                            grade=grade,
                            order_qty=row["quantity"],
                            order_transaction_amount=Decimal(
                                row["displayed_transaction_amount"]
                            ),
                            observed_at=completed,
                        )
                    )
            marker = JINCHENG_RECONCILED if items else "TRUSTED_EMPTY"
            if bool(items) != (orders["source_evidence"] == JINCHENG_RECONCILED):
                raise OrderObservationError(
                    "Jincheng source evidence does not match its rows"
                )
            if items and orders["group_list_endpoint"] not in {
                "NATIVE_SCROLL_END_RECONCILED",
                "已经到底了～",
                "没有更多了",
            }:
                raise OrderObservationError(
                    "Jincheng statistics scope did not reach its end"
                )
            return normalize_order_observation_batch(
                OrderObservationBatchInput(
                    observation_batch_id=observation_batch_id,
                    automation_run_id=automation_run_id,
                    platform_name=platform_name,
                    requested_platform_trade_date=target,
                    trade_day_status="CLOSED",
                    capability_result="SUCCEEDED",
                    batch_status="ACCEPTED",
                    scan_started_at=started,
                    scan_completed_at=completed,
                    scope_complete=True,
                    end_marker_verified=True,
                    end_marker_kind=marker,
                    page_count=1 + len(groups),
                    adapter_capabilities={
                        "supports_order_scan": True,
                        "supports_historical_trade_day": True,
                    },
                    items=tuple(items),
                    jincheng_reconciliation=JinchengOrderReconciliation(
                        target,
                        date.fromisoformat(evidence["active_delivery_date"]),
                        evidence["statistics_quantity"],
                        tuple(groups),
                    ),
                )
            )
        except OrderObservationError:
            raise
        except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
            raise OrderObservationError(
                "Jincheng capture is malformed or lacks reconciliation"
            ) from None


def _read_windows_closing(target: date) -> dict[str, Any]:
    from app.uia_process import collect_jincheng_scan

    return collect_jincheng_scan("closing", target.isoformat())
