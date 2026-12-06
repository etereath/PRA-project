from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
import json
import sqlite3

import pytest

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
from app.enums import AutomationRunStatus
from app.operations_web.app import create_application
from app.operations_web.composition import OperationsWebPaths, OperationsWebSettings, build_container
from app.operations_web.queries import OperationsQueryService
from app.operations_web.read_models import ReadState
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.authoritative_inventory import sqlite_logical_snapshot_sha256
from app.services.current_sales import (
    CurrentSalesQueryService,
    CurrentSalesScope,
    DirectSalesEvidence,
    select_current_sales,
)
from app.services.operational_time import OperationalTimeService
from app.services.order_observation import (
    OrderObservationError,
    OrderObservationImporter,
)
from tests.test_order_observation import (
    NOW,
    SCHEDULED_FOR,
    _batch,
    _importer,
    _mappings,
    _runtime_with_order_claim,
    _success_outcome,
)
from tests.test_operations_web_read_models import _call_app, _login


CADENCE = timedelta(minutes=15)
SCOPE = CurrentSalesScope(
    MAYI_HUATUAN_PLATFORM,
    date(2026, 7, 31),
    "合成玫瑰甲",
    "A级",
    "扎",
)
START = OperationalTimeService().platform_trade_day_window(SCOPE.platform_trade_date)[0]


def _read(runtime, *, now=NOW, name="合成玫瑰甲", grade="A级"):
    return CurrentSalesQueryService(runtime).read(
        platform_name=MAYI_HUATUAN_PLATFORM,
        platform_product_name=name,
        grade=grade,
        now=now,
        expected_cadence=CADENCE,
    )


def _evidence(quantity, at, *, provider="CURRENT_TRADE_DAY_SALES", ref="aggregate"):
    return DirectSalesEvidence(
        SCOPE,
        provider,
        quantity,
        START,
        at,
        at,
        at,
        CADENCE,
        ref,
        "sha256:" + "a" * 64,
    )


def test_import_to_query_preserves_aggregate_and_replay_without_writes(tmp_path):
    runtime, repository, claim = _runtime_with_order_claim(tmp_path)
    batch = _batch(claim)
    imported = _importer(runtime).import_batch(batch, mappings=_mappings(), claim=claim)
    assert imported.batch_status == "PARTIAL"  # only SKU mapping is ambiguous
    assert (
        repository.get_run(claim.run.run_id).run_status is AutomationRunStatus.RUNNING
    )
    before = sqlite_logical_snapshot_sha256(runtime)
    state = _read(runtime)
    aggregate = _read(runtime, name="合成玫瑰乙", grade="B级")
    assert (state.quantity, state.quality, state.freshness) == (4, "CONFIRMED", "FRESH")
    assert (aggregate.quantity, aggregate.granularity) == (1, "VARIETY_GRADE")
    assert state.selected.source_ref == imported.observation_batch_id
    assert state.selected.content_sha256 == imported.content_sha256
    assert state.selected.observed_at == batch.items[0].observed_at
    assert not state.rejected_sources
    assert sqlite_logical_snapshot_sha256(runtime) == before
    assert (
        _importer(runtime)
        .import_batch(batch, mappings=_mappings(), claim=claim)
        .replayed
    )
    restarted = SQLiteRuntimeRepository(runtime.db_path)
    assert _read(restarted) == state
    changed = replace(
        batch, items=(replace(batch.items[0], order_qty=99), *batch.items[1:])
    )
    with pytest.raises(OrderObservationError, match="different content"):
        _importer(runtime).import_batch(changed, mappings=_mappings(), claim=claim)
    assert _read(runtime) == state


def test_query_distinguishes_missing_partial_and_verified_empty(tmp_path):
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    missing = _read(runtime)
    assert missing.quantity is None and missing.freshness == "MISSING"
    empty = replace(_batch(claim), items=(), end_marker_kind="TRUSTED_EMPTY")
    _importer(runtime).import_batch(empty, mappings=_mappings(), claim=claim)
    zero = _read(runtime)
    assert zero.quantity == 0 and zero.quality == "CONFIRMED"
    assert zero.selected.observed_at == empty.scan_started_at


def test_partial_source_is_not_a_confirmed_lower_bound_or_zero(tmp_path):
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    partial = replace(
        _batch(claim),
        batch_status="PARTIAL",
        capability_result="FAILED",
        scope_complete=False,
        end_marker_verified=False,
        end_marker_kind="",
        error_code="ORDER_SCROLL_INCOMPLETE",
    )
    _importer(runtime).import_batch(partial, mappings=_mappings(), claim=claim)
    result = _read(runtime)
    assert result.quantity is None and result.quality == "UNAVAILABLE"
    assert result.rejected_sources == (
        (partial.observation_batch_id, "SOURCE_NOT_QUALIFIED"),
    )


