from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.operations_web.auth import PrincipalCapabilityBackend
from app.operations_web.composition import OperationsWebSettings
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.execution_authorization import (
    ExecutionAuthorizationApplicationService, ExecutionAuthorizationConflict,
)
from app.services.listing_automation_gate import evaluate_automation_gate
from app.services.manual_task_orchestration import ManualTaskApplicationService, ManualTaskError, ManualTaskRequest
from app.services.master_data_management import CUTOVER_CONFIRMATION, MasterDataManagementService
from app.services.shadowbot_executor import ShadowBotFileQueueRunner
from app.services.shadowbot_queue import ShadowBotResultImporter, read_checked_queue_json
from app.services.task_execution_coordinator import TaskExecutionCoordinator
from app.services.uia_write_worker import UiaActionRegistry, UiaWriteWorker
from scripts.run_shadowbot_queue_services import build_execution_coordinator
from tests import test_execution_authorization as seed


PLATFORMS = (seed.PLATFORM, "锦成", "寻梦")
SKU = "AISHA-A-50-Z"


@pytest.fixture
def farm(tmp_path, monkeypatch):
    monkeypatch.setattr(seed, "NOW", datetime.now(UTC) - timedelta(seconds=1))
    template, runtime, _ = seed.execution_setup.__wrapped__(tmp_path)
    with closing(runtime.connect_write()) as connection, connection:
        connection.execute("UPDATE tasks SET task_status='cancelled'")
    rows = [dict(seed._mapping(f"MAP-{i}", SKU, "A级"), platform_name=p,
                 platform_product_id="same-platform-local-id") for i, p in enumerate(PLATFORMS)]
    seed._write_workbook(template.platform_mappings_workbook, seed.PLATFORM_MAPPING_HEADERS, rows)
    source = dict(products_workbook=template.products_workbook,
                  platform_mappings_workbook=template.platform_mappings_workbook)
    inputs = dict(**source, account_id_by_platform={p: f"legacy-{i}" for i, p in enumerate(PLATFORMS)})
    master = MasterDataManagementService(runtime)
    preview = master.preview_workbook_import(**inputs)
    imported = master.import_from_workbooks(**inputs, expected_request_sha256=preview.request_sha256,
                                            actor="owner", idempotency_key="import")
    compare = master.shadow_compare_workbooks(**inputs, actor="owner", idempotency_key="compare")
    master.activate_runtime_authority(**inputs, expected_product_snapshot_sha256=imported.product_snapshot_sha256,
                                      expected_mapping_snapshot_sha256=imported.mapping_snapshot_sha256,
                                      expected_shadow_compare_receipt_sha256=compare.receipt_sha256,
                                      confirmation=CUTOVER_CONFIRMATION, actor="owner", idempotency_key="activate")
    for platform in PLATFORMS:
        runtime.apply_shadowbot_inventory_observation(
            platform_name=platform, variety="艾莎", grade="A级", internal_sku=SKU,
            observed_price=Decimal("12"), platform_stock_qty=20, online_status="online",
            observed_at=seed.NOW, execution_attempt_id="ATTEMPT-OBS",
        )
    service = ExecutionAuthorizationApplicationService(
        runtime, **source, authorization=PrincipalCapabilityBackend(), configured_account_id="legacy-0",
        shadowbot_identity_mapping=template.shadowbot_identity_mapping, queue_root=tmp_path / "queue",
        applet_uri="", executor_kind="WINDOWS_UIA", execution_profile="development",
    )
    manual = ManualTaskApplicationService(runtime, **source, master_data_provider=service.master_data)
    return service, manual


