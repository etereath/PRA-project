from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from app.enums import AutomationRunStatus
from app.repositories.automation_repository import AutomationLeaseLostError
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.current_sales import CurrentSalesQueryService
from app.services.current_sales_observation import (
    SALES_OBSERVATION_EVENT,
    CurrentTradeDaySalesCapture,
    CurrentTradeDaySalesRow,
    import_current_sales_capture,
)
from app.services.current_sales_recovery import CurrentSalesRecoveryService
from app.services.daily_closing import DailyClosingService
from app.services.operational_time import OperationalTimeService
from tests.test_current_sales import CADENCE, NOW, SCOPE
from tests.test_current_sales_recovery import Reader, _runtime
from tests.test_daily_supply import _inventory
from tests.test_order_observation import _mappings


def _capture(now=NOW):
    return CurrentTradeDaySalesCapture(
        OperationalTimeService().classify(now).platform_trade_date,
        now - timedelta(seconds=2),
        now - timedelta(seconds=1),
        (CurrentTradeDaySalesRow("合成玫瑰甲", "A级", 7),),
        "扎",
        True,
        "NO_MORE",
        "EXPLICIT_PAGE_DATE",
        "a" * 64,
        "b" * 64,
    )


def test_uia_composition_retires_current_order_authority_without_deleting_history(tmp_path):
    from app.services.uia_listing_runtime import uia_listing_jobs
    from tests.test_current_sales import _read
    from tests.test_order_observation import _batch, _importer, _runtime_with_order_claim
    runtime, repo, claim = _runtime_with_order_claim(tmp_path)
    _importer(runtime).import_batch(_batch(claim), mappings=_mappings(), claim=claim)
    assert _read(runtime).quantity == 4
    with runtime.connect_read() as connection:
        before = [dict(row) for row in connection.execute("SELECT * FROM order_observation_items")]
    for job in uia_listing_jobs():
        repo.upsert_job(job, now=NOW)
    state = _read(runtime)
    assert state.quantity is None and state.quality == "UNAVAILABLE"
    with runtime.connect_read() as connection:
        assert [dict(row) for row in connection.execute("SELECT * FROM order_observation_items")] == before


class CumulativeReader(Reader):
    def __init__(self):
        super().__init__()
        self.cumulative = _capture()
        self.cumulative_calls = 0
        self.ack_failure = False

    def read_current_trade_day_sales_read_only(self, request):
        assert request.execution_mode == "READ_ONLY"
        self.cumulative_calls += 1
        return self.cumulative

    def acknowledge_last_result(self):
        if self.ack_failure:
            raise OSError("synthetic ACK loss")


def _run(service, reader, now=NOW):
    return service.run_cycle(
        reader=reader,
        mappings_provider=_mappings,
        clock=lambda: now,
        owner_token="cumulative-test",
        regular_observation=True,
    )


