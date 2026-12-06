"""Cumulative sales facts in the existing fenced Automation event ledger.

The trusted Reader must establish date semantics outside this module. A page
title or host clock alone is not date qualification. No order is synthesized.
"""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timezone

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
from app.repositories.automation_repository import (
    AutomationRepository,
    _insert_event,
    read_order_scan_target_trade_date,
    validate_live_automation_claim_in_transaction,
)
from app.services.operational_time import OperationalTimeService
from app.services.product_mapping import normalize_mapping_text


CURRENT_SALES_ORDER_JOB_ID = "AUTOMATION-CURRENT-SALES-ORDER"
CURRENT_SALES_LIGHT_JOB_ID = "AUTOMATION-UIA-LIGHT-SCAN-10M"
SALES_OBSERVATION_EVENT = "CURRENT_TRADE_DAY_SALES_ACCEPTED"
QUALIFIED_SALES_DATE_BASES = frozenset(
    {"EXPLICIT_PAGE_DATE", "VERIFIED_CUTOFF_RESET", "OWNER_CONFIRMED_SALES_DAY"}
)


@dataclass(frozen=True, slots=True)
class CurrentTradeDaySalesRow:
    platform_product_name: str
    grade: str
    quantity: int


@dataclass(frozen=True, slots=True)
class CurrentTradeDaySalesCapture:
    platform_trade_date: date
    scan_started_at: datetime
    scan_completed_at: datetime
    rows: tuple[CurrentTradeDaySalesRow, ...]
    unit: str
    scope_complete: bool
    end_marker: str
    # Qualification references come from the trusted Adapter, never Web input.
    date_basis: str
    date_evidence_sha256: str
    page_evidence_sha256: str


def _utc(value):
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("sales observation requires timezone-aware timestamps")
    return value.astimezone(timezone.utc)


def _digest(value):
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _normalize(capture, run, time_service, received_at):
    started, completed, received = map(
        _utc, (capture.scan_started_at, capture.scan_completed_at, received_at)
    )
    if not started <= completed <= received:
        raise ValueError("invalid sales observation interval")
    day = capture.platform_trade_date
    if not isinstance(day, date) or isinstance(day, datetime):
        raise ValueError("sales observation requires a trade date")
    contexts = tuple(time_service.classify(at) for at in (started, completed, received))
    if any(
        c.platform_trade_date != day
        or c.time_policy_version != run["time_policy_version"]
        for c in contexts
    ):
        raise ValueError("sales observation crossed trade date or time policy")
    if (
        (run["job_id"], run["job_type"]) not in {
            (CURRENT_SALES_ORDER_JOB_ID, "ORDER_SCAN"),
            (CURRENT_SALES_LIGHT_JOB_ID, "ONLINE_PULSE"),
        }
        or run["platform_name"] != MAYI_HUATUAN_PLATFORM
        or run["platform_trade_date"] != day.isoformat()
    ):
        raise ValueError("sales observation run scope mismatch")
    if capture.unit != "扎" or capture.scope_complete is not True:
        raise ValueError("sales observation unit or completeness is unqualified")
    if capture.date_basis not in QUALIFIED_SALES_DATE_BASES:
        raise ValueError("sales observation date semantics are unqualified")
    if capture.date_basis == "OWNER_CONFIRMED_SALES_DAY" and (
        time_service.policy_registry.select(started).platform_cutoff_local_time
        != time(18)
    ):
        raise ValueError("owner-confirmed sales coverage does not match time policy")
    for digest in (capture.date_evidence_sha256, capture.page_evidence_sha256):
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("sales observation qualification evidence is required")
    if not isinstance(capture.rows, tuple) or len(capture.rows) > 2000:
        raise ValueError("sales observation rows exceed bounded input")
    if capture.end_marker != ("NO_MORE" if capture.rows else "TRUSTED_EMPTY"):
        raise ValueError("sales observation end marker is unqualified")
    rows = []
    seen = set()
    for row in capture.rows:
        if not isinstance(row, CurrentTradeDaySalesRow):
            raise ValueError("sales observation row type is invalid")
        if not all(
            isinstance(v, str) and 0 < len(v.strip()) <= 200
            for v in (row.platform_product_name, row.grade)
        ):
            raise ValueError("sales observation dimensions are invalid")
        key = tuple(map(normalize_mapping_text, (row.platform_product_name, row.grade)))
        if key in seen or not all(key):
            raise ValueError("duplicate or empty aggregate dimensions")
        if type(row.quantity) is not int or not 0 <= row.quantity <= 2**63 - 1:
            raise ValueError("sales quantity must be a nonnegative integer")
        seen.add(key)
        rows.append(asdict(CurrentTradeDaySalesRow(*key, row.quantity)))
    start, _ = time_service.platform_trade_day_window(
        day, policy_version=run["time_policy_version"]
    )
    return {
        "version": 1,
        "run_id": run["run_id"],
        "platform_name": run["platform_name"],
        "platform_trade_date": day.isoformat(),
        "time_policy_version": run["time_policy_version"],
        "coverage_started_at": start.isoformat(),
        "scan_started_at": started.isoformat(),
        "scan_completed_at": completed.isoformat(),
        "rows": sorted(rows, key=lambda r: (r["platform_product_name"], r["grade"])),
        "unit": capture.unit,
        "scope_complete": True,
        "end_marker": capture.end_marker,
        "date_basis": capture.date_basis,
        "date_evidence_sha256": capture.date_evidence_sha256,
        "page_evidence_sha256": capture.page_evidence_sha256,
    }


