"""Current order-provider health and opt-in READ_ONLY recovery composition.

Health is derived, never a second persisted recovery state machine. Automation
Run/link/event/lease remains the only recovery owner and persistence mechanism.
This composition is for an isolated Runtime until the F3 consumer cutover.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from app.adapters.mayi_huatuan_order import (
    MAYI_HUATUAN_PLATFORM,
    MayiHuatuanOrderPageReader,
    OrderReadOnlyRequest,
)
from app.automation_models import (
    AutomationCycleResult,
    AutomationJob,
    AutomationRun,
    AutomationRunOutcome,
    AutomationScheduleResult,
)
from app.adapters.mayi_huatuan_uia import UiaReadError
from app.enums import AutomationRunStatus, IncidentCategory, IncidentStatus
from app.repositories.automation_repository import AutomationRepository
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.automation import (
    AutomationService,
    CHILD_ONLY,
    FULL_MARKET_SCAN,
    MANUAL_ONLY,
    ORDER_SCAN,
)
from app.services.current_sales import CurrentSalesQueryService, CurrentSalesState
from app.services.current_sales_observation import (
    CURRENT_SALES_ORDER_JOB_ID,
    CurrentTradeDaySalesCapture,
    import_current_sales_capture,
)
from app.services.operational_time import OperationalTimeService
from app.services.trading_status import TradingStatus, trading_status
from app.services.order_scan_automation import (
    FullMarketScanOrderDispatchHandler,
)
from app.services.product_mapping import CompiledProductMappings


RECOVERY_JOB_ID = "AUTOMATION-CURRENT-SALES-RECOVERY"
ORDER_JOB_ID = CURRENT_SALES_ORDER_JOB_ID
REQUEST_EVENT = "CURRENT_SALES_RECOVERY_REQUESTED"
OBSERVATION_EVENT = "CURRENT_SALES_OBSERVATION_REQUESTED"
HEALTH_SOURCE = "CURRENT_SALES_HEALTH"


def current_sales_cadence_from_environment(environ=None) -> timedelta | None:
    """One explicit opt-in for Web, authorization and the read-only host."""
    source = os.environ if environ is None else environ
    raw = source.get("PRA_CURRENT_SALES_CADENCE_SECONDS", "").strip()
    if not raw:
        return None
    if re.fullmatch(r"[0-9]+", raw) is None or int(raw) <= 0:
        raise ValueError("PRA_CURRENT_SALES_CADENCE_SECONDS must be a positive integer")
    try:
        return timedelta(seconds=int(raw))
    except OverflowError as exc:
        raise ValueError("current sales cadence is out of range") from exc


def runtime_sales_cadence(runtime, requested):
    """After cutover every consumer uses the installed sales scan interval."""
    from app.services.daily_closing import first_inventory_closing_date
    from app.services.uia_listing_runtime import UIA_LIGHT_JOB_ID
    if not runtime.db_path.is_file():
        return requested
    with closing(runtime.connect_read()) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                  "AND name='operational_time_policies'").fetchone():
            return requested
        if first_inventory_closing_date(connection) is None:
            return requested
        row = connection.execute("SELECT schedule_expression FROM automation_jobs WHERE job_id=? "
                                 "AND schedule_kind='INTERVAL_MINUTES'", (UIA_LIGHT_JOB_ID,)).fetchone()
        if row is None or int(row[0]) <= 0:
            raise ValueError("已切换的当前销量缺少有效轻扫周期")
        return timedelta(minutes=int(row[0]))


@dataclass(frozen=True, slots=True)
class RecoveryProgress:
    parent: AutomationRun
    work: AutomationRun
    paused: bool = False
    confirmed_failure_scope: str = ""


@dataclass(frozen=True, slots=True)
class ObservationHealth:
    level: str
    owner: str
    next_step: str
    recovery_run_id: str = ""


def evaluate_observation_health(
    primary: CurrentSalesState,
    *,
    now: datetime,
    recovery: RecoveryProgress | None = None,
    fallback: CurrentSalesState | None = None,
) -> ObservationHealth:
    """Provider cadence determines missed windows; no universal minute limit.

    F1's order composition has no qualified fallback yet. The optional fallback
    is a qualified distinct direct provider, not a stale value or QUICK estimate.
    This result is diagnostic; it is not permission to perform a platform write.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("health time must be timezone-aware")
    selected = primary.selected
    fresh = (
        primary.quality == "CONFIRMED"
        and selected is not None
        and selected.received_at
        <= now
        < selected.observed_at + selected.expected_cadence
    )
    if fresh:
        return ObservationHealth("S0", "Automation", "按采集节奏继续观察")
    run_id = recovery.parent.run_id if recovery else ""
    if recovery and recovery.confirmed_failure_scope == "PLATFORM":
        return ObservationHealth(
            "S4", "Human", "平台恢复已确认失败，请排查后显式重试只读恢复", run_id
        )
    if recovery and recovery.work.run_status in {
        AutomationRunStatus.SCHEDULED,
        AutomationRunStatus.RUNNING,
    }:
        step = (
            "自动化已暂停，恢复请求已保留，启用后继续"
            if recovery.paused
            else "恢复已交接 Automation，等待 UI 资源或采集完成"
        )
        return ObservationHealth("S3", "Automation", step, run_id)
    if (
        primary.quality == "CONFIRMED"
        and selected is not None
        and selected.received_at
        <= now
        < selected.observed_at + 2 * selected.expected_cadence
    ):
        return ObservationHealth(
            "S1", "Automation", "首次超出采集节奏，等待下一次合格观察"
        )
    if (
        fallback is not None
        and fallback.scope == primary.scope
        and fallback.quality == "CONFIRMED"
        and fallback.selected is not None
        and fallback.selected.provider
        != (selected.provider if selected else "CURRENT_DAY_ORDERS")
        and fallback.selected.received_at
        <= now
        < fallback.selected.observed_at + fallback.selected.expected_cadence
    ):
        return ObservationHealth(
            "S2", "Human", "主来源连续缺失，备用来源仍可信；增加风险前需额外确认"
        )
    if recovery:
        return ObservationHealth(
            "S3", "Human", "恢复未取得合格当前事实，请检查采集结果后显式重试", run_id
        )
    return ObservationHealth("S3", "Automation", "需要只读恢复，尚未持久排队")


