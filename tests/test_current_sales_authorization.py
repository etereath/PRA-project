"""Opt-in health gates on real authorization, durable continuation and HTTP.

Reuse existing temporary Runtime/master-data/Queue fixtures. Synthetic health
levels isolate policy edges; the missing-provider journey uses the real query.
"""

import json
import re
from datetime import timedelta
from urllib.parse import urlsplit

import pytest

from app.operations_web.app import create_application
from app.operations_web.auth import Capability, Principal
from app.services.current_sales_recovery import (
    CurrentSalesRecoveryService,
    ObservationHealth,
)
from app.services.execution_authorization import (
    ExecutionAuthorizationConflict,
    ExecutionAuthorizationForbidden,
)
from tests.test_human_price_journey import decide, rebuild, seed
from tests.test_operations_web_foundation import call_app, header_values
from tests.test_price_execution_resolution import web

pytest_plugins = (
    "tests.test_human_price_journey",
    "tests.test_execution_authorization",
)
CADENCE = timedelta(minutes=15)
ADMIN = Principal("admin", frozenset(Capability))
OPERATOR = Principal("operator", frozenset({Capability.SUBMIT_EXECUTION}))


def health(monkeypatch, level):
    monkeypatch.setattr(
        CurrentSalesRecoveryService,
        "health",
        lambda self, state, *, now: ObservationHealth(level, "Human", "synthetic"),
    )


def submit(service, task, prepared, *, principal=ADMIN, confirmed=True):
    return service.submit_execution(
        principal,
        [task],
        prepared.confirmation_digest,
        prepared.idempotency_key,
        observation_confirmed=confirmed,
    )


def no_publication(service, runtime):
    assert not list(service.queue_root.glob("inbox/*.ready.json"))
    with runtime.connect_read() as connection:
        for table in (
            "shadowbot_execution_attempts",
            "shadowbot_operations",
            "shadowbot_write_locks",
        ):
            assert (
                connection.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 0
            )


@pytest.mark.parametrize(
    "level,price,mode,allowed",
    [
        ("S0", "11", "", True),
        ("S1", "11", "", True),
        ("S2", "11", "FALLBACK_CONFIRMATION", True),
        ("S3", "11", "ADMIN_OVERRIDE", True),
        ("S4", "11", "", False),
        ("S3", "13", "RISK_REDUCTION", True),
        ("S4", "13", "RISK_REDUCTION", True),
    ],
)
def test_price_risk_and_health_bind_to_durable_authorization(
    journey, monkeypatch, level, price, mode, allowed
):
    j = journey
    j.service.current_sales_expected_cadence = CADENCE
    health(monkeypatch, level)
    task = decide(j, price)
    if not allowed:
        with pytest.raises(ExecutionAuthorizationConflict, match="S4"):
            j.service.prepare_execution(ADMIN, [task], "gate")
        no_publication(j.service, j.runtime)
        assert not j.service.continuations.active()
        return
    prepared = j.service.prepare_execution(ADMIN, [task], "gate")
    assert prepared.observation_confirmation == mode
    result = submit(j.service, task, prepared)
    row = j.service.continuations.replay(ADMIN.subject, "gate")
    envelope = json.loads(row["envelope_json"])
    guard = envelope["observation_guard"]
    assert guard["level"] == level and guard["confirmation"] == mode
    assert guard["risk"] == ("REDUCING" if price == "13" else "INCREASING")
    assert guard["platform_name"] == seed.PLATFORM
    assert envelope["principal_subject"] == ADMIN.subject
    assert (
        submit(j.service, task, prepared, confirmed=False).batch_id == result.batch_id
    )
    no_publication(j.service, j.runtime)


@pytest.mark.parametrize(
    "failure", ["ordinary", "missing_checkbox", "revoked_admin", "degraded"]
)
def test_confirmation_cannot_be_inferred_or_upgraded(journey, monkeypatch, failure):
    j = journey
    j.service.current_sales_expected_cadence = CADENCE
    task = decide(j, "11")
    health(monkeypatch, "S0" if failure == "degraded" else "S3")
    if failure == "ordinary":
        with pytest.raises(ExecutionAuthorizationForbidden, match="管理员"):
            j.service.prepare_execution(OPERATOR, [task], "deny")
    else:
        p = j.service.prepare_execution(ADMIN, [task], "deny")
        if failure == "degraded":
            health(monkeypatch, "S3")
        principal = (
            Principal(ADMIN.subject, OPERATOR.capabilities)
            if failure == "revoked_admin"
            else ADMIN
        )
        with pytest.raises(
            (ExecutionAuthorizationForbidden, ExecutionAuthorizationConflict)
        ):
            submit(
                j.service,
                task,
                p,
                principal=principal,
                confirmed=failure != "missing_checkbox",
            )
    assert not j.service.continuations.active()
    no_publication(j.service, j.runtime)


