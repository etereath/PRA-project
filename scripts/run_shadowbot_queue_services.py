from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

try:
    import msvcrt
except ImportError:  # pragma: no cover - Linux Core only imports coordinator helpers
    msvcrt = None  # type: ignore[assignment]

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.exceptions import NotificationDeliveryError, ValidationError  # noqa: E402
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository  # noqa: E402
from app.services.automation import AutomationHeartbeatStore  # noqa: E402
from app.services.notification_outbox import (  # noqa: E402
    NotificationOutboxWorker,
    is_test_notification_channel,
)
from app.services.runtime import DEFAULT_RUNTIME_DB, ReviewTaskService  # noqa: E402
from app.services.shadowbot_executor import (  # noqa: E402
    build_shadowbot_task_runner_from_environment,
)
from app.services.shadowbot_product_read import (  # noqa: E402
    DEFAULT_INVENTORY_PRODUCTS_PATH,
)
from app.services.shadowbot_queue import (  # noqa: E402
    ShadowBotLoginVerificationMonitor,
    ShadowBotQueuePaths,
    ShadowBotQueueWatchdog,
    ShadowBotResultImporter,
)
from app.services.task_execution_coordinator import TaskExecutionCoordinator  # noqa: E402
from app.services.execution_authorization import (  # noqa: E402
    ExecutionAuthorizationApplicationService, executor_kind_from_environment,
)
from app.operations_web.auth import PrincipalCapabilityBackend  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run ShadowBot result importer and queue watchdog")
    parser.add_argument("--runtime-db", type=Path, default=Path(os.environ.get('PRA_RUNTIME_DB') or DEFAULT_RUNTIME_DB))
    parser.add_argument("--products", type=Path, default=Path(os.environ.get('PRA_PRODUCTS_WORKBOOK') or DEFAULT_INVENTORY_PRODUCTS_PATH))
    parser.add_argument("--account-id", default=os.environ.get("PRA_ACCOUNT_ID", ""))
    parser.add_argument("--queue-dir", type=Path, default=None)
    parser.add_argument("--poll-seconds", type=float, default=3.0)
    parser.add_argument("--stale-seconds", type=int, default=30)
    parser.add_argument("--heartbeat", type=Path, default=None)
    parser.add_argument("--once", action="store_true")
    return parser


