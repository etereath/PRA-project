"""Offline WP-02 queue and SQLite acceptance. All desktop operations are injected."""

import json
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.enums import TaskActionType, TaskOriginType, TaskStatus
from app.models import Task
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services import shadowbot_commit_pipeline as price_pipeline
from app.services import shadowbot_listing_action_pipeline as listing_pipeline
from app.services.shadowbot_commit_batch import (
    build_commit_manifest,
    build_commit_request,
    compute_instruction_hash as v4_hash,
)
from app.services.shadowbot_executor import (
    ShadowBotFileQueueRunner,
    _build_queue_request_payload,
    compute_instruction_hash as v1_hash,
)
from app.services.shadowbot_listing_action_contract import (
    build_listing_action_request,
    compute_listing_instruction_hash as v5_hash,
    compute_listing_result_hash,
)
from app.services.shadowbot_listing_sync import import_listing_sync_result
from app.services.shadowbot_queue import (
    ShadowBotLoginVerificationMonitor,
    ShadowBotQueueWatchdog,
    ShadowBotResultImporter,
    _try_worker_stop_lock,
    read_checked_queue_json,
)
from app.services.uia_write_worker import UiaActionRegistry, UiaWriteWorker
from tests.test_shadowbot_listing_action_pipeline import _insert_set_offline_task
from tests.test_shadowbot_listing_sync import PLATFORM, _mapping_file, _repository, _request, _result

MAPPING_PATH = "shadowbot/test2/product_identity_mapping.json"
UIA = "WINDOWS_UIA"


def _task(task_id, sku, old_price, target_price):
    now = datetime.now(UTC)
    return Task(
        task_id=task_id,
        internal_sku=sku,
        platform_name="蚂蚁花团供应商",
        action_type=TaskActionType.UPDATE_PRICE,
        priority=10,
        task_status=TaskStatus.PENDING,
        created_at=now,
        origin_type=TaskOriginType.MANUAL,
        origin_ref_id=f"test-harness:uia-worker:{task_id}",
        expected_old_price=Decimal(old_price),
        target_price=Decimal(target_price),
        expires_at=now + timedelta(hours=1),
        scope_key=sku,
    )


def _seed_listing_status(repository):
    with closing(repository.connect_write()) as connection, connection:
        connection.executemany(
            """
            INSERT INTO listing_status(
                listing_status_id, platform_name, internal_sku, variety, grade,
                current_price, platform_stock_qty, sold_qty, online_status, source,
                updated_at, inventory_source, inventory_observed_at,
                inventory_source_attempt_id
            ) VALUES (?, ?, ?, ?, ?, ?, 1, 0, 'online', 'test', ?, 'default', NULL, '')
            """,
            [
                ("LISTING-TEST-CAP-B", "蚂蚁花团供应商", "CAPPUCCINO-B-60-Z", "卡布奇诺", "B", "46.30", "2026-07-22T00:00:00+00:00"),
                ("LISTING-TEST-AISHA-B", "蚂蚁花团供应商", "SKU-002", "艾莎", "B", "26.30", "2026-07-22T00:00:00+00:00"),
            ],
        )


def price_request(attempt, kind=None):
    return _build_queue_request_payload(
        task_id="TASK-UIA-001", operation_id="OP-UIA-001", execution_attempt_id=attempt,
        execution_mode="COMMIT", platform_name=PLATFORM,
        product_identity={"expected_product_name": "Rose", "expected_grade": "B"},
        expected_old_price=Decimal("19.00"), target_price=Decimal("20.00"),
        approved_payload_hash="test-approval", approval_id="REVIEW-UIA-001",
        approval_expires_at=None, overrides={"executor_kind": kind, "applet_uri": "wx-applet://test"},
    )


def batch_price_request():
    manifest = build_commit_manifest(
        batch_id="BATCH-UIA-001", platform_name=PLATFORM,
        identity_mapping={"SKU-UIA-001": {"expected_product_name": "Rose", "expected_grade": "B"}},
        task_items=[{"source_task_id": "TASK-UIA-001", "internal_sku": "SKU-UIA-001",
                     "expected_old_price": "19.00", "target_price": "20.00"}],
    )
    return build_commit_request(
        manifest, execution_profile="production", batch_task_id="TASK-UIA-001",
        operation_id="OP-UIA-001", execution_attempt_id="ATTEMPT-UIA-001",
        applet_uri="wx-applet://test", executor_kind=UIA,
    )


