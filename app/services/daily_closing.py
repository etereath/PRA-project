"""Frozen historical order closing on the existing Automation/Review ledgers.

Activated inventory posting and the historical source are committed together.
The combined current-sales host owns progress and repairs notification handoffs.
"""

from __future__ import annotations

from contextlib import closing, nullcontext
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import hashlib
import json
import re
from zoneinfo import ZoneInfo

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM, MayiHuatuanOrderReadOnlyAdapter
from app.automation_models import AutomationJob, AutomationRunOutcome
from app.enums import AutomationRunStatus, ReviewTaskStatus
from app.models import ReviewTask
from app.operations_web.auth import Capability
from app.repositories.automation_repository import (
    AutomationRepository, _insert_event, read_order_scan_target_trade_date,
    validate_live_automation_claim_in_transaction,
)
from app.repositories.operational_summary_repository import OperationalSummaryRepository
from app.services.automation import CHILD_ONLY, FULL_MARKET_SCAN, MANUAL_ONLY, ORDER_SCAN
from app.services.authoritative_inventory import (
    InventoryAuthorityError, InventoryConflictError, InventoryInsufficientError, InventorySalesApplicationService,
)
from app.services.trading_status import TradingStatus, trading_status
from app.services.notification_outbox import NotificationOutboxService
from app.services.operational_time import F3_TIME_POLICY_VERSION, OperationalTimeService
from app.services.order_observation import (
    OrderObservationBatchInput, OrderObservationImporter, OrderObservationInput,
    normalize_order_observation_batch, order_batch_content_sha256, zero_refund_items_from_metadata,
)
from app.services.order_scan_automation import FullMarketScanOrderDispatchHandler, OrderScanHandler


CLOSING_JOB_ID = "AUTOMATION-DAILY-CLOSING"
CLOSING_ORDER_JOB_ID = "AUTOMATION-DAILY-CLOSING-ORDER"
REQUEST = "DAILY_CLOSING_REQUESTED"
LOCKED = "DAILY_CLOSING_LOCKED"
STARTED = "DAILY_CLOSING_READ_STARTED"
REVIEW_TYPE = "daily_sales_closing"
ACTIVE = {AutomationRunStatus.SCHEDULED, AutomationRunStatus.RUNNING}
REVIEW_MAINTENANCE_JOB = "AUTOMATION-REVIEW-TIMEOUT-MAINTENANCE"


def first_inventory_closing_date(connection):
    row = connection.execute(
        "SELECT effective_from, timezone_name, platform_cutoff_local_time FROM operational_time_policies "
        "WHERE policy_version=?", (F3_TIME_POLICY_VERSION,)).fetchone()
    if not row:
        return None
    activated = datetime.fromisoformat(row["effective_from"]).astimezone(ZoneInfo(row["timezone_name"]))
    cutoff = datetime.combine(activated.date(), time.fromisoformat(row["platform_cutoff_local_time"]),
                              tzinfo=activated.tzinfo)
    return cutoff.date() + timedelta(days=1 + int(activated > cutoff))


def closing_jobs():
    config = {"platform_name": MAYI_HUATUAN_PLATFORM, "requires_ui_channel": True}
    return (
        AutomationJob(CLOSING_JOB_ID, FULL_MARKET_SCAN, "19:00 历史日结", True, MANUAL_ONLY, "-", 55, config),
        AutomationJob(CLOSING_ORDER_JOB_ID, ORDER_SCAN, "历史日结订单采集", False, CHILD_ONLY, "-", 55, config),
    )


@dataclass(frozen=True)
class ClosingResult:
    target_trade_date: date
    parent_status: str
    child_status: str | None
    read_result: str | None
    inventory_result: str
    locked: bool
    batch_id: str | None = None

    @property
    def summary(self):
        label = {
            None: "处理中", "skipped": "计划跳过", "read_failed": "读取失败或来源不完整",
            "zero_orders_complete": "完整读取零成交", "orders_found": "读取到订单",
        }[self.read_result]
        lock = "已锁定" if self.locked else "未锁定"
        return (f"父调度 {self.parent_status} · 子任务 {self.child_status or '未派发'} · {label}"
                f" · 库存 {self.inventory_result} · 日结{lock}")


