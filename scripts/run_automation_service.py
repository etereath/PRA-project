from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.repositories.automation_repository import AutomationRepository  # noqa: E402
from app.repositories.sqlite_connection import (  # noqa: E402
    SQLiteConnectionConfig,
)
from app.repositories.sqlite_runtime_repository import (  # noqa: E402
    SQLiteRuntimeRepository,
)
from app.runtime_schema import LATEST_RUNTIME_SCHEMA_VERSION  # noqa: E402
from app.services.automation import (  # noqa: E402
    AutomationHeartbeatStore,
    AutomationService,
    FULL_MARKET_SCAN,
    PRE_CUTOFF_FULL_SCAN,
    ensure_default_automation_jobs,
    safe_automation_error_message,
)
from app.services.incident_automation import (  # noqa: E402
    build_incident_notification_handlers,
    ensure_incident_notification_automation_job,
)
from app.services.maintenance_automation import (  # noqa: E402
    build_maintenance_handlers,
    ensure_release_backup_automation_job,
)
from app.services.listing_automation_runtime import (  # noqa: E402
    build_listing_read_only_handlers,
)
from app.services.operational_time import (  # noqa: E402
    OperationalTimeService,
)
from app.services.operations_automation import (  # noqa: E402
    build_operations_control_handlers,
)
from app.services.order_automation_runtime import (  # noqa: E402
    build_order_read_only_handlers,
)
from app.services.runtime import DEFAULT_RUNTIME_DB  # noqa: E402
from app.services.settlement_automation import (  # noqa: E402
    build_sales_settlement_handlers,
)
from app.services.shadowbot_worker_recovery import (  # noqa: E402
    build_worker_recovery_coordinator_from_environment,
)
from scripts.release_backup import create_backup, verify_backup  # noqa: E402

