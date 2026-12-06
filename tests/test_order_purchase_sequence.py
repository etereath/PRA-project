from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
import json

import pytest

from app.adapters.mayi_huatuan_order import (
    MAYI_HUATUAN_PLATFORM, MayiHuatuanOrderReadOnlyAdapter, page_capture_from_json,
)
from app.services.current_sales import CurrentSalesQueryService
from app.repositories.operational_summary_repository import OperationalSummaryRepository
from app.services.operational_time import OperationalTimeService
from app.services.order_observation import (
    OrderObservationError, normalize_order_observation_batch, order_batch_content_sha256,
)
from tests.test_order_observation import (
    FIXTURE, NOW, FixtureReader, _runtime_with_order_claim, _importer, _mappings,
)


def _capture_batch(run_id, values=None):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    if values is not None:
        for row, value in zip(payload["rows"], values, strict=True):
            row["purchase_sequence"] = value
    adapter = MayiHuatuanOrderReadOnlyAdapter(
        FixtureReader(page_capture_from_json(payload)), operational_time=OperationalTimeService(),
    )
    return adapter.scan(observation_batch_id="legacy-batch", automation_run_id=run_id,
        platform_name=MAYI_HUATUAN_PLATFORM, requested_platform_trade_date=date(2026, 7, 31))


def test_optional_purchase_sequence_preserves_legacy_hash_and_is_not_occurrence_number(tmp_path):
    # Calculated with the fixed F1 parent implementation, not the modified hash function.
    legacy = _capture_batch("legacy-run")
    assert order_batch_content_sha256(legacy) == "sha256:07f1f6bd24ee68e871d3cf0144084366f9aab21d2cee8087f919c8eff9caa568"
    assert all(item.purchase_sequence is None for item in legacy.items)
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    batch = _capture_batch(claim.run.run_id, ("第 7 次购买", 7, None))
    imported = _importer(runtime).import_batch(batch, mappings=_mappings(), claim=claim)
    runtime.init_schema()  # repeat migration must not reinterpret populated v20 as provisional v14
    assert runtime.check_schema_health().ok
    assert [item.purchase_sequence for item in imported.items] == [7, 7, None]
    assert [item.occurrence_no for item in imported.items] == [1, 2, 1]
    snapshot = OperationalSummaryRepository(runtime).get_order_snapshot(imported.observation_batch_id)
    assert sorted(item.purchase_sequence or 0 for item in snapshot.items) == [0, 7, 7]
    assert _importer(runtime).import_batch(batch, mappings=_mappings(), claim=claim).replayed
    with closing(runtime.connect_read()) as connection:
        assert sorted(row[0] or 0 for row in connection.execute("SELECT purchase_sequence FROM order_observation_items")) == [0, 7, 7]
    current = CurrentSalesQueryService(runtime).read_all(platform_name=MAYI_HUATUAN_PLATFORM,
        now=NOW, expected_cadence=timedelta(minutes=15))
    assert current.total.quantity == 5 and current.total.quality == "CONFIRMED"
    changed = replace(batch, items=(replace(batch.items[0], purchase_sequence=8), *batch.items[1:]))
    assert order_batch_content_sha256(changed) != imported.content_sha256
    with pytest.raises(OrderObservationError, match="different content"):
        _importer(runtime).import_batch(changed, mappings=_mappings(), claim=claim)


def test_purchase_sequence_rejects_inference_and_invalid_types():
    for value in (True, False, 0, -1, 1.5, "2", "复购客户", "第2.5次购买", "第0次购买", 2**63):
        batch = _capture_batch("synthetic-run", (value, None, None))
        assert batch.capability_result != "SUCCEEDED", value
    legacy = _capture_batch("legacy-run")
    for value in (True, 0, -1, 1.5, "2", 2**63):
        with pytest.raises(OrderObservationError, match="purchase_sequence"):
            normalize_order_observation_batch(replace(legacy,
                items=(replace(legacy.items[0], purchase_sequence=value),)))
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    payload["rows"][0]["buyer_name"] = "forbidden"
    with pytest.raises(OrderObservationError, match="forbidden"):
        page_capture_from_json(payload)