@pytest.mark.parametrize(
    "change", ["degraded", "disabled", "cadence", "missing_envelope_guard", "stable"]
)
def test_restart_rechecks_before_real_queue_publication(journey, monkeypatch, change):
    j = journey
    j.service.current_sales_expected_cadence = CADENCE
    health(monkeypatch, "S0" if change == "degraded" else "S3")
    task = decide(j, "11")
    p = j.service.prepare_execution(ADMIN, [task], "queued")
    submit(j.service, task, p)
    coordinator, _, _ = rebuild(j)
    if change != "disabled":
        coordinator.service.current_sales_expected_cadence = CADENCE
    if change == "cadence":
        coordinator.service.current_sales_expected_cadence = 2 * CADENCE
    if change == "degraded":
        health(monkeypatch, "S4")
    if change == "missing_envelope_guard":
        # No mutation of immutable authorization; exercise a legacy persisted
        # envelope at the read boundary, with its integrity hash recomputed.
        from app.repositories.execution_continuation_repository import digest_json

        original = coordinator.store.active

        def legacy():
            rows = [dict(row) for row in original()]
            for row in rows:
                envelope = json.loads(row["envelope_json"])
                envelope.pop("observation_guard")
                row["envelope_json"] = json.dumps(envelope)
                row["envelope_sha256"] = digest_json(envelope)
            return rows

        monkeypatch.setattr(coordinator.store, "active", legacy)
    events = coordinator.run_cycle()
    expected = "TRACKING" if change == "stable" else "RECONFIRM"
    assert events[0]["status"] == expected
    if change == "stable":
        requests = list(j.service.queue_root.glob("inbox/*.ready.json"))
        assert len(requests) == 1
        # Once published, even S4 may not stop tracking or cause republishing.
        health(monkeypatch, "S4")
        coordinator.service.current_sales_expected_cadence = None
        assert coordinator.run_cycle()[0]["status"] == "TRACKING"
        assert list(j.service.queue_root.glob("inbox/*.ready.json")) == requests
    else:
        no_publication(j.service, j.runtime)
        assert not coordinator.store.active()


def test_real_missing_provider_http_override_and_restart(journey):
    j = journey
    task = decide(j, "11")
    _, container, cookie = web(j)
    app = create_application(container, current_sales_expected_cadence=CADENCE)
    csrf = container.sessions.get(cookie).csrf_token

    def post(path, form):
        status, headers, body = call_app(
            app,
            path=path,
            method="POST",
            cookie=cookie,
            form={"csrf_token": csrf, **form},
        )
        assert status == "303 See Other", body
        query = urlsplit(header_values(headers, "Location")[0]).query
        status, _, body = call_app(app, path="/management", query=query, cookie=cookie)
        assert status == "200 OK", body
        return body

    form = {"task_ids": task, "idempotency_key": "http-override"}
    body = post("/management/executions/prepare", form)
    assert "当前观察健康：S3" in body and "我以管理员身份确认" in body
    assert 'name="observation_confirmed" value="yes" required' in body
    form["confirmation_digest"] = re.search(
        r'name="confirmation_digest" value="([^"]+)"', body
    ).group(1)
    denied = post("/management/executions/submit", form)
    assert "显式勾选" in denied
    assert not app.execution_authorization.continuations.active()
    form = {"task_ids": task, "idempotency_key": "http-confirmed"}
    body = post("/management/executions/prepare", form)
    form["confirmation_digest"] = re.search(
        r'name="confirmation_digest" value="([^"]+)"', body
    ).group(1)
    form["observation_confirmed"] = "yes"
    body = post("/management/executions/submit", form)
    assert "授权已保存" in body
    no_publication(j.service, j.runtime)
    coordinator, _, _ = rebuild(j)
    coordinator.service.current_sales_expected_cadence = CADENCE
    assert coordinator.run_cycle()[0]["status"] == "TRACKING"
    assert len(list(j.service.queue_root.glob("inbox/*.ready.json"))) == 1