def _scan(service, platform, online):
    from app.services.shadowbot_listing_sync import import_listing_sync_result
    from app.services.shadowbot_listing_action_contract import build_listing_action_request, compute_listing_result_hash
    from tests.test_shadowbot_listing_sync import _item, _result

    # Seed the existing scan ledger with a complete synthetic result.
    runtime = service.runtime
    from app.services.shadowbot_listing_action_contract import build_listing_action_manifest
    from app.services.shadowbot_listing_sync import mapping_source_version

    path = service.master_data.ensure_shadowbot_locator(service.shadowbot_identity_mapping, platform_name=platform)
    batch = "BATCH-OBS-" + str(PLATFORMS.index(platform))
    manifest = build_listing_action_manifest(batch_id=batch, action_type="sync_status", task_items=None,
                                             identity_mapping=None, platform_name=platform,
                                             mapping_source_version=mapping_source_version(path))
    request = build_listing_action_request(manifest, execution_profile="production", applet_uri="",
                                          execution_attempt_id=batch.replace("BATCH", "ATTEMPT"))
    now = datetime.now(UTC).isoformat()
    with closing(runtime.connect_write()) as conn, conn:
        conn.execute("INSERT INTO shadowbot_batch_registry VALUES (?, 'sync_status', 5, ?, ?)", (batch, platform, now))
        conn.execute("""INSERT INTO shadowbot_listing_action_batches
                     (batch_id, contract_version, execution_profile, action_type, platform_name, manifest_sha256,
                      instruction_hash, execution_attempt_id, status, created_at, updated_at)
                     VALUES (?,5,'production','sync_status',?,?,?,?,'QUEUED',?,?)""",
                     (batch, platform, manifest["manifest_sha256"], request["instruction_hash"],
                      request["execution_attempt_id"], now, now))
    result = _result(request, scan_started_at=now)
    snapshot = result["snapshot"]
    snapshot["platform_name"] = platform
    for key in snapshot:
        if key.endswith("_at"):
            snapshot[key] = now
    item = _item(snapshot_id=snapshot["snapshot_id"], suffix="0001", sku=SKU,
                 name="艾莎", grade="A级", location="online_only" if online else "waiting_only")
    prefix = "online" if online else "waiting"
    item.update({prefix + "_observed_at": now, prefix + "_observed_price": "12.00",
                 prefix + "_observed_inventory": 20})
    snapshot["items"] = [item]
    result["ended_at"] = now
    result["result_payload_sha256"] = compute_listing_result_hash(result)
    import_listing_sync_result(runtime, request=request, result=result, result_file_sha256="a" * 64,
                               source_result_path="synthetic-scan.json")


def _decide(manual, platform, action):
    request = ManualTaskRequest(varieties=("艾莎",), grades=("A级",), platforms=(platform,), action=action,
                                price_value=Decimal("17") if action in {"SET_PRICE", "SET_ONLINE"} else None,
                                target_inventory=101 if action in {"UPDATE_EXPOSURE", "SET_ONLINE"} else None,
                                idempotency_key="decide-" + platform + action)
    preview = manual.preview(request)
    assert preview.creatable, preview
    return manual.create(request, expected_preview_digest=preview.preview_digest,
                         authenticated_subject="owner").task_ids


@pytest.mark.parametrize(("platform", "action", "online"), [
    (PLATFORMS[0], "SET_PRICE", True), ("锦成", "SET_ONLINE", False),
    (PLATFORMS[0], "SET_OFFLINE", True), ("寻梦", "UPDATE_EXPOSURE", False),
])
def test_authorization_through_worker_and_import(farm, platform, action, online):
    service, manual = farm
    _scan(service, platform, online)
    ids = _decide(manual, platform, action)
    prepared = service.prepare_execution(seed._admin(), ids, "authorize")
    receipt = service.submit_execution(seed._admin(), ids, prepared.confirmation_digest, "authorize")
    assert not receipt.execution_attempt_id and not receipt.shadowbot_run_id
    assert not list(service.queue_root.glob("inbox/*.ready.json"))
    assert len(service.continuations.active()) == 1
    route = prepared.action_type.value.upper()
    registry = UiaActionRegistry(enabled_actions=[(platform, route)])
    seen = []

    def execute(ctx, item):
        seen.append((ctx.request["platform_name"], item["internal_sku"]))
        ctx.mark_submit_intent(item_id=item["item_id"], detail_save=action == "UPDATE_EXPOSURE")
        now = datetime.now(UTC).isoformat()
        if action == "SET_PRICE":
            return dict(status="VERIFIED", side_effect_state="VERIFIED", submit_attempted=True,
                        submit_clicked_at=now, readback_observed_at=now, actual_price=item["target_price"])
        return dict(operation_result="VERIFIED", detail_effect_state="VERIFIED",
                    listing_effect_state="VERIFIED", readback_observed_at=now,
                    actual_status=item["target_status"], actual_inventory=item.get("target_inventory"),
                    actual_price=item.get("target_price"))

    registry.register(platform, route, execute)
    worker = UiaWriteWorker(service.queue_root, registry=registry, telemetry_collector=dict,
                            desktop_lock_factory=lambda: nullcontext(SimpleNamespace(abandoned=False)))
    worker.heartbeat()
    importer = ShadowBotResultImporter(service.runtime, ShadowBotFileQueueRunner(service.queue_root), service.queue_root)
    coordinator = TaskExecutionCoordinator(service, executor=importer.executor)
    assert coordinator.run_cycle()[0]["status"] == "TRACKING"
    request = read_checked_queue_json(next(worker.paths.inbox.glob("*.ready.json")))[0]
    assert (request["platform_name"], request["window_title"], request["executor_kind"], request["applet_uri"]) == (
        platform, platform, "WINDOWS_UIA", "")
    assert request["contract_version"] == (4 if action == "SET_PRICE" else 5)
    assert datetime.fromisoformat(request["expires_at"]) <= prepared.expires_at
    locator = service.master_data.ensure_shadowbot_locator(service.shadowbot_identity_mapping, platform_name=platform)
    identity = json.loads(locator.read_text(encoding="utf-8"))["mappings"][0]
    assert request["items"][0]["platform_product_identity_digest"] == identity["platform_product_identity_digest"]
    if action == "UPDATE_EXPOSURE":
        item = request["items"][0]
        assert (item["expected_old_inventory"], item["target_inventory"], item["target_price"]) == (20, 101, None)
        assert item["expected_old_status"] == item["target_status"] == "offline"
    assert coordinator.run_cycle()[0]["status"] == "TRACKING"
    assert worker.run(once=True)["processed"] == 1
    assert seen == [(platform, SKU)]
    importer.import_one(next(worker.paths.results.glob("*.result.json")))
    assert coordinator.run_cycle()[0]["status"] == "COMPLETE"
    assert not service.continuations.active()
    assert service.runtime.get_task(ids[0]).task_status.value == "success"
    if action == "UPDATE_EXPOSURE":
        fact = service.runtime.get_listing_status(platform, "艾莎", "A级")
        assert (fact.online_status, fact.platform_stock_qty, fact.current_price) == ("offline", 101, Decimal("12"))
        assert service.inventory.get_balance(SKU).current_qty == 72


