"""Owner-confirmed trade dates. Read scheduling only, never a write authorization."""

from datetime import date
from enum import StrEnum
import json
import os


class TradingStatus(StrEnum):
    CONFIRMED_CLOSED = "CONFIRMED_CLOSED"
    CONFIRMED_OPEN = "CONFIRMED_OPEN"
    UNKNOWN = "UNKNOWN"

    @property
    def label(self) -> str:
        return {self.CONFIRMED_CLOSED: "已确认休售", self.CONFIRMED_OPEN: "已确认营业",
                self.UNKNOWN: "营业状态未知"}[self]


def trading_status(platform: str, trade_date: date) -> TradingStatus:
    """Inclusive platform trade dates, independent of device or observation health."""
    try:
        windows = json.loads(os.environ.get("PRA_TRADING_WINDOWS", "[]"))
        if not isinstance(windows, list):
            return TradingStatus.UNKNOWN
        matches = set()
        for window in windows:
            if not isinstance(window, dict):
                return TradingStatus.UNKNOWN
            if window["platform_name"] != platform:
                continue
            first = date.fromisoformat(window["start_trade_date"])
            last = date.fromisoformat(window["end_trade_date"])
            if last < first:
                return TradingStatus.UNKNOWN
            if first <= trade_date <= last:
                matches.add(TradingStatus(window["status"]))
        if len(matches) == 1:
            return matches.pop()
    except (ValueError, TypeError, KeyError):
        pass
    return TradingStatus.UNKNOWN