def test_offline_s4_uses_existing_v5_and_audits_confirmation(
    execution_setup, monkeypatch
):
    service, runtime, calls = execution_setup
    service.current_sales_expected_cadence = CADENCE
    health(monkeypatch, "S4")
    task = "TASK-OFFLINE-B"
    p = service.prepare_execution(OPERATOR, [task], "offline")
    assert p.observation_confirmation == "RISK_REDUCTION"
    assert submit(service, task, p, principal=OPERATOR).outcome == "DISPATCHED"
    assert [kind for kind, _ in calls] == ["v5"]
    with runtime.connect_read() as connection:
        row = connection.execute(
            "SELECT metadata_json FROM task_status_history WHERE reason='execution_submission_authorized'"
        ).fetchone()
    assert json.loads(row[0])["observation_guard"]["confirmation"] == "RISK_REDUCTION"


def test_risk_classification_covers_online_and_mixed_batch(
    execution_setup, monkeypatch
):
    service, _, _ = execution_setup
    service.current_sales_expected_cadence = CADENCE
    health(monkeypatch, "S4")
    facts = {"platform_name": seed.PLATFORM, "action_type": "SET_ONLINE", "items": []}
    with pytest.raises(ExecutionAuthorizationConflict, match="S4"):
        service._observation_guard(facts, seed.NOW)
    facts.update(
        action_type="UPDATE_PRICE",
        items=[
            {"expected_old_price": "12", "target_price": "13"},
            {"expected_old_price": "9", "target_price": "8"},
        ],
    )
    with pytest.raises(ExecutionAuthorizationConflict, match="S4"):
        service._observation_guard(facts, seed.NOW)
    facts["platform_name"] = "other-platform"
    assert service._observation_guard(facts, seed.NOW) == {}


def test_already_applied_closure_does_not_need_sales_override(journey, monkeypatch):
    from tests.test_price_authorization_no_write import observe, qualified_target

    j = journey
    task = decide(j)
    observe(j)
    j.service.current_sales_expected_cadence = CADENCE
    j.service.listing_quality.latest = lambda **kwargs: qualified_target(j)
    health(monkeypatch, "S4")
    p = j.service.prepare_execution(OPERATOR, [task], "close")
    assert p.already_applied and not p.observation_confirmation
    assert (
        submit(j.service, task, p, principal=OPERATOR, confirmed=False).outcome
        == "ALREADY_APPLIED"
    )
    no_publication(j.service, j.runtime)


@pytest.mark.parametrize("confirmed", [False, True])
def test_s2_operator_requires_separate_confirmation(journey, monkeypatch, confirmed):
    j = journey
    j.service.current_sales_expected_cadence = CADENCE
    health(monkeypatch, "S2")
    task = decide(j, "11")
    p = j.service.prepare_execution(OPERATOR, [task], "fallback")
    if confirmed:
        assert submit(j.service, task, p, principal=OPERATOR).outcome == "ACCEPTED"
    else:
        with pytest.raises(ExecutionAuthorizationForbidden, match="显式勾选"):
            submit(j.service, task, p, principal=OPERATOR, confirmed=False)
        assert not j.service.continuations.active()
    no_publication(j.service, j.runtime)


def test_health_evidence_is_bound_to_confirmation_digest(execution_setup, monkeypatch):
    service, _, _ = execution_setup
    service.current_sales_expected_cadence = CADENCE
    health(monkeypatch, "S3")
    facts = service._revalidate(("TASK-PRICE-A",), seed.NOW)
    p = service.prepare_execution(ADMIN, ["TASK-PRICE-A"], "bound")
    stored = service._preparations[p.confirmation_digest]
    guard = dict(stored.observation_guard)
    stored.observation_guard["source_ref"] = "substituted-evidence"
    with pytest.raises(ExecutionAuthorizationConflict, match="确认方式"):
        submit(service, "TASK-PRICE-A", p)
    assert not service.continuations.active()
    with pytest.raises(ExecutionAuthorizationConflict, match="交易日"):
        service.check_observation_authorization(
            guard, facts, seed.NOW + timedelta(days=1)
        )


def test_stronger_confirmation_survives_health_improvement(journey, monkeypatch):
    j = journey
    j.service.current_sales_expected_cadence = CADENCE
    health(monkeypatch, "S3")
    task = decide(j, "11")
    p = j.service.prepare_execution(ADMIN, [task], "improved")
    health(monkeypatch, "S2")
    assert submit(j.service, task, p).outcome == "ACCEPTED"
    coordinator, _, _ = rebuild(j)
    coordinator.service.current_sales_expected_cadence = CADENCE
    assert coordinator.run_cycle()[0]["status"] == "TRACKING"
