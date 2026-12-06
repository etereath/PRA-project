from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from app.adapters.mayi_huatuan_order import page_capture_from_json
from app.automation_models import AutomationRunOutcome
from app.enums import AutomationRunStatus
from app.operations_web.app import create_application
from app.operations_web.auth import Capability, Principal
from app.operations_web.composition import (
    OperationsWebPaths,
    OperationsWebSettings,
    build_container,
)
from app.repositories.automation_repository import AutomationRepository
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.current_sales import select_current_sales
from app.services.current_sales_observation import (
    CurrentTradeDaySalesCapture,
    CurrentTradeDaySalesRow,
)
from app.services.current_sales_recovery import (
    ConfirmedCalibrationFailure,
    CurrentSalesRecoveryService,
    RECOVERY_JOB_ID,
    current_sales_recovery_jobs,
    evaluate_observation_health,
)
from app.services.operational_time import OperationalTimeService
from app.services.authoritative_inventory import sqlite_logical_snapshot_sha256
from tests.test_current_sales import CADENCE, NOW, SCOPE, START, _evidence
from tests.test_order_observation import _mappings
from tests.test_operations_web_read_models import _call_app, _login


class Reader:
    def __init__(self, failure=None):
        fixture = (
            Path(__file__).parent
            / "fixtures/order_observation/mayi_huatuan_complete.json"
        )
        self.capture = page_capture_from_json(
            json.loads(fixture.read_text(encoding="utf-8"))
        )
        self.failure = failure
        self.calls = 0

    def read_orders_read_only(self, request):
        assert request.execution_mode == "READ_ONLY"
        self.calls += 1
        if self.failure:
            raise self.failure
        return self.capture

    def read_current_trade_day_sales_read_only(self, request):
        assert request.execution_mode == "READ_ONLY"
        self.calls += 1
        if self.failure:
            raise self.failure
        totals = {}
        for row in self.capture.rows:
            key = (row.platform_product_name, row.grade)
            totals[key] = totals.get(key, 0) + row.order_qty
        return CurrentTradeDaySalesCapture(
            self.capture.selected_platform_trade_date,
            self.capture.scan_started_at,
            self.capture.scan_completed_at,
            tuple(CurrentTradeDaySalesRow(name, grade, qty)
                  for (name, grade), qty in totals.items()),
            "扎", True, "NO_MORE" if totals else "TRUSTED_EMPTY",
            "EXPLICIT_PAGE_DATE", "a" * 64, "b" * 64,
        )


def _runtime(tmp_path, *, enabled=True):
    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    runtime.init_schema()
    repo = AutomationRepository(runtime)
    for job in current_sales_recovery_jobs(enabled=enabled):
        repo.upsert_job(job, now=NOW)
    return runtime, repo, CurrentSalesRecoveryService(runtime, expected_cadence=CADENCE)


def _business_rows(runtime):
    with closing(runtime.connect_read()) as connection:
        names = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
            if not row[0].startswith(("automation_", "order_observation_", "sqlite_"))
        ]
        return {
            name: tuple(
                tuple(row) for row in connection.execute('SELECT * FROM "' + name + '"')
            )
            for name in names
        }


@pytest.mark.parametrize("cumulative_method", [False, True])
def test_intraday_missing_cumulative_never_opens_order_management(
    tmp_path, cumulative_method
):
    runtime, repo, service = _runtime(tmp_path)

    class OrderOnlyReader:
        order_calls = 0

        def read_orders_read_only(self, request):
            self.order_calls += 1
            raise AssertionError("order management is reserved for Closing")

    reader = OrderOnlyReader()
    if cumulative_method:
        reader.read_current_trade_day_sales_read_only = lambda request: None
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW)
    assert reader.order_calls == 0
    assert service.current(now=NOW).quantity is None
    assert any(run.error_code == "CURRENT_SALES_CUMULATIVE_UNAVAILABLE"
               for run in repo.list_runs())
    with closing(runtime.connect_read()) as connection:
        assert connection.execute("SELECT COUNT(*) FROM order_observation_batches").fetchone()[0] == 0


