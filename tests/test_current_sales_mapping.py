from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from openpyxl import load_workbook

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
from app.operations_web.composition import OperationsWebPaths
from app.operations_web.queries import OperationsQueryService
from app.platform_product_identity import PLATFORM_PRODUCT_IDENTITY_SCHEMA_VERSION
from app.repositories.master_data_repository import RuntimeMasterDataRepository
from app.services.authoritative_inventory import sqlite_logical_snapshot_sha256
from app.services.current_sales import CurrentSalesQueryService
from app.services import master_data_management
from tests import test_runtime_master_data as master_fixture
from tests.test_current_sales import CADENCE, NOW, START
from tests.test_order_observation import _runtime_with_order_claim, _batch, _importer


@pytest.mark.parametrize(
    "variant,reason",
    [
        ("stable", "CONFIRMED"),
        ("offline", "CONFIRMED"),
        ("adjacent", "CONFIRMED"),
        ("multiple", "MAPPING_RANGE_NOT_UNIQUE"),
        ("switch", "MAPPING_RANGE_NOT_UNIQUE"),
        ("gap", "MAPPING_RANGE_NOT_UNIQUE"),
        ("unit", "UNIT_MISMATCH"),
        ("late_cutover", "MAPPING_HISTORY_UNPROVEN"),
        ("changed", "MAPPING_HISTORY_UNPROVEN"),
        ("boundary_cutover", "MAPPING_HISTORY_UNPROVEN"),
        ("workbook", "MAPPING_HISTORY_UNPROVEN"),
    ],
)
def test_sku_projection_requires_unchanged_authority_and_whole_range_uniqueness(
    tmp_path, monkeypatch, variant, reason
):
    runtime, _, claim = _runtime_with_order_claim(tmp_path)
    monkeypatch.setattr(master_fixture, "PLATFORM", MAYI_HUATUAN_PLATFORM)
    before_start = START - timedelta(hours=1)
    clock = START + timedelta(seconds=1) if variant == "late_cutover" else before_start
    if variant == "boundary_cutover":
        clock = START
    monkeypatch.setattr(master_data_management, "utc_text", lambda: clock.isoformat())
    products, mappings = master_fixture._sources(tmp_path)
    workbook = load_workbook(products)
    sheet = workbook.active
    headers = [cell.value for cell in sheet[1]]
    if variant == "offline":
        sheet.cell(2, headers.index("sale_enabled") + 1, "false")
    if variant == "unit":
        sheet.cell(2, headers.index("unit") + 1, "枝")
    if variant in {"multiple", "switch"}:
        row = [cell.value for cell in sheet[2]]
        row[headers.index("internal_sku")] = "SKU-002"
        row[headers.index("sale_enabled")] = "false"
        sheet.append(row)
    workbook.save(products)
    workbook.close()
    if variant in {"multiple", "switch", "adjacent", "gap"}:
        workbook = load_workbook(mappings)
        sheet = workbook.active
        headers = [cell.value for cell in sheet[1]]
        row = [cell.value for cell in sheet[2]]
        row[headers.index("mapping_id")] = "MAP-002"
        row[headers.index("platform_product_id")] = "platform-product-2"
        row[headers.index("internal_sku")] = (
            "SKU-002" if variant in {"multiple", "switch"} else "SKU-001"
        )
        if variant != "multiple":
            midpoint = START + timedelta(hours=1)
            sheet.cell(2, headers.index("effective_to") + 1, midpoint.isoformat())
            row[headers.index("effective_from")] = (
                midpoint + (timedelta(seconds=1) if variant == "gap" else timedelta(0))
            ).isoformat()
        sheet.append(row)
        workbook.save(mappings)
        workbook.close()
    service, _, imported = master_fixture._import_candidate(runtime, products, mappings)
    if variant != "workbook":
        master_fixture._activate_candidate(service, imported, products, mappings)
    if variant == "changed":
        monkeypatch.setattr(master_data_management, "utc_text", lambda: NOW.isoformat())
        service.create_mapping(
            mapping_id="MAP-NEW",
            platform_name=MAYI_HUATUAN_PLATFORM,
            account_id=master_fixture.ACCOUNT,
            platform_product_identity={
                "schema_version": PLATFORM_PRODUCT_IDENTITY_SCHEMA_VERSION,
                "identity_type": "stable_platform_product_id",
                "components": {"platform_product_id": "new-alias"},
            },
            platform_product_name="艾莎",
            grade="A级",
            mapping_status="VERIFIED",
            internal_sku="SKU-001",
            actor="owner",
            idempotency_key="same-day-mapping-change",
        )
    batch = _batch(claim)
    batch = replace(
        batch,
        items=tuple(
            replace(item, platform_product_name="艾莎", grade="A级")
            for item in batch.items
        ),
    )
    _importer(runtime).import_batch(
        batch,
        mappings=RuntimeMasterDataRepository(runtime).compiled_mappings(),
        claim=claim,
    )
    before = sqlite_logical_snapshot_sha256(runtime)
    view = CurrentSalesQueryService(runtime).read_all(
        platform_name=MAYI_HUATUAN_PLATFORM, now=NOW, expected_cadence=CADENCE
    )
    (projection,) = view.sku_projections
    assert view.total.quantity == projection.source.quantity == 5
    assert projection.source.freshness == "FRESH"
    assert projection.reason == reason
    assert projection.quantity == (5 if reason == "CONFIRMED" else None)
    assert projection.internal_sku == ("SKU-001" if reason == "CONFIRMED" else None)
    if reason == "CONFIRMED":
        assert (
            projection.mapping_snapshot_sha256.startswith("sha256:")
            and projection.authority_event_ref
        )
    paths = OperationsWebPaths(
        runtime.db_path,
        products,
        tmp_path / "price.xlsx",
        tmp_path / "listing.xlsx",
        tmp_path / "queue",
    )
    page = OperationsQueryService(
        runtime, paths, now_provider=lambda: NOW, current_sales_expected_cadence=CADENCE
    ).database(
        section="quality",
        dataset="freshness",
        page=1,
        trade_date=None,
        platform_name="",
    )
    assert page.table.columns[-1] == "SKU 归属"
    assert (page.table.rows[1][-1] == "SKU-001") is (reason == "CONFIRMED")
    assert sqlite_logical_snapshot_sha256(runtime) == before