def qualify_sales_event(connection, stored, *, time_service):
    payload = json.loads(stored["payload_json"])
    if set(payload) != {"observation", "content_sha256"}:
        raise ValueError("invalid cumulative sales event envelope")
    observation = payload["observation"]
    run = connection.execute(
        "SELECT * FROM automation_runs WHERE run_id=?", (stored["run_id"],)
    ).fetchone()
    if run is None:
        raise ValueError("sales observation run missing")
    capture = CurrentTradeDaySalesCapture(
        date.fromisoformat(observation["platform_trade_date"]),
        datetime.fromisoformat(observation["scan_started_at"]),
        datetime.fromisoformat(observation["scan_completed_at"]),
        tuple(CurrentTradeDaySalesRow(**row) for row in observation["rows"]),
        observation["unit"],
        observation["scope_complete"],
        observation["end_marker"],
        observation["date_basis"],
        observation["date_evidence_sha256"],
        observation["page_evidence_sha256"],
    )
    normalized = _normalize(
        capture, run, time_service, datetime.fromisoformat(stored["created_at"])
    )
    if normalized != observation or _digest(normalized) != payload["content_sha256"]:
        raise ValueError("sales observation content mismatch")
    if (
        _sales_target(connection, run)
        != capture.platform_trade_date
    ):
        raise ValueError("sales observation target binding mismatch")
    return normalized, payload["content_sha256"]


def import_current_sales_capture(runtime, capture, *, claim, now):
    """One immutable fact per Run; exact replay requires a live fenced claim."""
    with closing(runtime.connect_write()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        validate_live_automation_claim_in_transaction(connection, claim, now=now)
        run = connection.execute(
            "SELECT * FROM automation_runs WHERE run_id=?", (claim.run.run_id,)
        ).fetchone()
        time_service = OperationalTimeService(
            policies=AutomationRepository(runtime).load_operational_time_policies(
                connection=connection
            )
        )
        observation = _normalize(capture, run, time_service, now)
        if (
            _sales_target(connection, run)
            != capture.platform_trade_date
        ):
            raise ValueError("sales observation target binding mismatch")
        digest = _digest(observation)
        existing = connection.execute(
            "SELECT * FROM automation_run_events WHERE run_id=? AND event_type=?",
            (run["run_id"], SALES_OBSERVATION_EVENT),
        ).fetchall()
        if existing:
            if len(existing) != 1 or qualify_sales_event(
                connection, existing[0], time_service=time_service
            ) != (observation, digest):
                raise ValueError("sales observation replay has different content")
            return digest
        _insert_event(
            connection,
            run_id=run["run_id"],
            event_type=SALES_OBSERVATION_EVENT,
            from_status=claim.run.run_status,
            to_status=claim.run.run_status,
            payload={"observation": observation, "content_sha256": digest},
            created_at=_utc(now),
        )
        return digest


def _sales_target(connection, run):
    if (run["job_id"], run["job_type"]) == (CURRENT_SALES_LIGHT_JOB_ID, "ONLINE_PULSE"):
        return date.fromisoformat(run["platform_trade_date"])
    return read_order_scan_target_trade_date(connection, run["run_id"])
