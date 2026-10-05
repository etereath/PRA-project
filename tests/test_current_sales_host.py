"""Isolated host, incident/outbox handoff and the shared F1 startup setting."""

import json
import sys
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.enums import IncidentStatus
from app.operations_web.app import create_application
from app.operations_web.composition import OperationsWebSettings
from app.repositories.operational_incident_repository import (
    OperationalIncidentRepository,
)
from app.services.current_sales_recovery import (
    CurrentSalesRecoveryService,
    ConfirmedCalibrationFailure,
    HEALTH_SOURCE,
    OBSERVATION_EVENT,
    current_sales_cadence_from_environment,
)
from app.services.notification_outbox import FakeSender, NotificationOutboxService
from app.services.runtime_master_data import RuntimeMasterDataProvider
from scripts import run_automation_service as host
from scripts.run_shadowbot_queue_services import build_execution_coordinator
from tests.test_current_sales_recovery import (
    CADENCE,
    NOW,
    Reader,
    _mappings,
    _runtime,
    _recovery_web,
)


def records(runtime, table):
    with runtime.connect_read() as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM " + table)]


def assert_read_only(runtime):
    for table in (
        "tasks",
        "review_tasks",
        "shadowbot_operations",
        "inventory_transactions",
    ):
        assert not records(runtime, table)


def test_incident_failure_retry_recovery_and_outbox_replay(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader(
        ConfirmedCalibrationFailure(scope="PLATFORM", evidence_sha256="a" * 64)
    )
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: NOW,
        notification_channel="fake",
    )
    service.run_cycle(**kwargs)
    incident = OperationalIncidentRepository(runtime).list_active()[0]
    assert incident.source_type == HEALTH_SOURCE and incident.severity == "S4"
    assert not incident.blocks_finalization
    events = records(runtime, "operational_incident_events")
    notifications = records(runtime, "notification_outbox")
    assert len(events) == len(notifications) == 2
    service.run_cycle(**kwargs)
    assert records(runtime, "operational_incident_events") == events
    assert records(runtime, "notification_outbox") == notifications
    assert reader.calls == 1
    state = service.current(now=NOW)
    service.request(
        now=NOW, retry_of_run_id=service.health(state, now=NOW).recovery_run_id
    )
    reader.failure = None
    service.run_cycle(**kwargs)
    assert service.health(service.current(now=NOW), now=NOW).level == "S0"
    assert not OperationalIncidentRepository(runtime).list_active()
    assert records(runtime, "operational_incidents")[0]["incident_status"] == "RESOLVED"
    count = len(records(runtime, "notification_outbox"))
    assert count == 4
    service.sync_health_incident(
        now=NOW + timedelta(seconds=1), notification_channel="fake"
    )
    assert len(records(runtime, "notification_outbox")) == count
    # Only FakeSender is ever invoked. Real Outbox leases and delivery persist.
    sender = FakeSender()
    outbox = NotificationOutboxService(runtime)
    for _ in range(count):
        assert outbox.deliver_once(sender) is not None
    assert len(sender.calls) == count
    assert outbox.deliver_once(sender) is None
    assert_read_only(runtime)


@pytest.mark.parametrize("failure_phase", ["detection", "resolution"])
def test_event_repairs_outbox_after_exit_even_when_incident_resolved(
    tmp_path, monkeypatch, failure_phase
):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    original = NotificationOutboxService.enqueue
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: NOW,
        notification_channel="fake",
    )
    calls = 0

    def fail_at_boundary(self, **kwargs):
        nonlocal calls
        calls += 1
        if calls == (1 if failure_phase == "detection" else 2):
            raise SystemExit("synthetic exit after immutable incident event")
        return original(self, **kwargs)

    monkeypatch.setattr(NotificationOutboxService, "enqueue", fail_at_boundary)
    with pytest.raises(SystemExit, match="synthetic exit"):
        service.run_cycle(**kwargs)
    assert len(records(runtime, "notification_outbox")) == (
        0 if failure_phase == "detection" else 1
    )
    monkeypatch.setattr(NotificationOutboxService, "enqueue", original)
    restarted = CurrentSalesRecoveryService(runtime, expected_cadence=CADENCE)
    restarted.run_cycle(**kwargs)
    assert len(records(runtime, "notification_outbox")) == 2
    assert not OperationalIncidentRepository(runtime).list_active()
    assert reader.calls == 1
    assert_read_only(runtime)