def run_cycle(
    importer: ShadowBotResultImporter,
    watchdog: ShadowBotQueueWatchdog,
    login_monitor: ShadowBotLoginVerificationMonitor | None = None,
    notification_worker: NotificationOutboxWorker | None = None,
    review_service: ReviewTaskService | None = None,
    coordinator: TaskExecutionCoordinator | None = None,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    if login_monitor is not None:
        try:
            events.extend(login_monitor.inspect())
        except (OSError, ValidationError, ValueError, json.JSONDecodeError) as exc:
            events.append(
                {
                    "status": "RETRY_PENDING",
                    "error_code": "LOGIN_VERIFICATION_MONITOR_FAILED",
                    "error_message": str(exc),
                }
            )
    events.extend(importer.import_available())
    try:
        events.extend(watchdog.inspect())
    except (OSError, ValidationError, ValueError, json.JSONDecodeError) as exc:
        events.append(
            {
                "status": "RETRY_PENDING",
                "error_code": "WATCHDOG_INSPECTION_FAILED",
                "error_message": str(exc),
            }
        )
    if review_service is not None:
        try:
            reminder_summary = review_service.renew_overdue_manual_reviews()
            if reminder_summary.renewed_review_tasks:
                events.append(
                    {
                        "status": "REVIEW_REMINDERS_RENEWED",
                        "scanned_review_tasks": (
                            reminder_summary.scanned_review_tasks
                        ),
                        "renewed_review_tasks": (
                            reminder_summary.renewed_review_tasks
                        ),
                        "notification_logs_created": (
                            reminder_summary.notification_logs_created
                        ),
                    }
                )
            for error in reminder_summary.errors or []:
                events.append(
                    {
                        "status": "RETRY_PENDING",
                        "error_code": "REVIEW_REMINDER_FAILED",
                        "error_message": error,
                    }
                )
        except (OSError, ValueError) as exc:
            events.append(
                {
                    "status": "RETRY_PENDING",
                    "error_code": "REVIEW_REMINDER_SCAN_FAILED",
                    "error_message": str(exc),
                }
            )
    if notification_worker is not None:
        try:
            recovered = notification_worker.run_watchdog()
            if recovered:
                events.append(
                    {
                        "status": "NOTIFICATION_LEASES_RECOVERED",
                        "recovered_count": len(recovered),
                    }
                )
            for _ in range(10):
                delivered = notification_worker.run_once()
                if delivered is None:
                    break
                events.append(
                    {
                        "status": "NOTIFICATION_DELIVERED",
                        "notification_id": delivered.notification_id,
                        "delivery_status": delivered.status,
                        "channel": delivered.channel,
                    }
                )
        except (NotificationDeliveryError, OSError, ValueError) as exc:
            events.append(
                {
                    "status": "RETRY_PENDING",
                    "error_code": "NOTIFICATION_WORKER_FAILED",
                    "error_message": str(exc),
                }
            )
    if coordinator is not None:
        try:
            events.extend(coordinator.run_cycle())
        except sqlite3.DatabaseError:
            raise
        except Exception:
            events.append({'status': 'RETRY_PENDING', 'error_code': 'COORDINATOR_FAILED'})
    return events


def resolve_execution_profile(environ: Mapping[str, str] | None = None) -> str:
    """Resolve PRA_ENV with fail-closed validation on invalid explicit values."""
    source = os.environ if environ is None else environ
    raw_profile = source.get("PRA_ENV")
    if raw_profile is None:
        return "production"
    profile = raw_profile.strip().lower()
    if profile not in {"development", "production"}:
        raise ValueError(
            "PRA_ENV 必须为 development 或 production（未设置时默认 production），"
            f"当前值无效：{raw_profile!r}"
        )
    return profile


def build_execution_coordinator(
    repository, importer, *, products, queue_dir, configured_account_id=""
):
    """Use the same fixed workbook/identity settings as Operations Web."""
    from app.services.current_sales_recovery import current_sales_cadence_from_environment, runtime_sales_cadence
    profile = resolve_execution_profile()
    service = ExecutionAuthorizationApplicationService(
        repository, authorization=PrincipalCapabilityBackend(),
        products_workbook=products,
        platform_mappings_workbook=Path(os.environ.get('PRA_PLATFORM_MAPPINGS_WORKBOOK')
                                       or PROJECT_ROOT / 'data/samples/platform_mappings.xlsx'),
        shadowbot_identity_mapping=Path(os.environ.get('PRA_SHADOWBOT_IDENTITY_MAPPING')
                                       or PROJECT_ROOT / 'shadowbot/test2/product_identity_mapping.json'),
        queue_root=queue_dir, applet_uri=os.environ.get('SHADOWBOT_APPLET_URI', ''),
        executor_kind=executor_kind_from_environment(os.environ),
        execution_profile=profile,
        configured_account_id=configured_account_id,
        current_sales_expected_cadence=runtime_sales_cadence(repository, current_sales_cadence_from_environment()),
    )
    return TaskExecutionCoordinator(service, executor=importer.executor)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    args = build_parser().parse_args()
    try:
        resolve_execution_profile()
        executor_kind_from_environment(os.environ)
    except ValueError as exc:
        print(
            json.dumps(
                {
                    "status": "CONFIGURATION_ERROR",
                    "error_code": "INVALID_EXECUTOR_KIND" if str(exc) == "INVALID_EXECUTOR_KIND" else "INVALID_PRA_ENV",
                    "error_message": str(exc),
                },
                ensure_ascii=False,
            )
        )
        return 2
    queue_dir = args.queue_dir or Path(
        os.environ.get("SHADOWBOT_QUEUE_DIR")
        or os.environ.get("SHADOWBOT_REQUEST_DIR")
        or "data/runtime/shadowbot_queue"
    )
    os.environ["SHADOWBOT_QUEUE_DIR"] = str(queue_dir)
    # --queue-dir is an explicit process boundary.  Keep the legacy alias in
    # lockstep so Executor-created RECONCILE requests cannot land elsewhere.
    os.environ["SHADOWBOT_REQUEST_DIR"] = str(queue_dir)
    paths = ShadowBotQueuePaths(queue_dir)
    paths.ensure()
    lock_path = paths.control / "pra_queue_services.lock"
    heartbeat = AutomationHeartbeatStore(
        args.heartbeat or paths.control / "pra_queue_services_heartbeat.json"
    )
    repository = SQLiteRuntimeRepository(args.runtime_db)
    repository.init_schema()
    review_service = ReviewTaskService(repository)
    notification_channel = os.environ.get(
        "DEFAULT_NOTIFICATION_CHANNEL", ""
    ).strip().lower()
    notification_worker = None
    if notification_channel:
        allow_test_channels = (
            os.environ.get("DEV_MODE", "false").strip().lower() == "true"
        )
        if (
            is_test_notification_channel(notification_channel)
            and not allow_test_channels
        ):
            print(
                json.dumps(
                    {
                        "status": "CONFIGURATION_ERROR",
                        "error_code": "TEST_NOTIFICATION_CHANNEL_DISABLED",
                        "channel": notification_channel,
                    },
                    ensure_ascii=False,
                )
            )
            return 2
        notification_worker = NotificationOutboxWorker.for_channel(
            repository,
            notification_channel,
            allow_test_channels=allow_test_channels,
        )
    runner = build_shadowbot_task_runner_from_environment()
    importer = ShadowBotResultImporter(
        repository,
        runner,
        queue_dir,
        inventory_products_path=args.products,
    )
    coordinator = build_execution_coordinator(
        repository,
        importer,
        products=args.products,
        queue_dir=queue_dir,
        configured_account_id=args.account_id,
    )
    login_monitor = ShadowBotLoginVerificationMonitor(repository, runner, queue_dir)
    watchdog = ShadowBotQueueWatchdog(
        queue_dir,
        stale_seconds=args.stale_seconds,
        repository=repository,
    )
    if msvcrt is None:
        raise RuntimeError("ShadowBot queue services process lock requires Windows (msvcrt).")
    with lock_path.open("a+b") as lock_file:
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print(json.dumps({"status": "ALREADY_RUNNING", "lock_path": str(lock_path)}, ensure_ascii=False))
            return 2
        started_at = datetime.now(UTC)
        cycle_count = 0
        try:
            while True:
                heartbeat.write(
                    _service_heartbeat_payload(
                        status="RUNNING",
                        started_at=started_at,
                        cycle_count=cycle_count,
                        notification_worker_enabled=notification_worker is not None,
                        notification_channel=notification_channel,
                    )
                )
                events = run_cycle(
                    importer,
                    watchdog,
                    login_monitor,
                    notification_worker,
                    review_service,
                    coordinator,
                )
                cycle_count += 1
                for event in events:
                    print(json.dumps(event, ensure_ascii=False, sort_keys=True, default=str), flush=True)
                heartbeat.write(
                    _service_heartbeat_payload(
                        status="RUNNING",
                        started_at=started_at,
                        cycle_count=cycle_count,
                        last_event_count=len(events),
                        notification_worker_enabled=notification_worker is not None,
                        notification_channel=notification_channel,
                    )
                )
                if args.once:
                    heartbeat.write(
                        _service_heartbeat_payload(
                            status="STOPPED",
                            started_at=started_at,
                            cycle_count=cycle_count,
                            last_event_count=len(events),
                            reason="once_complete",
                            notification_worker_enabled=notification_worker is not None,
                            notification_channel=notification_channel,
                        )
                    )
                    return 0
                time.sleep(max(args.poll_seconds, 0.2))
        except KeyboardInterrupt:
            heartbeat.write(
                _service_heartbeat_payload(
                    status="STOPPED",
                    started_at=started_at,
                    cycle_count=cycle_count,
                    reason="operator_interrupt",
                    notification_worker_enabled=notification_worker is not None,
                    notification_channel=notification_channel,
                )
            )
            return 130
        except Exception as exc:
            heartbeat.write(
                _service_heartbeat_payload(
                    status="FAILED",
                    started_at=started_at,
                    cycle_count=cycle_count,
                    reason=type(exc).__name__,
                    notification_worker_enabled=notification_worker is not None,
                    notification_channel=notification_channel,
                )
            )
            raise


def _service_heartbeat_payload(
    *,
    status: str,
    started_at: datetime,
    cycle_count: int,
    last_event_count: int = 0,
    reason: str = "",
    notification_worker_enabled: bool = False,
    notification_channel: str = "",
) -> dict[str, object]:
    return {
        "schema_version": "queue-services-heartbeat-1.0",
        "service": "shadowbot_queue_services",
        "status": status,
        "started_at": started_at.isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
        "cycle_count": cycle_count,
        "last_event_count": last_event_count,
        "notification_worker_enabled": notification_worker_enabled,
        "notification_channel": notification_channel,
        "components": [
            "result_importer",
            "queue_watchdog",
            "login_verification_monitor",
            "review_reminder",
            "notification_outbox",
            "task_execution_coordinator",
        ],
        "reason": reason,
    }


if __name__ == "__main__":
    raise SystemExit(main())