@pytest.mark.parametrize("paused", [False, True])
def test_recovery_persists_once_survives_restart_and_reads_without_accounting(
    tmp_path, paused
):
    runtime, repo, service = _runtime(tmp_path, enabled=not paused)
    before = _business_rows(runtime)
    initial = service.current(now=NOW)
    assert service.health(initial, now=NOW).level == "S3"
    first, created = service.request(now=NOW)
    assert created
    restarted = CurrentSalesRecoveryService(
        SQLiteRuntimeRepository(runtime.db_path), expected_cadence=CADENCE
    )
    replay, created = restarted.request(now=NOW + timedelta(seconds=1))
    assert replay.run_id == first.run_id and not created
    reader = Reader()
    if paused:
        cycle = restarted.run_cycle(
            reader=reader, mappings_provider=_mappings, clock=lambda: NOW
        )
        assert not cycle.claimed_run_ids and reader.calls == 0
        health = restarted.health(initial, now=NOW)
        assert (
            health.level == "S3"
            and health.owner == "Automation"
            and "暂停" in health.next_step
        )
        repo.upsert_job(replace(repo.get_job(RECOVERY_JOB_ID), enabled=True), now=NOW)
    cycle = restarted.run_cycle(
        reader=reader, mappings_provider=_mappings, clock=lambda: NOW
    )
    assert len(cycle.completed_run_ids) == 2 and reader.calls == 1
    current = restarted.current(now=NOW)
    assert current.quantity == 5
    assert restarted.health(current, now=NOW).level == "S0"
    assert restarted.request(now=NOW) is None
    assert _business_rows(runtime) == before
    assert not (tmp_path / "queue").exists()


def test_live_ui_lease_keeps_recovery_pending_until_owner_finishes(tmp_path):
    runtime, repo, service = _runtime(tmp_path)
    job = repo.get_job(RECOVERY_JOB_ID)
    holder, _ = repo.ensure_run(
        job=job,
        scheduled_for=NOW,
        time_context=OperationalTimeService().classify(NOW),
        initial_status=AutomationRunStatus.SCHEDULED,
        now=NOW,
        logical_run_key="existing-ui-owner",
    )
    claim = repo.claim_run(
        run_id=holder.run_id, owner_token="ui-owner", now=NOW, lease_seconds=600
    )
    assert claim is not None
    reader = Reader()
    cycle = service.run_cycle(
        reader=reader, mappings_provider=_mappings, clock=lambda: NOW
    )
    assert not cycle.claimed_run_ids and reader.calls == 0
    health = service.health(service.current(now=NOW), now=NOW)
    assert health.level == "S3" and health.owner == "Automation"
    assert repo.finish_run(
        claim, AutomationRunOutcome(AutomationRunStatus.SUCCESS), now=NOW
    )
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW)
    assert service.health(service.current(now=NOW), now=NOW).level == "S0"


@pytest.mark.parametrize(
    "failure,level",
    [
        (TimeoutError("synthetic timeout"), "S3"),
        (ConfirmedCalibrationFailure(scope="SKU", evidence_sha256="a" * 64), "S3"),
        (ConfirmedCalibrationFailure(scope="PLATFORM", evidence_sha256="b" * 64), "S4"),
    ],
)
def test_only_confirmed_platform_failure_is_s4_and_manual_retry_recovers(
    tmp_path, failure, level
):
    runtime, repo, service = _runtime(tmp_path)
    before = _business_rows(runtime)
    reader = Reader(failure)
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW)
    current = service.current(now=NOW)
    health = service.health(current, now=NOW)
    assert health.level == level and health.owner == "Human"
    first = health.recovery_run_id
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW)
    assert reader.calls == 1  # An automatic poll never guesses a second recovery.
    later = NOW + timedelta(seconds=1)
    manual, created = service.request(now=later, retry_of_run_id=first)
    assert created and manual.run_id != first
    assert service.request(now=later, retry_of_run_id=first)[1] is False
    reader.failure = None
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: later)
    assert service.health(service.current(now=later), now=later).level == "S0"
    assert reader.calls == 2 and _business_rows(runtime) == before


