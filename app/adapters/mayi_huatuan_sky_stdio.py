"""Private in-memory domain port to a node_repl-owned public Sky client.

This is PRA's synchronous Reader boundary, not a client for Codex's internal
desktop helper protocol. Only named read/navigation operations cross it.
Never run it with stdout captured to a file: replies may contain transient UIA.
"""
from __future__ import annotations

import json
import queue
import re
import sys
import threading
import time
from datetime import datetime, timedelta

from app.adapters.mayi_huatuan_uia import OrderUiaSnapshot, UiaReadError, uia_utc_now


class SkyStdioPort:
    def __init__(self, *, input_stream=None, output_stream=None, timeout_seconds=30):
        self.input = input_stream or sys.stdin
        self.output = output_stream or sys.stdout
        for stream in (self.input, self.output):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        self.timeout_seconds = timeout_seconds
        self.callback = None
        self.serial = 0
        self.replies = queue.Queue(maxsize=1)
        self.failed = False
        threading.Thread(target=self._receive, daemon=True).start()

    def _receive(self):
        try:
            for line in self.input:
                if len(line) > 2_100_000:
                    break
                self.replies.put(json.loads(line))
        except Exception:
            pass
        self.failed = True

    def set_wait_callback(self, callback):
        self.callback = callback

    def _call(self, operation, **parameters):
        if self.failed:
            raise UiaReadError("SKY_CHANNEL_CLOSED")
        self.serial += 1
        serial = self.serial
        expires = uia_utc_now() + timedelta(seconds=self.timeout_seconds)
        self.output.write("PRA_SKY_REQUEST " + json.dumps(
            {"id": serial, "operation": operation, "parameters": parameters, "expires_at": expires.isoformat()},
            ensure_ascii=False, separators=(",", ":")) + "\n")
        self.output.flush()
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            if self.callback and self.callback() is False:
                self.failed = True
                raise UiaReadError("UIA_READER_CLAIM_LOST")
            try:
                reply = self.replies.get(timeout=0.2)
            except queue.Empty:
                if self.failed:
                    break
                continue
            if reply.get("id") != serial:
                self.failed = True
                raise UiaReadError("SKY_RESPONSE_BINDING_INVALID")
            if reply.get("ok") is not True:
                error_code = reply.get("error_code")
                raise UiaReadError(error_code if isinstance(error_code, str) and re.fullmatch(r"SKY_[A-Z_]+", error_code)
                                   else "SKY_READ_ONLY_OPERATION_FAILED")
            value = reply.get("value")
            if operation.startswith("observe_"):
                if not isinstance(value, dict) or not isinstance(value.get("tree"), str):
                    raise UiaReadError("SKY_RESPONSE_INVALID")
                context = value.get("source_context")
                if context is not None and not isinstance(context, dict):
                    raise UiaReadError("SKY_RESPONSE_INVALID")
                return OrderUiaSnapshot(value["tree"], datetime.fromisoformat(value["observed_at"]), context)
            return None
        self.failed = True
        raise UiaReadError("SKY_READ_ONLY_TIMEOUT")

    def open_order_date_read_only(self, target):
        return self._call("open_order_date_read_only", target=target.isoformat())

    def open_today_supply_read_only(self, target):
        return self._call("open_today_supply_read_only", target=target.isoformat())

    def open_listing_page_read_only(self, page):
        if page not in {"online", "waiting"}:
            raise UiaReadError("SKY_LIST_SCOPE_INVALID")
        return self._call("open_listing_page_read_only", page=page)

    def open_home_read_only(self):
        return self._call("open_home_read_only")

    def open_frozen_sales_read_only(self):
        return self._call("open_frozen_sales_read_only")

    def observe_order_page(self):
        return self._call("observe_order_page")

    def observe_home_page(self):
        return self._call("observe_home_page")

    def observe_frozen_sales_page(self):
        return self._call("observe_frozen_sales_page")

    def observe_today_supply_page(self):
        return self._call("observe_today_supply_page")

    def observe_listing_page(self):
        return self._call("observe_listing_page")

    def scroll_orders_read_only(self):
        return self._call("scroll_orders_read_only")

    def scroll_frozen_sales_read_only(self):
        return self._call("scroll_frozen_sales_read_only")

    def scroll_today_supply_read_only(self):
        return self._call("scroll_today_supply_read_only")

    def scroll_listing_read_only(self):
        return self._call("scroll_listing_read_only")