class ConfirmedCalibrationFailure(RuntimeError):
    """Trusted reader signal, only after observing a scoped provider failure.

    Generic exceptions, timeout, scheduler wait and row parse errors must not be
    converted into this signal. Store only an evidence digest, never raw secrets.
    """

    def __init__(self, *, scope: str, evidence_sha256: str) -> None:
        if (
            scope not in {"PLATFORM", "SKU"}
            or re.fullmatch(r"[0-9a-f]{64}", evidence_sha256) is None
        ):
            raise ValueError("confirmed failure needs scope and evidence SHA-256")
        super().__init__("confirmed read-only calibration failure")
        self.scope = scope
        self.evidence_sha256 = evidence_sha256


def current_sales_recovery_jobs(*, enabled: bool) -> tuple[AutomationJob, ...]:
    """Return explicit setup inputs; never change production configuration here."""
    return (
        AutomationJob(
            RECOVERY_JOB_ID,
            FULL_MARKET_SCAN,
            "当前销量只读恢复",
            enabled,
            MANUAL_ONLY,
            "-",
            50,
            {"platform_name": MAYI_HUATUAN_PLATFORM},
        ),
        AutomationJob(
            ORDER_JOB_ID,
            ORDER_SCAN,
            "当前销量累计读取",
            False,
            CHILD_ONLY,
            "-",
            50,
            {"platform_name": MAYI_HUATUAN_PLATFORM},
        ),
    )