def test_new_failed_scan_keeps_prior_fact_without_renewing_freshness(tmp_path):
    runtime, repository, claim = _runtime_with_order_claim(tmp_path)
    first = _batch(claim)
    _importer(runtime).import_batch(first, mappings=_mappings(), claim=claim)
    assert repository.finish_run(claim, _success_outcome(), now=NOW)
    later = SCHEDULED_FOR + timedelta(minutes=10)
    time_service = OperationalTimeService()
    parent, _ = repository.ensure_run(
        job=repository.get_job("FULL"),
        scheduled_for=later,
        time_context=time_service.classify(later),
        initial_status=AutomationRunStatus.SCHEDULED,
        now=later,
    )
    parent_claim = repository.claim_run(
        run_id=parent.run_id,
        owner_token="later-parent",
        now=later,
        lease_seconds=600,
    )
    assert parent_claim is not None
    child, _ = repository.ensure_child_run_fenced(
        parent_claim,
        repository.get_job("ORDER"),
        relation_type="ORDER_SCAN_CHILD",
        now=later,
    )
    assert repository.finish_run(parent_claim, _success_outcome(), now=later)
    child_claim = repository.claim_run(
        run_id=child.run_id,
        owner_token="later-order",
        now=later,
        lease_seconds=600,
    )
    assert child_claim is not None
    repository.bind_order_scan_target_trade_date(
        child_claim,
        target_trade_date=SCOPE.platform_trade_date,
        now=later,
    )
    failed = replace(
        first,
        observation_batch_id="FAILED-LATER",
        automation_run_id=child.run_id,
        scan_started_at=later,
        scan_completed_at=later + timedelta(minutes=1),
        capability_result="FAILED",
        batch_status="FAILED",
        scope_complete=False,
        end_marker_verified=False,
        end_marker_kind="",
        items=(),
        error_code="ORDER_PAGE_NOT_LOADED",
    )
    OrderObservationImporter(
        runtime,
        operational_time=time_service,
        clock=lambda: later + timedelta(minutes=2),
    ).import_batch(failed, mappings=_mappings(), claim=child_claim)
    result = _read(runtime, now=later + timedelta(minutes=2))
    assert result.quantity == 4 and result.freshness == "FRESH"
    assert result.selected.source_ref == first.observation_batch_id
    assert result.rejected_sources == (("FAILED-LATER", "SOURCE_NOT_QUALIFIED"),)
    assert _read(runtime, now=later + timedelta(minutes=10)).freshness == "STALE"


@pytest.mark.parametrize(
    "corruption", ["quantity", "missing_row", "metadata", "run_target"]
)
def test_query_rejects_corrupted_persisted_source(tmp_path, corruption, monkeypatch):
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    _importer(runtime).import_batch(_batch(claim), mappings=_mappings(), claim=claim)
    if corruption == "run_target":
        with closing(runtime.connect_write()) as connection:
            connection.execute(
                "UPDATE automation_runs SET platform_trade_date = '2026-07-30' WHERE run_id = ?",
                (claim.run.run_id,),
            )
            connection.commit()
    else:
        # Fault-inject the read boundary; never disable the immutable DB guards.
        original_connect = runtime.connect_read

        def corrupted_read():
            connection = original_connect()

            def row_factory(cursor, values):
                row = dict(sqlite3.Row(cursor, values))
                if corruption == "quantity" and "order_qty" in row:
                    row["order_qty"] = 99
                if "requested_range_json" in row:
                    if corruption == "metadata":
                        row["requested_range_json"] = "[]"
                    elif corruption == "missing_row":
                        metadata = json.loads(row["requested_range_json"])
                        metadata["source_row_count"] += 1
                        row["requested_range_json"] = json.dumps(metadata)
                return row

            connection.row_factory = row_factory
            return connection

        monkeypatch.setattr(runtime, "connect_read", corrupted_read)
    result = _read(runtime)
    assert result.quantity is None and result.rejected_sources