@pytest.mark.parametrize(
    "elapsed,expected", [(14, "S0"), (15, "S1"), (29, "S1"), (30, "S3")]
)
def test_health_cadence_boundary_and_qualified_fallback(elapsed, expected):
    order = _evidence(5, NOW, provider="CURRENT_DAY_ORDERS")
    now = NOW + timedelta(minutes=elapsed)
    primary = select_current_sales(SCOPE, [order], now=now, coverage_started_at=START)
    assert evaluate_observation_health(primary, now=now).level == expected
    if expected == "S3":
        alternate = _evidence(6, now, ref="qualified-fallback")
        fallback = select_current_sales(
            SCOPE, [alternate], now=now, coverage_started_at=START
        )
        assert (
            evaluate_observation_health(primary, now=now, fallback=fallback).level
            == "S2"
        )
        incompatible = replace(fallback, scope=replace(SCOPE, unit="枝"))
        assert (
            evaluate_observation_health(primary, now=now, fallback=incompatible).level
            == "S3"
        )
        same_provider = replace(
            fallback, selected=replace(alternate, provider="CURRENT_DAY_ORDERS")
        )
        assert (
            evaluate_observation_health(primary, now=now, fallback=same_provider).level
            == "S3"
        )


def test_recovery_refuses_legacy_dispatch_composition(tmp_path):
    _, repo, service = _runtime(tmp_path)
    existing = repo.get_job(RECOVERY_JOB_ID)
    repo.upsert_job(replace(existing, job_id="LEGACY-FULL"), now=NOW)
    with pytest.raises(ValueError, match="F3 composition"):
        service.request(now=NOW)
    assert not repo.list_runs()


def test_concurrent_requests_share_one_durable_handoff(tmp_path):
    runtime, repo, _ = _runtime(tmp_path)

    def request(offset):
        service = CurrentSalesRecoveryService(
            SQLiteRuntimeRepository(runtime.db_path), expected_cadence=CADENCE
        )
        return service.request(now=NOW + timedelta(seconds=offset))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(request, (0, 1)))
    assert len({result[0].run_id for result in results}) == 1
    assert sum(result[1] for result in results) == 1
    assert len(repo.list_runs()) == 1


def test_imported_fact_is_healthy_even_when_ack_fails(tmp_path):
    _, repo, service = _runtime(tmp_path)
    reader = Reader()

    def failed_ack():
        raise TimeoutError("synthetic ACK timeout after committed import")

    reader.acknowledge_last_result = failed_ack
    result = service.run_cycle(
        reader=reader, mappings_provider=_mappings, clock=lambda: NOW
    )
    assert any(
        repo.get_run(run_id).run_status is AutomationRunStatus.FAILED
        for run_id in result.completed_run_ids
    )
    current = service.current(now=NOW)
    assert current.quantity == 5 and service.health(current, now=NOW).level == "S0"
    assert service.request(now=NOW) is None


def test_queued_prior_day_recovery_never_reads_as_current_day(tmp_path):
    _, repo, service = _runtime(tmp_path)
    prior, _ = service.request(now=NOW)
    later = NOW + timedelta(hours=1)
    trade_date = OperationalTimeService().classify(later).platform_trade_date
    reader = Reader()
    reader.capture = replace(
        reader.capture,
        selected_platform_trade_date=trade_date,
        scan_started_at=later,
        scan_completed_at=later,
        rows=(),
        trusted_empty_marker_visible=True,
    )
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: later)
    children = repo.list_links(parent_run_id=prior.run_id)
    prior_child = next(
        repo.get_run(link.child_run_id)
        for link in children
        if link.relation_type == "ORDER_SCAN_CHILD"
    )
    assert prior_child.error_code == "RECOVERY_TRADE_DAY_ENDED"
    assert reader.calls == 1
    current = service.current(now=later)
    assert current.quantity == 0 and current.scope.platform_trade_date == trade_date
    assert service.health(current, now=later).level == "S0"


