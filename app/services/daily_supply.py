"""Human supply input and read-only composition with the actual F1 service."""

from __future__ import annotations

from datetime import UTC, date, datetime

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
from app.operations_web.auth import Capability
from app.repositories.automation_repository import AutomationRepository
from app.repositories.daily_supply_repository import DailySupplyRepository
from app.services.current_sales import CurrentSalesQueryService, CurrentSalesScope, CurrentSalesState
from app.services.harvest_forecast import forecast_group_key
from app.services.operational_time import OperationalTimeService
from app.services.product_mapping import normalize_mapping_text


STAGE_LABELS = {
    "PRODUCTION_FORECAST": "生产预测",
    "HARVEST_ESTIMATE": "采收估计",
    "PACKAGED_ACTUAL": "包装实数",
    "CARRYOVER_CONFIRMED": "确认结余",
}
SUPPLY_PRIORITY = ("PACKAGED_ACTUAL", "HARVEST_ESTIMATE", "PRODUCTION_FORECAST")


def _group_commitment(sales, master, group):
    # Exact business groups remain usable before Product/Mapping cutover. An
    # alias or different grade label needs the existing whole-range SKU proof;
    # today's mapping alone cannot relabel historical cumulative sales.
    exact = tuple(state for state in sales.groups if
                  (state.scope.platform_product_name, state.scope.grade) == group[:2])
    sources = {state.scope: state for state in exact if state.scope.unit == group[2]}
    if master.authority_mode == "DB_AUTHORITY":
        skus = {product.internal_sku for product in master.products if
                tuple(map(normalize_mapping_text, (product.product_name, product.grade, product.unit))) == group}
        for projection in sales.sku_projections:
            if (projection.reason == "CONFIRMED" and projection.internal_sku in skus
                    and projection.mapping_snapshot_sha256 == master.mapping_snapshot_sha256
                    and projection.source.scope.unit == group[2]):
                sources[projection.source.scope] = projection.source
    values = tuple(sources.values())
    if not values:
        return next(iter(exact), None)  # retain the existing unit-mismatch diagnostic
    if len(values) == 1:
        return values[0]
    qualified = all(value.quality == "CONFIRMED" and value.quantity is not None for value in values)
    return CurrentSalesState(
        CurrentSalesScope(sales.total.scope.platform_name, sales.total.scope.platform_trade_date,
                          group[0], group[1], group[2]),
        sum(value.quantity for value in values) if qualified else None,
        "CONFIRMED" if qualified else "PARTIAL",
        "FRESH" if all(value.freshness == "FRESH" for value in values) else "STALE",
        None, tuple(value.selected for value in values if value.selected is not None),
    )