def test_platform_locator_isolation_and_mixed_batch(farm):
    service, manual = farm
    paths = [service.master_data.ensure_shadowbot_locator(service.shadowbot_identity_mapping, platform_name=p)
             for p in PLATFORMS]
    assert len(set(paths)) == 3
    assert [json.loads(p.read_text(encoding="utf-8"))["platform_name"] for p in paths] == list(PLATFORMS)
    ids = [_decide(manual, p, "SET_PRICE")[0] for p in PLATFORMS]
    with pytest.raises(ExecutionAuthorizationConflict, match="同平台"):
        service.prepare_execution(seed._admin(), ids, "mixed")
    for p, task_id in zip(PLATFORMS, ids, strict=True):
        assert service.prepare_execution(seed._admin(), [task_id], p).platform_name == p


def test_exposure_reconcile_stays_on_original_platform_and_executor(farm):
    service, manual = farm
    platform = "寻梦"
    _scan(service, platform, online=False)
    ids = _decide(manual, platform, "UPDATE_EXPOSURE")
    prepared = service.prepare_execution(seed._admin(), ids, "unknown")
    service.submit_execution(seed._admin(), ids, prepared.confirmation_digest, "unknown")
    registry = UiaActionRegistry(enabled_actions=[(platform, "UPDATE_EXPOSURE"), (platform, "RECONCILE")])

    def drift(ctx, item):
        ctx.mark_submit_intent(item_id=item["item_id"], detail_save=True)
        return dict(operation_result="VERIFIED", actual_inventory=3, actual_status="offline",
                    readback_observed_at=datetime.now(UTC).isoformat())

    def reconcile(ctx, item):
        return dict(operation_result="VERIFIED", actual_inventory=101, actual_status="offline",
                    detail_effect_state="VERIFIED", readback_observed_at=datetime.now(UTC).isoformat())

    registry.register(platform, "UPDATE_EXPOSURE", drift)
    registry.register(platform, "RECONCILE", reconcile)
    worker = UiaWriteWorker(service.queue_root, registry=registry, telemetry_collector=dict,
                            desktop_lock_factory=lambda: nullcontext(SimpleNamespace(abandoned=False)))
    importer = ShadowBotResultImporter(service.runtime, ShadowBotFileQueueRunner(service.queue_root), service.queue_root)
    coordinator = TaskExecutionCoordinator(service, executor=importer.executor)
    worker.heartbeat()
    assert coordinator.run_cycle()[0]["status"] == "TRACKING"
    assert worker.run(once=True)["processed"] == 1
    result = next(worker.paths.results.glob("*.result.json"))
    assert read_checked_queue_json(result)[0]["batch_status"] == "UNKNOWN"
    importer.import_one(result)
    assert coordinator.run_cycle()[0]["status"] == "RECONCILING"
    pending = list(worker.paths.inbox.glob("*.ready.json"))
    assert len(pending) == 1
    request = read_checked_queue_json(pending[0])[0]
    assert (request["execution_mode"], request["platform_name"], request["executor_kind"]) == (
        "RECONCILE", platform, "WINDOWS_UIA")
    assert worker.run(once=True)["processed"] == 1
    importer.import_one(next(worker.paths.results.glob("*.result.json")))
    assert coordinator.run_cycle()[0]["status"] == "COMPLETE"
    assert not service.continuations.active()