@pytest.fixture
def listing_batch(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    runner = ShadowBotFileQueueRunner(tmp_path / "queue")
    skus = ("SKU-ONLINE-001", "SKU-WAITING-001")
    sync = _request(repository, tmp_path, batch_id="BATCH-UIA-SYNC", attempt_id="ATTEMPT-UIA-SYNC")
    now = datetime.now(UTC).isoformat()
    observed = _result(sync, locations=dict.fromkeys(skus, "online_only"), scan_started_at=now)
    for field in ("scan_completed_at", "online_scan_completed_at", "waiting_scan_started_at", "waiting_scan_completed_at"):
        observed["snapshot"][field] = now
    for item in observed["snapshot"]["items"]:
        item["online_observed_at"] = now
    observed["ended_at"] = now
    observed["result_payload_sha256"] = compute_listing_result_hash(observed)
    import_listing_sync_result(repository, request=sync, result=observed,
                               result_file_sha256="a" * 64, source_result_path="fixture.result.json")
    task_ids = [
        _insert_set_offline_task(repository, task_id=f"TASK-UIA-{i:03}", internal_sku=sku).task_id
        for i, sku in enumerate(skus, start=1)
    ]
    proposal = listing_pipeline.propose_listing_action_batch(
        repository, batch_id="BATCH-UIA-001", task_ids=task_ids,
        mapping_path=_mapping_file(tmp_path / "mapping.json"), execution_profile="production",
    )
    # Opt this fixture into UIA before signing and persisting the request.
    monkeypatch.setattr(listing_pipeline, "build_listing_action_request",
                        partial(build_listing_action_request, executor_kind=UIA))
    request, _ = listing_pipeline.publish_listing_action_batch(
        repository, runner, proposal=proposal, applet_uri="wx-applet://test",
    )
    return repository, runner, request


def read_result(worker, request):
    path = worker.paths.results / (request["execution_attempt_id"] + ".result.json")
    return read_checked_queue_json(path)[0]


def run_one(worker, request):
    assert worker.run(once=True)["processed"] == 1
    return read_result(worker, request)


@pytest.mark.parametrize(("digest", "legacy"), [
    (v1_hash, "732ad06e107ba2864c6504b69206919892051761f4f57b561df70c35f2eea312"),
    (v4_hash, "86853e6831b3b91e07f48a2d4a5a135c8797aebb21c5e7ba96525737892e5c28"),
    (v5_hash, "3684fac51fc25ca1d6e9aa5cfd878a9a37d6322c1a7d8e3bfa68095b63643632"),
])
def test_executor_kind_binds_only_when_present(digest, legacy):
    # Digests of this fixed input from the pre-WP-02 contract.
    fields = {"task_id": "TASK-UIA-001", "execution_mode": "COMMIT", "platform_name": "test"}
    assert digest(fields) == "sha256:" + legacy
    assert len({digest(fields), digest(dict(fields, executor_kind=UIA)),
                digest(dict(fields, executor_kind="SHADOWBOT"))}) == 3
    for invalid in (None, "unknown"):
        with pytest.raises(ValueError, match="INVALID_EXECUTOR_KIND"):
            digest(dict(fields, executor_kind=invalid))


def test_routing_and_cold_standby_share_worker_lock(tmp_path):
    runner = ShadowBotFileQueueRunner(tmp_path)
    requests = [price_request(f"ATTEMPT-UIA-{i:03}", kind)
                for i, kind in enumerate((None, "SHADOWBOT", UIA))]
    for req in requests:
        runner.start(req)
    assert "executor_kind" not in requests[0]
    desktop = Mock()
    worker = UiaWriteWorker(tmp_path, desktop_lock_factory=desktop, telemetry_collector=dict)
    with _try_worker_stop_lock(worker.paths.control / "worker.lock") as cold_standby:
        assert cold_standby
        assert worker.run(once=True)["status"] == "ALREADY_RUNNING"
        assert len(list(worker.paths.inbox.glob("*.ready.json"))) == 3
    result = run_one(worker, requests[-1])
    assert (result["status"], result["side_effect_state"]) == ("FAILED", "NOT_STARTED")
    assert result["error_code"] == "UIA_ACTION_NOT_ENABLED"
    desktop.assert_not_called()
    for req in requests[:2]:
        assert read_checked_queue_json(worker.paths.inbox / (req["execution_attempt_id"] + ".ready.json"))[0] == req


def test_disabled_v4_commit(tmp_path):
    request = batch_price_request()
    ShadowBotFileQueueRunner(tmp_path).start(request)
    registry = UiaActionRegistry()
    handler = Mock()
    registry.register(PLATFORM, "UPDATE_PRICE", handler)
    desktop = Mock()
    result = run_one(UiaWriteWorker(tmp_path, registry=registry, desktop_lock_factory=desktop,
                                    telemetry_collector=dict), request)
    assert (result["status"], result["side_effect_state"]) == ("FAILED", "NOT_STARTED")
    assert result["error_code"] == "UIA_ACTION_NOT_ENABLED"
    assert result["items"][0]["submit_attempted"] is False
    desktop.assert_not_called()
    handler.assert_not_called()


def test_unregistered_v5_commit(listing_batch):
    _, runner, request = listing_batch
    registry = UiaActionRegistry(enabled_actions=[(PLATFORM, "SET_OFFLINE")])
    desktop = Mock()
    worker = UiaWriteWorker(runner.queue_dir, registry=registry, desktop_lock_factory=desktop,
                            telemetry_collector=dict)
    result = run_one(worker, request)
    assert (result["status"], result["side_effect_state"]) == ("FAILED", "NOT_STARTED")
    assert result["error_code"] == "UIA_ACTION_NOT_ENABLED"
    assert all(item[key] is False for item in result["items"]
               for key in ("detail_save_clicked", "action_confirm_clicked"))
    desktop.assert_not_called()


@contextmanager
def offline_desktop():
    yield SimpleNamespace(abandoned=False)


def test_v4_submit_intent_failure_routes_only_affected_item_to_uia(tmp_path, monkeypatch):
    repository = SQLiteRuntimeRepository(tmp_path / "runtime.sqlite3")
    repository.init_schema()
    tasks = [_task("TASK-UIA-001", "CAPPUCCINO-B-60-Z", "46.30", "46.40"),
             _task("TASK-UIA-002", "AISHA-B-60-Z", "26.30", "26.40")]
    repository.insert_tasks(tasks)
    _seed_listing_status(repository)
    runner = ShadowBotFileQueueRunner(tmp_path / "queue")
    manifest = price_pipeline.prepare_task_commit_batch(
        repository, task_ids=[task.task_id for task in tasks], mapping_path=Path(MAPPING_PATH),
        batch_id="BATCH-UIA-001", execution_profile="production",
    )
    monkeypatch.setattr(price_pipeline, "build_commit_request", partial(build_commit_request, executor_kind=UIA))
    request, _ = price_pipeline.publish_task_commit_batch(
        repository, runner, manifest=manifest, execution_profile="production", applet_uri="wx-applet://test",
    )
    visited = []

    def lose_readback(ctx, item):
        ctx.mark_submit_intent(item_id=item["item_id"])
        visited.append(item["item_id"])
        raise RuntimeError("lost readback")

    registry = UiaActionRegistry(enabled_actions=[(PLATFORM, "UPDATE_PRICE")])
    registry.register(PLATFORM, "UPDATE_PRICE", lose_readback)
    worker = UiaWriteWorker(runner.queue_dir, registry=registry, desktop_lock_factory=offline_desktop,
                            telemetry_collector=dict)
    result = run_one(worker, request)
    assert visited == [request["items"][0]["item_id"]]
    assert [item["status"] for item in result["items"]] == ["UNKNOWN", "NOT_ATTEMPTED"]
    assert result["error_code"] == "SUBMIT_RESULT_UNKNOWN"
    event, = ShadowBotResultImporter(repository, runner, runner.queue_dir).import_available()
    assert event["status"] == "IMPORTED", event
    path, = worker.paths.inbox.glob("*.ready.json")
    reconcile = read_checked_queue_json(path)[0]
    assert reconcile["execution_mode"] == "RECONCILE"
    assert reconcile["operation_id"] == request["items"][0]["operation_id"]
    assert reconcile["executor_kind"] == UIA
    assert reconcile["instruction_hash"] == v1_hash(reconcile)


@pytest.mark.parametrize("after_intent", [False, True])
def test_batch_failure_and_unique_read_only_reconcile(listing_batch, after_intent):
    repository, runner, request = listing_batch
    items = request["items"]
    visited = []
    registry = UiaActionRegistry(enabled_actions=[(PLATFORM, "SET_OFFLINE")])

    def fail(ctx, item):
        visited.append(item["item_id"])
        if after_intent:
            ctx.mark_submit_intent(item_id=item["item_id"])
        raise RuntimeError("injected handler failure")

    registry.register(PLATFORM, "SET_OFFLINE", fail)
    desktop = Mock(side_effect=offline_desktop)
    worker = UiaWriteWorker(runner.queue_dir, registry=registry, desktop_lock_factory=desktop,
                            telemetry_collector=dict)
    result = run_one(worker, request)
    assert visited == [items[0]["item_id"]]
    assert (result["status"], result["side_effect_state"]) == (
        ("UNKNOWN", "UNKNOWN") if after_intent else ("FAILED", "NOT_STARTED")
    )
    assert [item["operation_result"] for item in result["items"]] == [
        "NEEDS_RECONCILIATION" if after_intent else "FAILED", "NOT_ATTEMPTED",
    ]
    phase_path = worker.paths.working / (request["execution_attempt_id"] + ".phase.json")
    phase = json.loads(phase_path.read_text(encoding="utf-8"))
    assert phase["phase"] == ("ACTION_INTENT_RECORDED" if after_intent else "UI_STARTED")
    importer = ShadowBotResultImporter(repository, runner, runner.queue_dir)
    event, = importer.import_available()
    assert event["status"] == "IMPORTED", event
    pending = list(worker.paths.inbox.glob("*.ready.json"))
    assert len(pending) == int(after_intent)
    if after_intent:
        reconcile = read_checked_queue_json(pending[0])[0]
        assert reconcile["executor_kind"] == UIA
        assert reconcile["execution_mode"] == "RECONCILE"
        assert reconcile["operation_id"] == items[0]["operation_id"]
        rejected = run_one(worker, reconcile)
        assert (rejected["status"], rejected["side_effect_state"]) == ("UNKNOWN", "UNKNOWN")
        assert rejected["error_code"] == "UIA_ACTION_NOT_ENABLED"
        item, = rejected["items"]
        assert item["operation_result"] == "NEEDS_RECONCILIATION"
        assert item["detail_save_clicked"] is item["action_confirm_clicked"] is False
        assert item["listing_effect_state"] == item["detail_effect_state"] == "UNKNOWN"
        event, = importer.import_available()
        assert event["status"] == "IMPORTED", event
        assert event["reconcile_events"] == []
    assert importer.import_available() == []
    assert not list(worker.paths.inbox.glob("*.ready.json"))
    desktop.assert_called_once_with()
    with closing(repository.connect_read()) as db:
        locks = dict(db.execute("SELECT operation_id, status FROM shadowbot_write_locks"))
        reconciles = db.execute(
            "SELECT operation_id FROM shadowbot_execution_attempts WHERE execution_mode = 'RECONCILE'"
        ).fetchall()
    assert locks[items[0]["operation_id"]] == ("UNKNOWN" if after_intent else "RELEASED")
    assert locks[items[1]["operation_id"]] == "RELEASED"
    assert [row[0] for row in reconciles] == ([items[0]["operation_id"]] if after_intent else [])


def test_login_wait_refreshes_phase_and_heartbeat_for_ten_minutes(listing_batch):
    repository, runner, request = listing_batch
    watchdog = ShadowBotQueueWatchdog(runner.queue_dir, repository=repository, stale_seconds=30)
    monitor = ShadowBotLoginVerificationMonitor(repository, runner, runner.queue_dir)
    start = datetime.now(UTC)
    elapsed = 0
    held = False
    samples = []
    reviews = set()

    @contextmanager
    def desktop():
        nonlocal held
        held = True
        try:
            yield SimpleNamespace(abandoned=False)
        finally:
            held = False

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    def now():
        return start + timedelta(seconds=elapsed)

    def wait(ctx, item):
        def check_home():
            assert held and not ctx.intent
            phase = json.loads(ctx.path.read_text(encoding="utf-8"))
            heartbeat = json.loads(worker.paths.heartbeat.read_text(encoding="utf-8"))
            assert heartbeat["status"] == "RUNNING"
            assert phase["phase"] == "LOGIN_VERIFICATION_REQUIRED"
            assert phase["phase_at"] == heartbeat["updated_at"] == now().isoformat()
            assert watchdog.inspect(now=now()) == []
            event, = monitor.inspect()
            reviews.add(event["review_task_id"])
            samples.append(elapsed)
            return False

        ctx.wait_for_login_verification(check_home, clock=lambda: elapsed, sleeper=advance, poll_seconds=20)

    registry = UiaActionRegistry(enabled_actions=[(PLATFORM, "SET_OFFLINE")])
    registry.register(PLATFORM, "SET_OFFLINE", wait)
    worker = UiaWriteWorker(runner.queue_dir, registry=registry, desktop_lock_factory=desktop,
                            now=now, telemetry_collector=dict)
    result = run_one(worker, request)
    assert result["error_code"] == "LOGIN_VERIFICATION_TIMEOUT"
    assert elapsed == 600 and not held
    assert samples == list(range(0, 600, 20))
    assert len(reviews) == 1
    review = repository.get_review_task(reviews.pop())
    assert review.scope_key == request["items"][0]["item_execution_attempt_id"]
    assert review.review_payload["verification_detected_at"] == start.isoformat()
    assert 590 < (review.required_by - start).total_seconds() <= 600
    assert result["counts"]["attempted_count"] == 0


def test_version_change_is_diagnostic_only(tmp_path):
    runner = ShadowBotFileQueueRunner(tmp_path)
    versions = iter([{"weixin_version": "1", "wmpf_version": "10"},
                     {"weixin_version": "2", "wmpf_version": "11"}])
    registry = UiaActionRegistry(enabled_actions=[(PLATFORM, "UPDATE_PRICE")])
    visited = []

    def verify(ctx, item):
        ctx.mark_submit_intent()
        visited.append(item["execution_attempt_id"])
        return {"status": "VERIFIED", "side_effect_state": "VERIFIED", "run_success_flag": True,
                "business_operation_completed": True, "actual_price": item["target_price"]}

    registry.register(PLATFORM, "UPDATE_PRICE", verify)
    worker = UiaWriteWorker(tmp_path, registry=registry, desktop_lock_factory=offline_desktop,
                            telemetry_collector=lambda: next(versions))
    requests = [price_request(f"ATTEMPT-UIA-{i:03}", UIA) for i in (1, 2)]
    for request in requests:
        runner.start(request)
        run_one(worker, request)
    assert visited == [req["execution_attempt_id"] for req in requests]
    assert read_result(worker, requests[0])["diagnostics"]["version_changes"] == {}
    result = read_result(worker, requests[1])
    assert result["status"] == "VERIFIED"
    assert result["diagnostics"]["version_changes"] == {"weixin_version": ["1", "2"], "wmpf_version": ["10", "11"]}


def test_worker_cli_registry_opt_in_and_fail_closed(tmp_path):
    from scripts.run_uia_write_worker import build_registry

    empty = build_registry()
    assert empty.enabled_actions == set()
    assert empty.handlers == {}

    mayi = build_registry(["蚂蚁花团供应商:update_price", "蚂蚁花团供应商:RECONCILE"])
    assert mayi.enabled_actions == {("蚂蚁花团供应商", "UPDATE_PRICE"), ("蚂蚁花团供应商", "RECONCILE")}
    assert ("蚂蚁花团供应商", "SET_OFFLINE") not in mayi.enabled_actions

    with pytest.raises(ValueError, match="JINCHENG_RUNTIME_DB_REQUIRED"):
        build_registry(["锦成:UPDATE_PRICE"])
    jincheng = build_registry(["锦成:UPDATE_PRICE"], runtime_db=tmp_path / "isolated.sqlite3")
    assert jincheng.enabled_actions == {("锦成", "UPDATE_PRICE")}

    with pytest.raises(ValueError, match="XUNMENG_RUNTIME_DB_REQUIRED"):
        build_registry(["寻梦:UPDATE_PRICE"])
    xunmeng = build_registry(["寻梦:UPDATE_PRICE"], runtime_db=tmp_path / "isolated.sqlite3")
    assert xunmeng.enabled_actions == {("寻梦", "UPDATE_PRICE")}

    for bad in ("badformat", "未知平台:UPDATE_PRICE", "蚂蚁花团供应商:UNKNOWN_ACTION"):
        with pytest.raises(ValueError, match="INVALID_ENABLE_ACTION"):
            build_registry([bad])