def test_manual_request_reuses_active_recovery_and_web_reports_real_failure(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    pending, _ = service.request(now=NOW)
    manual, created = service.request(now=NOW, retry_of_run_id=pending.run_id)
    assert manual.run_id == pending.run_id and not created
    reader = Reader(
        ConfirmedCalibrationFailure(scope="PLATFORM", evidence_sha256="c" * 64)
    )
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW)
    paths = OperationsWebPaths(
        runtime.db_path,
        tmp_path / "products.xlsx",
        tmp_path / "price.xlsx",
        tmp_path / "listing.xlsx",
        tmp_path / "queue",
    )
    container = build_container(
        OperationsWebSettings(
            environment="development",
            public_scheme="http",
            cookie_secure=False,
            admin_username="admin",
            admin_password="synthetic-password",
            paths=paths,
        )
    )
    app = create_application(container, current_sales_expected_cadence=CADENCE)
    app.queries.now_provider = lambda: NOW
    cookie = _login(app, container)
    before = sqlite_logical_snapshot_sha256(runtime)
    for path in ("/today", "/database/quality"):
        status, _, body = _call_app(app, path=path, cookie=cookie)
        assert status == "200 OK" and "观察健康 S4" in body, path
        assert "平台恢复已确认失败" in body and "显式重试" in body
    assert reader.calls == 1 and sqlite_logical_snapshot_sha256(runtime) == before
    with ThreadPoolExecutor(max_workers=2) as pool:
        retries = list(
            pool.map(
                lambda _: service.request(
                    now=NOW + timedelta(seconds=1), retry_of_run_id=pending.run_id
                ),
                (0, 1),
            )
        )
    assert len({result[0].run_id for result in retries}) == 1
    assert sum(result[1] for result in retries) == 1


RECOVERY_ROUTE = "/management/automation/current-sales-recovery"


def _recovery_web(runtime, tmp_path, *, enabled=True):
    paths = OperationsWebPaths(
        runtime.db_path,
        tmp_path / "products.xlsx",
        tmp_path / "price.xlsx",
        tmp_path / "listing.xlsx",
        tmp_path / "queue",
    )
    container = build_container(
        OperationsWebSettings(
            environment="development",
            public_scheme="http",
            cookie_secure=False,
            admin_username="admin",
            admin_password="synthetic-password",
            paths=paths,
        )
    )
    app = create_application(
        container, current_sales_expected_cadence=CADENCE if enabled else None
    )
    app.queries.now_provider = lambda: NOW
    cookie = _login(app, container)
    return app, container, cookie


def _recovery_form(app, cookie):
    status, _, body = _call_app(app, path="/management", cookie=cookie)
    assert status == "200 OK"
    match = re.search(
        r'<form method="post" action="' + RECOVERY_ROUTE + r'">(.*?)</form>', body, re.S
    )
    assert match is not None
    assert f'name="job_id" value="{RECOVERY_JOB_ID}"' not in body
    return dict(re.findall(r'name="([^"]+)" value="([^"]*)"', match.group(1)))