class DailyClosingService:
    def __init__(self, runtime):
        self.runtime = runtime
        self.automation = AutomationRepository(runtime)

    def configured(self):
        jobs = {job.job_id: job for job in self.automation.list_jobs()}
        if not ({CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID} & jobs.keys()):
            return False
        for expected in closing_jobs():
            self.automation.validate_job_static_identity(expected)
        return True

    def install_jobs(self, *, now):
        """Explicit local composition setup; keep the Closing pair atomic and reject legacy jobs."""
        from app.services.current_sales_recovery import current_sales_recovery_jobs
        current_jobs = current_sales_recovery_jobs(enabled=True)
        from app.services.uia_listing_runtime import uia_listing_jobs
        expected = {job.job_id: job for job in (*current_jobs, *closing_jobs(), *uia_listing_jobs())}
        actual = {job.job_id: job for job in self.automation.list_jobs()}
        with closing(self.runtime.connect_read()) as connection:
            maintenance = {REVIEW_MAINTENANCE_JOB} if first_inventory_closing_date(connection) else set()
        if (any(job.job_id not in expected and job.job_id not in maintenance and job.enabled for job in actual.values())
                or any(job.job_id not in actual for job in current_jobs)):
            raise ValueError("Closing setup requires the isolated current-sales composition; legacy jobs are not allowed")
        for job_id in actual:
            if job_id in expected:
                self.automation.validate_job_static_identity(expected[job_id])
        with closing(self.runtime.connect_write()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            for job in closing_jobs():
                connection.execute(
                    "INSERT OR IGNORE INTO automation_jobs(job_id,job_type,display_name,enabled,schedule_kind,"
                    "schedule_expression,priority,config_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (job.job_id, job.job_type, job.display_name, int(job.enabled), job.schedule_kind,
                     job.schedule_expression, job.priority, json.dumps(job.config, ensure_ascii=True), now.isoformat(), now.isoformat()),
                )

    def time_service(self):
        return OperationalTimeService(policies=self.automation.load_operational_time_policies())

    def host_paused(self):
        from app.services.current_sales_recovery import RECOVERY_JOB_ID
        job = self.automation.get_job(RECOVERY_JOB_ID)
        return job is None or not job.enabled

    def due_at(self, target: date, *, now):
        context = self.time_service().classify(now)
        return datetime.combine(target, time(19), tzinfo=ZoneInfo(context.timezone_name))

    def requests(self):
        with closing(self.runtime.connect_read()) as connection:
            rows = connection.execute(
                "SELECT e.run_id,e.payload_json FROM automation_run_events e "
                "JOIN automation_runs r ON r.run_id=e.run_id WHERE r.job_id=? AND e.event_type=? ORDER BY e.rowid",
                (CLOSING_JOB_ID, REQUEST),
            ).fetchall()
        return tuple((self.automation.get_run(row["run_id"]), json.loads(row["payload_json"])) for row in rows)

    def history(self, target, *, connection=None):
        if connection is None:
            with closing(self.runtime.connect_read()) as owned:
                return self.history(target, connection=owned)
        rows = connection.execute(
            "SELECT e.payload_json FROM automation_run_events e JOIN automation_runs r ON r.run_id=e.run_id "
            "WHERE r.job_id=? AND e.event_type=? AND r.platform_name=? "
            "AND json_extract(e.payload_json,'$.target_trade_date')=? ORDER BY e.rowid DESC",
            (CLOSING_JOB_ID, LOCKED, MAYI_HUATUAN_PLATFORM, target.isoformat()),
        ).fetchall()
        return tuple(json.loads(row[0]) for row in rows)

    def _request(self, target, *, mode, attempt, now, actor="Automation", reason="19:00 历史日结", key="", expected=""):
        payload = {"target_trade_date": target.isoformat(), "mode": mode, "attempt": attempt,
                   "actor": actor, "reason": reason, "expected_source": expected}
        identity = f"closing:{MAYI_HUATUAN_PLATFORM}:{target}:{attempt}" if mode == "AUTO" else "closing-maintenance:" + hashlib.sha256((actor + "\0" + key).encode("utf-8")).hexdigest()
        # Replays retain the first request's timestamp and payload.
        for run, existing in self.requests():
            if run.logical_run_key == identity:
                if {k: v for k, v in existing.items()
                        if mode != "AUTO" or k not in ("trading_status", "error_code")} != payload:
                    raise ValueError("相同提交编号已用于不同日结维护内容。")
                return run
        scheduled = self.due_at(target, now=now) if mode == "AUTO" else now
        initial_status = AutomationRunStatus.SCHEDULED
        if mode == "AUTO":
            status = trading_status(MAYI_HUATUAN_PLATFORM, target)
            payload["trading_status"] = status.value
            # Preserve an existing handoff/retry. A new closed day gets a terminal
            # scheduling receipt only, never an empty order batch or a closing lock.
            if attempt == 1 and status == TradingStatus.CONFIRMED_CLOSED:
                initial_status = AutomationRunStatus.SKIPPED
                payload["error_code"] = "CONFIRMED_CLOSED"
        try:
            run, _ = self.automation.ensure_run(
                job=self.automation.get_job(CLOSING_JOB_ID), scheduled_for=scheduled,
                time_context=self.time_service().classify(scheduled), initial_status=initial_status,
                now=now, logical_run_key=identity, event_type=REQUEST, event_payload=payload,
                before_create=(
                    lambda connection: self._validate_maintenance_handoff(connection, target, expected)
                ) if mode == "MAINTENANCE" else None,
            )
        except ValueError:
            # Two identical HTTP submissions can race with different server timestamps.
            for existing_run, existing in self.requests():
                if existing_run.logical_run_key == identity and existing == payload:
                    return existing_run
            raise
        return run

    def _validate_maintenance_handoff(self, connection, target, expected):
        """Recheck mutable handoff conditions under the Run insertion lock."""
        from app.services.current_sales_recovery import RECOVERY_JOB_ID
        enabled = connection.execute(
            "SELECT COUNT(*) FROM automation_jobs WHERE job_id IN (?,?) AND enabled=1",
            (CLOSING_JOB_ID, RECOVERY_JOB_ID),
        ).fetchone()[0]
        if enabled != 2:
            raise ValueError("日结后台未启用或已暂停。")
        history = self.history(target, connection=connection)
        if (history[0]["observation_batch_id"] if history else "") != expected:
            raise ValueError("历史日结已更新，请刷新后重新确认。")
        active = connection.execute(
            "SELECT 1 FROM automation_run_events e "
            "JOIN automation_runs r ON r.run_id=e.run_id "
            "LEFT JOIN automation_run_links l ON l.parent_run_id=r.run_id "
            "AND l.relation_type='ORDER_SCAN_CHILD' "
            "LEFT JOIN automation_runs c ON c.run_id=l.child_run_id "
            "WHERE r.job_id=? AND r.platform_name=? AND e.event_type=? "
            "AND json_extract(e.payload_json,'$.target_trade_date')=? "
            "AND COALESCE(c.run_status,r.run_status) IN ('SCHEDULED','RUNNING') LIMIT 1",
            (CLOSING_JOB_ID, MAYI_HUATUAN_PLATFORM, REQUEST, target.isoformat()),
        ).fetchone()
        if active is not None:
            raise ValueError("该日结仍由后台处理，请等待当前请求结束。")

    def request_maintenance(self, principal, *, authorization, target, reason, idempotency_key, expected_source, now):
        if not authorization.allows(principal, Capability.SYSTEM_ADMIN):
            raise PermissionError("历史日结维护需要管理员权限。")
        if not self.configured() or self.host_paused() or not self.automation.get_job(CLOSING_JOB_ID).enabled:
            raise ValueError("日结后台未启用或已暂停。")
        if type(target) is not date or target >= self.time_service().classify(now).platform_trade_date or now < self.due_at(target, now=now):
            raise ValueError("只能维护已经结束并到达日结时间的交易日。")
        if not 1 <= len(reason.strip()) <= 500 or not 1 <= len(idempotency_key.strip()) <= 160:
            raise ValueError("必须填写维护原因和有效提交编号。")
        # A committed request can be recovered even after its result changed the current source.
        identity = "closing-maintenance:" + hashlib.sha256((principal.subject + "\0" + idempotency_key.strip()).encode("utf-8")).hexdigest()
        requests = self.requests()
        replay = any(run.logical_run_key == identity for run, _ in requests)
        history = self.history(target)
        if not replay and (history[0]["observation_batch_id"] if history else "") != expected_source:
            raise ValueError("历史日结已更新，请刷新后重新确认。")
        if not replay and any(self._work(run).run_status in ACTIVE for run, p in requests if p["target_trade_date"] == target.isoformat()):
            raise ValueError("该日结仍由后台处理，请等待当前请求结束。")
        return self._request(target, mode="MAINTENANCE", attempt=1, now=now, actor=principal.subject,
            reason=reason.strip(), key=idempotency_key.strip(), expected=expected_source)

    def _work(self, parent):
        links = self.automation.list_links(parent_run_id=parent.run_id)
        children = [link for link in links if link.relation_type == "ORDER_SCAN_CHILD"]
        return self.automation.get_run(children[0].child_run_id) if children else parent

    def tick(self, *, now, notification_channel):
        """The existing host invokes this before/after dispatch, including restart."""
        if not self.configured():
            return ()
        time_service = self.time_service()
        target = time_service.classify(now).platform_trade_date - timedelta(days=1)
        enabled = self.automation.get_job(CLOSING_JOB_ID).enabled and not self.host_paused()
        due = self.due_at(target, now=now)
        policy = time_service.policy_registry.select(now)
        if (enabled and now >= due and not self.history(target)
                and (policy.policy_version != F3_TIME_POLICY_VERSION or due >= policy.effective_from)):
            self._request(target, mode="AUTO", attempt=1, now=now)
        errors = []
        for parent, payload in self.requests():
            day = date.fromisoformat(payload["target_trade_date"])
            work = self._work(parent)
            history = self.history(day)
            if work.run_status in ACTIVE:
                continue
            if any(event.event_type == LOCKED for event in self.automation.list_events(parent.run_id)):
                continue
            # Terminal parent without a child, incomplete source, timeout or interruption is failure.
            second = payload["mode"] == "MAINTENANCE" or payload["attempt"] == 2
            if work.error_code in {"CLOSING_ALREADY_LOCKED", "CONFIRMED_CLOSED"}:
                continue
            if second and history and (payload["mode"] == "AUTO" or history[0]["observation_batch_id"] != payload["expected_source"]):
                continue
            try:
                self._report_failure(parent, payload, now=now, channel=notification_channel, second=second)
            except Exception:
                errors.append("CLOSING_REPORT_PENDING")  # terminal Run remains durable repair input
            if enabled and not second and not history:
                self._request(day, mode="AUTO", attempt=2, now=now)
        return tuple(dict.fromkeys(errors))

    def _report_failure(self, parent, payload, *, now, channel, second):
        if not channel:
            raise ValueError("Closing requires a notification outbox channel")
        target = date.fromisoformat(payload["target_trade_date"])
        outbox = NotificationOutboxService(self.runtime, clock=lambda: now)
        if not second:
            stage = "已读取订单，库存记账未完成" if self._work(parent).error_code in {
                "CLOSING_INVENTORY_INSUFFICIENT", "CLOSING_INVENTORY_BLOCKED"
            } else "首次采集未完成"
            outbox.enqueue(notification_type=REVIEW_TYPE, notification_key="closing-failure:" + parent.run_id,
                recipient_type="operator", recipient_ref="configured-operator", channel=channel,
                payload={"platform_name": MAYI_HUATUAN_PLATFORM, "trade_date": target.isoformat(),
                         "message": f"{target} 历史日结{stage}，自动重试上限为一次；请在历史日结页查看最新处理进度。新日销量独立评估。"})
            return
        review_id = "CLOSING-REVIEW-" + hashlib.sha256(parent.run_id.encode("utf-8")).hexdigest()[:24]
        if self.runtime.get_review_task(review_id) is not None:
            return
        review = ReviewTask(review_id, target, "daily_closing", target.isoformat(), review_id, None,
            REVIEW_TYPE, ReviewTaskStatus.PENDING, platform_name=MAYI_HUATUAN_PLATFORM,
            reason="历史日结 S2：自动重试已停止，需要管理员维护",
            review_payload={"severity": "S2", "owner": "SYSTEM_ADMIN", "closing_run_id": parent.run_id,
                            "next_step": "登录业务管理的历史日结页，填写原因并提交维护采集；合格新来源落地后收口。"},
            created_at=now, updated_at=now)
        notification, log = outbox.build_review_notification_candidate(review, event_version="closing-s2",
            channel=channel, message=review.reason + "。请登录历史日结管理页处理；不能以普通批准替代订单证据。")
        self.runtime.insert_review_task_with_notification_outbox(review, notification, compatibility_log=log)

    def handlers(self, *, reader, mappings_provider, clock):
        def requested(parent):
            return next(event.payload for event in self.automation.list_events(parent.run_id) if event.event_type == REQUEST)

        def dispatch(run, context):
            payload = requested(run)
            target = date.fromisoformat(payload["target_trade_date"])
            if payload["mode"] == "AUTO" and self.history(target):
                return AutomationRunOutcome(AutomationRunStatus.SKIPPED, error_code="CLOSING_ALREADY_LOCKED")
            return FullMarketScanOrderDispatchHandler(child_job_id=CLOSING_ORDER_JOB_ID)(run, context)

        def publish(context, parent, payload, evidence):
            try:
                return self._lock(context, parent, payload, evidence, now=clock())
            except (InventoryInsufficientError, InventoryAuthorityError, InventoryConflictError) as exc:
                # _lock has already rolled back. Preserve which qualified batch
                # was read, including when a retry reused the first import.
                return AutomationRunOutcome(
                    AutomationRunStatus.FAILED,
                    error_code=("CLOSING_INVENTORY_INSUFFICIENT" if isinstance(exc, InventoryInsufficientError)
                                else "CLOSING_INVENTORY_BLOCKED"),
                    event_payload={"observation_batch_id": evidence["observation_batch_id"]},
                )

        def read(run, context):
            links = self.automation.list_links(child_run_id=run.run_id)
            parents = [link for link in links if link.relation_type == "ORDER_SCAN_CHILD"]
            if len(parents) != 1:
                raise ValueError("Closing requires exactly one parent")
            parent = self.automation.get_run(parents[0].parent_run_id)
            if parent.job_id != CLOSING_JOB_ID:
                raise ValueError("Closing requires its configured parent")
            payload = requested(parent)
            target = date.fromisoformat(payload["target_trade_date"])
            if payload["mode"] == "AUTO" and self.history(target):
                return AutomationRunOutcome(AutomationRunStatus.SKIPPED, error_code="CLOSING_ALREADY_LOCKED")
            if clock() < self.due_at(target, now=clock()):
                return AutomationRunOutcome(AutomationRunStatus.FAILED, error_code="CLOSING_NOT_DUE")
            history = self.history(target)
            batch_id = "CLOSING-ORDER-" + run.run_id
            own_result = next((item for item in history if item["observation_batch_id"] == batch_id), None)
            if own_result is not None:
                return AutomationRunOutcome(AutomationRunStatus.SUCCESS, output_manifest_sha256=own_result["content_sha256"])
            if payload["mode"] == "MAINTENANCE" and (history[0]["observation_batch_id"] if history else "") != payload["expected_source"]:
                return AutomationRunOutcome(AutomationRunStatus.FAILED, error_code="CLOSING_MAINTENANCE_CONFLICT")
            context.bind_order_scan_target_trade_date(target)
            if payload["mode"] == "AUTO" and payload["attempt"] == 2:
                # A prior import may have committed before publication of the closing pointer failed.
                # Reuse that exact immutable source; do not perform a second scan to recover local storage.
                for previous, request in self.requests():
                    if request["mode"] == "AUTO" and request["attempt"] == 1 and request["target_trade_date"] == target.isoformat():
                        try:
                            evidence = self.qualified_batch("CLOSING-ORDER-" + self._work(previous).run_id, target=target)
                        except (ValueError, TypeError, KeyError):
                            pass
                        else:
                            return publish(context, parent, payload, evidence)
            with closing(self.runtime.connect_read()) as connection:
                exists = connection.execute("SELECT 1 FROM order_observation_batches WHERE observation_batch_id=?", (batch_id,)).fetchone()
            if not exists:
                if not self._mark_started(context, now=clock()):
                    return AutomationRunOutcome(AutomationRunStatus.FAILED, error_code="CLOSING_INTERRUPTED_WITHOUT_RESULT")
                handler = OrderScanHandler(
                    adapter=MayiHuatuanOrderReadOnlyAdapter(reader, operational_time=context.operational_time),
                    importer=OrderObservationImporter(self.runtime, operational_time=context.operational_time, clock=clock),
                    mappings_provider=mappings_provider, batch_id_factory=lambda _: batch_id,
                    target_trade_date=lambda _: target,
                )
                try:
                    handler(run, context)
                except Exception as exc:
                    # A lost ACK/response after commit must recover the imported batch, never rescan.
                    with closing(self.runtime.connect_read()) as connection:
                        if not connection.execute("SELECT 1 FROM order_observation_batches WHERE observation_batch_id=?", (batch_id,)).fetchone():
                            code = getattr(exc, "code", "")
                            reason = code if isinstance(code, str) and re.fullmatch(r"(?:WINDOWS_UIA|UIA)_[A-Z_]{1,80}", code) else ""
                            return AutomationRunOutcome(AutomationRunStatus.FAILED, error_code="CLOSING_READ_FAILED",
                                                        error_message=reason)
            try:
                evidence = self.qualified_batch(batch_id, target=target)
            except (ValueError, TypeError, KeyError):
                return AutomationRunOutcome(AutomationRunStatus.FAILED, error_code="CLOSING_SOURCE_INCOMPLETE")
            return publish(context, parent, payload, evidence)

        return dispatch, read

    def _mark_started(self, context, *, now):
        with closing(self.runtime.connect_write()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            validate_live_automation_claim_in_transaction(connection, context.claim, now=now)
            if connection.execute("SELECT 1 FROM automation_run_events WHERE run_id=? AND event_type=?", (context.claim.run.run_id, STARTED)).fetchone():
                return False
            _insert_event(connection, run_id=context.claim.run.run_id, event_type=STARTED,
                from_status=AutomationRunStatus.RUNNING, to_status=AutomationRunStatus.RUNNING,
                payload={"execution_mode": "READ_ONLY"}, created_at=now)
        return True

    def qualified_batch(self, batch_id, *, target, connection=None):
        owns_connection = connection is None
        with (closing(self.runtime.connect_read()) if connection is None else nullcontext(connection)) as connection:
            if owns_connection:
                connection.execute("BEGIN")
            stored = connection.execute("SELECT * FROM order_observation_batches WHERE observation_batch_id=?", (batch_id,)).fetchone()
            if stored is None or stored["trade_day_status"] != "CLOSED" or stored["requested_platform_trade_date"] != target.isoformat() or stored["platform_name"] != MAYI_HUATUAN_PLATFORM:
                raise ValueError("Closing requires an exact frozen historical source")
            metadata = json.loads(stored["requested_range_json"])
            if metadata["source_batch_status"] != "ACCEPTED" or metadata["actual_platform_trade_date"] != target.isoformat() or stored["batch_status"] not in {"ACCEPTED", "PARTIAL"}:
                raise ValueError("Closing source must be complete")
            run = connection.execute("SELECT * FROM automation_runs WHERE run_id=?", (stored["automation_run_id"],)).fetchone()
            if run is None or run["job_id"] != CLOSING_ORDER_JOB_ID or run["job_type"] != ORDER_SCAN or date.fromisoformat(run["platform_trade_date"]) <= target or run["platform_name"] != MAYI_HUATUAN_PLATFORM or run["time_policy_version"] != stored["time_policy_version"] or read_order_scan_target_trade_date(connection, run["run_id"]) != target:
                raise ValueError("Closing source run binding is invalid")
            rows = connection.execute("SELECT * FROM order_observation_items WHERE observation_batch_id=?", (batch_id,)).fetchall()
            items = tuple(OrderObservationInput(datetime.fromisoformat(row["order_created_at"]), row["platform_product_name"],
                row["grade"], row["order_qty"], Decimal(row["order_transaction_amount"]),
                datetime.fromisoformat(row["observed_at"]), row["purchase_sequence"]) for row in rows)
            batch = normalize_order_observation_batch(OrderObservationBatchInput(
                batch_id, stored["automation_run_id"], stored["platform_name"], target, "CLOSED",
                stored["capability_result"], metadata["source_batch_status"], datetime.fromisoformat(stored["scan_started_at"]),
                datetime.fromisoformat(stored["scan_completed_at"]), bool(stored["scope_complete"]), bool(stored["end_marker_verified"]),
                metadata["end_marker_kind"], metadata["page_count"], metadata["adapter_capabilities"], items,
                zero_refund_items=zero_refund_items_from_metadata(metadata)))
            if batch.capability_result != "SUCCEEDED" or not batch.adapter_capabilities["supports_historical_trade_day"] or metadata["source_row_count"] != len(items) or order_batch_content_sha256(batch) != stored["content_sha256"]:
                raise ValueError("Closing source hash/capability mismatch")
            time_service = OperationalTimeService(policies=self.automation.load_operational_time_policies(connection=connection))
            if any(time_service.classify(item.order_created_at).platform_trade_date != target for item in items + batch.zero_refund_items) or time_service.classify(batch.scan_started_at).platform_trade_date <= target:
                raise ValueError("Closing source dates are invalid")
            return {"observation_batch_id": batch_id, "content_sha256": stored["content_sha256"],
                    "observed_at": stored["scan_completed_at"], "order_count": len(items) + len(batch.zero_refund_items),
                    "zero_refund_count": len(batch.zero_refund_items),
                    "quantity": sum(item.order_qty for item in items),
                    "transaction_amount": str(sum((item.order_transaction_amount for item in items), Decimal(0))),
                    "purchase_sequence_missing": sum(item.purchase_sequence is None for item in items + batch.zero_refund_items)}

    def _lock(self, context, parent, payload, evidence, *, now):
        target = date.fromisoformat(payload["target_trade_date"])
        changed_balances = []
        with closing(self.runtime.connect_write()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            validate_live_automation_claim_in_transaction(connection, context.claim, now=now)
            history = self.history(target, connection=connection)
            if history and history[0]["observation_batch_id"] == evidence["observation_batch_id"]:
                return AutomationRunOutcome(AutomationRunStatus.SUCCESS, output_manifest_sha256=evidence["content_sha256"])
            if history and payload["mode"] == "AUTO":
                return AutomationRunOutcome(AutomationRunStatus.SKIPPED, error_code="CLOSING_ALREADY_LOCKED")
            if payload["mode"] == "MAINTENANCE" and (history[0]["observation_batch_id"] if history else "") != payload["expected_source"]:
                return AutomationRunOutcome(AutomationRunStatus.FAILED, error_code="CLOSING_MAINTENANCE_CONFLICT")
            first_date = first_inventory_closing_date(connection)
            if first_date is not None and target >= first_date:
                verified = self.qualified_batch(evidence["observation_batch_id"], target=target, connection=connection)
                if verified != evidence:
                    raise ValueError("库存记账前日结来源校验不一致")
                changed_balances = InventorySalesApplicationService(self.runtime).apply_closing_orders(
                    connection, platform=MAYI_HUATUAN_PLATFORM, target=target, evidence=verified,
                    actor=payload["actor"], now=now)
            _insert_event(connection, run_id=parent.run_id, event_type=LOCKED,
                from_status=parent.run_status, to_status=parent.run_status,
                payload={**payload, **evidence, "recorded_at": now.isoformat()}, created_at=now)
            # Evidence repairs only Closing reviews for this platform/date.
            pending_reviews = connection.execute(
                "SELECT review_task_id FROM review_tasks WHERE review_type=? AND platform_name=? AND trade_date=? AND review_status=?",
                (REVIEW_TYPE, MAYI_HUATUAN_PLATFORM, target.isoformat(), ReviewTaskStatus.PENDING.value),
            ).fetchall()
            connection.execute("UPDATE review_tasks SET review_status=?, resolved_by=?, resolved_at=?, updated_at=?, resolution_note=?, resolution_payload_json=? "
                "WHERE review_type=? AND platform_name=? AND trade_date=? AND review_status=?",
                (ReviewTaskStatus.APPROVED.value, payload["actor"], now.isoformat(), now.isoformat(),
                 "日结合格新来源已落地", json.dumps(evidence, ensure_ascii=True), REVIEW_TYPE,
                 MAYI_HUATUAN_PLATFORM, target.isoformat(), ReviewTaskStatus.PENDING.value))
            for review in pending_reviews:
                self.runtime._cancel_review_outbox_on_connection(connection, review["review_task_id"], changed_at=now)
        alert_errors = []
        if changed_balances:
            from app.services.inventory_alert import InventoryAlertService
            alerts = InventoryAlertService(self.runtime)
            for transaction in changed_balances:
                try:
                    alerts.evaluate_transaction(transaction)
                except Exception as exc:
                    alert_errors.append({"transaction_id": transaction.transaction_id, "error": type(exc).__name__})
        return AutomationRunOutcome(AutomationRunStatus.SUCCESS, output_manifest_sha256=evidence["content_sha256"],
                                    event_payload={**evidence, "inventory_alert_errors": alert_errors} if alert_errors else evidence)

    def closing_result(self, parent, payload, work):
        """Use the bound target and evidence, never the parent's dispatch success."""
        target = date.fromisoformat(payload["target_trade_date"])
        child = work if work.run_id != parent.run_id else None
        lock = next((e.payload for e in self.automation.list_events(parent.run_id)
                     if e.event_type == LOCKED and e.payload["target_trade_date"] == target.isoformat()), None)
        result = ClosingResult(target, parent.run_status.value, child.run_status.value if child else None,
                               None, "未记账", lock is not None)
        if not lock and work.run_status in ACTIVE:
            return result
        if not lock and work.run_status == AutomationRunStatus.SKIPPED:
            return replace(result, read_result="skipped")
        if child is None:
            return replace(result, read_result="read_failed")

        # A second attempt can publish the first attempt's immutable batch.
        finish = next((e.payload for e in self.automation.list_events(child.run_id)
                       if e.event_type == "RUN_FINISHED"), {})
        batch_id = (lock or finish).get("observation_batch_id") or "CLOSING-ORDER-" + child.run_id
        try:
            evidence = self.qualified_batch(batch_id, target=target)
        except (ValueError, TypeError, KeyError):
            return replace(result, read_result="read_failed", inventory_result="需核对" if lock else "未记账")

        with closing(self.runtime.connect_read()) as connection:
            first = first_inventory_closing_date(connection)
            count, delta = connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(inventory_delta),0) FROM inventory_transactions "
                "WHERE source_type='DAILY_CLOSING_ORDERS' AND source_ref_id=? "
                "AND platform_name=? AND platform_trade_date=?",
                (batch_id, parent.platform_name, target.isoformat()),
            ).fetchone()
        if count:
            inventory = f"该批次已记账 {count} 笔，净变动 {delta:+d}"
        elif child.error_code == "CLOSING_INVENTORY_INSUFFICIENT":
            inventory = "余额不足或缺失，未记账"
        elif first is None or target < first:
            inventory = "未到扣减生效日"
        elif lock and not evidence["quantity"]:
            inventory = "无变动流水"
        else:
            inventory = "未见记账流水，需核对"
        return replace(result, batch_id=batch_id, inventory_result=inventory,
                       read_result="orders_found" if evidence["order_count"] else "zero_orders_complete")

    def scan_summary(self, run):
        """Return the business date and joint status for the operations dashboard."""
        if run.job_id == CLOSING_ORDER_JOB_ID:
            links = [link for link in self.automation.list_links(child_run_id=run.run_id)
                     if link.relation_type == "ORDER_SCAN_CHILD"]
            if len(links) != 1:
                return None
            run = self.automation.get_run(links[0].parent_run_id)
        if run is None or run.job_type != FULL_MARKET_SCAN:
            return None
        if run.job_id == CLOSING_JOB_ID:
            payload = next((e.payload for e in self.automation.list_events(run.run_id) if e.event_type == REQUEST), None)
            if not payload or not payload.get("target_trade_date"):
                return run.platform_trade_date, "日结请求缺失，需核对", "PARTIAL"
            work = self._work(run)
            result = self.closing_result(run, payload, work)
            status = work.run_status.value
            if status == "SUCCESS" and (not result.locked or result.read_result == "read_failed"):
                status = "PARTIAL"
            return result.target_trade_date, result.summary, status

        # A listing or cumulative read is not a frozen order batch.
        children = [self.automation.get_run(link.child_run_id) for link in
                    self.automation.list_links(parent_run_id=run.run_id)
                    if link.relation_type in {"ORDER_SCAN_CHILD", "LISTING_STATUS_CHILD"}]
        statuses = {AutomationRunStatus.SUCCESS: "读取完成", AutomationRunStatus.FAILED: "读取失败",
                    AutomationRunStatus.SKIPPED: "计划跳过", AutomationRunStatus.PARTIAL: "读取不完整"}
        detail = "、".join(statuses.get(child.run_status, child.run_status.value) for child in children)
        status = run.run_status.value
        if status == "SUCCESS" and (not children or any(child.run_status != AutomationRunStatus.SUCCESS for child in children)):
            status = "PARTIAL"
        return run.platform_trade_date, f"父调度 {run.run_status.value} · 子采集 {detail or '暂无回执'}", status

    def view(self, target):
        history = self.history(target)
        runs = tuple((run, p, self._work(run)) for run, p in self.requests() if p["target_trade_date"] == target.isoformat())
        active = next((work for _, _, work in reversed(runs) if work.run_status in ACTIVE), None)
        reviews = tuple(review for review in self.runtime.list_review_tasks(status=ReviewTaskStatus.PENDING)
                        if review.review_type == REVIEW_TYPE and review.trade_date == target)
        snapshot = None
        zero_refunds = ()
        source_error = ""
        if history:
            try:
                self.qualified_batch(history[0]["observation_batch_id"], target=target)
                snapshot = OperationalSummaryRepository(self.runtime).get_order_snapshot(history[0]["observation_batch_id"])
                with closing(self.runtime.connect_read()) as connection:
                    metadata = json.loads(connection.execute("SELECT requested_range_json FROM order_observation_batches WHERE observation_batch_id=?",
                                          (history[0]["observation_batch_id"],)).fetchone()[0])
                zero_refunds = zero_refund_items_from_metadata(metadata)
            except (ValueError, TypeError, KeyError):
                source_error = "历史来源当前无法通过校验，请管理员维护；不自动重扫。"
        return {"target": target, "history": history, "runs": runs,
                "trading_status": trading_status(MAYI_HUATUAN_PLATFORM, target),
                "results": {parent.run_id: self.closing_result(parent, payload, work)
                            for parent, payload, work in runs}, "active": active, "reviews": reviews,
                "snapshot": snapshot, "zero_refund_items": zero_refunds, "source_error": source_error, "host_paused": self.host_paused(),
                "auto_enabled": self.automation.get_job(CLOSING_JOB_ID).enabled}