def test_cumulative_host_restart_then_new_cumulative_keeps_inventory(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    before = _inventory(runtime)
    reader = CumulativeReader()
    assert not _run(service, reader).errors
    state = service.current(now=NOW)
    assert state.quantity == 7 and state.selected.provider == "CURRENT_TRADE_DAY_SALES"
    assert service.health(state, now=NOW).level == "S0"
    assert reader.calls == 0 and reader.cumulative_calls == 1
    restarted = CurrentSalesRecoveryService(
        SQLiteRuntimeRepository(runtime.db_path), expected_cadence=CADENCE
    )
    assert restarted.current(now=NOW) == state
    _run(restarted, reader)
    assert reader.cumulative_calls == 1
    later = NOW + CADENCE
    reader.cumulative = replace(
        _capture(later),
        rows=(CurrentTradeDaySalesRow("合成玫瑰甲", "A级", 9),),
    )
    assert not _run(restarted, reader, later).errors
    current = restarted.current(now=later)
    assert current.quantity == 9 and current.selected.provider == "CURRENT_TRADE_DAY_SALES"
    assert reader.calls == 0
    assert len(current.evidence) == 2
    view = CurrentSalesQueryService(runtime).read_all(
        platform_name=SCOPE.platform_name, now=later, expected_cadence=CADENCE
    )
    assert sum(group.quantity for group in view.groups) == 9
    assert _inventory(runtime) == before


@pytest.mark.parametrize("today_available", [False, True])
def test_owner_qualified_uia_keeps_closing_separate_from_midnight_source(tmp_path, today_available):
    from app.adapters.mayi_huatuan_uia import MayiHuatuanCurrentSalesUiaReader
    from tests.test_mayi_huatuan_uia import ScriptedCurrentSalesPort, ScriptedProductPort, _tree, _frozen, _header, _card, _native_snapshot, _native_parent_hash

    class Port(ScriptedCurrentSalesPort):
        def open_order_date_read_only(self, target):
            self.opened.append(target)
            quantity = 5 if target == SCOPE.platform_trade_date else 9
            header = _header(quantity, str(quantity * 4), day=target)
            header[header.index("买家:") + 1] = "1"
            card = _card("90001", quantity, str(quantity * 4), sequence=3)
            card = [f"下单时间：{target.isoformat()} 00:00:00" if token.startswith("下单时间：") else token for token in card]
            self.views = iter([_tree(header + card + ["没有更多了"])] * 2)

    class TodayPort(Port):
        open_today_supply_read_only = ScriptedProductPort.open_today_supply_read_only
        observe_today_supply_page = ScriptedProductPort.observe_product_page
        scroll_today_supply_read_only = ScriptedProductPort.scroll_today_supply_read_only

        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.page = None
            self.product_views = {}

    runtime, _, service = _runtime(tmp_path)
    before = _inventory(runtime)
    tokens = _frozen(quantity="7")
    tokens[tokens.index("D")] = "A"
    port = (TodayPort if today_available else Port)(quantity="7", frozen=[_tree(tokens)] * 2, now=NOW + timedelta(hours=2))
    reader = MayiHuatuanCurrentSalesUiaReader(port, clock=lambda: port.now,
        monotonic=lambda: port.elapsed, sleeper=port.advance)
    closing = DailyClosingService(runtime)
    closing.install_jobs(now=port.now)

    def cycle(current):
        result = current.run_cycle(reader=reader, mappings_provider=_mappings,
            clock=lambda: port.now, owner_token="synthetic-owner-uia", regular_observation=True)
        assert not result.errors

    cycle(service)
    frozen = service.current(now=port.now)
    assert frozen.quantity == 7 and frozen.selected.provider == "CURRENT_TRADE_DAY_SALES"
    assert closing.view(SCOPE.platform_trade_date)["history"][0]["quantity"] == 5
    restarted = CurrentSalesRecoveryService(SQLiteRuntimeRepository(runtime.db_path), expected_cadence=CADENCE)
    assert restarted.current(now=port.now) == frozen
    calls = list(port.opened)
    cycle(restarted)
    assert port.opened == calls  # fresh fact and locked Closing both survive restart
    # Midnight of the same sales day cannot trigger an intraday order read.
    port.now = port.now.replace(hour=16, minute=0, second=0, microsecond=0)
    # Tomorrow-stock clears at midnight. That zero is not a current-sales fact,
    # even when today's replacement source is temporarily unavailable.
    port.home_views = iter([["今日供应", "9", "扎", "明日备货", "0", "扎"]] * 4)
    port.views = iter([_tree(["商品名称", "汇总数量", "金额", "暂无信息"])] * 2)
    target = OperationalTimeService().classify(port.now).platform_trade_date
    if today_available:
        snapshot = _native_snapshot("today", now=port.now, grade="A级", qty="9")
        snapshot = replace(snapshot, source_context={**snapshot.source_context,
            "selected_date": target.isoformat()})
        snapshot.source_context["parent_content_sha256"] = _native_parent_hash(snapshot.source_context)
        port.product_views = {"today": iter([snapshot] * 4)}
    restarted.run_cycle(reader=reader, mappings_provider=_mappings,
        clock=lambda: port.now, owner_token="synthetic-owner-uia", regular_observation=True)
    assert port.opened == calls + ([("today", target)] if today_available else [])
    current = restarted.current(now=port.now)
    expected_quantity = 9 if today_available else 7
    assert current.quantity == expected_quantity and current.selected.provider == "CURRENT_TRADE_DAY_SALES"
    assert current.freshness == ("FRESH" if today_available else "STALE") and len(current.evidence) == (2 if today_available else 1)
    aggregate = CurrentSalesQueryService(runtime).read_all(platform_name=SCOPE.platform_name,
        now=port.now, expected_cadence=CADENCE)
    assert sum(row.quantity for row in aggregate.groups) == expected_quantity
    assert closing.view(SCOPE.platform_trade_date)["history"][0]["quantity"] == 5
    assert _inventory(runtime) == before
    if today_available:
        after_restart = CurrentSalesRecoveryService(SQLiteRuntimeRepository(runtime.db_path), expected_cadence=CADENCE)
        assert after_restart.current(now=port.now).quantity == 9
        calls = list(port.opened)
        cycle(after_restart)
        assert port.opened == calls


@pytest.mark.parametrize("cutoff", [17, 18])
def test_owner_basis_cannot_label_another_time_policy_as_18_hour_coverage(cutoff):
    from datetime import time
    from app.services.current_sales_observation import _normalize, CURRENT_SALES_ORDER_JOB_ID
    from app.services.operational_time import OperationalTimePolicy

    now = NOW - timedelta(hours=6)  # same date under both policies, before noon
    time_service = OperationalTimeService(OperationalTimePolicy(
        policy_version=f"synthetic-hour-{cutoff}", platform_cutoff_local_time=time(cutoff)))
    context = time_service.classify(now)
    capture = replace(_capture(now), date_basis="OWNER_CONFIRMED_SALES_DAY")
    run = {"run_id": "synthetic-owner-policy", "job_id": CURRENT_SALES_ORDER_JOB_ID,
           "job_type": "ORDER_SCAN", "platform_name": SCOPE.platform_name,
           "platform_trade_date": context.platform_trade_date.isoformat(),
           "time_policy_version": context.time_policy_version}
    if cutoff == 17:
        with pytest.raises(ValueError, match="coverage does not match time policy"):
            _normalize(capture, run, time_service, now)
    else:
        assert _normalize(capture, run, time_service, now)["date_basis"] == capture.date_basis


@pytest.mark.parametrize(
    "change",
    [
        {"date_basis": "PAGE_TITLE_AND_CLOCK"},
        {"date_evidence_sha256": ""},
        {"scope_complete": False},
        {"unit": "枝"},
        {"rows": (), "end_marker": "NO_MORE"},
        {"rows": (CurrentTradeDaySalesRow("合成玫瑰甲", "A级", True),)},
        {"rows": (CurrentTradeDaySalesRow("合成玫瑰甲", "A级", 1),) * 2},
    ],
)
def test_unqualified_capture_never_becomes_zero_or_falls_back_to_orders(
    tmp_path, change
):
    runtime, _, service = _runtime(tmp_path)
    reader = CumulativeReader()
    reader.cumulative = replace(reader.cumulative, **change)
    _run(service, reader)
    assert service.current(now=NOW).quantity is None
    assert reader.calls == 0
    with closing(runtime.connect_read()) as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM automation_run_events WHERE event_type=?",
                (SALES_OBSERVATION_EVENT,),
            ).fetchone()[0]
            == 0
        )