def test_authenticated_web_recovery_to_failure_retry_and_success(tmp_path):
    runtime, repo, service = _runtime(tmp_path)
    app, _, cookie = _recovery_web(runtime, tmp_path)
    before = _business_rows(runtime)
    before_get = sqlite_logical_snapshot_sha256(runtime)
    form = _recovery_form(app, cookie)
    assert sqlite_logical_snapshot_sha256(runtime) == before_get
    assert (
        _call_app(app, path=RECOVERY_ROUTE, cookie=cookie)[0]
        == "405 Method Not Allowed"
    )
    for _ in range(2):
        status, headers, _ = _call_app(
            app, path=RECOVERY_ROUTE, method="POST", form=form, cookie=cookie
        )
        assert status == "303 See Other"
        assert any(
            key == "Location" and value.startswith("/management?automation_receipt=")
            for key, value in headers
        )
    assert len(repo.list_runs()) == 1
    first = repo.list_runs()[0]
    request_event = next(
        event
        for event in repo.list_events(first.run_id)
        if event.event_type == "CURRENT_SALES_RECOVERY_REQUESTED"
    )
    assert request_event.payload["requested_by"] == "admin"
    assert request_event.payload["execution_mode"] == "READ_ONLY"
    reader = Reader(
        ConfirmedCalibrationFailure(scope="PLATFORM", evidence_sha256="d" * 64)
    )
    service.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW)
    form = _recovery_form(app, cookie)
    assert form["retry_of_run_id"] == first.run_id
    for _ in range(2):
        assert (
            _call_app(
                app, path=RECOVERY_ROUTE, method="POST", form=form, cookie=cookie
            )[0]
            == "303 See Other"
        )
    assert len([run for run in repo.list_runs() if run.job_id == RECOVERY_JOB_ID]) == 2
    reader.failure = None
    restarted = CurrentSalesRecoveryService(
        SQLiteRuntimeRepository(runtime.db_path), expected_cadence=CADENCE
    )
    restarted.run_cycle(reader=reader, mappings_provider=_mappings, clock=lambda: NOW)
    assert reader.calls == 2
    for path in ("/today", "/database/quality", "/management"):
        status, _, body = _call_app(app, path=path, cookie=cookie)
        assert status == "200 OK" and "观察健康 S0" in body, path
        if path == "/management":
            assert f'action="{RECOVERY_ROUTE}"' not in body
    assert _business_rows(runtime) == before


@pytest.mark.parametrize(
    "denial,expected_status",
    [
        ("anonymous", "303 See Other"),
        ("csrf", "403 Forbidden"),
        ("read_only", "403 Forbidden"),
        ("disabled", "404 Not Found"),
    ],
)
def test_web_recovery_authentication_csrf_capability_and_opt_in(
    tmp_path, denial, expected_status
):
    runtime, _, _ = _runtime(tmp_path)
    app, container, cookie = _recovery_web(
        runtime, tmp_path, enabled=denial != "disabled"
    )
    session = container.sessions.get(cookie)
    form = {
        "csrf_token": session.csrf_token,
        "trade_date": "2026-07-31",
        "retry_of_run_id": "",
    }
    if denial == "anonymous":
        cookie = ""
    elif denial == "csrf":
        form["csrf_token"] = "invalid"
    elif denial == "read_only":
        session.principal = Principal(
            "reader", frozenset({Capability.VIEW_TODAY, Capability.VIEW_DATABASE})
        )
    before = sqlite_logical_snapshot_sha256(runtime)
    assert (
        _call_app(app, path=RECOVERY_ROUTE, method="POST", form=form, cookie=cookie)[0]
        == expected_status
    )
    assert sqlite_logical_snapshot_sha256(runtime) == before


@pytest.mark.parametrize(
    "invalid",
    ["date", "cutoff", "malformed", "foreign_run", "foreign_active", "configure"],
)
def test_web_recovery_rejects_stale_scope_and_general_configuration(tmp_path, invalid):
    runtime, _, service = _runtime(tmp_path)
    app, _, cookie = _recovery_web(runtime, tmp_path)
    form = _recovery_form(app, cookie)
    route = RECOVERY_ROUTE
    if invalid == "date":
        form["trade_date"] = "2026-07-30"
    elif invalid == "cutoff":
        app.queries.now_provider = lambda: NOW + timedelta(hours=1)
    elif invalid == "malformed":
        form["trade_date"] = "not-a-date"
    elif invalid in {"foreign_run", "foreign_active"}:
        if invalid == "foreign_active":
            service.request(now=NOW)
        form["retry_of_run_id"] = "unrelated-recovery"
    else:
        route = "/management/automation/configure"
        form.update(job_id=RECOVERY_JOB_ID, enabled="true", interval_minutes="60")
    before = sqlite_logical_snapshot_sha256(runtime)
    status, headers, _ = _call_app(
        app, path=route, method="POST", form=form, cookie=cookie
    )
    assert status == "303 See Other"
    assert any(
        key == "Location" and value.startswith("/management?automation_error=")
        for key, value in headers
    )
    assert sqlite_logical_snapshot_sha256(runtime) == before