class DailySupplyService:
    def __init__(self, runtime, *, authorization, master_data, expected_cadence, clock=None):
        if expected_cadence.total_seconds() <= 0:
            raise ValueError("supply composition requires a positive F1 cadence")
        self.runtime = runtime
        self.authorization = authorization
        self.master_data = master_data
        self.expected_cadence = expected_cadence
        self.clock = clock or (lambda: datetime.now(UTC))
        self.repository = DailySupplyRepository(runtime)
        self.current_sales = CurrentSalesQueryService(runtime)

    def groups(self) -> tuple[tuple[str, str, str], ...]:
        return tuple(sorted({
            tuple(normalize_mapping_text(value) for value in (p.product_name, p.grade, p.unit))
            for p in self.master_data.snapshot().products
        }))

    def trade_date(self, now=None) -> date:
        policies = AutomationRepository(self.runtime).load_operational_time_policies()
        return OperationalTimeService(policies=policies).classify(now or self.clock()).platform_trade_date

    def revise(self, principal, *, fact_date: date, variety: str, grade: str, unit: str,
               stage: str, quantity: int | None, expected_previous_id: str | None,
               reason: str, idempotency_key: str, carryover_confirmed: bool = False) -> dict:
        if not self.authorization.allows(principal, Capability.MANAGE_BUSINESS):
            raise PermissionError("当前账号没有供给录入权限。")
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("supply time must be timezone-aware")
        if type(fact_date) is not date or stage not in STAGE_LABELS:
            raise ValueError("请选择有效的日期与供给阶段。")
        if quantity is not None and (type(quantity) is not int or not 0 <= quantity < 2**63):
            raise ValueError("数量必须为非负整数。")
        scope = tuple(normalize_mapping_text(value) for value in (variety, grade, unit))
        if scope not in self.groups():
            raise ValueError("品种、等级或单位与当前商品资料不一致，请刷新。")
        if not 1 <= len(reason.strip()) <= 500 or not 1 <= len(idempotency_key.strip()) <= 160:
            raise ValueError("请填写来源或修订原因，并使用有效的提交编号。")
        if stage == "CARRYOVER_CONFIRMED":
            if fact_date > self.trade_date(now):
                raise ValueError("尚未进入该交易日，不能提前确认结余。")
            if quantity is not None and carryover_confirmed is not True:
                raise ValueError("请确认结余已排除上一周期销售承诺占用。")
        return self.repository.append({
            "fact_date": fact_date.isoformat(), "variety": scope[0], "grade": scope[1], "unit": scope[2],
            "stage": stage, "quantity": quantity, "supersedes_revision_id": expected_previous_id or None,
            "reason": reason.strip(),
        }, actor=principal.subject, idempotency_key=idempotency_key.strip(), now=now)

    def view(self, *, fact_date: date, variety: str, grade: str, unit: str, before_sequence=None) -> dict:
        sales = self.current_sales.read_all(platform_name=MAYI_HUATUAN_PLATFORM, now=self.clock(),
                                           expected_cadence=self.expected_cadence)
        reference = self.reference(fact_date=fact_date, variety=variety, grade=grade, unit=unit,
                                   sales=sales, master=self.master_data.snapshot())
        history = self.repository.history(fact_date=fact_date, variety=reference["variety"],
                                          grade=reference["grade"], unit=reference["unit"],
                                          before_sequence=before_sequence)
        return {**reference, "history": history}

    def reference(self, *, fact_date, variety, grade, unit, sales, master) -> dict:
        """Compose one farm group using the caller's current sales and product snapshot."""
        variety, grade, unit = (normalize_mapping_text(value) for value in (variety, grade, unit))
        scope = dict(fact_date=fact_date, variety=variety, grade=grade, unit=unit)
        current = self.repository.current(**scope)
        supply = next((current[stage] for stage in SUPPLY_PRIORITY
                       if stage in current and current[stage]["quantity"] is not None), None)
        carryover = current.get("CARRYOVER_CONFIRMED")
        if carryover and carryover["quantity"] is None:
            carryover = None
        commitment = _group_commitment(sales, master, (variety, grade, unit))
        # A qualified, explicitly empty whole-platform observation can prove 0.
        # An absent variety in a non-empty result is not silently interpreted as 0.
        if commitment is None and sales.total.quality == "CONFIRMED" and sales.total.quantity == 0:
            commitment = sales.total
        problems = []
        if fact_date != sales.total.scope.platform_trade_date:
            problems.append("所选生产日不属于当前平台交易日")
        if supply is None:
            problems.append("缺少当日供给")
        if carryover is None:
            problems.append("缺少确认结余")
        if commitment is None or commitment.quality != "CONFIRMED" or commitment.freshness != "FRESH":
            problems.append("缺少新鲜合格的同范围当前销量")
        elif commitment.scope.unit != unit:
            problems.append("销量与供给单位不一致")
        quantity = None if problems else carryover["quantity"] + supply["quantity"] - commitment.quantity
        return {
            **scope, "group_key": forecast_group_key(variety, grade), "current": current,
            "supply": supply, "carryover": carryover, "commitment": commitment,
            "reference_quantity": quantity, "problems": tuple(problems),
        }