DEFAULT_HEARTBEAT_PATH = Path("data/runtime/automation_service/heartbeat.json")
DEFAULT_SHADOWBOT_QUEUE_DIR = Path(
    os.environ.get(
        "SHADOWBOT_QUEUE_DIR",
        "data/runtime/shadowbot_queue",
    )
)
DEFAULT_PLATFORM_MAPPINGS = PROJECT_ROOT / "data" / "samples" / "platform_mappings.xlsx"
DEFAULT_PRODUCTS = PROJECT_ROOT / "data" / "samples" / "products.xlsx"
DEFAULT_PRICE_RULES = PROJECT_ROOT / "data" / "samples" / "price_rules.xlsx"
DEFAULT_LISTING_RULES = PROJECT_ROOT / "data" / "samples" / "listing_rules.xlsx"
DEFAULT_LISTING_LOCATOR = (
    PROJECT_ROOT / "shadowbot" / "test2" / "product_identity_mapping.json"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the independent PRA Automation scheduler and leased "
            "application-service dispatcher."
        )
    )
    parser.add_argument(
        "--runtime-db",
        type=Path,
        default=DEFAULT_RUNTIME_DB,
    )
    parser.add_argument(
        "--platform-name",
        default="蚂蚁花团供应商",
    )
    parser.add_argument(
        "--account-id",
        default=os.environ.get("PRA_ACCOUNT_ID", ""),
        help="Configured target account for account-scoped Product Mapping reads.",
    )
    parser.add_argument(
        "--heartbeat",
        type=Path,
        default=DEFAULT_HEARTBEAT_PATH,
    )
    parser.add_argument("--poll-seconds", type=float, default=5.0)
    parser.add_argument("--windows-uia-read-only", action="store_true",
                        help="Use the Owner-approved standalone Windows UIA reader in the F1/F2 host.")
    parser.add_argument("--uia-credential-config", type=Path,
                        help="Private existing employee credential configuration; never log its contents.")
    parser.add_argument("--stop-file", type=Path,
                        help="Stop the read-only host at a completed cycle boundary when this file exists.")
    parser.add_argument("--stop-at", type=_parse_stop_at,
                        help="Absolute timezone-aware deadline for the standalone read-only host.")
    parser.add_argument("--sky-stdio-read-only", action="store_true",
                        help="Connect the existing host to a node_repl-owned public Sky port.")
    parser.add_argument("--enable-uia-listing-read-only", action="store_true",
                        help="Register UIA Light Scan and hourly complete listing scans in the F1/F2 host.")
    parser.add_argument("--miniprogram-uri-file", type=Path,
                        help="Optional local UTF-8 business URI file; never log its contents.")
    parser.add_argument("--lease-seconds", type=int, default=60)
    parser.add_argument("--max-runs-per-cycle", type=int, default=8)
    parser.add_argument("--max-windows-per-job", type=int, default=16)
    parser.add_argument(
        "--enable-order-read-only",
        action="store_true",
        help=(
            "Register only FULL_MARKET_SCAN order dispatch and ORDER_SCAN "
            "READ_ONLY handlers; no platform-write handler is registered."
        ),
    )
    parser.add_argument(
        "--enable-listing-read-only",
        action="store_true",
        help=(
            "Register full-scan listing child dispatch and the existing "
            "SYNC_STATUS READ_ONLY handler; no platform-write handler is "
            "registered."
        ),
    )
    parser.add_argument(
        "--enable-incident-monitoring",
        action="store_true",
        help=(
            "Register the read-only Incident notification/reminder maintenance "
            "handler; it never registers a platform-write handler."
        ),
    )
    parser.add_argument(
        "--enable-worker-recovery",
        action="store_true",
        help=(
            "Attach the fail-closed ShadowBot host recovery coordinator to "
            "Incident monitoring. Real host actions additionally require "
            "PRA_ENABLE_SHADOWBOT_HOST_RECOVERY=true and a reviewed helper."
        ),
    )
    parser.add_argument(
        "--shadowbot-queue-dir",
        type=Path,
        default=DEFAULT_SHADOWBOT_QUEUE_DIR,
    )
    parser.add_argument(
        "--listing-locator",
        type=Path,
        default=DEFAULT_LISTING_LOCATOR,
        help=(
            "ShadowBot SYNC_STATUS locator artifact path. DB authority "
            "materializes a generation-bound JSON locator at this path."
        ),
    )
    parser.add_argument(
        "--enable-release-backup",
        action="store_true",
        help=(
            "Register the fixed manual-only release backup handler. "
            "It never accepts a script, path, or command from a Web request."
        ),
    )
    parser.add_argument("--release-wheel", type=Path)
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument(
        "--platform-mappings",
        type=Path,
        default=DEFAULT_PLATFORM_MAPPINGS,
    )
    parser.add_argument("--products", type=Path, default=DEFAULT_PRODUCTS)
    parser.add_argument("--price-rules", type=Path, default=DEFAULT_PRICE_RULES)
    parser.add_argument("--listing-rules", type=Path, default=DEFAULT_LISTING_RULES)
    parser.add_argument(
        "--order-timeout-seconds",
        type=float,
        default=330.0,
    )
    parser.add_argument("--once", action="store_true")
    return parser