def _baseline_key(state: CurrentSalesState) -> str:
    # Failed attempts do not manufacture a new episode on every scheduler poll.
    evidence = sorted(
        {(item.source_ref, item.content_sha256) for item in state.evidence}
    )
    latest = state.selected
    source = [(latest.source_ref, latest.content_sha256)] if latest else evidence
    content = [
        state.scope.platform_name,
        state.scope.platform_trade_date.isoformat(),
        source,
    ]
    return hashlib.sha256(
        json.dumps(content, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class CurrentSalesRecoveryService:
    def __init__(
        self, runtime: SQLiteRuntimeRepository, *, expected_cadence: timedelta
    ):
        if expected_cadence <= timedelta(0):
            raise ValueError("expected cadence must be positive")
        self.runtime = runtime
        self.expected_cadence = expected_cadence
        self.automation = AutomationRepository(runtime)

    def current(self, *, now: datetime) -> CurrentSalesState:
        return (
            CurrentSalesQueryService(self.runtime)
            .read_all(
                platform_name=MAYI_HUATUAN_PLATFORM,
                now=now,
                expected_cadence=self.expected_cadence,
            )
            .total
        )

    def progress(
        self, state: CurrentSalesState, *, now: datetime
    ) -> RecoveryProgress | None:
        with closing(self.runtime.connect_read()) as connection:
            row = connection.execute(
                """SELECT runs.run_id FROM automation_runs AS runs
                   JOIN automation_run_events AS events ON events.run_id = runs.run_id
                   WHERE runs.job_id = ? AND runs.platform_name = ?
                     AND runs.platform_trade_date = ? AND events.event_type = ?
                     AND json_extract(events.payload_json, '$.baseline_key') = ?
                     AND julianday(events.created_at) <= julianday(?)
                   ORDER BY events.rowid DESC LIMIT 1""",
                (
                    RECOVERY_JOB_ID,
                    state.scope.platform_name,
                    state.scope.platform_trade_date.isoformat(),
                    REQUEST_EVENT,
                    _baseline_key(state),
                    now.isoformat(),
                ),
            ).fetchone()
        if row is None:
            return None
        parent = self.automation.get_run(row["run_id"])
        assert parent is not None
        children = [
            link.child_run_id
            for link in self.automation.list_links(parent_run_id=parent.run_id)
            if link.relation_type == "ORDER_SCAN_CHILD"
        ]
        if len(children) > 1:
            raise ValueError("recovery parent must have at most one order child")
        work = self.automation.get_run(children[0]) if children else parent
        assert work is not None
        job = self.automation.get_job(RECOVERY_JOB_ID)
        confirmed_scope = ""
        if (
            children
            and work.job_type == ORDER_SCAN
            and work.run_status is AutomationRunStatus.FAILED
        ):
            for event in self.automation.list_events(work.run_id):
                if (
                    event.event_type == "RUN_FINISHED"
                    and event.created_at <= now
                    and event.payload.get("error_code")
                    == "CONFIRMED_CALIBRATION_FAILURE"
                    and event.payload.get("failure_scope") in {"PLATFORM", "SKU"}
                    and re.fullmatch(
                        r"[0-9a-f]{64}",
                        str(event.payload.get("failure_evidence_sha256", "")),
                    )
                ):
                    confirmed_scope = str(event.payload["failure_scope"])
        return RecoveryProgress(
            parent,
            work,
            paused=job is None or not job.enabled,
            confirmed_failure_scope=confirmed_scope,
        )

    def health(self, state: CurrentSalesState, *, now: datetime) -> ObservationHealth:
        if (
            state.granularity != "PLATFORM"
            or state.scope.platform_name != MAYI_HUATUAN_PLATFORM
        ):
            raise ValueError(
                "order recovery is only qualified for its platform aggregate"
            )
        return evaluate_observation_health(
            state, now=now, recovery=self.progress(state, now=now)
        )

    def request(
        self,
        *,
        now: datetime,
        retry_of_run_id: str | None = None,
        expected_trade_date: date | None = None,
        requested_by: str = "automation",
    ) -> tuple[AutomationRun, bool] | None:
        """Persist one recovery per baseline, or one retry of a terminal Run.

        The HTTP hosting boundary retains authentication, management capability
        and CSRF checks. A submitted page date cannot silently switch trade days.
        """
        state = self.current(now=now)
        if (
            expected_trade_date is not None
            and state.scope.platform_trade_date != expected_trade_date
        ):
            raise ValueError("recovery page trade date is no longer current")
        if trading_status(MAYI_HUATUAN_PLATFORM, state.scope.platform_trade_date) == TradingStatus.CONFIRMED_CLOSED:
            return None
        if not requested_by.strip() or len(requested_by) > 200:
            raise ValueError("recovery requester is required")
        baseline = _baseline_key(state)
        logical_key = (
            f"current-sales-recovery:{baseline}:{retry_of_run_id or 'automatic'}"
        )
        if retry_of_run_id is not None:
            if not retry_of_run_id or len(retry_of_run_id) > 200:
                raise ValueError("invalid recovery predecessor")
            with closing(self.runtime.connect_read()) as connection:
                replay = connection.execute(
                    "SELECT run_id FROM automation_runs WHERE logical_run_key = ?",
                    (logical_key,),
                ).fetchone()
            if replay is not None:
                run = self.automation.get_run(replay["run_id"])
                assert run is not None
                return run, False
        progress = self.progress(state, now=now)
        if retry_of_run_id is not None and (
            progress is None or progress.parent.run_id != retry_of_run_id
        ):
            raise ValueError("manual retry must reference the current recovery")
        health = evaluate_observation_health(state, now=now, recovery=progress)
        if health.level in {"S0", "S1", "S2"}:
            return None
        if progress and (
            retry_of_run_id is None
            or progress.work.run_status
            in {
                AutomationRunStatus.SCHEDULED,
                AutomationRunStatus.RUNNING,
            }
        ):
            return progress.parent, False
        job = self.configured_job()
        time_service = OperationalTimeService(
            policies=self.automation.load_operational_time_policies()
        )
        context = time_service.classify(now)
        start, _ = time_service.platform_trade_day_window(
            context.platform_trade_date, policy_version=context.time_policy_version
        )
        anchor = state.selected.observed_at if state.selected else start
        anchor = max(anchor, time_service.policy_registry.select(now).effective_from)
        return self.automation.ensure_run(
            job=job,
            scheduled_for=anchor,
            time_context=time_service.classify(anchor),
            initial_status=AutomationRunStatus.SCHEDULED,
            now=now,
            logical_run_key=logical_key,
            event_type=REQUEST_EVENT,
            event_payload={
                "baseline_key": baseline,
                "provider": "CURRENT_DAY_ORDERS",
                "execution_mode": "READ_ONLY",
                "requested_at": now.isoformat(),
                "retry_of_run_id": retry_of_run_id,
                "requested_by": requested_by,
            },
        )

    def configured_job(self) -> AutomationJob:
        """Read and validate the explicit recovery composition without mutation."""
        jobs = {job.job_id: job for job in self.automation.list_jobs()}
        for expected in current_sales_recovery_jobs(enabled=True):
            actual = jobs.get(expected.job_id)
            if (
                actual is None
                or actual.job_type != expected.job_type
                or actual.schedule_kind != expected.schedule_kind
                or actual.config.get("platform_name") != MAYI_HUATUAN_PLATFORM
            ):
                raise ValueError(
                    "current sales recovery jobs require explicit isolated configuration"
                )
        from app.services.daily_closing import DailyClosingService, CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID
        allowed = {RECOVERY_JOB_ID, ORDER_JOB_ID}
        if DailyClosingService(self.runtime).configured():
            allowed.update({CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID})
            from app.services.daily_closing import first_inventory_closing_date, REVIEW_MAINTENANCE_JOB
            with closing(self.runtime.connect_read()) as connection:
                if first_inventory_closing_date(connection):
                    allowed.add(REVIEW_MAINTENANCE_JOB)
        from app.services.uia_listing_runtime import uia_listing_jobs
        listing_jobs = uia_listing_jobs()
        if any(expected.job_id in jobs for expected in listing_jobs):
            for expected in listing_jobs:
                self.automation.validate_job_static_identity(expected)
            allowed.update(expected.job_id for expected in listing_jobs)
        if any(job.job_id not in allowed and job.enabled for job in jobs.values()):
            raise ValueError(
                "other automation jobs require F3 composition cutover first"
            )
        return jobs[RECOVERY_JOB_ID]

    def request_observation(
        self, *, now: datetime, resume_transient: bool = False
    ) -> tuple[AutomationRun, bool] | None:
        """A normal cadence read, distinct from the active recovery evidence.

        One Run per last qualified baseline. A failed regular read is not S4;
        if it stays missing, the existing S3 recovery owns the next attempt.
        """
        job = self.configured_job()
        state = self.current(now=now)
        if not job.enabled or trading_status(
            MAYI_HUATUAN_PLATFORM, state.scope.platform_trade_date
        ) == TradingStatus.CONFIRMED_CLOSED:
            return None
        baseline = _baseline_key(state)
        key = "current-sales-observation:" + baseline
        if self.health(state, now=now).level == "S1":
            scheduled = state.selected.observed_at + self.expected_cadence
        elif resume_transient:
            progress = self.progress(state, now=now)
            if progress is None or progress.work.run_status != AutomationRunStatus.FAILED or progress.work.finished_at is None:
                return None
            failure = progress.work
            if failure.error_code != "UIA_NETWORK_OR_LOAD_ERROR" and not (
                failure.error_code == "AUTOMATION_HANDLER_FAILED"
                and failure.error_message.partition(" [")[0] == "UIA_NETWORK_OR_LOAD_ERROR"
            ):
                return None
            scheduled = progress.work.finished_at + self.expected_cadence
            if now < scheduled:
                return None
            # One ordinary observation after this failed recovery. Polls and
            # restarts reuse it, including if that observation has also failed.
            key += ":after:" + progress.work.run_id
        else:
            return None
        time_service = OperationalTimeService(
            policies=self.automation.load_operational_time_policies()
        )
        return self.automation.ensure_run(
            job=job,
            scheduled_for=scheduled,
            time_context=time_service.classify(now),
            initial_status=AutomationRunStatus.SCHEDULED,
            now=now,
            logical_run_key=key,
            event_type=OBSERVATION_EVENT,
            event_payload={
                "baseline_key": _baseline_key(state),
                "execution_mode": "READ_ONLY",
            },
        )

    def run_cycle(
        self,
        *,
        reader: MayiHuatuanOrderPageReader,
        mappings_provider: Callable[[], CompiledProductMappings],
        clock: Callable[[], datetime],
        notification_channel: str | None = None,
        owner_token: str | None = None,
        regular_observation: bool = False,
        uia_listing=None,
        should_stop: Callable[[], bool] | None = None,
    ) -> AutomationCycleResult:
        """An existing Automation host calls this; no daemon or HTTP GET writes."""
        if should_stop is not None and should_stop():
            return AutomationCycleResult(AutomationScheduleResult(), blocked_reason="STOP_REQUEST")
        job = self.configured_job()
        if uia_listing is None:
            from app.services.uia_listing_runtime import UIA_FULL_JOB_ID, UIA_LIGHT_JOB_ID
            if any(item.job_id in {UIA_FULL_JOB_ID, UIA_LIGHT_JOB_ID} for item in self.automation.list_jobs()):
                raise ValueError("persisted UIA list jobs require their read-only handlers")
        else:
            from app.adapters.mayi_huatuan_uia import current_sales_uia_phase
            if current_sales_uia_phase(clock())[1] == "TODAY_SUPPLY":
                # The regular Light Scan imports the same complete cumulative
                # source. Recovery still handles missing/failed observations.
                regular_observation = False
        operational_time = OperationalTimeService(
            policies=self.automation.load_operational_time_policies()
        )
        cycle_at = clock()
        current_day = operational_time.classify(cycle_at).platform_trade_date
        closed = trading_status(MAYI_HUATUAN_PLATFORM, current_day) == TradingStatus.CONFIRMED_CLOSED
        notification_errors = ()
        if not closed:
            if regular_observation:
                self.request_observation(now=cycle_at, resume_transient=uia_listing is not None)
            self.request(now=cycle_at)
            notification_errors = self._sync_health_safely(
                now=cycle_at, channel=notification_channel
            )
        # Closing has its own target date. Never suspend historical work with today's scans.
        from app.services.daily_closing import DailyClosingService, CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID
        closing_service = DailyClosingService(self.runtime)
        closing_enabled = closing_service.configured()
        if closing_enabled:
            notification_errors += closing_service.tick(now=clock(), notification_channel=notification_channel)
        if not job.enabled:
            return AutomationCycleResult(
                AutomationScheduleResult(),
                blocked_reason="CURRENT_SALES_RECOVERY_PAUSED",
                errors=notification_errors,
            )

        def read_order(run, context):
            # A queued run crossing cutoff cannot claim to recover today's facts.
            if (
                context.operational_time.classify(clock()).platform_trade_date
                != run.platform_trade_date
            ):
                return AutomationRunOutcome(
                    AutomationRunStatus.SKIPPED, error_code="RECOVERY_TRADE_DAY_ENDED"
                )
            state = self.current(now=clock())
            if self.health(state, now=clock()).level == "S0":
                return AutomationRunOutcome(
                    AutomationRunStatus.SKIPPED, error_code="CURRENT_FACT_ALREADY_FRESH"
                )
            try:
                # Intraday observation/recovery only reads cumulative sales.
                # Order-management reads belong exclusively to Closing below.
                read_cumulative = getattr(reader, "read_current_trade_day_sales_read_only", None)
                if callable(read_cumulative):
                    target = context.bind_order_scan_target_trade_date(run.platform_trade_date)
                    wait_callback = getattr(reader, "set_wait_callback", None)
                    if callable(wait_callback):
                        wait_callback(context.heartbeat)
                    try:
                        capture = read_cumulative(OrderReadOnlyRequest(
                            "READ_ONLY", run.run_id, f"CURRENT-SALES-{run.run_id}", run.platform_name, target))
                        if capture is not None:
                            if not isinstance(capture, CurrentTradeDaySalesCapture):
                                raise ValueError("invalid current sales Reader result")
                            digest = import_current_sales_capture(self.runtime, capture, claim=context.claim, now=clock())
                            acknowledge = getattr(reader, "acknowledge_last_result", None)
                            if callable(acknowledge):
                                acknowledge()
                            return AutomationRunOutcome(AutomationRunStatus.SUCCESS, output_manifest_sha256=digest)
                    finally:
                        if callable(wait_callback):
                            wait_callback(None)
                return AutomationRunOutcome(
                    AutomationRunStatus.FAILED,
                    error_code="CURRENT_SALES_CUMULATIVE_UNAVAILABLE",
                )
            except UiaReadError as exc:
                if exc.code != "UIA_NETWORK_OR_LOAD_ERROR":
                    raise
                return AutomationRunOutcome(AutomationRunStatus.FAILED, error_code=exc.code,
                                            error_message=str(exc))
            except ConfirmedCalibrationFailure as exc:
                return AutomationRunOutcome(
                    AutomationRunStatus.FAILED,
                    error_code="CONFIRMED_CALIBRATION_FAILURE",
                    event_payload={
                        "failure_scope": exc.scope,
                        "failure_evidence_sha256": exc.evidence_sha256,
                    },
                )

        parent_handler = FullMarketScanOrderDispatchHandler(child_job_id=ORDER_JOB_ID)
        if closing_enabled:
            closing_dispatch, closing_read = closing_service.handlers(reader=reader, mappings_provider=mappings_provider, clock=clock)
            current_read = read_order
            current_dispatch = parent_handler

            def combined_parent(run, context):
                return (closing_dispatch if run.job_id == CLOSING_JOB_ID else current_dispatch)(run, context)

            def combined_order(run, context):
                return (closing_read if run.job_id == CLOSING_ORDER_JOB_ID else current_read)(run, context)

            parent_handler = combined_parent
            read_order = combined_order
        handlers = {FULL_MARKET_SCAN: parent_handler, ORDER_SCAN: read_order}
        if uia_listing is not None:
            from app.services.uia_listing_runtime import UIA_FULL_JOB_ID
            previous_parent = parent_handler

            def dispatch(run, context):
                return (uia_listing.dispatch if run.job_id == UIA_FULL_JOB_ID else previous_parent)(run, context)

            handlers[FULL_MARKET_SCAN] = dispatch
            handlers.update(uia_listing.handlers())
        selected_jobs = set() if closed else {
            item.job_id for item in current_sales_recovery_jobs(enabled=True)
        }
        if closing_enabled:
            selected_jobs.update((CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID))
            from app.services.daily_closing import REVIEW_MAINTENANCE_JOB, first_inventory_closing_date
            from app.services.automation import REVIEW_TIMEOUT_MAINTENANCE
            from app.services.operations_automation import ReviewTimeoutAutomationHandler
            with closing(self.runtime.connect_read()) as connection:
                if first_inventory_closing_date(connection):
                    selected_jobs.add(REVIEW_MAINTENANCE_JOB)
                    handlers[REVIEW_TIMEOUT_MAINTENANCE] = ReviewTimeoutAutomationHandler(self.runtime)
        if uia_listing is not None and not closed:
            from app.services.uia_listing_runtime import uia_listing_jobs
            selected_jobs.update(item.job_id for item in uia_listing_jobs())
        cycle = AutomationService(
            self.automation,
            handlers=handlers,
            clock=clock,
            operational_time=operational_time,
            owner_token=owner_token,
            lease_seconds=600,
            allowed_job_ids=selected_jobs,
            should_stop=should_stop,
        ).run_cycle()
        if should_stop is not None and should_stop():
            return replace(cycle, blocked_reason="STOP_REQUEST", errors=cycle.errors + notification_errors)
        if not closed:
            notification_errors += self._sync_health_safely(
                now=clock(), channel=notification_channel
            )
        if closing_enabled:
            notification_errors += closing_service.tick(now=clock(), notification_channel=notification_channel)
        return replace(
            cycle, errors=cycle.errors + tuple(dict.fromkeys(notification_errors))
        )

    def _sync_health_safely(
        self, *, now: datetime, channel: str | None
    ) -> tuple[str, ...]:
        if channel is not None:
            try:
                self.sync_health_incident(now=now, notification_channel=channel)
            except Exception:
                # Notification/projection availability must not stop READ_ONLY
                # calibration or reinterpret its result. Durable events retry.
                return ("CURRENT_SALES_INCIDENT_SYNC_FAILED",)
        return ()

    def sync_health_incident(
        self, *, now: datetime, notification_channel: str
    ) -> ObservationHealth:
        """Project health into existing Incident/events and repair pending Outbox.

        Called only by the single Automation host, never by GET or authorization.
        The event is the durable notification handoff: an exit before enqueue is
        repaired on the next host cycle. No sender, Review or Emergency action.
        """
        from app.services.incident_management import (
            IncidentDetection,
            IncidentManagementService,
        )

        if not notification_channel.strip():
            raise ValueError("health notification channel is required")
        state = self.current(now=now)
        health = self.health(state, now=now)
        incidents = IncidentManagementService(self.runtime)
        active = [
            item
            for item in incidents.repository.list_active(
                category=IncidentCategory.ORDER_PAGE_UNAVAILABLE
            )
            if item.source_type == HEALTH_SOURCE
            and item.platform_name == state.scope.platform_name
        ]
        current = None
        for item in active:
            if item.platform_trade_date == state.scope.platform_trade_date:
                current = item
                continue
            # Ending an old current scope is not evidence of historical recovery.
            incidents.transition(
                item.incident_id,
                to_status=IncidentStatus.RESOLVED,
                event_key=f"current-sales-scope-ended:{item.incident_id}",
                occurred_at=now,
                source_type=HEALTH_SOURCE,
                reason="交易日已结束，旧当前观察责任结束；不推断历史平台恢复成功。",
            )
        details = {
            "owner": health.owner,
            "next_step": health.next_step,
            "recovery_run_id": health.recovery_run_id,
            "baseline_key": _baseline_key(state),
        }
        notification = {
            "channel": notification_channel.strip().lower(),
            "payload": {
                "platform_name": state.scope.platform_name,
                "trade_date": state.scope.platform_trade_date.isoformat(),
                "message": (
                    f"记录时间（北京时间）：{now.astimezone(timezone(timedelta(hours=8))):%Y-%m-%d %H:%M:%S}。"
                    f"当前销量观察 {health.level}，交易日 {state.scope.platform_trade_date}。"
                    f"负责方：{health.owner}；{health.next_step}。"
                    "请登录 PRA 管理页查看当前状态及只读恢复入口。"
                ),
            },
        }
        if health.level == "S0" and current is not None:
            incidents.repository.transition_status(
                current.incident_id,
                to_status=IncidentStatus.RESOLVED,
                event_key=f"current-sales-recovered:{current.incident_id}:{_baseline_key(state)}",
                occurred_at=now,
                source_type=HEALTH_SOURCE,
                source_ref_id=state.selected.source_ref if state.selected else "",
                event_payload={
                    "reason": "新的合格当前事实已恢复观察",
                    **details,
                    "notification": notification,
                },
            )
        elif health.level in {"S3", "S4"} or current is not None:
            signature = hashlib.sha256(
                json.dumps(
                    [
                        details,
                        health.level,
                        state.scope.platform_trade_date.isoformat(),
                    ],
                    sort_keys=True,
                    ensure_ascii=True,
                ).encode("utf-8")
            ).hexdigest()
            event_key = "current-sales-health:" + signature
            with closing(self.runtime.connect_read()) as connection:
                exists = connection.execute(
                    "SELECT 1 FROM operational_incident_events WHERE event_key = ?",
                    (event_key,),
                ).fetchone()
            if exists is None:
                incidents.detect(
                    IncidentDetection(
                        event_key=event_key,
                        category=IncidentCategory.ORDER_PAGE_UNAVAILABLE,
                        source_type=HEALTH_SOURCE,
                        source_ref_id=health.recovery_run_id,
                        severity=health.level,
                        blocks_finalization=False,
                        subject_type="CURRENT_SALES",
                        subject_key=state.scope.platform_name,
                        title="当前销量观察需要恢复",
                        description=health.next_step,
                        occurred_at=now,
                        platform_name=state.scope.platform_name,
                        platform_trade_date=state.scope.platform_trade_date,
                        reason="CURRENT_SALES_OBSERVATION",
                        payload={**details, "notification": notification},
                    )
                )
        self._enqueue_health_events(now=now)
        return health

    def _enqueue_health_events(self, *, now: datetime) -> None:
        from app.services.notification_outbox import NotificationOutboxService

        # Missing Outbox rows remain discoverable even after Incident resolution.
        # The immutable event supplies its original channel/content on restart.
        with closing(self.runtime.connect_read()) as connection:
            rows = connection.execute(
                """SELECT e.event_id, e.event_payload_json
                   FROM operational_incident_events e
                   WHERE e.source_type = ? AND NOT EXISTS (
                       SELECT 1 FROM notification_outbox n
                       WHERE n.notification_key = 'current-sales-health:' || e.event_id
                   ) AND (
                       json_type(e.event_payload_json, '$.transition.notification') = 'object'
                       OR json_type(e.event_payload_json, '$.detection.details.notification') = 'object'
                   ) ORDER BY e.rowid LIMIT 100""",
                (HEALTH_SOURCE,),
            ).fetchall()
        outbox = NotificationOutboxService(self.runtime, clock=lambda: now)
        for row in rows:
            payload = json.loads(row["event_payload_json"])
            intent = (
                payload.get("transition", {}).get("notification")
                or payload["detection"]["details"]["notification"]
            )
            outbox.enqueue(
                notification_type="current_sales_health",
                notification_key="current-sales-health:" + row["event_id"],
                recipient_type="operator",
                recipient_ref="configured-operator",
                channel=intent["channel"],
                payload=intent["payload"],
            )