def test_freshness_uses_observed_row_and_trade_day_uses_only_platform_cutoff(tmp_path):
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    batch = _batch(claim)
    _importer(runtime).import_batch(batch, mappings=_mappings(), claim=claim)
    # Completion at 09:03 and import at 09:05 cannot renew a 09:01 row.
    stale = _read(runtime, now=batch.items[0].observed_at + CADENCE)
    assert stale.quantity == 4 and stale.freshness == "STALE"
    before_received = _read(runtime, now=batch.scan_completed_at)
    assert before_received.quantity is None
    after_cutoff = _read(runtime, now=SCHEDULED_FOR + timedelta(hours=1))
    after_planning = _read(runtime, now=SCHEDULED_FOR + timedelta(hours=3))
    assert after_cutoff.quantity is None and after_planning.quantity is None
    assert after_cutoff.scope.platform_trade_date == date(2026, 8, 1)
    assert (
        after_planning.scope.platform_trade_date
        == after_cutoff.scope.platform_trade_date
    )


def test_cumulative_takeover_uses_observation_time_and_does_not_sum_or_clamp():
    earlier = _evidence(22, NOW - timedelta(minutes=3))
    later = _evidence(25, NOW - timedelta(minutes=1), ref="aggregate-new")
    old_orders = _evidence(
        23,
        NOW - timedelta(minutes=2),
        provider="CURRENT_DAY_ORDERS",
        ref="orders-old",
    )
    takeover = _evidence(27, NOW, provider="CURRENT_DAY_ORDERS", ref="orders-new")

    def select(values):
        return select_current_sales(SCOPE, values, now=NOW, coverage_started_at=START)

    assert select([later, earlier, old_orders]).quantity == 25
    assert select([later, earlier, old_orders, takeover]).quantity == 27
    # A proven newer correction may reduce the cumulative value; max(qty) is wrong.
    assert select([earlier, later, replace(takeover, quantity=24)]).quantity == 24
    assert select([later, later]).quantity == 25
    incompatible = [
        replace(takeover, scope=replace(SCOPE, unit="枝")),
        replace(takeover, scope=replace(SCOPE, platform_trade_date=date(2026, 8, 1))),
        replace(takeover, scope=replace(SCOPE, grade="B级")),
        replace(takeover, scope=replace(SCOPE, platform_name="other")),
        replace(takeover, coverage_started_at=START + timedelta(hours=1)),
    ]
    assert select([later, *incompatible]).quantity == 25


def test_overlapping_conflicting_scans_keep_evidence_without_inventing_current():
    old = replace(
        _evidence(22, NOW - timedelta(minutes=2)), observed_through=NOW, received_at=NOW
    )
    new = _evidence(25, NOW - timedelta(minutes=1), ref="second")
    result = select_current_sales(SCOPE, [old, new], now=NOW, coverage_started_at=START)
    assert result.quantity is None and result.quality == "CONFLICT"
    assert len(result.evidence) == 2
    recovered = _evidence(26, NOW + timedelta(minutes=1), ref="recovered")
    result = select_current_sales(
        SCOPE,
        [old, new, recovered],
        now=recovered.received_at,
        coverage_started_at=START,
    )
    assert result.quantity == 26


def test_operations_query_seam_consumes_real_imported_orders(tmp_path):
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    _importer(runtime).import_batch(_batch(claim), mappings=_mappings(), claim=claim)
    paths = OperationsWebPaths(
        runtime.db_path,
        tmp_path / "products.xlsx",
        tmp_path / "price.xlsx",
        tmp_path / "listing.xlsx",
        tmp_path / "queue",
    )
    queries = OperationsQueryService(runtime, paths, now_provider=lambda: NOW)
    before = sqlite_logical_snapshot_sha256(runtime)
    result = queries.current_sales(
        platform_name=MAYI_HUATUAN_PLATFORM,
        platform_product_name="合成玫瑰甲",
        grade="A级",
        expected_cadence=CADENCE,
    )
    assert result == _read(runtime)
    assert sqlite_logical_snapshot_sha256(runtime) == before
    assert not paths.queue_root.exists()