def test_ack_loss_preserves_committed_observation_without_repeat_read(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    reader = CumulativeReader()
    reader.ack_failure = True
    _run(service, reader)
    assert service.current(now=NOW).quantity == 7
    _run(CurrentSalesRecoveryService(runtime, expected_cadence=CADENCE), reader)
    assert reader.cumulative_calls == 1


def test_live_claim_concurrent_replay_conflict_fencing_and_corruption(tmp_path):
    runtime, repository, service = _runtime(tmp_path)
    reader = CumulativeReader()
    # Intercept the existing handler's live lease, without an alternate writer.
    captures = []
    original = reader.read_current_trade_day_sales_read_only

    def read(request):
        run = repository.get_run(request.automation_run_id)
        from app.automation_models import AutomationRunClaim

        claim = AutomationRunClaim(
            run, run.lease_owner, run.lease_version, run.lease_expires_at, False
        )
        captures.append(claim)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda _: import_current_sales_capture(
                        runtime, reader.cumulative, claim=claim, now=NOW
                    ),
                    range(2),
                )
            )
        assert results[0] == results[1]
        with pytest.raises(ValueError, match="different content"):
            import_current_sales_capture(
                runtime,
                replace(
                    reader.cumulative,
                    rows=(CurrentTradeDaySalesRow("合成玫瑰甲", "A级", 8),),
                ),
                claim=claim,
                now=NOW,
            )
        return original(request)

    reader.read_current_trade_day_sales_read_only = read
    outcome = _run(service, reader)
    assert not outcome.errors
    assert service.current(now=NOW).quantity == 7
    with pytest.raises(AutomationLeaseLostError):
        import_current_sales_capture(
            runtime, reader.cumulative, claim=captures[0], now=NOW
        )
    with closing(runtime.connect_write()) as connection, connection:
        events = connection.execute(
            "SELECT * FROM automation_run_events WHERE event_type=?",
            (SALES_OBSERVATION_EVENT,),
        ).fetchall()
        assert len(events) == 1
        payload = json.loads(events[0]["payload_json"])
        payload["observation"]["rows"][0]["quantity"] = 99
        connection.execute(
            "UPDATE automation_run_events SET payload_json=? WHERE event_id=?",
            (json.dumps(payload), events[0]["event_id"]),
        )
    state = service.current(now=NOW)
    assert state.quantity is None and state.rejected_sources