def test_v5_changed_context_requires_new_confirmation(farm):
    service, manual = farm
    _scan(service, "锦成", online=False)
    ids = _decide(manual, "锦成", "SET_ONLINE")
    prepared = service.prepare_execution(seed._admin(), ids, "original")
    service.submit_execution(seed._admin(), ids, prepared.confirmation_digest, "original")
    service.executor_kind = None
    assert TaskExecutionCoordinator(service, executor=None).run_cycle()[0]["status"] == "RECONFIRM"
    assert not list(service.queue_root.glob("inbox/*.ready.json"))


def test_exposure_manual_rejects_invalid_quantities(farm):
    _, manual = farm
    for qty in (None, True, -1, 1.5, "1.5"):
        request = ManualTaskRequest(varieties=("艾莎",), grades=("A级",), platforms=("锦成",),
                                    action="UPDATE_EXPOSURE", target_inventory=qty)
        with pytest.raises(ManualTaskError, match="非负整数"):
            manual.preview(request)


@pytest.mark.parametrize("kind", [None, "", "SHADOWBOT", "WINDOWS_UIA", "invalid"])
def test_executor_environment(tmp_path, monkeypatch, kind):
    runtime = SQLiteRuntimeRepository(tmp_path / "runtime.db")
    runtime.init_schema()
    env = {"PRA_ENV": "development", "PRA_WEB_PUBLIC_SCHEME": "http", "PRA_COOKIE_SECURE": "false"}
    monkeypatch.delenv("PRA_EXECUTOR_KIND", raising=False)
    if kind is not None:
        env["PRA_EXECUTOR_KIND"] = kind
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    readers = (lambda: OperationsWebSettings.from_environment(env, project_root=tmp_path),
               lambda: build_execution_coordinator(runtime, SimpleNamespace(executor=None),
                                                   products=tmp_path / "products.xlsx", queue_dir=tmp_path / "queue").service)
    for read in readers:
        if kind == "invalid":
            with pytest.raises(ValueError, match="INVALID_EXECUTOR_KIND"):
                read()
        else:
            assert read().executor_kind == (kind or None)


def test_equal_exposure_is_already_applied_and_blockers_win():
    args = dict(action_type="update_exposure", internal_sku=SKU, gate_phase="PRE_PUBLISH", snapshot_valid=True,
                listing_location="waiting_only", observed_inventory=0, target_inventory=0)
    assert evaluate_automation_gate(**args).decision == "ALREADY_APPLIED"
    for overrides in ({"snapshot_valid": False}, {"target_inventory": True}, {"target_inventory": -1},
                      {"write_locks": [{"status": "ACTIVE"}]},
                      {"open_reviews": [{"blocked_actions": ["update_exposure"]}]}):
        assert evaluate_automation_gate(**(args | overrides)).decision == "BLOCKED"


def test_v20_price_authorization_survives_migration(tmp_path):
    service, original, _ = seed.execution_setup.__wrapped__(tmp_path)
    ids = ["TASK-PRICE-A"]
    prepared = service.prepare_execution(seed._admin(), ids, "legacy")
    service.submit_execution(seed._admin(), ids, prepared.confirmation_digest, "legacy")
    migrated = SQLiteRuntimeRepository(tmp_path / "v20.db")
    # Reproduce the four historical table definitions while retaining real v4 data.
    with closing(original.connect_read()) as source, closing(sqlite3.connect(migrated.db_path)) as old:
        for line in source.iterdump():
            if line.startswith("CREATE TABLE"):
                line = line.replace(", 'update_exposure'", "")
                if "CREATE TABLE execution_continuations" in line:
                    line = line.replace("REFERENCES shadowbot_batch_registry(batch_id)",
                                        "REFERENCES shadowbot_commit_batches(batch_id)")
                if "action_type = 'update_exposure'" in line:
                    first = line.rindex("OR (", 0, line.index("action_type = 'update_exposure'"))
                    end = line.index("AND typeof(target_inventory) = 'integer'", first)
                    line = line[:first] + line[line.index(")", end + len("AND typeof(target_inventory) = 'integer'")) + 1:]
            old.execute(line)
        old.execute("DELETE FROM runtime_schema_migrations WHERE schema_version=21")
        old.commit()
        assert old.execute("PRAGMA foreign_key_list(execution_continuations)").fetchone()[2] == "shadowbot_commit_batches"
        history = old.execute("SELECT * FROM execution_continuations").fetchall()
        assert len(history) == 1
        tables = old.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    migrated.init_schema()
    migrated.init_schema()
    assert migrated.check_schema_health().ok
    with closing(sqlite3.connect(migrated.db_path)) as db:
        assert tables == db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        assert history == db.execute("SELECT * FROM execution_continuations").fetchall()
        assert db.execute("PRAGMA foreign_key_list(execution_continuations)").fetchone()[2] == "shadowbot_batch_registry"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        for statement in ("DELETE FROM execution_continuations", "UPDATE execution_continuations SET envelope_json='{}'"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                db.execute(statement)