@pytest.mark.parametrize(
    ("scenario", "expected_quantity", "expected_state", "message"),
    [
        ("complete", 5, ReadState.READY, "当前销量可用"),
        ("missing", None, ReadState.UNAVAILABLE, "当前销量不可用"),
        ("empty", 0, ReadState.TRUSTWORTHY_ZERO, "可信零销量"),
        ("partial", None, ReadState.UNAVAILABLE, "当前销量不可用"),
        ("stale", 5, ReadState.STALE, "销量已过期"),
        ("conflict", None, ReadState.INCOMPLETE, "销量来源冲突"),
        ("offsetting-conflict", None, ReadState.INCOMPLETE, "销量来源冲突"),
    ],
)
def test_current_sales_http_pages_share_qualified_source(
    tmp_path, monkeypatch, scenario, expected_quantity, expected_state, message,
):
    runtime, repository, claim = _runtime_with_order_claim(tmp_path)
    batch = _batch(claim)
    if scenario == "empty":
        batch = replace(batch, items=(), end_marker_kind="TRUSTED_EMPTY")
    elif scenario == "partial":
        batch = replace(batch, batch_status="PARTIAL", capability_result="FAILED",
                        scope_complete=False, end_marker_verified=False, end_marker_kind="",
                        error_code="ORDER_SCROLL_INCOMPLETE")
    if scenario != "missing":
        _importer(runtime).import_batch(batch, mappings=_mappings(), claim=claim)
    if scenario in {"conflict", "offsetting-conflict"}:
        items = list(batch.items)
        items[0] = replace(items[0], order_qty=items[0].order_qty + 1)
        if scenario == "offsetting-conflict":
            items[0] = replace(batch.items[0], order_qty=batch.items[0].order_qty - 1)
            items[-1] = replace(items[-1], order_qty=items[-1].order_qty + 1)
        assert repository.finish_run(claim, _success_outcome(), now=NOW)
        parent, _ = repository.ensure_run(
            job=repository.get_job("FULL"), scheduled_for=NOW,
            time_context=OperationalTimeService().classify(NOW),
            initial_status=AutomationRunStatus.SCHEDULED, now=NOW,
        )
        parent_claim = repository.claim_run(
            run_id=parent.run_id, owner_token="conflict-parent", now=NOW, lease_seconds=600,
        )
        assert parent_claim is not None
        child, _ = repository.ensure_child_run_fenced(
            parent_claim, repository.get_job("ORDER"), relation_type="ORDER_SCAN_CHILD", now=NOW,
        )
        assert repository.finish_run(parent_claim, _success_outcome(), now=NOW)
        claim = repository.claim_run(
            run_id=child.run_id, owner_token="conflict-order", now=NOW, lease_seconds=600,
        )
        assert claim is not None
        repository.bind_order_scan_target_trade_date(claim, target_trade_date=SCOPE.platform_trade_date, now=NOW)
        _importer(runtime).import_batch(
            replace(batch, observation_batch_id="CONFLICTING-BATCH", automation_run_id=child.run_id, items=tuple(items)),
            mappings=_mappings(), claim=claim,
        )
    paths = OperationsWebPaths(runtime.db_path, tmp_path / "products.xlsx",
                               tmp_path / "price.xlsx", tmp_path / "listing.xlsx", tmp_path / "queue")
    container = build_container(OperationsWebSettings(
        environment="development", public_scheme="http", cookie_secure=False,
        admin_username="admin", admin_password="synthetic-password", paths=paths,
    ))
    app = create_application(container, current_sales_expected_cadence=CADENCE)
    now = NOW + CADENCE if scenario == "stale" else NOW
    app.queries.now_provider = lambda: now
    for path in ("/today", "/database/quality"):
        assert _call_app(app, path=path)[0] == "303 See Other"
    cookie = _login(app, container)

    def no_legacy_sales(*args, **kwargs):
        raise AssertionError("current page must not consume Settlement summaries")

    monkeypatch.setattr(app.queries.summaries, "list_summaries_page", no_legacy_sales)
    before = sqlite_logical_snapshot_sha256(runtime)
    view = CurrentSalesQueryService(runtime).read_all(
        platform_name=MAYI_HUATUAN_PLATFORM, now=now, expected_cadence=CADENCE,
    )
    assert view.total.quantity == expected_quantity
    assert view.total.granularity == "PLATFORM"
    today = app.queries.today()
    quality = app.queries.database(section="quality", dataset="freshness", page=1,
                                   trade_date=None, platform_name="")
    assert today.state.state == quality.table.state.state == expected_state
    assert today.products.rows == quality.table.rows
    assert today.metrics[0].value == ("—" if expected_quantity is None else f"{expected_quantity} 扎")
    if scenario == "complete":
        assert {item.scope.grade: item.quantity for item in view.groups} == {"a级": 4, "b级": 1}
        assert all(item.granularity == "VARIETY_GRADE" for item in view.groups)
    for path in ("/today", "/database/quality"):
        status, _, body = _call_app(app, path=path, cookie=cookie)
        assert status == "200 OK"
        assert message in body and "当前销量与新鲜度" in body
    for query in ("trade_date=2026-07-30", "platform=unsupported"):
        status, _, body = _call_app(app, path="/database/quality", query=query, cookie=cookie)
        assert status == "200 OK"
        assert ("非当前交易日" if query.startswith("trade_date") else "来源不可用") in body
    assert sqlite_logical_snapshot_sha256(runtime) == before
    assert not paths.queue_root.exists()