def test_verified_empty_and_cross_cutoff_do_not_reuse_yesterday(tmp_path):
    runtime, repository, service = _runtime(tmp_path)
    reader = CumulativeReader()
    reader.cumulative = replace(reader.cumulative, rows=(), end_marker="TRUSTED_EMPTY")
    _run(service, reader)
    assert service.current(now=NOW).quantity == 0
    next_day = NOW + timedelta(hours=2)
    assert service.current(now=next_day).quantity is None
    # An old observation cannot be bound to the next day's live claim.
    _run(service, reader, next_day)
    assert service.current(now=next_day).quantity is None
    assert any(
        run.run_status == AutomationRunStatus.FAILED for run in repository.list_runs()
    )


def test_frozen_current_and_historical_closing_use_separate_reader_methods(tmp_path):
    runtime, _, service = _runtime(tmp_path)
    before = _inventory(runtime)
    now = NOW + timedelta(hours=2)
    closing_service = DailyClosingService(runtime)
    closing_service.install_jobs(now=now)
    reader = CumulativeReader()
    reader.cumulative = _capture(now)
    reader.capture = replace(
        reader.capture,
        scan_started_at=now - timedelta(seconds=1),
        scan_completed_at=now,
        rows=tuple(replace(row, observed_at=now) for row in reader.capture.rows),
    )
    assert not _run(service, reader, now).errors
    assert reader.cumulative_calls == 1 and reader.calls == 1
    assert service.current(now=now).quantity == 7
    assert service.current(
        now=now
    ).scope.platform_trade_date == SCOPE.platform_trade_date + timedelta(days=1)
    history = closing_service.view(SCOPE.platform_trade_date)
    assert len(history["history"]) == 1 and history["history"][0]["quantity"] == 5
    assert _inventory(runtime) == before


def test_cumulative_provider_label_follows_persisted_source_across_web_pages(tmp_path):
    from app.operations_web.app import create_application
    from app.operations_web.composition import OperationsWebPaths, OperationsWebSettings, build_container
    from app.operations_web.supply import render_supply
    from tests.test_operations_web_read_models import _call_app, _login

    runtime, _, service = _runtime(tmp_path)
    _run(service, CumulativeReader())
    container = build_container(OperationsWebSettings(
        environment="development", public_scheme="http", cookie_secure=False,
        admin_username="admin", admin_password="synthetic-password",
        paths=OperationsWebPaths(runtime.db_path, tmp_path / "products.xlsx",
            tmp_path / "price.xlsx", tmp_path / "listing.xlsx", tmp_path / "queue")))
    app = create_application(container, current_sales_expected_cadence=CADENCE)
    app.queries.now_provider = lambda: NOW
    cookie = _login(app, container)
    for path in ("/today", "/database/quality"):
        status, _, body = _call_app(app, path=path, cookie=cookie)
        assert status == "200 OK"
        assert "平台累计销量观察" in body
        assert "完整订单页" not in body
    model = {"variety": "合成玫瑰甲", "grade": "A级", "unit": "扎", "fact_date": SCOPE.platform_trade_date,
             "reference_quantity": None, "supply": None, "carryover": None,
             "commitment": service.current(now=NOW), "problems": [], "current": {}, "history": []}
    assert "平台累计销量观察" in render_supply(model, groups=[("合成玫瑰甲", "A级", "扎")], csrf_token="synthetic")