def test_prior_trade_day_incident_ends_without_claiming_historical_recovery(tmp_path):
    runtime, _, service = _runtime(tmp_path, enabled=False)
    service.request(now=NOW)
    service.sync_health_incident(now=NOW, notification_channel="fake")
    old = OperationalIncidentRepository(runtime).list_active()[0]
    later = NOW + timedelta(days=1)
    service.request(now=later)
    service.sync_health_incident(now=later, notification_channel="fake")
    old = OperationalIncidentRepository(runtime).get(old.incident_id)
    assert old.incident_status is IncidentStatus.RESOLVED
    assert (
        "不推断历史平台恢复成功"
        in OperationalIncidentRepository(runtime)
        .list_events(old.incident_id)[-1]
        .event_payload["transition"]["reason"]
    )
    assert len(OperationalIncidentRepository(runtime).list_active()) == 1
    assert_read_only(runtime)


def test_notification_failure_does_not_stop_calibration_or_change_health(
    tmp_path, monkeypatch
):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    original = NotificationOutboxService.enqueue

    def unavailable(self, **kwargs):
        raise RuntimeError("synthetic outbox failure")

    monkeypatch.setattr(NotificationOutboxService, "enqueue", unavailable)
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: NOW,
        notification_channel="fake",
    )
    cycle = service.run_cycle(**kwargs)
    assert cycle.errors == ("CURRENT_SALES_INCIDENT_SYNC_FAILED",)
    assert reader.calls == 1
    assert service.health(service.current(now=NOW), now=NOW).level == "S0"
    assert not records(runtime, "notification_outbox")
    monkeypatch.setattr(NotificationOutboxService, "enqueue", original)
    assert not service.run_cycle(**kwargs).errors
    assert len(records(runtime, "notification_outbox")) == 2
    assert reader.calls == 1


def test_regular_cadence_read_is_not_a_confirmed_recovery_failure(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    service.run_cycle(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: NOW,
        regular_observation=True,
    )
    fresh = service.current(now=NOW)
    later = fresh.selected.observed_at + CADENCE
    reader.failure = ConfirmedCalibrationFailure(
        scope="PLATFORM", evidence_sha256="b" * 64
    )
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: later,
        regular_observation=True,
    )
    service.run_cycle(**kwargs)
    assert reader.calls == 2
    assert service.health(service.current(now=later), now=later).level == "S1"
    events = records(runtime, "automation_run_events")
    assert sum(row["event_type"] == OBSERVATION_EVENT for row in events) == 1
    service.run_cycle(**kwargs)
    assert reader.calls == 2
    later += CADENCE
    service.run_cycle(**kwargs)
    assert reader.calls == 3
    assert service.health(service.current(now=later), now=later).level == "S4"
    assert_read_only(runtime)


def test_successful_regular_reads_keep_current_fresh_without_repeated_recovery(
    tmp_path,
):
    runtime, _, service = _runtime(tmp_path)
    reader = Reader()
    original = reader.capture
    current = NOW
    kwargs = dict(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: current,
        regular_observation=True,
        notification_channel="fake",
    )
    service.run_cycle(**kwargs)
    previous_ref = service.current(now=current).selected.source_ref
    for step in (1, 2):
        shift = step * CADENCE
        current = NOW + shift
        reader.capture = replace(
            original,
            scan_started_at=original.scan_started_at + shift,
            scan_completed_at=original.scan_completed_at + shift,
            rows=tuple(
                replace(row, observed_at=row.observed_at + shift)
                for row in original.rows
            ),
        )
        assert not service.run_cycle(**kwargs).errors
        state = service.current(now=current)
        assert state.quantity == 5 and state.freshness == "FRESH"
        assert state.selected.source_ref != previous_ref
        previous_ref = state.selected.source_ref
        assert service.health(state, now=current).level == "S0"
        service.run_cycle(**kwargs)
        assert reader.calls == step + 1
    events = records(runtime, "automation_run_events")
    assert sum(row["event_type"] == OBSERVATION_EVENT for row in events) == 2
    assert (
        sum(row["event_type"] == "CURRENT_SALES_RECOVERY_REQUESTED" for row in events)
        == 1
    )
    assert len(records(runtime, "notification_outbox")) == 2
    assert_read_only(runtime)