class ProcessFileLock:
    """Cross-platform non-blocking single-process lock for one service."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._stream = None

    def __enter__(self) -> "ProcessFileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self._stream.seek(0)
                if self._stream.read(1) == b"":
                    self._stream.write(b"0")
                    self._stream.flush()
                self._stream.seek(0)
                msvcrt.locking(self._stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(
                    self._stream.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )
        except OSError:
            self._stream.close()
            self._stream = None
            raise RuntimeError("Automation Service 已有实例持有单实例锁。") from None
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._stream is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._stream.seek(0)
                msvcrt.locking(self._stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
        finally:
            self._stream.close()
            self._stream = None


def automation_service_lock_path(runtime_db: Path) -> Path:
    """Derive one lock identity from the normalized Runtime database path."""

    resolved = Path(runtime_db).resolve()
    normalized = os.path.normcase(str(resolved))
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return resolved.parent / f".automation-service-{digest}.lock"


def _parse_stop_at(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.utcoffset() is None:
            raise ValueError("timezone required")
        return result.astimezone(timezone.utc)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--stop-at requires an ISO timestamp with timezone") from exc


def main(*, current_sales_reader=None, clock=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    args = build_parser().parse_args()
    from app.services.current_sales_recovery import current_sales_cadence_from_environment, runtime_sales_cadence

    cadence = runtime_sales_cadence(SQLiteRuntimeRepository(args.runtime_db), current_sales_cadence_from_environment())
    if args.enable_uia_listing_read_only and cadence is None:
        raise ValueError("UIA list scans require the F1/F2 cadence composition")
    if args.sky_stdio_read_only:
        if current_sales_reader is not None or not args.windows_uia_read_only:
            raise ValueError("Sky stdio requires the fixed Windows UIA composition")
        from app.adapters.mayi_huatuan_sky_stdio import SkyStdioPort
        from app.adapters.mayi_huatuan_windows_uia import build_windows_order_reader
        current_sales_reader = build_windows_order_reader(sky_port=SkyStdioPort())
    if args.miniprogram_uri_file is not None and not args.windows_uia_read_only:
        raise ValueError("--miniprogram-uri-file requires --windows-uia-read-only")
    if args.uia_credential_config is not None and (not args.windows_uia_read_only or args.sky_stdio_read_only):
        raise ValueError("--uia-credential-config requires the standalone Windows UIA composition")
    if args.stop_at is not None and (not args.windows_uia_read_only or args.sky_stdio_read_only or cadence is None):
        raise ValueError("--stop-at requires the standalone F1/F2 read-only composition")
    if args.windows_uia_read_only and not args.sky_stdio_read_only:
        if cadence is None or current_sales_reader is not None or args.platform_name != "蚂蚁花团供应商" or any((
            args.enable_order_read_only, args.enable_listing_read_only,
            args.enable_incident_monitoring, args.enable_worker_recovery, args.enable_release_backup,
        )):
            raise ValueError("Windows UIA requires the isolated F1/F2 read-only composition")
        from app.adapters.mayi_huatuan_windows_uia import build_windows_order_reader
        current_sales_reader = build_windows_order_reader(uri_file=args.miniprogram_uri_file, native=True,
                                                          credential_config=args.uia_credential_config,
                                                          max_seconds=min(300, args.order_timeout_seconds),
                                                          absolute_deadline=args.stop_at)
    closing_opt_in = os.environ.get("PRA_ENABLE_DAILY_CLOSING", "").strip()
    if closing_opt_in not in {"", "0", "1"}:
        raise ValueError("PRA_ENABLE_DAILY_CLOSING must be 0 or 1")
    if closing_opt_in == "1" and cadence is None:
        raise ValueError("Daily Closing requires the isolated current-sales cadence composition")
    if args.poll_seconds < 0.2:
        raise ValueError("--poll-seconds 必须不小于 0.2。")
    if args.lease_seconds < 1:
        raise ValueError("--lease-seconds 必须为正整数。")
    if args.order_timeout_seconds <= 0:
        raise ValueError("--order-timeout-seconds 必须为正数。")
    if args.enable_worker_recovery and not args.enable_incident_monitoring:
        raise ValueError(
            "--enable-worker-recovery 要求同时启用 --enable-incident-monitoring。"
        )
    if args.enable_release_backup and (
        args.release_wheel is None or args.backup_dir is None
    ):
        raise ValueError(
            "--enable-release-backup 要求同时提供 --release-wheel 和 --backup-dir。"
        )

    if cadence is not None:
        return _run_current_sales_host(args, cadence=cadence, reader=current_sales_reader, clock=clock)

    heartbeat = AutomationHeartbeatStore(args.heartbeat)
    lock_path = automation_service_lock_path(args.runtime_db)
    service_instance_id = f"automation-service-{uuid4().hex}"
    lock_acquired = False
    try:
        with ProcessFileLock(lock_path):
            lock_acquired = True
            runtime_repository = SQLiteRuntimeRepository(
                args.runtime_db,
                connection_config=SQLiteConnectionConfig.from_environment(
                    purpose="background"
                ),
            )
            runtime_repository.init_schema()
            schema_health = runtime_repository.check_schema_health()
            if (
                not schema_health.ok
                or schema_health.actual_version != LATEST_RUNTIME_SCHEMA_VERSION
            ):
                raise RuntimeError(
                    "Automation Service 要求健康的 Runtime Schema "
                    f"v{LATEST_RUNTIME_SCHEMA_VERSION}。"
                )
            repository = AutomationRepository(runtime_repository)
            from app.services.current_sales_recovery import RECOVERY_JOB_ID, ORDER_JOB_ID
            from app.services.daily_closing import CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID
            if any(job.job_id in {RECOVERY_JOB_ID, ORDER_JOB_ID, CLOSING_JOB_ID, CLOSING_ORDER_JOB_ID}
                   for job in repository.list_jobs()):
                raise RuntimeError("Isolated current-sales/Closing Runtime cannot load legacy settlement handlers")
            ensure_default_automation_jobs(
                repository,
                platform_name=args.platform_name,
                now=datetime.now(timezone.utc),
            )
            if args.enable_incident_monitoring:
                ensure_incident_notification_automation_job(
                    repository,
                    platform_name=args.platform_name,
                    now=datetime.now(timezone.utc),
                )
            if args.enable_release_backup:
                ensure_release_backup_automation_job(
                    repository,
                    platform_name=args.platform_name,
                    now=datetime.now(timezone.utc),
                )
            operational_time = OperationalTimeService(
                policies=repository.load_operational_time_policies()
            )
            handlers = dict(
                build_sales_settlement_handlers(
                    runtime_repository=runtime_repository,
                    platform_name=args.platform_name,
                )
            )
            handlers.update(
                build_operations_control_handlers(
                    runtime_repository=runtime_repository,
                    products_path=args.products,
                    price_rules_path=args.price_rules,
                    listing_rules_path=args.listing_rules,
                )
            )
            if args.enable_order_read_only:
                handlers.update(
                    build_order_read_only_handlers(
                        runtime_repository=runtime_repository,
                        queue_dir=args.shadowbot_queue_dir,
                        mapping_workbook=args.platform_mappings,
                        configured_account_id=args.account_id,
                        operational_time=operational_time,
                        timeout_seconds=args.order_timeout_seconds,
                    )
                )
            if args.enable_listing_read_only:
                handlers.update(
                    build_listing_read_only_handlers(
                        runtime_repository=runtime_repository,
                        queue_dir=args.shadowbot_queue_dir,
                        locator_path=args.listing_locator,
                        configured_account_id=args.account_id,
                        platform_mappings_workbook=args.platform_mappings,
                        full_market_parent_handler=handlers.get(
                            FULL_MARKET_SCAN
                        ),
                        pre_cutoff_parent_handler=handlers.get(
                            PRE_CUTOFF_FULL_SCAN
                        ),
                        timeout_seconds=args.order_timeout_seconds,
                    )
                )
            if args.enable_incident_monitoring:
                worker_recovery = (
                    build_worker_recovery_coordinator_from_environment(
                        runtime_repository,
                        queue_dir=args.shadowbot_queue_dir,
                    )
                    if args.enable_worker_recovery
                    else None
                )
                handlers.update(
                    build_incident_notification_handlers(
                        runtime_repository=runtime_repository,
                        worker_recovery=worker_recovery,
                    )
                )
            if args.enable_release_backup:
                release_wheel = args.release_wheel.resolve(strict=True)
                backup_dir = args.backup_dir.resolve(strict=False)

                def execute_release_backup(backup_id: str) -> dict[str, object]:
                    target = backup_dir / backup_id
                    created = False
                    if target.is_dir():
                        manifest = verify_backup(target)
                    else:
                        created_path = create_backup(
                            runtime_db=args.runtime_db,
                            backup_dir=backup_dir,
                            wheel_path=release_wheel,
                            input_specs=(
                                ("products.xlsx", args.products),
                                ("price_rules.xlsx", args.price_rules),
                                ("listing_rules.xlsx", args.listing_rules),
                                ("platform_mappings.xlsx", args.platform_mappings),
                            ),
                            git_root=PROJECT_ROOT,
                            backup_id=backup_id,
                        )
                        manifest = verify_backup(created_path)
                        created = True
                    return {
                        "backup_id": str(manifest.get("backup_id") or ""),
                        "verified": True,
                        "created": created,
                    }

                handlers.update(
                    build_maintenance_handlers(
                        release_backup_executor=execute_release_backup,
                    )
                )
            service = AutomationService(
                repository,
                handlers=handlers,
                owner_token=service_instance_id,
                lease_seconds=args.lease_seconds,
                max_runs_per_cycle=args.max_runs_per_cycle,
                max_windows_per_job=args.max_windows_per_job,
            )
            while True:
                cycle_started_at = datetime.now(timezone.utc)
                cycle = service.run_cycle()
                health = repository.health_snapshot(now=datetime.now(timezone.utc))
                payload = {
                    "schema_version": "automation-heartbeat-1.0",
                    "status": "RUNNING",
                    "mode": (
                        "ORDER_READ_ONLY_INCIDENT_AND_SETTLEMENT"
                        if args.enable_order_read_only
                        and args.enable_incident_monitoring
                        else (
                            "ORDER_READ_ONLY_AND_SETTLEMENT"
                            if args.enable_order_read_only
                            else (
                                "INCIDENT_AND_SETTLEMENT"
                                if args.enable_incident_monitoring
                                else "SETTLEMENT_ONLY"
                            )
                        )
                    ),
                    "registered_job_types": sorted(handlers),
                    "platform_write_handlers_registered": False,
                    "worker_recovery_handler_registered": bool(
                        args.enable_worker_recovery
                    ),
                    "release_backup_handler_registered": bool(
                        args.enable_release_backup
                    ),
                    "shadowbot_host_recovery_enabled": (
                        os.environ.get(
                            "PRA_ENABLE_SHADOWBOT_HOST_RECOVERY",
                            "",
                        )
                        .strip()
                        .lower()
                        in {"1", "true", "yes"}
                    ),
                    "service_instance_id": service_instance_id,
                    "cycle_started_at": cycle_started_at.isoformat(),
                    "last_cycle_at": datetime.now(timezone.utc).isoformat(),
                    "scheduled_run_count": len(cycle.scheduled.created_run_ids),
                    "missed_run_count": len(cycle.scheduled.missed_run_ids),
                    "merged_run_count": len(cycle.scheduled.merged_run_ids),
                    "truncated_window_count": (cycle.scheduled.truncated_window_count),
                    "claimed_run_count": len(cycle.claimed_run_ids),
                    "completed_run_count": len(cycle.completed_run_ids),
                    "blocked_reason": cycle.blocked_reason,
                    "errors": list(cycle.errors),
                    "runtime_health": health,
                }
                heartbeat.write(payload)
                print(
                    json.dumps(
                        payload,
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    flush=True,
                )
                if args.once:
                    heartbeat.write(
                        {
                            **payload,
                            "status": "STOPPED",
                            "stopped_at": datetime.now(timezone.utc).isoformat(),
                            "reason": "ONCE_COMPLETED",
                        }
                    )
                    return 0
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        if lock_acquired:
            heartbeat.write(
                {
                    "schema_version": "automation-heartbeat-1.0",
                    "status": "STOPPED",
                    "service_instance_id": service_instance_id,
                    "stopped_at": datetime.now(timezone.utc).isoformat(),
                    "reason": "KEYBOARD_INTERRUPT",
                }
            )
        return 0
    except Exception as exc:
        safe_message = safe_automation_error_message(exc)
        failure_payload = {
            "schema_version": "automation-heartbeat-1.0",
            "status": "FAILED",
            "service_instance_id": service_instance_id,
            "stopped_at": datetime.now(timezone.utc).isoformat(),
            "reason": "AUTOMATION_SERVICE_FAILED",
            "error_code": "AUTOMATION_SERVICE_FAILED",
            "error_type": type(exc).__name__,
            "error_message": safe_message,
        }
        if lock_acquired:
            try:
                heartbeat.write(failure_payload)
            except Exception:
                pass
        print(
            json.dumps(failure_payload, ensure_ascii=False, sort_keys=True),
            flush=True,
        )
        return 2


def _run_current_sales_host(args, *, cadence, reader, clock=None) -> int:
    """Isolated F1 composition under the existing Automation process lock.

    A qualified reader is supplied by the trusted local composition or the fixed
    Windows UIA opt-in, never by an HTTP payload or an arbitrary module path.
    Missing readers and incompatible compositions fail before opening Runtime.
    """
    from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
    from app.adapters.mayi_huatuan_uia import uia_utc_now
    from app.services.current_sales_recovery import (
        CurrentSalesRecoveryService, current_sales_recovery_jobs,
    )
    from app.services.runtime_master_data import RuntimeMasterDataProvider

    if reader is None or not callable(getattr(reader, "read_orders_read_only", None)):
        raise ValueError("F1 requires a qualified read-only reader from the local composition")
    if args.enable_uia_listing_read_only and (not callable(getattr(reader, "read_light_scan_read_only", None))
                                             or not callable(getattr(reader, "read_listing_status_read_only", None))):
        raise ValueError("UIA listing composition requires the shared list Readers")
    if args.platform_name != MAYI_HUATUAN_PLATFORM or any((
        args.enable_order_read_only, args.enable_listing_read_only,
        args.enable_incident_monitoring, args.enable_worker_recovery, args.enable_release_backup,
    )):
        raise ValueError("F1 current sales cannot mix legacy Automation handlers")
    clock = clock or uia_utc_now
    instance = f"current-sales-{uuid4().hex}"
    heartbeat = AutomationHeartbeatStore(args.heartbeat)
    acquired = False
    try:
        with ProcessFileLock(automation_service_lock_path(args.runtime_db)):
            acquired = True
            runtime = SQLiteRuntimeRepository(
                args.runtime_db,
                connection_config=SQLiteConnectionConfig.from_environment(purpose="background"),
            )
            runtime.init_schema()
            schema = runtime.check_schema_health()
            if not schema.ok or schema.actual_version != LATEST_RUNTIME_SCHEMA_VERSION:
                raise RuntimeError("F1 requires a healthy current Runtime schema")
            repository = AutomationRepository(runtime)
            from app.services.daily_closing import closing_jobs
            from app.services.uia_listing_runtime import uia_listing_jobs
            existing = {job.job_id: job for job in repository.list_jobs()}
            expected_ids = {job.job_id for job in (*current_sales_recovery_jobs(enabled=True), *closing_jobs(), *uia_listing_jobs())}
            from app.services.daily_closing import REVIEW_MAINTENANCE_JOB, first_inventory_closing_date
            with closing(runtime.connect_read()) as connection:
                if first_inventory_closing_date(connection):
                    expected_ids.add(REVIEW_MAINTENANCE_JOB)
            if any(job.enabled and job.job_id not in expected_ids for job in existing.values()):
                raise ValueError("Active legacy jobs must be retired before F1/F2 composition")
            for job in current_sales_recovery_jobs(enabled=True):
                if job.job_id not in existing:
                    repository.upsert_job(job, now=clock())
                else:
                    repository.validate_job_static_identity(job)
            service = CurrentSalesRecoveryService(runtime, expected_cadence=cadence)
            from app.services.daily_closing import DailyClosingService
            if os.environ.get("PRA_ENABLE_DAILY_CLOSING", "").strip() == "1":
                DailyClosingService(runtime).install_jobs(now=clock())
            from app.services.uia_listing_runtime import UiaListingHandlers, uia_listing_jobs
            if args.enable_uia_listing_read_only:
                actual = {job.job_id: job for job in repository.list_jobs()}
                for job in uia_listing_jobs():
                    if job.job_id not in actual:
                        repository.upsert_job(job, now=clock())
                    else:
                        repository.validate_job_static_identity(job)
            service.configured_job()
            closing_configured = DailyClosingService(runtime).configured()
            def stop_reason():
                deadline = getattr(args, "stop_at", None)
                if deadline is not None and clock() >= deadline:
                    return "STOP_DEADLINE"
                if args.stop_file is not None and args.stop_file.is_file():
                    return "STOP_REQUEST"
                return getattr(reader, "stop_reason", "")

            master_data = RuntimeMasterDataProvider(
                runtime, configured_account_id=args.account_id,
                products_workbook=args.products, platform_mappings_workbook=args.platform_mappings,
            )
            uia_listing = (UiaListingHandlers(runtime, reader, master_data, args.listing_locator)
                           if args.enable_uia_listing_read_only else None)
            while True:
                reason = stop_reason()
                if reason:
                    heartbeat.write({"schema_version": "automation-heartbeat-1.0", "status": "STOPPED",
                                     "mode": "CURRENT_SALES_READ_ONLY", "service_instance_id": instance,
                                     "reason": reason, "stopped_at": clock().isoformat()})
                    return 0 if reason in {"STOP_DEADLINE", "STOP_REQUEST"} else 2
                cycle = service.run_cycle(
                    reader=reader, mappings_provider=lambda: master_data.snapshot().mappings,
                    clock=clock, owner_token=instance,
                    regular_observation=True,
                    uia_listing=uia_listing,
                    notification_channel=os.environ.get("DEFAULT_NOTIFICATION_CHANNEL", "feishu"),
                    should_stop=lambda: bool(stop_reason()),
                )
                payload = {
                    "schema_version": "automation-heartbeat-1.0", "status": "RUNNING",
                    "mode": "CURRENT_SALES_AND_CLOSING_READ_ONLY" if closing_configured else "CURRENT_SALES_READ_ONLY", "service_instance_id": instance,
                    "last_cycle_at": clock().isoformat(), "expected_cadence_seconds": cadence.total_seconds(),
                    "platform_write_handlers_registered": False,
                    "registered_job_types": (["FULL_MARKET_SCAN", "ORDER_SCAN", "ONLINE_PULSE", "LISTING_STATUS_SCAN"]
                                              if uia_listing else ["FULL_MARKET_SCAN", "ORDER_SCAN"]),
                    "completed_run_count": len(cycle.completed_run_ids),
                    "blocked_reason": cycle.blocked_reason, "errors": list(cycle.errors),
                }
                heartbeat.write(payload)
                print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)
                if args.once:
                    heartbeat.write({**payload, "status": "STOPPED", "reason": "ONCE_COMPLETED"})
                    return 0
                reason = stop_reason()
                if reason:
                    heartbeat.write({**payload, "status": "STOPPED", "reason": reason})
                    return 0 if reason in {"STOP_DEADLINE", "STOP_REQUEST"} else 2
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        if acquired:
            heartbeat.write({"status": "STOPPED", "mode": "CURRENT_SALES_READ_ONLY",
                             "reason": "KEYBOARD_INTERRUPT", "stopped_at": clock().isoformat()})
        return 0
    except Exception as exc:
        # Do not replace the running owner's heartbeat if lock acquisition failed.
        failure = {"status": "FAILED", "mode": "CURRENT_SALES_READ_ONLY",
                   "service_instance_id": instance, "stopped_at": clock().isoformat(),
                   "error_code": "CURRENT_SALES_HOST_FAILED", "error_type": type(exc).__name__}
        if acquired:
            heartbeat.write(failure)
        print(json.dumps(failure, ensure_ascii=False, sort_keys=True), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
