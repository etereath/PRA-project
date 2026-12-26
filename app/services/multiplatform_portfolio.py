"""Read the farm's shared supply and independently observed platform exposures."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import logging

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
from app.enums import ProductMappingStatus
from app.listing_identity import listing_identity_key
from app.repositories.inventory_repository import InventoryRepository
from app.services.manual_task_orchestration import LISTING_STATUS_FACT_MAX_AGE
from app.services.product_mapping import normalize_mapping_text


PLATFORMS = (MAYI_HUATUAN_PLATFORM, "锦成", "寻梦")
INVENTORY_SCOPE_NOTE = "实物库存余额仅扣减蚂蚁花团日结，不含锦成/寻梦销量。账面 0 不代表停用库存管理，也不能证明现场无货。"
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlatformSalesSummary:
    platform_name: str
    sales_qty: int | None
    health_status: str
    latest_observed_at: datetime | None
    source_note: str


@dataclass(frozen=True)
class PlatformExposureSummary:
    platform_name: str
    online_status: str | None = None
    current_price: Decimal | None = None
    platform_stock_qty: int | None = None
    observed_at: datetime | None = None
    health_status: str = "UNAVAILABLE"


@dataclass(frozen=True)
class SkuPortfolio:
    internal_sku: str
    variety: str
    grade: str
    unit: str
    physical_inventory_qty: int | None
    supply_carryover_reference: int | None
    platform_exposures: tuple[PlatformExposureSummary, ...]
    inventory_scope_note: str = INVENTORY_SCOPE_NOTE


@dataclass(frozen=True)
class OnlineSuggestion:
    sku: str
    variety: str
    grade: str
    platform_name: str
    current_price: Decimal
    platform_stock_qty: int


@dataclass(frozen=True)
class MultiplatformPortfolio:
    platform_sales: tuple[PlatformSalesSummary, ...]
    total_sales_qty: int | None
    available_platforms_sales_subtotal: int | None
    included_platforms: tuple[str, ...]
    missing_platforms: tuple[str, ...]
    products: tuple[SkuPortfolio, ...]
    online_suggestions: tuple[OnlineSuggestion, ...]
    product_note: str = ""


def _time(value) -> datetime | None:
    if value is None:
        return None
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return stamp.astimezone(UTC) if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def _exposure(platform, status, price, stock, times, now):
    observed = [stamp for stamp in times if stamp is not None]
    health = "HEALTHY"
    if not observed:
        health = "UNAVAILABLE"
    elif any(not timedelta(0) <= now - stamp <= LISTING_STATUS_FACT_MAX_AGE for stamp in observed):
        health = "STALE"
    elif status not in {"offline", "online"} or price is None or stock is None:
        health = "PARTIAL"
    return PlatformExposureSummary(platform, status, price, stock, max(observed, default=None), health)


def _sales_summary(view):
    if view is None:
        return PlatformSalesSummary(PLATFORMS[0], None, "UNAVAILABLE", None, "当前交易日销量来源不可用")
    total = view.total
    observed = max((item.observed_at for item in total.evidence), default=None)
    if total.quality != "CONFIRMED" or total.selected is None:
        health = "UNAVAILABLE" if total.quality == "UNAVAILABLE" else "PARTIAL"
        return PlatformSalesSummary(PLATFORMS[0], None, health, observed, "缺少一致的合格销量观察")
    note = "当日详细订单" if total.selected.provider == "CURRENT_DAY_ORDERS" else "当前交易日累计销量观察"
    fresh = total.freshness == "FRESH"
    return PlatformSalesSummary(PLATFORMS[0], total.quantity if fresh else None,
                                "HEALTHY" if fresh else "STALE", total.selected.observed_at, note)


def _latest_scans(connection, platform):
    # A positive-only online scan cannot establish that an offline SKU vanished.
    scans = []
    for kind in ("LISTING_STATUS_SCAN", "ONLINE_PULSE"):
        batch = connection.execute(
            """SELECT * FROM product_observation_batches WHERE platform_name=? AND scan_type=?
               ORDER BY julianday(scan_completed_at) DESC, rowid DESC LIMIT 1""", (platform, kind)
        ).fetchone()
        if batch is None:
            continue
        items = defaultdict(list)
        for item in connection.execute("SELECT * FROM product_observation_items WHERE observation_batch_id=?",
                                       (batch["observation_batch_id"],)):
            key = listing_identity_key(platform, item["platform_product_name"], item["grade"])
            items[key].append(item)
        scans.append((_time(batch["scan_completed_at"]), batch, items))
    return sorted(scans, key=lambda scan: scan[0])


def _mapped_exposure(platform, mapping, listing, scans, now):
    key = listing_identity_key(platform, mapping.platform_product_name, mapping.grade)
    result = PlatformExposureSummary(platform)
    status_at = price_at = stock_at = None
    if listing is not None and listing.internal_sku.upper() in {"", mapping.internal_sku.upper()}:
        stock_at = _time(listing.inventory_observed_at)
        price_at = _time(listing.price_observed_at)
        status_at = _time(listing.online_status_observed_at) or stock_at
        result = _exposure(platform, listing.online_status if status_at else None,
                           listing.current_price if price_at else None,
                           listing.platform_stock_qty if stock_at else None, (status_at, price_at, stock_at), now)
    for completed, batch, items in scans:
        rows = items.get(key, ())
        if batch["scan_type"] == "ONLINE_PULSE" and not rows and result.online_status == "offline":
            continue
        if all(stamp and stamp > completed for stamp in (status_at, price_at, stock_at)):
            continue
        if batch["batch_status"] in {"FAILED", "UNAVAILABLE"}:
            result = PlatformExposureSummary(platform, observed_at=completed)
            continue
        if len(rows) != 1 or rows[0]["mapping_status"] != "VERIFIED" or rows[0]["internal_sku"] != mapping.internal_sku:
            partial = bool(rows) or batch["batch_status"] == "PARTIAL"
            result = PlatformExposureSummary(platform, observed_at=completed,
                                             health_status="PARTIAL" if partial else "UNAVAILABLE")
            continue
        row = rows[0]
        at = _time(row["observed_at"])
        status, price, stock = result.online_status, result.current_price, result.platform_stock_qty
        if not status_at or at >= status_at:
            status_at, status = at, "online" if row["observed_online"] else "offline"
        if not price_at or at >= price_at:
            price_at, price = at, Decimal(row["observed_price"]) if row["observed_price"] is not None else None
        if not stock_at or at >= stock_at:
            stock_at, stock = at, row["observed_inventory"]
        result = _exposure(platform, status, price, stock, (status_at, price_at, stock_at), now)
        if batch["batch_status"] == "PARTIAL" and result.health_status == "HEALTHY":
            result = replace(result, health_status="PARTIAL")
    return result


class MultiplatformPortfolioService:
    def __init__(self, runtime, *, master_data, daily_supply):
        self.runtime = runtime
        self.master_data = master_data
        self.daily_supply = daily_supply

    def read(self, *, now: datetime) -> MultiplatformPortfolio:
        sales = None
        if self.daily_supply is not None:
            try:
                sales = self.daily_supply.current_sales.read_all(
                    platform_name=PLATFORMS[0], now=now, expected_cadence=self.daily_supply.expected_cadence)
            except Exception as exc:
                LOGGER.warning("Portfolio current sales unavailable: %s", type(exc).__name__)
        summaries = (_sales_summary(sales),) + tuple(
            PlatformSalesSummary(p, None, "UNAVAILABLE", None, "当日销量来源尚未接入") for p in PLATFORMS[1:]
        )
        included = tuple(s.platform_name for s in summaries if s.sales_qty is not None)
        missing = tuple(s.platform_name for s in summaries if s.sales_qty is None)
        subtotal = sum(s.sales_qty for s in summaries if s.sales_qty is not None) if included else None
        try:
            products, suggestions = self._products(now, sales)
            note = ""
        except Exception as exc:
            LOGGER.warning("Portfolio product data unavailable: %s", type(exc).__name__)
            products, suggestions, note = (), (), "商品或库存资料暂不可用"
        return MultiplatformPortfolio(summaries, None if missing else subtotal, subtotal, included, missing,
                                      products, suggestions, note)

    def _products(self, now, sales):
        master = self.master_data.execution_snapshot()
        references = {}
        rows = []
        suggestions = []
        with closing(self.runtime.connect_read()) as connection:
            connection.execute("BEGIN")
            balances = {b.internal_sku: b.current_qty for b in InventoryRepository(self.runtime).list_balances(
                connection=connection)}
            blocked = {row[0] for row in connection.execute(
                """SELECT internal_sku FROM tasks WHERE platform_name='寻梦' AND action_type='set_online'
                   AND task_status IN ('pending','running','manual_review')
                   UNION
                   SELECT t.internal_sku FROM shadowbot_write_locks l
                   JOIN shadowbot_operations o ON o.operation_id=l.operation_id
                   JOIN tasks t ON t.task_id=o.task_id
                   WHERE o.platform='寻梦' AND l.status != 'RELEASED'""")}
            exposures = {}
            ready_to_list = set()
            for platform in PLATFORMS:
                try:
                    exposures[platform], candidates = self._platform_rows(connection, platform, master, now)
                    ready_to_list.update(candidates - blocked)
                except Exception as exc:
                    LOGGER.warning("Portfolio exposure unavailable for %s: %s", platform, type(exc).__name__)
                    exposures[platform] = {}
        for product in master.products:
            sku = product.internal_sku
            group = tuple(map(normalize_mapping_text, (product.product_name, product.grade, product.unit)))
            if sales is not None and group not in references:
                reference = self.daily_supply.reference(fact_date=sales.total.scope.platform_trade_date,
                                                       variety=group[0], grade=group[1], unit=group[2],
                                                       sales=sales, master=master)
                references[group] = reference["reference_quantity"]
            platforms = tuple(exposures[p].get(sku, PlatformExposureSummary(p)) for p in PLATFORMS)
            rows.append(SkuPortfolio(sku, product.product_name, product.grade, product.unit, balances.get(sku),
                                     references.get(group), platforms))
            xunmeng = platforms[-1]
            if product.sale_enabled and sku in ready_to_list:
                suggestions.append(OnlineSuggestion(sku, product.product_name, product.grade, "寻梦",
                                                    xunmeng.current_price, xunmeng.platform_stock_qty))
        return tuple(rows), tuple(suggestions)

    def _platform_rows(self, connection, platform, master, now):
        scans = _latest_scans(connection, platform)
        listings = {listing_identity_key(platform, row.variety, row.grade): row
                    for row in self.runtime.list_listing_statuses(platform_name=platform)}
        by_sku = defaultdict(list)
        by_name = defaultdict(list)
        for record in master.mappings.records:
            if record.platform_name == platform and record.is_effective_at(now):
                by_sku[record.internal_sku].append(record)
                by_name[listing_identity_key(platform, record.platform_product_name, record.grade)].append(record)
        results = {}
        candidates = set()
        for sku, records in by_sku.items():
            record = records[0]
            key = listing_identity_key(platform, record.platform_product_name, record.grade)
            if (sku and len(records) == 1 and len(by_name[key]) == 1
                    and record.mapping_status is ProductMappingStatus.VERIFIED):
                listing = listings.get(key)
                row = _mapped_exposure(platform, record, listing, scans, now)
                results[sku] = row
                if (platform == "寻梦" and listing is not None and row.health_status == "HEALTHY"
                        and listing.internal_sku.upper() in {"", sku.upper()}
                        and listing.online_status == row.online_status == "offline"
                        and listing.current_price == row.current_price > 0
                        and listing.platform_stock_qty == row.platform_stock_qty > 0):
                    candidates.add(sku)
        return results, candidates