def host_args(tmp_path, monkeypatch):
    monkeypatch.setenv("PRA_CURRENT_SALES_CADENCE_SECONDS", "900")
    monkeypatch.setenv("DEFAULT_NOTIFICATION_CHANNEL", "fake")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_automation_service",
            "--once",
            "--runtime-db",
            str(tmp_path / "runtime.sqlite3"),
            "--heartbeat",
            str(tmp_path / "heartbeat.json"),
        ],
    )


def test_host_runs_restarts_and_retains_existing_pause(tmp_path, monkeypatch):
    host_args(tmp_path, monkeypatch)
    monkeypatch.setattr(
        RuntimeMasterDataProvider,
        "snapshot",
        lambda self: SimpleNamespace(mappings=_mappings()),
    )
    reader = Reader()
    assert host.main(current_sales_reader=reader, clock=lambda: NOW) == 0
    heartbeat = json.loads((tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert (
        heartbeat["status"] == "STOPPED"
        and heartbeat["mode"] == "CURRENT_SALES_READ_ONLY"
    )
    assert heartbeat["platform_write_handlers_registered"] is False
    assert reader.calls == 1
    assert host.main(current_sales_reader=reader, clock=lambda: NOW) == 0
    assert reader.calls == 1
    runtime, repo, service = _runtime(tmp_path, enabled=False)
    future = NOW + timedelta(hours=1)
    assert host.main(current_sales_reader=reader, clock=lambda: future) == 0
    assert reader.calls == 1
    assert not service.configured_job().enabled
    assert_read_only(runtime)


def test_host_accepts_bounded_uia_reader_and_reuses_source_after_restart(
    tmp_path, monkeypatch
):
    from app.services.operational_time import OperationalTimeService
    from tests.test_mayi_huatuan_uia import (
        ScriptedOrderPort,
        _empty_order_tokens,
        _tree,
    )

    host_args(tmp_path, monkeypatch)
    monkeypatch.setattr(
        RuntimeMasterDataProvider,
        "snapshot",
        lambda self: SimpleNamespace(mappings=_mappings()),
    )
    tokens = _empty_order_tokens()
    tokens[1] = OperationalTimeService().classify(NOW).platform_trade_date.isoformat()
    tree = _tree(tokens)
    port = ScriptedOrderPort([tree, tree])
    port.now = NOW
    reader = port.reader()
    assert host.main(current_sales_reader=reader, clock=lambda: port.now) == 0
    assert host.main(current_sales_reader=reader, clock=lambda: port.now) == 0
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository

    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    service = CurrentSalesRecoveryService(runtime, expected_cadence=CADENCE)
    assert service.current(now=port.now).quantity == 0 and port.observations == 2
    heartbeat = json.loads((tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert heartbeat["status"] == "STOPPED"
    assert heartbeat["platform_write_handlers_registered"] is False
    assert_read_only(runtime)


def test_windows_uia_cli_selects_fixed_factory_and_keeps_read_only_host(tmp_path, monkeypatch):
    from app.adapters import mayi_huatuan_windows_uia as native
    host_args(tmp_path, monkeypatch)
    sys.argv.append("--windows-uia-read-only")
    monkeypatch.setattr(RuntimeMasterDataProvider, "snapshot", lambda self: SimpleNamespace(mappings=_mappings()))
    calls = []
    reader = Reader()
    monkeypatch.setattr(native, "build_windows_order_reader", lambda **kwargs: calls.append(kwargs) or reader)
    assert host.main(clock=lambda: NOW) == 0
    assert calls == [{"uri_file": None}] and reader.calls == 1
    from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    assert CurrentSalesRecoveryService(runtime, expected_cadence=CADENCE).current(now=NOW).quantity == 5
    assert_read_only(runtime)


@pytest.mark.parametrize("blocker", ["missing_cadence", "legacy", "uri_without_flag", "reader_and_flag", "dependency"])
def test_windows_uia_cli_rejects_unqualified_startup_before_runtime(tmp_path, monkeypatch, blocker):
    from app.adapters import mayi_huatuan_windows_uia as native
    host_args(tmp_path, monkeypatch)
    def unavailable(**kwargs):
        raise ValueError("WINDOWS_UIA_DEPENDENCY_UNAVAILABLE")
    monkeypatch.setattr(native, "build_windows_order_reader", unavailable)
    if blocker == "uri_without_flag":
        sys.argv += ["--miniprogram-uri-file", str(tmp_path / "private.txt")]
    else:
        sys.argv.append("--windows-uia-read-only")
    if blocker == "missing_cadence":
        monkeypatch.delenv("PRA_CURRENT_SALES_CADENCE_SECONDS")
    if blocker == "legacy":
        sys.argv.append("--enable-order-read-only")
    with pytest.raises(ValueError):
        host.main(current_sales_reader=Reader() if blocker == "reader_and_flag" else None, clock=lambda: NOW)
    assert not (tmp_path / "runtime.sqlite3").exists()


@pytest.mark.parametrize("blocker", ["reader", "legacy_flag", "legacy_job", "lock"])
def test_host_fail_closed_before_read_or_legacy_dispatch(
    tmp_path, monkeypatch, blocker
):
    host_args(tmp_path, monkeypatch)
    reader = Reader()
    if blocker == "reader":
        with pytest.raises(ValueError, match="qualified read-only reader"):
            host.main()
        assert not (tmp_path / "runtime.sqlite3").exists()
    elif blocker == "legacy_flag":
        sys.argv.append("--enable-order-read-only")
        with pytest.raises(ValueError, match="legacy"):
            host.main(current_sales_reader=reader)
        assert not (tmp_path / "runtime.sqlite3").exists()
    elif blocker == "legacy_job":
        runtime, repo, _ = _runtime(tmp_path)
        from app.services.automation import ensure_default_automation_jobs

        ensure_default_automation_jobs(repo, platform_name="蚂蚁花团供应商", now=NOW)
        before = records(runtime, "automation_jobs")
        assert host.main(current_sales_reader=reader, clock=lambda: NOW) == 2
        assert records(runtime, "automation_jobs") == before
        assert not records(runtime, "automation_runs")
    else:
        heartbeat = tmp_path / "heartbeat.json"
        heartbeat.write_text('{"owner":"running"}', encoding="utf-8")
        with host.ProcessFileLock(
            host.automation_service_lock_path(tmp_path / "runtime.sqlite3")
        ):
            assert host.main(current_sales_reader=reader) == 2
        assert json.loads(heartbeat.read_text(encoding="utf-8")) == {"owner": "running"}
        assert not (tmp_path / "runtime.sqlite3").exists()
    assert reader.calls == 0


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "1.5", "infinity"])
def test_shared_cadence_rejects_invalid_configuration(raw):
    with pytest.raises(ValueError):
        current_sales_cadence_from_environment(
            {"PRA_CURRENT_SALES_CADENCE_SECONDS": raw}
        )


def test_web_and_queue_use_same_explicit_environment_setting(tmp_path, monkeypatch):
    source = {
        "PRA_ENV": "development",
        "PRA_WEB_PUBLIC_SCHEME": "http",
        "PRA_COOKIE_SECURE": "false",
        "PRA_CURRENT_SALES_CADENCE_SECONDS": "900",
    }
    settings = OperationsWebSettings.from_environment(source, project_root=tmp_path)
    assert settings.current_sales_expected_cadence == CADENCE
    runtime, _, _ = _runtime(tmp_path)
    _, container, _ = _recovery_web(runtime, tmp_path)
    container = replace(
        container,
        settings=replace(
            container.settings,
            current_sales_expected_cadence=settings.current_sales_expected_cadence,
        ),
    )
    app = create_application(container)
    assert app.execution_authorization.current_sales_expected_cadence == CADENCE
    assert app.current_sales_recovery.expected_cadence == CADENCE
    monkeypatch.setenv("PRA_CURRENT_SALES_CADENCE_SECONDS", "900")
    coordinator = build_execution_coordinator(
        runtime,
        SimpleNamespace(executor=None),
        products=tmp_path / "products.xlsx",
        queue_dir=tmp_path / "queue",
    )
    assert coordinator.service.current_sales_expected_cadence == CADENCE
    assert current_sales_cadence_from_environment({}) is None
