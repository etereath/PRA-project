"""Task 13.5-7C 运营事实查询。

本模块只组合既有权威 Repository 和工作簿读取器，不创建 Schema、不修复数据，也不
调用 Queue、Worker、Importer 或平台 Adapter。
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import quote, urlencode

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
from app.enums import (
    DataQualityLevel,
    ReviewTaskStatus,
    SellerPhase,
    TaskActionType,
    TaskStatus,
)
from app.exceptions import ValidationError
from app.models import Product, ReviewTask, Task
from app.operations_web.composition import OperationsWebPaths
from app.operations_web.rendering import current_sales_provider_label
from app.operations_web.read_models import (
    AutomationControlReadModel,
    ComponentReadModel,
    CurrentSalesRecoveryControlReadModel,
    DatabaseReadModel,
    DetailFieldReadModel,
    DetailReadModel,
    InventoryAlertControlReadModel,
    ManagementReadModel,
    MetricReadModel,
    MobileReviewReadModel,
    NotificationDrawerReadModel,
    NotificationItemReadModel,
    ReadState,
    ReviewActionReadModel,
    ReviewControlReadModel,
    StateReadModel,
    SystemReadModel,
    TableReadModel,
    TodayReadModel,
)
from app.repositories.automation_repository import AutomationRepository
from app.repositories.inventory_repository import InventoryRepository
from app.repositories.operational_incident_repository import (
    OperationalIncidentRepository,
)
from app.repositories.operational_summary_repository import (
    OperationalSummaryRepository,
)
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.review_policy import allowed_review_statuses, review_action_label
from app.services.automation import (
    DAILY_TASK_GENERATION,
    FULL_MARKET_SCAN,
    ONLINE_PULSE,
    PLATFORM_TRADE_DAY_SETTLEMENT,
    REVIEW_TIMEOUT_MAINTENANCE,
    SALES_PLAN_INPUT_BUILD,
)
from app.services.automation_configuration import CONFIGURABLE_JOB_TYPES
from app.services.operational_time import OperationalTimeContext, OperationalTimeService
from app.services.current_sales import CurrentSalesQueryService, CurrentSalesState, CurrentSalesView
from app.services.current_sales_recovery import CurrentSalesRecoveryService, RECOVERY_JOB_ID, ORDER_JOB_ID
from app.services.daily_closing import DailyClosingService
from app.services.trading_status import TradingStatus, trading_status
from app.services.authoritative_inventory import InventoryProvider
from app.services.runtime_master_data import RuntimeMasterDataProvider
from app.services.notification_outbox import (
    NOTIFICATION_TYPE_TITLES,
    REVIEW_TYPE_LABELS,
)
from app.services.runtime import ReviewTokenService, RuntimeTaskService, TERMINAL_TASK_STATUSES
from app.services.shadowbot_worker_health import (
    build_shadowbot_worker_health_report,
)


DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 25
LOGGER = logging.getLogger("app.operations_web.queries")

QUALITY_LABELS = {
    "ORDER_COMPLETE": "订单数据完整",
    "ORDER_PARTIAL": "订单数据不完整",
    "SCAN_ESTIMATED_HIGH": "库存变化估算（高可信）",
    "SCAN_ESTIMATED_MEDIUM": "库存变化估算（中等可信）",
    "SCAN_ESTIMATED_LOW": "库存变化估算（低可信）",
    "UNAVAILABLE": "不可用",
}
SOURCE_LABELS = {
    "ORDER_OBSERVED": "订单记录",
    "SCAN_ESTIMATED": "库存变化估算",
}
SUMMARY_STATUS_LABELS = {
    "PROVISIONAL": "初步结算",
    "OBSERVED": "已记录",
    "RECONCILED": "已对账",
    "FINAL": "已确认结算",
}
TASK_STATUS_LABELS = {
    "pending": "待处理",
    "running": "执行中",
    "success": "成功",
    "failed": "失败",
    "skipped": "已跳过",
    "manual_review": "需人工复核",
    "cancelled": "已取消",
    "expired": "已过期",
}
ACTION_LABELS = {
    "update_price": "调整价格",
    "set_online": "上架",
    "set_offline": "下架",
    "sync_status": "同步状态",
}

PRICE_EXECUTION_FAILURE_LABELS = {
    "OLD_PRICE_PARSE_FAILED": "无法读取当前供货价格",
}
REVIEW_STATUS_LABELS = {
    "pending": "待复核",
    "approved": "已批准",
    "rejected": "人工处理",
    "adjusted": "已调整",
    "expired": "已过期",
    "cancelled": "已取消",
}
PHASE_LABELS = {
    SellerPhase.NORMAL_SALES: "正常销售时段",
    SellerPhase.PEAK_SALES: "销售高峰时段",
    SellerPhase.DELIVERY_OVERLAP: "截单后交接时段",
}
AUTOMATION_JOB_LABELS = {
    "ONLINE_PULSE": "上架商品快速扫描",
    "FULL_MARKET_SCAN": "完整市场扫描",
    "PRE_CUTOFF_FULL_SCAN": "截单前完整扫描",
    "POST_CUTOFF_PULSE": "截单后状态扫描",
    "PLATFORM_TRADE_DAY_SETTLEMENT": "交易日结算",
    "SALES_PLAN_INPUT_BUILD": "销售计划数据整理",
    "REVIEW_TIMEOUT_MAINTENANCE": "人工复核超时维护",
    "DAILY_TASK_GENERATION": "每日任务生成",
    "LISTING_STATUS_SCAN": "商品状态扫描",
    "ORDER_SCAN": "订单扫描",
    "INCIDENT_NOTIFICATION_MAINTENANCE": "异常通知维护",
}

BUSINESS_DATASETS = (
    ("sales", "销售与订单"),
    ("products", "商品与库存"),
    ("prices", "平台价格"),
    ("settlements", "交易日结算"),
    ("varieties", "品种销售结构"),
    ("inventory-adjustments", "库存调整流水"),
    ("mappings", "商品映射"),
    ("history", "历史经营快照"),
)
PROJECT_DATASETS = (
    ("tasks", "任务"),
    ("reviews", "复核"),
    ("runs", "自动化运行"),
    ("incidents", "异常"),
    ("executions", "执行记录"),
    ("notifications", "通知"),
)
ANALYSIS_DATASETS = (
    ("overview", "销售总览"),
    ("variety", "按品种"),
    ("grade", "按等级"),
    ("time", "按销售时段"),
)


@dataclass(frozen=True, slots=True)
class _TimeContextReadResult:
    context: OperationalTimeContext | None
    state: StateReadModel


class OperationsQueryService:
    """只读 Composition Service；所有页面共享同一固定依赖集合。"""

    def __init__(
        self,
        runtime_repository: SQLiteRuntimeRepository,
        paths: OperationsWebPaths,
        *,
        master_data_provider: RuntimeMasterDataProvider | None = None,
        now_provider: Callable[[], datetime] | None = None,
        current_sales_expected_cadence: timedelta | None = None,
    ) -> None:
        if current_sales_expected_cadence is not None and current_sales_expected_cadence <= timedelta(0):
            raise ValueError("current sales cadence must be positive")
        self.current_sales_expected_cadence = current_sales_expected_cadence
        self.runtime = runtime_repository
        self.paths = paths
        self.automation = AutomationRepository(runtime_repository)
        self.incidents = OperationalIncidentRepository(runtime_repository)
        self.summaries = OperationalSummaryRepository(runtime_repository)
        self.inventory = InventoryRepository(runtime_repository)
        self.inventory_provider = InventoryProvider(self.inventory)
        self.master_data = master_data_provider or RuntimeMasterDataProvider(
            runtime_repository,
            products_workbook=paths.products_workbook,
            platform_mappings_workbook=paths.platform_mappings_workbook,
        )
        self.now_provider = now_provider or (lambda: datetime.now(timezone.utc))

    def current_sales(
        self, *, platform_name: str, platform_product_name: str, grade: str,
        expected_cadence: timedelta,
    ) -> CurrentSalesState:
        """F1 query seam; current production pages retain their cutover gate."""
        return CurrentSalesQueryService(self.runtime).read(
            platform_name=platform_name, platform_product_name=platform_product_name,
            grade=grade, now=self._now(), expected_cadence=expected_cadence,
        )

    def notification_drawer(self) -> NotificationDrawerReadModel:
        items: list[NotificationItemReadModel] = []
        review_count = 0
        incident_count = 0
        system_impact = 0
        try:
            review_count = self.runtime.count_review_tasks(
                status=ReviewTaskStatus.PENDING
            )
            reviews = self.runtime.list_review_tasks(
                status=ReviewTaskStatus.PENDING,
                limit=3,
            )
            items.extend(self._review_notification(item) for item in reviews)
        except Exception:
            system_impact += 1
        try:
            incident_count = self.incidents.count_active()
            active = self.incidents.list_active(limit=3)
            items.extend(
                NotificationItemReadModel(
                    title=item.title or "运营异常待处理",
                    detail=_incident_detail(item.severity, item.occurrence_count),
                    severity=item.severity,
                    url="/database/project?dataset=incidents",
                )
                for item in active
            )
        except Exception:
            system_impact += 1
        try:
            schema = self.runtime.check_schema_health()
            operational = self.runtime.check_operational_health()
            if not schema.ok or not operational.ok:
                system_impact += 1
                items.append(
                    NotificationItemReadModel(
                        title="运行数据需要维护",
                        detail="业务数据暂时无法正常读取，请联系管理员处理。",
                        severity="S2",
                        url="/system",
                    )
                )
        except Exception:
            system_impact += 1
        return NotificationDrawerReadModel(
            total=review_count + incident_count + system_impact,
            items=tuple(items[:6]),
        )

    def today(self) -> TodayReadModel:
        now = self._now()
        time_result = self._time_context(now)
        products, products_error = self._load_products()
        inventory_value = (
            sum(
                item.current_stock
                for item in products
                if item.sale_enabled and item.current_stock is not None
            )
            if products
            else None
        )
        inventory_state = (
            ReadState.FAILED
            if products_error
            else (ReadState.READY if products else ReadState.UNAVAILABLE)
        )
        drawer = self.notification_drawer()
        if time_result.context is None:
            unavailable_metrics = tuple(
                MetricReadModel(
                    label,
                    "—",
                    time_result.state.detail,
                    time_result.state.state,
                )
                for label in ("今日已售", "成交金额", "成交均价")
            )
            return TodayReadModel(
                platform_trade_date="不可用",
                observed_at=_datetime(now),
                trade_day_status="UNAVAILABLE",
                phase_label="销售时段不可用",
                state=time_result.state,
                metrics=unavailable_metrics
                + (
                    MetricReadModel(
                        "当前可售库存",
                        _qty(inventory_value),
                        "仅统计当前允许销售的商品",
                        inventory_state,
                    ),
                ),
                products=_state_table(
                    "today-products",
                    "品种销售与库存",
                    time_result.state,
                ),
                todo_items=drawer.items,
                timeline=(),
            )

        context = time_result.context
        if self.current_sales_expected_cadence is not None:
            return self._current_sales_today(context, now, drawer, inventory_value, inventory_state)
        platform_summaries = ()
        summary_error = ""
        if self._schema_is_ready():
            try:
                platform_summaries = self.summaries.list_summaries_page(
                    platform_trade_date=context.platform_trade_date,
                    scope_type="PLATFORM",
                    current_only=True,
                    limit=101,
                )
            except Exception as exc:
                summary_error = type(exc).__name__
        else:
            summary_error = "RUNTIME_SCHEMA_UNAVAILABLE"

        sales_state = self._summary_state(platform_summaries, summary_error)
        valid_sold = [item.sold_qty for item in platform_summaries if item.sold_qty is not None]
        valid_amount = [
            item.transaction_amount_total
            for item in platform_summaries
            if item.transaction_amount_total is not None
        ]
        sold_qty = sum(valid_sold) if valid_sold else None
        amount = sum(valid_amount, Decimal("0")) if valid_amount else None
        average = (
            amount / Decimal(sold_qty)
            if amount is not None and sold_qty not in (None, 0)
            else (Decimal("0") if amount == 0 and sold_qty == 0 else None)
        )
        source_note = _joined_labels(
            SOURCE_LABELS.get(item.fact_source.value, "来源未知")
            for item in platform_summaries
            if item.fact_source is not None
        )
        metrics = (
            MetricReadModel("今日已售", _qty(sold_qty), source_note, sales_state.state),
            MetricReadModel("成交金额", _money(amount), source_note, sales_state.state),
            MetricReadModel("成交均价", _money(average), "按成交金额 ÷ 销量", sales_state.state),
            MetricReadModel(
                "当前可售库存",
                _qty(inventory_value),
                "仅统计当前允许销售的商品",
                inventory_state,
            ),
        )
        product_table = self._today_product_table(
            context.platform_trade_date,
            products,
            products_error,
        )
        timeline = self._today_timeline(context.platform_trade_date)
        observed = max(
            (item.updated_at for item in platform_summaries),
            default=now,
        )
        return TodayReadModel(
            platform_trade_date=context.platform_trade_date.isoformat(),
            observed_at=_datetime(observed),
            trade_day_status="OPEN",
            phase_label=PHASE_LABELS.get(context.seller_phase, "销售时段待确认"),
            state=sales_state,
            metrics=metrics,
            products=product_table,
            todo_items=drawer.items,
            timeline=timeline,
        )

    def database(
        self,
        *,
        section: str,
        dataset: str,
        page: int,
        trade_date: date | None,
        platform_name: str,
    ) -> DatabaseReadModel:
        time_result = self._time_context(self._now())
        selected_date = trade_date or (
            time_result.context.platform_trade_date
            if time_result.context is not None
            else None
        )
        normalized_page = max(1, int(page))
        if section == "project":
            options = PROJECT_DATASETS
            selected = dataset if dataset in dict(options) else "tasks"
            table = self._project_table(selected, normalized_page, selected_date)
            title = "项目运行数据"
            route = "/database/project"
        elif section == "sales-analysis":
            options = ANALYSIS_DATASETS
            selected = dataset if dataset in dict(options) else "overview"
            table = (
                self._analysis_table(
                    selected,
                    normalized_page,
                    selected_date,
                    platform_name,
                )
                if selected_date is not None
                else _state_table(selected, dict(options)[selected], time_result.state)
            )
            title = "销售分析"
            route = "/database/sales-analysis"
        elif section == "dictionary":
            options = (("fields", "字段说明"),)
            selected = "fields"
            table = self._dictionary_table(normalized_page)
            title = "字段说明"
            route = "/database/dictionary"
        elif section == "quality":
            options = (("freshness", "质量与新鲜度"),)
            selected = "freshness"
            table = (
                self._quality_table(
                    normalized_page,
                    selected_date,
                    platform_name,
                )
                if selected_date is not None
                else _state_table("freshness", "质量与新鲜度", time_result.state)
            )
            title = "当前销量与新鲜度" if self.current_sales_expected_cadence is not None else "质量与新鲜度"
            route = "/database/quality"
        else:
            options = BUSINESS_DATASETS
            selected = dataset if dataset in dict(options) else "sales"
            table = (
                self._business_table(
                    selected,
                    normalized_page,
                    selected_date,
                    platform_name,
                )
                if selected_date is not None
                or selected not in {"sales", "settlements", "varieties"}
                else _state_table(selected, dict(options)[selected], time_result.state)
            )
            title = "业务数据"
            route = "/database"
        option_models = tuple(
            (
                key,
                label,
                route
                + "?"
                + urlencode({
                    "dataset": key,
                    **(
                        {"trade_date": selected_date.isoformat()}
                        if selected_date is not None
                        else {}
                    ),
                    "platform": platform_name,
                }),
            )
            for key, label in options
        )
        platform_options = tuple(
            dict.fromkeys(
                ([platform_name] if platform_name else [])
                + ([MAYI_HUATUAN_PLATFORM]
                   if section == "quality" and self.current_sales_expected_cadence is not None
                   else list(self._platform_options(selected_date)))
            )
        )
        notice = (
            "销售分析功能正在完善；当前展示已经确认的销售汇总。"
            if section == "sales-analysis"
            else ""
        )
        if section == "quality" and self.current_sales_expected_cadence is not None:
            notice = table.state.detail
        if selected_date is None:
            time_notice = f"{time_result.state.title}：{time_result.state.detail}"
            notice = f"{notice} {time_notice}".strip()
        return DatabaseReadModel(
            section=section,
            section_title=title,
            dataset_options=option_models,
            selected_dataset=selected,
            trade_date=selected_date.isoformat() if selected_date is not None else "",
            platform_name=platform_name,
            platform_options=platform_options,
            filter_action=route,
            show_business_filters=section in {"business", "sales-analysis", "quality"},
            table=table,
            notice=notice,
        )

    def management(
        self,
        *,
        inventory_transaction_id: str = "",
        inventory_error_code: str = "",
    ) -> ManagementReadModel:
        pending_tasks = self._task_table(page=1, pending_only=True, page_size=6)
        pending_reviews = self._review_table(page=1, pending_only=True, page_size=6)
        runs = self._run_table(page=1, page_size=6)
        inventory_options: tuple[tuple[str, str, int, int], ...] = ()
        inventory_receipt = None
        inventory_error = _inventory_error_state(inventory_error_code)
        try:
            pending_task_options = tuple(
                (
                    item.task_id,
                    " · ".join(
                        filter(
                            None,
                            (
                                _task_action_label(item.action_type.value),
                                item.internal_sku or "",
                                item.platform_name or "",
                            ),
                        )
                    ),
                )
                for item in self.runtime.list_tasks(
                    status=TaskStatus.PENDING,
                    limit=50,
                )
                if item.action_type
                in {
                    TaskActionType.UPDATE_PRICE,
                    TaskActionType.UPDATE_EXPOSURE,
                    TaskActionType.SET_ONLINE,
                    TaskActionType.SET_OFFLINE,
                }
            )
        except Exception:
            pending_task_options = ()
        try:
            pending_review_options = []
            for review in self.runtime.list_review_tasks(
                status=ReviewTaskStatus.PENDING,
                limit=50,
            ):
                source_task = (
                    self.runtime.get_task(review.source_task_id)
                    if review.source_task_id
                    else None
                )
                actions = []
                for status in allowed_review_statuses(review, source_task):
                    label = review_action_label(review, source_task, status)
                    if label:
                        actions.append(
                            ReviewActionReadModel(
                                value=status.value,
                                label=label,
                                requires_target_price=(
                                    status is ReviewTaskStatus.ADJUSTED
                                ),
                            )
                        )
                if actions or review.review_type == 'price_execution_unknown':
                    pending_review_options.append(
                        ReviewControlReadModel(
                            review_task_id=review.review_task_id,
                            title=_review_type_label(review.review_type),
                            scope=_review_scope(review),
                            reason=review.reason or "需要人工确认",
                            actions=tuple(actions),
                        )
                    )
            pending_review_options = tuple(pending_review_options)
        except Exception:
            pending_review_options = ()
        try:
            selected_jobs = {}
            for job in self.automation.list_jobs():
                if job.job_id in {RECOVERY_JOB_ID, ORDER_JOB_ID}:
                    continue
                if job.job_type not in CONFIGURABLE_JOB_TYPES:
                    continue
                previous = selected_jobs.get(job.job_type)
                job_key = (
                    int(job.enabled),
                    job.updated_at or datetime.min.replace(tzinfo=timezone.utc),
                    job.job_id,
                )
                previous_key = (
                    (
                        int(previous.enabled),
                        previous.updated_at
                        or datetime.min.replace(tzinfo=timezone.utc),
                        previous.job_id,
                    )
                    if previous is not None
                    else None
                )
                if previous_key is None or job_key > previous_key:
                    selected_jobs[job.job_type] = job
            automation_options = []
            for job in sorted(
                selected_jobs.values(),
                key=lambda item: (item.priority, item.job_type),
            ):
                interval = None
                if job.job_type in {
                    ONLINE_PULSE,
                    FULL_MARKET_SCAN,
                    REVIEW_TIMEOUT_MAINTENANCE,
                }:
                    try:
                        interval = int(job.schedule_expression)
                    except ValueError:
                        interval = None
                offset = (
                    int(job.config.get("settlement_offset_minutes") or 5)
                    if job.job_type == SALES_PLAN_INPUT_BUILD
                    else (
                        int(job.config.get("plan_input_offset_minutes") or 5)
                        if job.job_type == DAILY_TASK_GENERATION
                        else None
                    )
                )
                automation_options.append(
                    AutomationControlReadModel(
                        job_id=job.job_id,
                        job_type=job.job_type,
                        title=_automation_job_label(job.job_type),
                        enabled=job.enabled,
                        schedule=job.schedule_expression,
                        interval_minutes=interval,
                        offset_minutes=offset,
                        can_edit_interval=job.job_type
                        in {
                            ONLINE_PULSE,
                            FULL_MARKET_SCAN,
                            REVIEW_TIMEOUT_MAINTENANCE,
                        },
                        can_edit_offset=job.job_type
                        in {SALES_PLAN_INPUT_BUILD, DAILY_TASK_GENERATION},
                        can_rerun=job.job_type
                        in {
                            PLATFORM_TRADE_DAY_SETTLEMENT,
                            SALES_PLAN_INPUT_BUILD,
                        },
                        enabled_sources=tuple(
                            str(value)
                            for value in job.config.get("source_allowlist", ())
                            if str(value) != "PRODUCTS"
                        ),
                    )
                )
            automation_options = tuple(automation_options)
        except Exception:
            LOGGER.exception("读取自动化配置失败")
            automation_options = ()
        try:
            inventory_alert_options = tuple(
                InventoryAlertControlReadModel(
                    scope_type=item.scope_type,
                    scope_key=item.scope_key,
                    enabled=item.enabled,
                    threshold_qty=item.threshold_qty,
                    repeat_interval_minutes=item.repeat_interval_minutes,
                    version=item.version,
                )
                for item in self.inventory.list_alert_policies()
            )
        except Exception:
            inventory_alert_options = ()
        try:
            authority = self.inventory.get_authority_state()
            if authority.authority_mode != "DB_AUTHORITY":
                inventory_state = StateReadModel(
                    ReadState.UNAVAILABLE,
                    "库存调整暂不可用",
                    "请联系管理员完成数据库库存初始化。",
                )
            else:
                products, product_error = self._load_products()
                if product_error:
                    raise RuntimeError(product_error)
                product_by_sku = {item.internal_sku: item for item in products}
                balances = self.inventory.list_balances()
                inventory_options = tuple(
                    (
                        item.internal_sku,
                        _inventory_product_label(product_by_sku.get(item.internal_sku)),
                        item.current_qty,
                        item.version,
                    )
                    for item in balances
                    if item.internal_sku in product_by_sku
                )
                inventory_state = StateReadModel(
                    ReadState.READY,
                    "数据库库存已启用",
                    "每次调整都会记录调整前后数量、来源和原因。",
                )
                if inventory_transaction_id:
                    transaction = self.inventory.get_transaction(
                        inventory_transaction_id
                    )
                    if transaction is not None:
                        inventory_receipt = (
                            transaction.internal_sku,
                            _qty(transaction.inventory_before),
                            _signed_qty(transaction.inventory_delta),
                            _qty(transaction.inventory_after),
                        )
        except Exception:
            inventory_state = StateReadModel(
                ReadState.FAILED,
                "库存服务暂不可用",
                "本次没有修改库存，请联系管理员检查库存数据。",
            )
        return ManagementReadModel(
            pending_tasks=pending_tasks,
            pending_reviews=pending_reviews,
            automation_runs=runs,
            inventory_state=inventory_state,
            inventory_options=inventory_options,
            inventory_receipt=inventory_receipt,
            inventory_error=inventory_error,
            inventory_idempotency_key=(
                "web-inventory:" + secrets.token_urlsafe(18)
            ),
            pending_task_options=pending_task_options,
            pending_review_options=pending_review_options,
            automation_options=automation_options,
            current_sales_recovery=self.current_sales_recovery_control(),
            inventory_alert_options=inventory_alert_options,
            task_idempotency_key="web-task:" + secrets.token_urlsafe(18),
            execution_idempotency_key=(
                "web-execution:" + secrets.token_urlsafe(18)
            ),
            automation_rerun_idempotency_key=(
                "web-automation-rerun:" + secrets.token_urlsafe(18)
            ),
        )

    def current_sales_recovery_control(self) -> CurrentSalesRecoveryControlReadModel | None:
        if self.current_sales_expected_cadence is None:
            return None
        service = CurrentSalesRecoveryService(self.runtime, expected_cadence=self.current_sales_expected_cadence)
        try:
            job = service.configured_job()
            now = self._now()
            current = service.current(now=now)
            health = service.health(current, now=now)
            status = trading_status(current.scope.platform_name, current.scope.platform_trade_date)
            if status == TradingStatus.CONFIRMED_CLOSED:
                return CurrentSalesRecoveryControlReadModel(
                    state=StateReadModel(ReadState.READY, status.label, "当日采集计划跳过，未代表零成交。"),
                    trade_date=current.scope.platform_trade_date.isoformat(),
                )
            can_request = job.enabled and health.level in {"S3", "S4"} and (
                not health.recovery_run_id or health.owner == "Human"
            )
            detail = health.next_step
            if not job.enabled:
                detail += "；恢复方案已停用，请管理员检查宿主配置。"
            return CurrentSalesRecoveryControlReadModel(
                state=StateReadModel(ReadState.READY if health.level == "S0" else ReadState.INCOMPLETE,
                                     f"{status.label} · 观察健康 {health.level}", detail),
                trade_date=current.scope.platform_trade_date.isoformat(),
                previous_run_id=health.recovery_run_id, can_request=can_request,
            )
        except Exception:
            return CurrentSalesRecoveryControlReadModel(StateReadModel(
                ReadState.UNAVAILABLE, "只读恢复暂不可用", "请管理员核对当前销售恢复配置与时间策略。",
            ))

    def system(self) -> SystemReadModel:
        now = self._now()
        checked_at = _datetime(now)
        components: list[ComponentReadModel] = [
            ComponentReadModel(
                "运营页面",
                StateReadModel(ReadState.READY, "运行中", "页面可以正常访问"),
                checked_at,
            )
        ]
        try:
            schema = self.runtime.check_schema_health()
            operational = self.runtime.check_operational_health()
            if schema.ok and operational.ok:
                state = StateReadModel(ReadState.READY, "正常", "业务数据可以正常读取")
            else:
                state = StateReadModel(
                    ReadState.UNAVAILABLE,
                    "需要维护",
                    "业务数据暂时无法正常读取，请联系管理员处理",
                )
        except Exception:
            state = StateReadModel(
                ReadState.FAILED,
                "检查失败",
                "数据库状态暂时无法读取，请联系管理员检查。",
            )
        components.append(ComponentReadModel("业务数据库", state, checked_at))

        workbook_paths = (
            self.paths.products_workbook,
            self.paths.price_rules_workbook,
            self.paths.listing_rules_workbook,
        )
        missing = sum(1 for item in workbook_paths if not item.is_file())
        workbook_state = (
            StateReadModel(ReadState.READY, "资料齐全", "商品和规则资料可以正常读取")
            if missing == 0
            else StateReadModel(
                ReadState.UNAVAILABLE,
                "资料不完整",
                f"有 {missing} 份商品或规则资料缺失，请联系管理员补充",
            )
        )
        components.append(ComponentReadModel("商品与规则资料", workbook_state, checked_at))

        components.append(
            ComponentReadModel(
                "自动任务服务",
                self._automation_state(now),
                checked_at,
            )
        )

        queue_state = self._queue_state()
        components.append(ComponentReadModel("平台任务传递", queue_state, checked_at))
        worker_state = self._worker_state(now)
        components.append(ComponentReadModel("影刀执行端", worker_state, checked_at))
        components.append(
            ComponentReadModel(
                "执行结果回收",
                self._importer_state(now),
                checked_at,
            )
        )
        components.append(
            ComponentReadModel(
                "通知发送",
                self._notification_state(now),
                checked_at,
            )
        )
        components.append(
            ComponentReadModel(
                "数据备份",
                self._backup_state(),
                checked_at,
            )
        )

        states = {item.state.state for item in components}
        if ReadState.FAILED in states:
            overall = StateReadModel(ReadState.FAILED, "部分服务检查失败", "请根据下方提示逐项处理")
        elif ReadState.UNAVAILABLE in states or ReadState.STALE in states:
            overall = StateReadModel(ReadState.INCOMPLETE, "部分服务需要处理", "请查看业务影响并按提示处理")
        else:
            overall = StateReadModel(ReadState.READY, "运行状态正常", "各项服务均可正常使用")
        return SystemReadModel(overall=overall, components=tuple(components))

    def detail(
        self,
        kind: str,
        entity_id: str,
        *,
        context: dict[str, str] | None = None,
    ) -> DetailReadModel | None:
        clean_id = str(entity_id).strip()
        if not clean_id:
            return None
        try:
            detail = None
            if kind == "product":
                detail = self._product_detail(clean_id)
            elif kind == "sales":
                detail = self._sales_detail(clean_id)
            elif kind == "settlement":
                detail = self._settlement_detail(clean_id)
            elif kind == "task":
                detail = self._task_detail(clean_id)
            elif kind == "review":
                detail = self._review_detail(clean_id)
            elif kind == "run":
                detail = self._run_detail(clean_id)
            elif kind == "execution":
                detail = self._execution_detail(clean_id)
            if detail is not None:
                back_url, back_label = _detail_back_link(kind, context or {})
                return replace(detail, back_url=back_url, back_label=back_label)
        except Exception:
            return DetailReadModel(
                title="详情暂不可用",
                subtitle="数据暂时无法读取",
                state=StateReadModel(
                    ReadState.FAILED,
                    "读取失败",
                    "请稍后重试；如持续失败，请联系管理员。",
                ),
                fields=(),
            )
        return None

    def mobile_review(
        self,
        review_task_id: str,
        raw_token: str,
    ) -> MobileReviewReadModel:
        try:
            validation = ReviewTokenService(self.runtime).validate_token(
                review_task_id,
                raw_token,
                action=None,
                now=self._now(),
            )
        except Exception:
            return MobileReviewReadModel(
                state=StateReadModel(
                    ReadState.FAILED,
                    "复核入口暂不可用",
                    "请稍后重试，本次没有提交任何处理结果。",
                ),
                review_title="人工复核",
                reason="",
                scope="",
                deadline="",
                allowed_actions=(),
                http_status="503 Service Unavailable",
            )

        review = validation.review_task
        token = validation.review_token
        reason = str(validation.failure_reason or "")
        if validation.is_valid and review is not None and token is not None:
            source_task = (
                self.runtime.get_task(review.source_task_id)
                if review.source_task_id
                else None
            )
            policy = {
                item.value for item in allowed_review_statuses(review, source_task)
            }
            actions = []
            action_options = []
            for item in token.allowed_actions:
                if item not in policy:
                    continue
                try:
                    status = ReviewTaskStatus(item)
                except ValueError:
                    continue
                label = review_action_label(review, source_task, status)
                if label:
                    actions.append(label)
                    action_options.append((status.value, label))
            return MobileReviewReadModel(
                state=StateReadModel(
                    ReadState.READY,
                    "等待处理",
                    "请选择处理方式；提交后结果会立即保存，请勿重复提交。",
                ),
                review_title=_mobile_review_title(review),
                reason=review.reason or "需要人工确认",
                scope=_review_scope(review),
                deadline=_datetime(review.required_by),
                allowed_actions=tuple(actions),
                http_status="200 OK",
                review_task_id=review_task_id,
                action_options=tuple(action_options),
            )
        if review is not None and (
            review.review_status is not ReviewTaskStatus.PENDING
            or "already used" in reason
            or "not pending" in reason
        ):
            return MobileReviewReadModel(
                state=StateReadModel(
                    ReadState.EMPTY,
                    "已经处理",
                    "该事项已经处理，无需重复提交。",
                ),
                review_title=_mobile_review_title(review),
                reason=review.resolution_note or review.reason,
                scope=_review_scope(review),
                deadline=_datetime(review.resolved_at),
                allowed_actions=(),
                http_status="200 OK",
            )
        if "expired" in reason:
            title = "链接已过期"
            status = "410 Gone"
        elif "revoked" in reason:
            title = "链接已失效"
            status = "410 Gone"
        else:
            title = "链接无效"
            status = "404 Not Found"
        return MobileReviewReadModel(
            state=StateReadModel(ReadState.UNAVAILABLE, title, "请从最新飞书通知重新进入。"),
            review_title="人工复核",
            reason="",
            scope="",
            deadline="",
            allowed_actions=(),
            http_status=status,
        )

    def _business_table(
        self,
        dataset: str,
        page: int,
        trade_date: date | None,
        platform_name: str,
    ) -> TableReadModel:
        if dataset == "products":
            return self._products_table(page)
        if dataset == "prices":
            return self._prices_table(page, platform_name)
        if dataset == "settlements":
            if trade_date is None:
                return _unavailable_table(dataset, "交易日结算", "当前交易日不可用，请显式选择历史交易日。")
            return self._summary_table(
                dataset,
                "交易日结算",
                page,
                trade_date,
                platform_name,
                scope_type="PLATFORM",
                current_only=True,
                detail_kind="settlement",
            )
        if dataset == "varieties":
            if trade_date is None:
                return _unavailable_table(dataset, "品种销售结构", "当前交易日不可用，请显式选择历史交易日。")
            return self._summary_table(
                dataset,
                "品种销售结构",
                page,
                trade_date,
                platform_name,
                scope_type="VARIETY",
                current_only=True,
                detail_kind="settlement",
            )
        if dataset == "inventory-adjustments":
            return self._inventory_transactions_table(page)
        if dataset == "mappings":
            return self._mappings_table(page)
        if dataset == "history":
            return self._summary_table(
                dataset,
                "历史经营快照",
                page,
                None,
                platform_name,
                scope_type="PLATFORM",
                current_only=True,
                detail_kind="settlement",
            )
        if trade_date is None:
            return _unavailable_table(dataset, "销售与订单", "当前交易日不可用，请显式选择历史交易日。")
        return self._sales_table(page, trade_date, platform_name)

    def _project_table(
        self,
        dataset: str,
        page: int,
        trade_date: date | None,
    ) -> TableReadModel:
        if dataset == "reviews":
            return self._review_table(page=page)
        if dataset == "runs":
            return self._run_table(page=page)
        if dataset == "incidents":
            return self._incident_table(page)
        if dataset == "executions":
            return self._execution_table(page)
        if dataset == "notifications":
            return self._notification_table(page)
        return self._task_table(page=page)

    def _analysis_table(
        self,
        dataset: str,
        page: int,
        trade_date: date,
        platform_name: str,
    ) -> TableReadModel:
        scope = {
            "overview": "PLATFORM",
            "variety": "VARIETY",
            "grade": "GRADE",
            "time": "TIME_BUCKET",
        }[dataset]
        title = dict(ANALYSIS_DATASETS)[dataset]
        return self._summary_table(
            dataset,
            title,
            page,
            trade_date,
            platform_name,
            scope_type=scope,
            current_only=True,
            detail_kind="settlement",
        )

    def _products_table(self, page: int) -> TableReadModel:
        products, error = self._load_products()
        if error:
            return _failed_table("products", "商品与数据库库存")
        start = (page - 1) * DEFAULT_PAGE_SIZE
        selected = products[start : start + DEFAULT_PAGE_SIZE + 1]
        visible, has_next = _visible(selected, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                item.product_name,
                item.grade,
                item.stem_length,
                _inventory_qty(item.current_stock),
                "可销售" if item.sale_enabled else "停止销售",
            )
            for item in visible
        )
        urls = tuple(
            f"/database/product/{quote(item.internal_sku, safe='')}?source=business&dataset=products"
            for item in visible
        )
        return self._table(
            dataset="products",
            title="商品与数据库库存",
            columns=("商品", "等级", "规格", "数据库库存", "销售状态"),
            rows=rows,
            row_urls=urls,
            page=page,
            has_next=has_next,
            base_path="/database",
            query={"dataset": "products"},
            state=_rows_state(rows, "当前没有商品资料"),
        )

    def _mappings_table(self, page: int) -> TableReadModel:
        try:
            snapshot = self.master_data.mapping_snapshot()
        except (OSError, UnicodeError, ValueError, ValidationError):
            return _failed_table("mappings", "商品映射")
        start = (page - 1) * DEFAULT_PAGE_SIZE
        selected = snapshot.mappings.records[
            start : start + DEFAULT_PAGE_SIZE + 1
        ]
        visible, has_next = _visible(selected, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                item.platform_name,
                item.account_id or "切换前未绑定",
                item.platform_product_name,
                item.grade,
                item.internal_sku or "—",
                item.mapping_status.value,
                str(item.effective_from or "—"),
                str(item.effective_to or "—"),
            )
            for item in visible
        )
        return self._table(
            dataset="mappings",
            title="商品映射",
            columns=(
                "平台",
                "目标账号",
                "平台商品",
                "等级",
                "内部 SKU",
                "状态",
                "生效时间",
                "失效时间",
            ),
            rows=rows,
            page=page,
            has_next=has_next,
            base_path="/database",
            query={"dataset": "mappings"},
            state=_rows_state(
                rows,
                "当前没有商品映射",
            ),
        )

    def _inventory_transactions_table(self, page: int) -> TableReadModel:
        try:
            values = self.inventory.list_transactions(
                limit=DEFAULT_PAGE_SIZE + 1,
                offset=(page - 1) * DEFAULT_PAGE_SIZE,
            )
        except Exception:
            return _failed_table("inventory-adjustments", "库存调整流水")
        visible, has_next = _visible(values, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                item.internal_sku,
                _inventory_transaction_label(item.transaction_type),
                _signed_qty(item.inventory_delta),
                _qty(item.inventory_before),
                _qty(item.inventory_after),
                item.reason,
                _datetime(item.recorded_at),
            )
            for item in visible
        )
        return self._table(
            dataset="inventory-adjustments",
            title="库存调整流水",
            columns=("商品编码", "类型", "调整值", "调整前", "调整后", "原因", "记录时间"),
            rows=rows,
            page=page,
            has_next=has_next,
            base_path="/database",
            query={"dataset": "inventory-adjustments"},
            state=_rows_state(rows, "当前没有库存调整记录"),
        )

    def _prices_table(self, page: int, platform_name: str) -> TableReadModel:
        try:
            values = self.runtime.list_listing_statuses(
                platform_name=platform_name or None,
                limit=DEFAULT_PAGE_SIZE + 1,
                offset=(page - 1) * DEFAULT_PAGE_SIZE,
            )
        except Exception:
            return _failed_table("prices", "平台价格")
        visible, has_next = _visible(values, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                item.variety,
                item.grade,
                item.platform_name,
                _money(item.current_price),
                _qty(item.platform_stock_qty),
                _datetime(item.price_observed_at or item.updated_at),
                _listing_status_label(item.online_status),
            )
            for item in visible
        )
        return self._table(
            dataset="prices",
            title="平台价格",
            columns=(
                "品种",
                "等级",
                "平台",
                "当前售价",
                "平台可购上限",
                "更新时间",
                "上架状态",
            ),
            rows=rows,
            page=page,
            has_next=has_next,
            base_path="/database",
            query={"dataset": "prices", "platform": platform_name},
            state=_rows_state(rows, "当前没有平台价格记录"),
        )

    def _sales_table(self, page: int, trade_date: date, platform_name: str) -> TableReadModel:
        try:
            values = self.summaries.list_order_snapshots_page(
                platform_name=platform_name or None,
                platform_trade_date=trade_date,
                limit=DEFAULT_PAGE_SIZE + 1,
                offset=(page - 1) * DEFAULT_PAGE_SIZE,
            )
        except Exception:
            return _failed_table("sales", "销售与订单")
        visible, has_next = _visible(values, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                item.platform_trade_date.isoformat(),
                item.platform_name,
                _trade_day_status_label(item.trade_day_status),
                str(len(item.items)),
                _qty(sum(row.order_qty for row in item.items)),
                _money(sum((row.order_transaction_amount for row in item.items), Decimal("0"))),
                _snapshot_quality(item),
                _datetime(item.scan_completed_at),
            )
            for item in visible
        )
        detail_query = urlencode(
            {
                "source": "business",
                "dataset": "sales",
                "trade_date": trade_date.isoformat(),
                "platform": platform_name,
            }
        )
        urls = tuple(
            f"/database/sales/{quote(item.observation_batch_id, safe='')}?{detail_query}"
            for item in visible
        )
        state = _snapshot_rows_state(visible)
        return self._table(
            dataset="sales",
            title="销售与订单",
            columns=("交易日", "平台", "销售日状态", "订单数", "销量", "成交金额", "数据情况", "更新时间"),
            rows=rows,
            row_urls=urls,
            page=page,
            has_next=has_next,
            base_path="/database",
            query={
                "dataset": "sales",
                "trade_date": trade_date.isoformat(),
                "platform": platform_name,
            },
            state=state,
        )

    def _summary_table(
        self,
        dataset: str,
        title: str,
        page: int,
        trade_date: date | None,
        platform_name: str,
        *,
        scope_type: str,
        current_only: bool | None,
        detail_kind: str,
    ) -> TableReadModel:
        try:
            values = self.summaries.list_summaries_page(
                platform_name=platform_name or None,
                platform_trade_date=trade_date,
                scope_type=scope_type,
                current_only=current_only,
                limit=DEFAULT_PAGE_SIZE + 1,
                offset=(page - 1) * DEFAULT_PAGE_SIZE,
            )
        except Exception:
            return _failed_table(dataset, title)
        visible, has_next = _visible(values, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                item.platform_trade_date.isoformat(),
                item.platform_name,
                _scope_label(item.scope_type, item.scope_key),
                _qty(item.sold_qty),
                _money(item.transaction_amount_total),
                QUALITY_LABELS.get(item.quality_level.value, "质量未知"),
                SUMMARY_STATUS_LABELS.get(item.summary_status.value, "状态未知"),
                _datetime(item.updated_at),
            )
            for item in visible
        )
        base_path = "/database/sales-analysis" if dataset in dict(ANALYSIS_DATASETS) else "/database"
        query = {"dataset": dataset, "platform": platform_name}
        if trade_date is not None:
            query["trade_date"] = trade_date.isoformat()
        detail_query = urlencode(
            {
                "source": "sales-analysis" if dataset in dict(ANALYSIS_DATASETS) else "business",
                **query,
            }
        )
        urls = tuple(
            f"/database/{detail_kind}/{quote(item.summary_id, safe='')}?{detail_query}"
            for item in visible
        )
        return self._table(
            dataset=dataset,
            title=title,
            columns=("交易日", "平台", "范围", "销量", "成交金额", "数据质量", "结算状态", "更新时间"),
            rows=rows,
            row_urls=urls,
            page=page,
            has_next=has_next,
            base_path=base_path,
            query=query,
            state=self._summary_state(visible, ""),
        )

    def _task_table(
        self,
        *,
        page: int,
        pending_only: bool = False,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> TableReadModel:
        try:
            if pending_only:
                RuntimeTaskService(self.runtime).expire_overdue_pending_tasks(now=self._now())
                values = self.runtime.list_tasks(
                    status=TaskStatus.PENDING,
                    limit=page_size + 1,
                    offset=(page - 1) * page_size,
                )
            else:
                values = self.runtime.list_task_history_page(
                    limit=page_size + 1,
                    offset=(page - 1) * page_size,
                )
        except Exception:
            return _failed_table("tasks", "任务", page_size=page_size)
        visible, has_next = _visible(values, page_size)
        rows = tuple(
            (
                ACTION_LABELS.get(item.action_type.value, "其他任务"),
                item.internal_sku or "全局",
                item.platform_name or "—",
                TASK_STATUS_LABELS.get(item.task_status.value, "状态未知"),
                _datetime(item.created_at),
            )
            for item in visible
        )
        urls = tuple(
            f"/management/task/{quote(item.task_id, safe='')}?source=project&dataset=tasks"
            for item in visible
        )
        return self._table(
            dataset="tasks",
            title="当前任务" if pending_only else "任务",
            columns=("任务", "商品", "平台", "状态", "创建时间"),
            rows=rows,
            row_urls=urls,
            page=page,
            page_size=page_size,
            has_next=has_next,
            base_path="/database/project",
            query={"dataset": "tasks"},
            state=_rows_state(rows, "当前没有任务"),
        )

    def _review_table(
        self,
        *,
        page: int,
        pending_only: bool = False,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> TableReadModel:
        try:
            if pending_only:
                values = self.runtime.list_review_tasks(
                    status=ReviewTaskStatus.PENDING,
                    limit=page_size + 1,
                    offset=(page - 1) * page_size,
                )
            else:
                values = self.runtime.list_review_history_page(
                    limit=page_size + 1,
                    offset=(page - 1) * page_size,
                )
        except Exception:
            return _failed_table("reviews", "复核", page_size=page_size)
        visible, has_next = _visible(values, page_size)
        rows = tuple(
            (
                _review_type_label(item.review_type),
                _review_scope(item),
                REVIEW_STATUS_LABELS.get(item.review_status.value, "状态未知"),
                _datetime(item.required_by),
                item.reason or "—",
            )
            for item in visible
        )
        urls = tuple(
            f"/management/review/{quote(item.review_task_id, safe='')}?source=project&dataset=reviews"
            for item in visible
        )
        return self._table(
            dataset="reviews",
            title="人工复核",
            columns=("复核类型", "范围", "状态", "处理期限", "原因"),
            rows=rows,
            row_urls=urls,
            page=page,
            page_size=page_size,
            has_next=has_next,
            base_path="/database/project",
            query={"dataset": "reviews"},
            state=_rows_state(rows, "当前没有复核事项"),
        )

    def _run_summary(self, run):
        return DailyClosingService(self.runtime).scan_summary(run) or (
            run.platform_trade_date, _automation_status_label(run.run_status.value), run.run_status.value
        )

    def _run_table(self, *, page: int, page_size: int = DEFAULT_PAGE_SIZE) -> TableReadModel:
        try:
            values = self.automation.list_runs(
                limit=page_size + 1,
                offset=(page - 1) * page_size,
            )
        except Exception:
            return _failed_table("runs", "自动化运行", page_size=page_size)
        visible, has_next = _visible(values, page_size)
        rows = tuple(
            (
                _automation_job_label(item.job_type),
                item.platform_name,
                target.isoformat(),
                summary,
                _datetime(item.scheduled_for),
            )
            for item in visible
            for target, summary, _ in (self._run_summary(item),)
        )
        urls = tuple(
            f"/database/run/{quote(item.run_id, safe='')}?source=project&dataset=runs"
            for item in visible
        )
        return self._table(
            dataset="runs",
            title="自动化运行",
            columns=("方案", "平台", "交易日", "状态", "计划时间"),
            rows=rows,
            row_urls=urls,
            page=page,
            page_size=page_size,
            has_next=has_next,
            base_path="/database/project",
            query={"dataset": "runs"},
            state=_rows_state(rows, "当前没有自动化运行记录"),
        )

    def _incident_table(self, page: int) -> TableReadModel:
        try:
            values = self.incidents.list_history_page(
                limit=DEFAULT_PAGE_SIZE + 1,
                offset=(page - 1) * DEFAULT_PAGE_SIZE,
            )
        except Exception:
            return _failed_table("incidents", "异常")
        visible, has_next = _visible(values, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                item.title or "运营异常",
                item.severity,
                _incident_status_label(item.incident_status.value),
                item.platform_name or "—",
                str(item.occurrence_count),
                _datetime(item.last_detected_at),
            )
            for item in visible
        )
        return self._table(
            dataset="incidents",
            title="异常",
            columns=("异常", "等级", "状态", "平台", "发生次数", "最近发生"),
            rows=rows,
            page=page,
            has_next=has_next,
            base_path="/database/project",
            query={"dataset": "incidents"},
            state=_rows_state(rows, "当前没有异常记录"),
        )

    def _execution_table(self, page: int) -> TableReadModel:
        try:
            values = self.runtime.list_execution_logs(
                limit=DEFAULT_PAGE_SIZE + 1,
                offset=(page - 1) * DEFAULT_PAGE_SIZE,
            )
        except Exception:
            return _failed_table("executions", "执行记录")
        visible, has_next = _visible(values, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                _executor_label(item.executor_name),
                _execution_status(item.success_flag),
                _execution_result_detail(item.success_flag),
                _datetime(item.start_time),
                _datetime(item.end_time),
            )
            for item in visible
        )
        urls = tuple(
            f"/database/execution/{quote(item.log_id, safe='')}?source=project&dataset=executions"
            for item in visible
        )
        return self._table(
            dataset="executions",
            title="执行记录",
            columns=("执行端", "结果", "说明", "开始时间", "结束时间"),
            rows=rows,
            row_urls=urls,
            page=page,
            has_next=has_next,
            base_path="/database/project",
            query={"dataset": "executions"},
            state=_rows_state(rows, "当前没有执行记录"),
        )

    def _notification_table(self, page: int) -> TableReadModel:
        try:
            values = self.runtime.list_notification_outbox(
                limit=DEFAULT_PAGE_SIZE + 1,
                offset=(page - 1) * DEFAULT_PAGE_SIZE,
            )
        except Exception:
            return _failed_table("notifications", "通知")
        visible, has_next = _visible(values, DEFAULT_PAGE_SIZE)
        rows = tuple(
            (
                _notification_type_label(item.notification_type),
                _notification_channel_label(item.channel),
                _notification_status_label(item.status),
                _datetime(item.created_at),
                _datetime(item.sent_at),
            )
            for item in visible
        )
        return self._table(
            dataset="notifications",
            title="通知",
            columns=("通知类型", "通道", "状态", "创建时间", "发送时间"),
            rows=rows,
            page=page,
            has_next=has_next,
            base_path="/database/project",
            query={"dataset": "notifications"},
            state=_rows_state(rows, "当前没有通知记录"),
        )

    def _dictionary_table(self, page: int) -> TableReadModel:
        values = (
            ("交易日", "平台销售使用的日期", "18:00 至次日 18:00"),
            ("卖家作业日", "日结和次日计划使用的日期", "20:00 至次日 20:00"),
            ("销量", "订单数量或符合条件的库存变化估算", "同一笔销量只计算一次"),
            ("成交金额", "页面展示成交金额的合计", "不代表卖家实收、退款净额或财务到账"),
            ("数据库库存", "目前还有多少花可以销售", "由入库、销售扣减和人工调整共同更新"),
            ("平台库存", "客户在该平台最多可购买的数量", "不等于数据库库存"),
            ("营业中", "当前销售日仍在进行", "显示截至最近更新时间的数据"),
            ("已确认结算", "数据完整且核对通过后的结算", "20:00 后先生成初步结算，核对完成后确认"),
        )
        return TableReadModel(
            dataset="fields",
            title="字段说明",
            columns=("名称", "定义", "边界"),
            rows=values,
            state=StateReadModel(ReadState.READY, "可用", "使用当前业务口径"),
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
        )

    def _quality_table(self, page: int, trade_date: date, platform_name: str) -> TableReadModel:
        if self.current_sales_expected_cadence is not None:
            view, state = self._current_sales_view(self._now(), trade_date, platform_name)
            return self._current_sales_table(view, state, page=page, trade_date=trade_date, platform_name=platform_name)
        return self._summary_table(
            "freshness",
            "质量与新鲜度",
            page,
            trade_date,
            platform_name,
            scope_type="PLATFORM",
            current_only=True,
            detail_kind="settlement",
        )

    def _current_sales_view(
        self, now: datetime, trade_date: date, platform_name: str = "",
    ) -> tuple[CurrentSalesView | None, StateReadModel]:
        if platform_name and platform_name != MAYI_HUATUAN_PLATFORM:
            return None, StateReadModel(ReadState.UNAVAILABLE, "来源不可用", "该平台尚未接入当前销售查询。")
        try:
            assert self.current_sales_expected_cadence is not None
            view = CurrentSalesQueryService(self.runtime).read_all(
                platform_name=MAYI_HUATUAN_PLATFORM, now=now,
                expected_cadence=self.current_sales_expected_cadence,
            )
            health = CurrentSalesRecoveryService(
                self.runtime, expected_cadence=self.current_sales_expected_cadence,
            ).health(view.total, now=now)
        except Exception as exc:
            LOGGER.warning("Current sales read failed: %s", type(exc).__name__)
            return None, StateReadModel(ReadState.FAILED, "当前销量读取失败", "请检查运行数据与时间策略；本页没有可用销量。")
        if view.total.scope.platform_trade_date != trade_date:
            return None, StateReadModel(ReadState.UNAVAILABLE, "非当前交易日", "当前销售查询仅展示当前平台交易日；历史日期请查看交易日结算。")
        state = _current_sales_state(view.total)
        return view, replace(state, detail=f"{state.detail} 观察健康 {health.level}：{health.next_step}。")

    def _current_sales_today(self, context, now, drawer, inventory_value, inventory_state):
        view, state = self._current_sales_view(now, context.platform_trade_date)
        total = view.total if view is not None else None
        selected = total.selected if total is not None else None
        return TodayReadModel(
            platform_trade_date=context.platform_trade_date.isoformat(),
            observed_at=_datetime(selected.observed_at) if selected else "不可用",
            trade_day_status="OPEN", phase_label=PHASE_LABELS.get(context.seller_phase, "当前销售时段"),
            state=state,
            metrics=(
                MetricReadModel("当前交易日累计销量", _qty(total.quantity if total else None),
                                f"单位：扎；仅蚂蚁花团，来源：{current_sales_provider_label(selected.provider if selected else None)}", state.state),
                MetricReadModel("当前可售库存", _qty(inventory_value), "实物库存参考，与累计销量分别读取", inventory_state),
            ),
            products=self._current_sales_table(view, state, page=1),
            todo_items=drawer.items,
            timeline=(("当前销量", state.title, state.detail),),
        )

    def _current_sales_table(
        self, view: CurrentSalesView | None, state: StateReadModel, *, page: int,
        trade_date: date | None = None, platform_name: str = "",
    ) -> TableReadModel:
        facts = (view.total, *view.groups) if view is not None else ()
        projections = {item.source.scope: item for item in view.sku_projections} if view else {}
        projection_labels = {
            "MAPPING_HISTORY_UNPROVEN": "缺少全时段映射证明",
            "MAPPING_RANGE_NOT_UNIQUE": "全时段归属不唯一或有缺口",
            "UNIT_MISMATCH": "数量单位不一致",
            "SALES_UNAVAILABLE": "销量不可用",
        }
        rows = tuple(
            (
                item.scope.platform_product_name or "平台合计", item.scope.grade or "—",
                "—" if item.quantity is None else str(item.quantity), item.scope.unit,
                current_sales_provider_label(item.selected.provider) if item.selected else "—",
                _datetime(item.selected.observed_at) if item.selected else "—",
                _datetime(item.selected.observed_through) if item.selected else "—",
                _current_sales_state(item).title,
                (projections[item.scope].internal_sku or projection_labels.get(projections[item.scope].reason, "归属未证实"))
                if item.scope in projections else "—",
            ) for item in facts
        )
        offset = (page - 1) * DEFAULT_PAGE_SIZE
        selected_date = trade_date or (view.total.scope.platform_trade_date if view else None)
        return self._table(
            dataset="freshness", title="当前销量与新鲜度",
            columns=("品种", "等级", "累计销量", "单位", "来源", "观察开始", "观察结束", "状态", "SKU 归属"),
            rows=rows[offset:offset + DEFAULT_PAGE_SIZE], state=state, page=page,
            has_next=len(rows) > offset + DEFAULT_PAGE_SIZE,
            base_path="/database/quality", query={
                "dataset": "freshness", "platform": platform_name,
                "trade_date": selected_date.isoformat() if selected_date else "",
            },
        )

    def _today_product_table(
        self,
        trade_date: date,
        products: list[Product],
        products_error: str,
    ) -> TableReadModel:
        if products_error:
            return _failed_table("today-products", "品种销售与库存")
        try:
            sales = self.summaries.list_summaries_page(
                platform_trade_date=trade_date,
                scope_type="SKU",
                current_only=True,
                limit=max(1, len(products) + 1),
            )
        except Exception:
            sales = ()
        by_sku = {item.scope_key: item for item in sales}
        rows: list[tuple[str, ...]] = []
        urls: list[str] = []
        for product in products[:DEFAULT_PAGE_SIZE]:
            summary = by_sku.get(product.internal_sku)
            sold = summary.sold_qty if summary else None
            amount = summary.transaction_amount_total if summary else None
            average = (
                amount / Decimal(sold)
                if amount is not None and sold not in (None, 0)
                else (Decimal("0") if amount == 0 and sold == 0 else None)
            )
            rows.append(
                (
                    product.product_name,
                    product.grade,
                    _qty(sold),
                    _money(average),
                    _money(amount),
                    _inventory_qty(product.current_stock),
                    QUALITY_LABELS.get(summary.quality_level.value, "质量未知")
                    if summary
                    else "销售数据待更新",
                )
            )
            urls.append(
                f"/database/product/{quote(product.internal_sku, safe='')}?source=today"
            )
        return TableReadModel(
            dataset="today-products",
            title="品种销售与库存",
            columns=("商品", "等级", "今日已售", "成交均价", "销售额", "数据库库存", "更新情况"),
            rows=tuple(rows),
            row_urls=tuple(urls),
            state=_rows_state(tuple(rows), "当前没有商品资料"),
            page_size=DEFAULT_PAGE_SIZE,
        )

    def _today_timeline(self, trade_date: date) -> tuple[tuple[str, str, str], ...]:
        values: list[tuple[datetime, str, str]] = []
        try:
            runs = self.automation.list_runs(limit=8)
            values.extend(
                (
                    item.updated_at or item.scheduled_for,
                    _automation_job_label(item.job_type),
                    summary,
                )
                for item in runs
                for target, summary, _ in (self._run_summary(item),)
                if target == trade_date
            )
        except Exception:
            pass
        try:
            logs = self.runtime.list_execution_logs(limit=8)
            values.extend(
                (
                    item.end_time or item.start_time,
                    "平台执行",
                    _execution_status(item.success_flag),
                )
                for item in logs
            )
        except Exception:
            pass
        values.sort(key=lambda item: _sortable_datetime(item[0]), reverse=True)
        return tuple((_datetime(moment), title, detail) for moment, title, detail in values[:8])

    def _product_detail(self, internal_sku: str) -> DetailReadModel | None:
        products, error = self._load_products()
        if error:
            raise RuntimeError(error)
        product = next((item for item in products if item.internal_sku == internal_sku), None)
        if product is None:
            return None
        listings = self.runtime.list_listing_statuses(internal_sku=internal_sku, limit=25)
        fields = [
            DetailFieldReadModel("商品", product.product_name),
            DetailFieldReadModel("等级", product.grade),
            DetailFieldReadModel("规格", product.stem_length),
            DetailFieldReadModel("数据库库存", _inventory_qty(product.current_stock)),
            DetailFieldReadModel("基础成本", _money(product.base_cost)),
            DetailFieldReadModel("销售状态", "可销售" if product.sale_enabled else "停止销售"),
            DetailFieldReadModel("库存来源", "数据库库存"),
        ]
        related = tuple(
            (
                f"{item.platform_name} · {_money(item.current_price)} · {_listing_status_label(item.online_status)}",
                "/database?" + urlencode({"dataset": "prices", "platform": item.platform_name}),
            )
            for item in listings
        )
        return DetailReadModel(
            title=f"{product.product_name} · {product.grade}",
            subtitle="商品与库存详情",
            state=StateReadModel(ReadState.READY, "可用", "商品资料已更新"),
            fields=tuple(fields),
            related=related,
        )

    def _sales_detail(self, batch_id: str) -> DetailReadModel | None:
        snapshot = self.summaries.get_order_snapshot(batch_id)
        if snapshot is None:
            return None
        qty = sum(item.order_qty for item in snapshot.items)
        amount = sum((item.order_transaction_amount for item in snapshot.items), Decimal("0"))
        state = _snapshot_rows_state((snapshot,))
        return DetailReadModel(
            title=f"{snapshot.platform_trade_date.isoformat()} 销售数据",
            subtitle=f"{snapshot.platform_name} · {_trade_day_status_label(snapshot.trade_day_status)}",
            state=state,
            fields=(
                DetailFieldReadModel("订单数", str(len(snapshot.items))),
                DetailFieldReadModel("销量", _qty(qty)),
                DetailFieldReadModel("成交金额", _money(amount)),
                DetailFieldReadModel("采集是否完整", "是" if snapshot.scope_complete else "否"),
                DetailFieldReadModel("是否读完全部订单", "是" if snapshot.end_marker_verified else "否"),
                DetailFieldReadModel("更新时间", _datetime(snapshot.scan_completed_at)),
            ),
        )

    def _settlement_detail(self, summary_id: str) -> DetailReadModel | None:
        summary = self.summaries.get_summary(summary_id)
        if summary is None:
            return None
        current = (
            summary
            if summary.is_current
            else self.summaries.get_current_summary(summary.summary_series_id)
        )
        if summary.is_current:
            state = self._summary_state((summary,), "")
            version_identity = "当前版本"
        else:
            current_version = (
                f"当前版本为 v{current.version_no}。"
                if current is not None
                else "当前版本暂不可读。"
            )
            state = StateReadModel(
                ReadState.STALE,
                "历史版本 · 已更新",
                current_version,
            )
            version_identity = "历史版本，已更新"
        return DetailReadModel(
            title=f"{summary.platform_trade_date.isoformat()} 交易日结算",
            subtitle=f"{summary.platform_name} · {_scope_label(summary.scope_type, summary.scope_key)}",
            state=state,
            fields=(
                DetailFieldReadModel("版本", f"v{summary.version_no}"),
                DetailFieldReadModel("版本状态", version_identity),
                DetailFieldReadModel(
                    "版本关系",
                    "基于上一版本重新结算"
                    if summary.supersedes_summary_id
                    else "首个版本",
                ),
                DetailFieldReadModel("销量", _qty(summary.sold_qty)),
                DetailFieldReadModel("成交金额", _money(summary.transaction_amount_total)),
                DetailFieldReadModel("数据来源", SOURCE_LABELS.get(summary.fact_source.value, "来源未知") if summary.fact_source else "不可用"),
                DetailFieldReadModel("数据质量", QUALITY_LABELS.get(summary.quality_level.value, "质量未知")),
                DetailFieldReadModel("结算状态", SUMMARY_STATUS_LABELS.get(summary.summary_status.value, "状态未知")),
                DetailFieldReadModel("质量说明", summary.quality_reason or "—"),
                DetailFieldReadModel("更新时间", _datetime(summary.updated_at)),
            ),
        )

    def _task_detail(self, task_id: str) -> DetailReadModel | None:
        item = self.runtime.get_task(task_id)
        if item is None:
            return None
        continuation = None
        readback = None
        if item.action_type.value == "update_price":
            from contextlib import closing

            with closing(self.runtime.connect_read()) as connection:
                continuation = connection.execute(
                    """SELECT c.*, b.status AS batch_status,
                              i.status AS item_status,
                              i.error_code AS item_error_code,
                              i.preflight_row,
                              i.submit_attempted,
                              i.side_effect_state
                       FROM execution_continuations c
                       JOIN shadowbot_commit_batches b ON b.batch_id = c.batch_id
                       JOIN shadowbot_commit_batch_items i ON i.batch_id = c.batch_id
                       WHERE i.source_task_id = ?
                       ORDER BY c.accepted_at DESC LIMIT 1""",
                    (task_id,),
                ).fetchone()
                readback = connection.execute(
                    """SELECT i.actual_price, i.readback_observed_at, i.item_execution_attempt_id,
                              i.operation_id, b.result_id
                       FROM shadowbot_commit_batch_items i
                       JOIN shadowbot_commit_batches b ON b.batch_id = i.batch_id
                       WHERE i.source_task_id = ? AND i.actual_price IS NOT NULL
                       ORDER BY i.updated_at DESC LIMIT 1""",
                    (task_id,),
                ).fetchone()
        historical_execution_display = _price_execution_display(continuation)
        execution_display = (
            None
            if item.task_status in TERMINAL_TASK_STATUSES
            else historical_execution_display
        )
        result_detail = (
            execution_display[0]
            if execution_display is not None
            else _task_result_detail(item)
        )
        fields = (
            DetailFieldReadModel("任务", ACTION_LABELS.get(item.action_type.value, "其他任务")),
            DetailFieldReadModel("商品", item.internal_sku or "全局"),
            DetailFieldReadModel("平台", item.platform_name or "—"),
            DetailFieldReadModel("状态", TASK_STATUS_LABELS.get(item.task_status.value, "状态未知")),
            DetailFieldReadModel("来源", _origin_label(item.origin_type.value)),
            DetailFieldReadModel("目标价格", _money(item.target_price)),
            DetailFieldReadModel("平台目标库存", _qty(item.target_inventory)),
            DetailFieldReadModel("创建时间", _datetime(item.created_at)),
            DetailFieldReadModel("结果", result_detail),
        )
        state = (
            execution_display[3]
            if execution_display is not None
            else _task_state(item)
        )
        if item.action_type.value == 'update_price':
            from app.services.task_execution_coordinator import MESSAGES
            fields += (DetailFieldReadModel('预期原价格', _money(item.expected_old_price)),
                       DetailFieldReadModel('决定有效期', _datetime(item.expires_at)))
            if continuation:
                outcome = continuation['outcome'] or 'ACCEPTED'
                progress = (
                    execution_display[1]
                    if execution_display is not None
                    else MESSAGES.get(outcome, '执行状态待核对。')
                )
                responsibility = (
                    execution_display[2]
                    if execution_display is not None
                    else _execution_responsibility(
                        outcome,
                        is_closed=continuation['closed_at'] is not None,
                    )
                )
                fields += (
                    DetailFieldReadModel('执行进度', progress),
                    DetailFieldReadModel('授权批次', continuation['batch_id']),
                    DetailFieldReadModel('当前责任方', responsibility),
                )
                if execution_display is None and historical_execution_display is not None:
                    fields += (
                        DetailFieldReadModel(
                            '最近执行记录', historical_execution_display[0]
                        ),
                    )
            else:
                fields += (DetailFieldReadModel('下一步', '人工预览并确认；先前操作未收口时保留本次决定。'),)
            if readback:
                fields += (DetailFieldReadModel('执行回读价格', _money(Decimal(readback['actual_price']))),
                           DetailFieldReadModel('回读时间', str(readback['readback_observed_at'] or '—')),
                           DetailFieldReadModel('回读来源', str(readback['item_execution_attempt_id'])),
                           DetailFieldReadModel('结果凭据', str(readback['result_id'])))
            with closing(self.runtime.connect_read()) as connection:
                reconciles = connection.execute(
                    """SELECT a.execution_attempt_id, a.status, a.raw_output_json, o.operation_id
                       FROM shadowbot_execution_attempts a JOIN shadowbot_operations o
                         ON o.operation_id = a.operation_id
                       WHERE o.task_id = ? AND a.execution_mode = 'RECONCILE'
                       ORDER BY a.started_at DESC LIMIT 1""", (task_id,),
                ).fetchone()
            if reconciles:
                raw = json.loads(reconciles['raw_output_json'] or '{}')
                fields += (DetailFieldReadModel('对账操作', reconciles['operation_id']),
                           DetailFieldReadModel('唯一对账记录', reconciles['execution_attempt_id']),
                           DetailFieldReadModel('对账状态', reconciles['status']))
                if raw.get('actual_price') and (raw.get('observed_at') or raw.get('readback_observed_at')):
                    fields += (DetailFieldReadModel('对账回读价格', str(raw['actual_price'])),
                               DetailFieldReadModel('对账观察时间', str(raw.get('readback_observed_at') or raw['observed_at'])))
        return DetailReadModel("任务详情", "任务信息", state, fields)

    def _review_detail(self, review_task_id: str) -> DetailReadModel | None:
        item = self.runtime.get_review_task(review_task_id)
        if item is None:
            return None
        return DetailReadModel(
            title="人工复核详情",
            subtitle=_review_type_label(item.review_type),
            state=StateReadModel(
                ReadState.READY if item.review_status is ReviewTaskStatus.PENDING else ReadState.EMPTY,
                REVIEW_STATUS_LABELS.get(item.review_status.value, "状态未知"),
                "查看已保存的复核结果",
            ),
            fields=(
                DetailFieldReadModel("范围", _review_scope(item)),
                DetailFieldReadModel("原因", item.reason or "—"),
                DetailFieldReadModel("处理期限", _datetime(item.required_by)),
                DetailFieldReadModel("处理结果", item.resolution_note or "—"),
                DetailFieldReadModel("处理时间", _datetime(item.resolved_at)),
            ),
        )

    def _run_detail(self, run_id: str) -> DetailReadModel | None:
        item = self.automation.get_run(run_id)
        if item is None:
            return None
        joint = DailyClosingService(self.runtime).scan_summary(item)
        target, status, outcome = joint or (
            item.platform_trade_date, _automation_status_label(item.run_status.value), item.run_status.value
        )
        detail = status if joint else _automation_result_detail(item.run_status.value)
        return DetailReadModel(
            title="自动化运行详情",
            subtitle=_automation_job_label(item.job_type),
            state=StateReadModel(_run_state(outcome), status, detail),
            fields=(
                DetailFieldReadModel("平台", item.platform_name),
                DetailFieldReadModel("交易日", target.isoformat()),
                DetailFieldReadModel("卖家作业日", item.seller_operation_date.isoformat()),
                DetailFieldReadModel("计划时间", _datetime(item.scheduled_for)),
                DetailFieldReadModel("开始时间", _datetime(item.started_at)),
                DetailFieldReadModel("完成时间", _datetime(item.finished_at)),
                DetailFieldReadModel("结果", detail),
            ),
        )

    def _execution_detail(self, log_id: str) -> DetailReadModel | None:
        item = self.runtime.get_execution_log(log_id)
        if item is None:
            return None
        return DetailReadModel(
            title="执行记录详情",
            subtitle=_executor_label(item.executor_name),
            state=StateReadModel(
                ReadState.READY if item.success_flag is True else (ReadState.FAILED if item.success_flag is False else ReadState.INCOMPLETE),
                _execution_status(item.success_flag),
                _execution_result_detail(item.success_flag),
            ),
            fields=(
                DetailFieldReadModel("执行结果", _execution_status(item.success_flag)),
                DetailFieldReadModel("开始时间", _datetime(item.start_time)),
                DetailFieldReadModel("结束时间", _datetime(item.end_time)),
                DetailFieldReadModel("结果说明", _execution_result_detail(item.success_flag)),
            ),
            related=(("查看关联任务", f"/management/task/{quote(item.task_id, safe='')}"),),
        )

    def _review_notification(self, item: ReviewTask) -> NotificationItemReadModel:
        return NotificationItemReadModel(
            title=_review_type_label(item.review_type),
            detail=item.reason or "需要人工确认",
            severity="S2",
            url=f"/management/review/{quote(item.review_task_id, safe='')}",
        )

    def _summary_state(
        self,
        values: Iterable,
        error: str,
    ) -> StateReadModel:
        summaries = tuple(values)
        if error:
            return StateReadModel(ReadState.FAILED, "销售数据读取失败", "请稍后重试；如持续失败，请联系管理员。")
        if not summaries:
            return StateReadModel(ReadState.UNAVAILABLE, "销售数据待更新", "尚未取得当前销售日的可用数据。")
        available = [
            item
            for item in summaries
            if item.quality_level is not DataQualityLevel.UNAVAILABLE
            and item.sold_qty is not None
        ]
        if not available:
            return StateReadModel(ReadState.UNAVAILABLE, "销售数据暂不可用", "当前没有完整订单或可用的库存变化估算。")
        if len(available) != len(summaries) or any(
            item.quality_level
            in {
                DataQualityLevel.ORDER_PARTIAL,
                DataQualityLevel.SCAN_ESTIMATED_MEDIUM,
                DataQualityLevel.SCAN_ESTIMATED_LOW,
            }
            for item in available
        ):
            return StateReadModel(ReadState.INCOMPLETE, "部分销售数据可用", "完整数据仍在补充，当前结果仅供参考。")
        latest = max(item.updated_at for item in available)
        if sum(item.sold_qty or 0 for item in available) == 0:
            return StateReadModel(
                ReadState.TRUSTWORTHY_ZERO,
                "已确认暂无销量",
                f"订单采集完整；最近更新于 {_datetime(latest)}",
            )
        quality = _joined_labels(
            QUALITY_LABELS.get(item.quality_level.value, "质量未知")
            for item in available
        )
        return StateReadModel(
            ReadState.READY,
            "销售数据已更新",
            f"{quality}；最近更新于 {_datetime(latest)}",
        )

    def _table(
        self,
        *,
        dataset: str,
        title: str,
        columns: tuple[str, ...],
        rows: tuple[tuple[str, ...], ...],
        state: StateReadModel,
        page: int,
        has_next: bool,
        base_path: str,
        query: dict[str, str],
        row_urls: tuple[str, ...] = (),
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> TableReadModel:
        previous_url = ""
        next_url = ""
        if page > 1:
            previous_url = base_path + "?" + urlencode({**query, "page": page - 1})
        if has_next:
            next_url = base_path + "?" + urlencode({**query, "page": page + 1})
        return TableReadModel(
            dataset=dataset,
            title=title,
            columns=columns,
            rows=rows,
            row_urls=row_urls,
            state=state,
            page=page,
            page_size=page_size,
            has_previous=page > 1,
            has_next=has_next,
            previous_url=previous_url,
            next_url=next_url,
        )

    def _load_products(self) -> tuple[list[Product], str]:
        try:
            snapshot = self.master_data.product_snapshot()
            products = list(snapshot.products)
            if snapshot.authority_mode == "PRE_CUTOVER":
                products = self.inventory_provider.hydrate_products(products)
            return products, ""
        except Exception as exc:
            return [], type(exc).__name__

    def _platform_options(self, trade_date: date | None) -> tuple[str, ...]:
        names: list[str] = []
        try:
            names.extend(
                item.platform_name
                for item in self.runtime.list_listing_statuses(limit=101)
                if item.platform_name
            )
        except Exception:
            pass
        if trade_date is not None:
            try:
                names.extend(
                    item.platform_name
                    for item in self.summaries.list_summaries_page(
                        platform_trade_date=trade_date,
                        current_only=True,
                        limit=101,
                    )
                    if item.platform_name
                )
            except Exception:
                pass
        return tuple(dict.fromkeys(names))

    def _schema_is_ready(self) -> bool:
        try:
            return bool(self.runtime.check_schema_health().ok)
        except Exception:
            return False

    def _time_context(self, now: datetime) -> _TimeContextReadResult:
        try:
            policies = self.automation.load_operational_time_policies()
        except Exception:
            return _TimeContextReadResult(
                context=None,
                state=StateReadModel(
                    ReadState.FAILED,
                    "销售日期读取失败",
                    "当前无法确定销售日期，请联系管理员检查时间设置。",
                ),
            )
        if not policies:
            return _TimeContextReadResult(
                context=None,
                state=StateReadModel(
                    ReadState.UNAVAILABLE,
                    "销售日期暂不可用",
                    "当前没有可用的销售日期设置，请联系管理员。",
                ),
            )
        try:
            service = OperationalTimeService(policies=policies)
        except ValueError:
            return _TimeContextReadResult(
                context=None,
                state=StateReadModel(
                    ReadState.FAILED,
                    "销售日期设置有误",
                    "当前销售日期设置存在冲突，请联系管理员。",
                ),
            )
        try:
            context = service.classify(now)
        except ValueError:
            return _TimeContextReadResult(
                context=None,
                state=StateReadModel(
                    ReadState.UNAVAILABLE,
                    "当前销售日期暂不可用",
                    "当前无法确定唯一的销售日期，请联系管理员。",
                ),
            )
        except Exception:
            return _TimeContextReadResult(
                context=None,
                state=StateReadModel(
                    ReadState.FAILED,
                    "销售日期计算失败",
                    "当前无法确定销售日期，请联系管理员检查时间设置。",
                ),
            )
        return _TimeContextReadResult(
            context=context,
            state=StateReadModel(
                ReadState.READY,
                "销售日期已确定",
                "已按当前营业时间设置计算。",
            ),
        )

    def _queue_state(self) -> StateReadModel:
        root = self.paths.queue_root
        if not root.is_dir():
            return StateReadModel(ReadState.UNAVAILABLE, "任务传递暂不可用", "平台任务暂时不能发送，请联系管理员")
        counts: dict[str, int] = {}
        try:
            for name in ("inbox", "working", "results", "archive"):
                path = root / name
                if not path.is_dir():
                    return StateReadModel(ReadState.UNAVAILABLE, "任务传递暂不可用", "平台任务暂时不能发送，请联系管理员")
                counts[name] = sum(1 for item in path.iterdir() if item.is_file())
        except OSError:
            return StateReadModel(ReadState.FAILED, "任务传递检查失败", "请联系管理员检查平台任务传递服务。")
        active = counts["inbox"] + counts["working"] + counts["results"]
        return StateReadModel(ReadState.READY, "运行正常", f"当前共有 {active} 项任务正在传递或等待回收")

    def _worker_state(self, now: datetime) -> StateReadModel:
        try:
            report = build_shadowbot_worker_health_report(
                self.paths.queue_root,
                expected_status="RUNNING",
                max_age_seconds=30,
                now=now,
            )
        except Exception:
            return StateReadModel(ReadState.FAILED, "执行端状态无法读取", "请使用上方恢复按钮检查影刀执行端。")
        if report.get("ok") is True:
            return StateReadModel(
                ReadState.READY,
                "运行中",
                f"最近更新时间 {str(report.get('updated_at') or '刚刚')}",
            )
        error_code = str(report.get("error_code") or "")
        if error_code == "WORKER_HEARTBEAT_MISSING":
            return StateReadModel(
                ReadState.UNAVAILABLE,
                "执行端未运行",
                "平台任务暂时不会执行，请使用恢复按钮检查",
            )
        status = str(report.get("status") or "UNKNOWN").upper()
        checks = report.get("checks") if isinstance(report.get("checks"), dict) else {}
        if not checks.get("heartbeat_fresh", False):
            return StateReadModel(
                ReadState.STALE,
                "执行端响应超时",
                "平台任务可能暂停，请使用恢复按钮检查",
            )
        if status == "RUNNING":
            return StateReadModel(ReadState.INCOMPLETE, "执行端需要检查", "平台任务可能受到影响，请使用恢复按钮检查")
        if status == "STOPPED":
            return StateReadModel(ReadState.UNAVAILABLE, "已停止", "平台任务不会执行，请使用恢复按钮启动")
        return StateReadModel(ReadState.INCOMPLETE, "状态未知", "请使用恢复按钮检查影刀执行端")

    def _automation_state(self, now: datetime) -> StateReadModel:
        heartbeat = self.paths.automation_heartbeat
        if heartbeat is None or not heartbeat.is_file():
            return StateReadModel(ReadState.UNAVAILABLE, "自动任务未运行", "定时扫描、日结和任务生成可能不会自动执行")
        try:
            payload = json.loads(heartbeat.read_text(encoding="utf-8-sig"))
            status = str(payload.get("status") or "UNKNOWN").upper()
            updated_raw = payload.get("last_cycle_at") or payload.get("updated_at")
            updated = datetime.fromisoformat(str(updated_raw).replace("Z", "+00:00"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return StateReadModel(ReadState.FAILED, "自动任务状态无法读取", "请联系管理员检查自动任务服务。")
        if _age(now, updated) > timedelta(seconds=30):
            return StateReadModel(ReadState.STALE, "自动任务响应超时", f"最近运行于 {_datetime(updated)}")
        if status != "RUNNING":
            return StateReadModel(ReadState.UNAVAILABLE, "已停止", f"最近运行于 {_datetime(updated)}")
        return StateReadModel(ReadState.READY, "运行中", f"最近运行于 {_datetime(updated)}")

    def _queue_services_state(self, now: datetime) -> StateReadModel:
        heartbeat = (
            self.paths.queue_root
            / "control"
            / "pra_queue_services_heartbeat.json"
        )
        if not heartbeat.is_file():
            return StateReadModel(
                ReadState.UNAVAILABLE,
                "结果回收和通知发送未运行",
                "执行结果回收和通知发送可能延迟",
            )
        try:
            payload = json.loads(heartbeat.read_text(encoding="utf-8-sig"))
            if payload.get("schema_version") != "queue-services-heartbeat-1.0":
                raise ValueError("unsupported queue service heartbeat")
            if payload.get("service") != "shadowbot_queue_services":
                raise ValueError("unexpected queue service identity")
            status = str(payload.get("status") or "UNKNOWN").upper()
            updated = datetime.fromisoformat(
                str(payload.get("updated_at") or "").replace("Z", "+00:00")
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return StateReadModel(
                ReadState.FAILED,
                "结果回收和通知状态无法读取",
                "请联系管理员检查结果回收和通知发送服务。",
            )
        if _age(now, updated) > timedelta(seconds=30):
            return StateReadModel(
                ReadState.STALE,
                "结果回收和通知响应超时",
                f"最近运行于 {_datetime(updated)}",
            )
        if status != "RUNNING":
            return StateReadModel(
                ReadState.UNAVAILABLE,
                "结果回收和通知已停止",
                f"最近运行于 {_datetime(updated)}",
            )
        return StateReadModel(
            ReadState.READY,
            "结果回收和通知运行中",
            f"最近运行于 {_datetime(updated)}",
        )

    def _importer_state(self, now: datetime) -> StateReadModel:
        service_state = self._queue_services_state(now)
        if service_state.state is not ReadState.READY:
            return service_state
        results = self.paths.queue_root / "results"
        if not results.is_dir():
            return StateReadModel(ReadState.UNAVAILABLE, "结果回收暂不可用", "平台执行结果可能无法及时更新")
        try:
            pending = sum(1 for item in results.iterdir() if item.is_file())
        except OSError:
            return StateReadModel(ReadState.FAILED, "结果回收检查失败", "请联系管理员检查执行结果回收服务。")
        if pending:
            return StateReadModel(ReadState.INCOMPLETE, "等待回收", f"当前有 {pending} 项执行结果等待回收")
        return StateReadModel(ReadState.READY, "运行正常", "当前没有等待回收的执行结果")

    def _notification_state(self, now: datetime) -> StateReadModel:
        service_state = self._queue_services_state(now)
        if service_state.state is not ReadState.READY:
            return service_state
        try:
            values = self.runtime.list_notification_outbox(limit=100, offset=0)
        except Exception:
            return StateReadModel(ReadState.FAILED, "通知状态读取失败", "请联系管理员检查通知发送服务。")
        failed = sum(str(item.status).upper() == "FAILED" for item in values)
        pending = sum(str(item.status).upper() in {"PENDING", "IN_FLIGHT"} for item in values)
        if failed:
            return StateReadModel(ReadState.FAILED, "存在发送失败", f"最近记录中有 {failed} 条通知发送失败")
        if pending:
            return StateReadModel(ReadState.INCOMPLETE, "等待发送", f"当前有 {pending} 条通知等待发送")
        return StateReadModel(ReadState.READY, "运行正常", "当前没有等待发送的通知")

    def _backup_state(self) -> StateReadModel:
        root = self.paths.backup_root
        latest = root / "latest.json" if root is not None else None
        if latest is None or not latest.is_file():
            return StateReadModel(ReadState.UNAVAILABLE, "尚无备份", "建议创建第一份数据备份")
        try:
            pointer = json.loads(latest.read_text(encoding="utf-8-sig"))
            backup_id = str(pointer.get("backup_id") or "").strip()
            manifest_path = root / backup_id / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            verified = (
                backup_id
                and str(manifest.get("backup_id") or "") == backup_id
                and manifest.get("secret_values_included") is False
                and manifest.get("database_validation", {}).get(
                    "logical_table_counts_match"
                )
                is True
            )
            created_at = str(manifest.get("created_at_utc") or "")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return StateReadModel(ReadState.FAILED, "备份记录无法读取", "请联系管理员检查最近一次备份。")
        if not verified:
            return StateReadModel(ReadState.FAILED, "最近备份不可用", "请联系管理员重新检查或创建备份。")
        return StateReadModel(ReadState.READY, "最近备份可用", created_at or "备份检查通过")

    def _now(self) -> datetime:
        value = self.now_provider()
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


def _visible(values: Iterable, page_size: int):
    items = tuple(values)
    return items[:page_size], len(items) > page_size


def _rows_state(rows: tuple[tuple[str, ...], ...], empty_detail: str) -> StateReadModel:
    if rows:
        return StateReadModel(ReadState.READY, "可用", f"当前显示 {len(rows)} 条")
    return StateReadModel(ReadState.EMPTY, "没有记录", empty_detail)


def _snapshot_rows_state(values: Iterable) -> StateReadModel:
    items = tuple(values)
    if not items:
        return StateReadModel(ReadState.EMPTY, "销售数据待更新", "尚未取得当前销售日的完整订单数据")
    complete = [item for item in items if item.scope_complete and item.end_marker_verified]
    if not complete:
        return StateReadModel(ReadState.INCOMPLETE, "订单采集未完成", "尚未读完当前销售日的全部订单")
    if any(not item.scope_complete or not item.end_marker_verified for item in items):
        return StateReadModel(ReadState.INCOMPLETE, "部分订单数据可用", "仍有部分订单数据等待补充")
    if all(len(item.items) == 0 for item in complete):
        return StateReadModel(ReadState.TRUSTWORTHY_ZERO, "已确认暂无订单", "当前销售日的订单已全部采集")
    return StateReadModel(ReadState.READY, "订单数据完整", "当前销售日的订单已全部采集")


def _unavailable_table(dataset: str, title: str, detail: str) -> TableReadModel:
    return TableReadModel(
        dataset=dataset,
        title=title,
        columns=(),
        rows=(),
        state=StateReadModel(ReadState.UNAVAILABLE, "数据暂不可用", detail),
    )


def _state_table(
    dataset: str,
    title: str,
    state: StateReadModel,
) -> TableReadModel:
    return TableReadModel(
        dataset=dataset,
        title=title,
        columns=(),
        rows=(),
        state=state,
    )


def _failed_table(
    dataset: str,
    title: str,
    *,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> TableReadModel:
    return TableReadModel(
        dataset=dataset,
        title=title,
        columns=(),
        rows=(),
        state=StateReadModel(ReadState.FAILED, "读取失败", "请稍后重试；如持续失败，请联系管理员。"),
        page_size=page_size,
    )


def _current_sales_state(item: CurrentSalesState) -> StateReadModel:
    if item.quality == "CONFLICT":
        return StateReadModel(ReadState.INCOMPLETE, "销量来源冲突", "现有观察无法确定一致的累计销量，请核对完整来源；本页不推算销量。")
    if item.quantity is None:
        return StateReadModel(ReadState.UNAVAILABLE, "当前销量不可用", "尚无当前交易日的完整合格来源，请完成只读采集；缺失不代表零销量。")
    if item.freshness == "STALE":
        return StateReadModel(ReadState.STALE, "销量已过期", "保留上次合格累计值，请刷新只读采集；观察时间没有续期。")
    if item.quantity == 0:
        return StateReadModel(ReadState.TRUSTWORTHY_ZERO, "可信零销量", "完整来源已确认该范围累计销量为零。")
    provider = current_sales_provider_label(item.selected.provider if item.selected else None)
    return StateReadModel(ReadState.READY, "当前销量可用", f"销量来自{provider}；SKU 归属另按完整累计时段校验。")


def _qty(value: int | None) -> str:
    return "—" if value is None else f"{value} 扎"


def _inventory_qty(value: int | None) -> str:
    return "NOT_INITIALIZED" if value is None else _qty(value)


def _signed_qty(value: int) -> str:
    return f"{value:+d} 扎"


def _inventory_transaction_label(value: str) -> str:
    return {
        "BOOTSTRAP": "期初库存",
        "SKU_INITIALIZATION": "新增商品初始化",
        "MANUAL_INBOUND": "新花入库",
        "MANUAL_ADJUSTMENT": "人工修正",
        "SALES_DEDUCTION": "销售扣减",
        "SALES_RESTORE": "销售恢复",
        "RECONCILIATION": "对账修正",
    }.get(value, "库存变动")


def _task_action_label(value: str) -> str:
    return {
        "update_exposure": "调整平台可售量",
        "update_price": "改价",
        "set_online": "上架",
        "set_offline": "下架",
    }.get(str(value), str(value))


def _inventory_product_label(product: Product | None) -> str:
    if product is None:
        return "商品资料缺失"
    return " · ".join(
        item
        for item in (product.product_name, product.grade, product.stem_length)
        if item
    )


def _money(value: Decimal | None) -> str:
    return "—" if value is None else f"¥{value.quantize(Decimal('0.01'))}"


def _datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is not None and value.utcoffset() is not None:
        value = value.astimezone(timezone(timedelta(hours=8)))
    return value.strftime("%Y-%m-%d %H:%M")


def _age(now: datetime, value: datetime) -> timedelta:
    reference = value
    if reference.tzinfo is None or reference.utcoffset() is None:
        reference = reference.replace(tzinfo=now.tzinfo or timezone.utc)
    return now - reference.astimezone(now.tzinfo or timezone.utc)


def _sortable_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _joined_labels(values: Iterable[str]) -> str:
    return " / ".join(dict.fromkeys(value for value in values if value)) or "—"


def _scope_label(scope_type: str, scope_key: str) -> str:
    labels = {
        "PLATFORM": "平台合计",
        "VARIETY": "品种",
        "GRADE": "等级",
        "SKU": "商品",
        "TIME_BUCKET": "销售时段",
    }
    label = labels.get(scope_type, "其他范围")
    return f"{label} · {scope_key}" if scope_key else label


def _trade_day_status_label(value: str) -> str:
    return {"OPEN": "营业中", "CLOSED": "已截单"}.get(value, "状态未知")


def _snapshot_quality(item) -> str:
    if item.scope_complete and item.end_marker_verified:
        return "完整" if item.items else "已确认无订单"
    return "采集未完成"


def _listing_status_label(value: str) -> str:
    return {"online": "上架中", "offline": "已下架"}.get(str(value).lower(), "状态未知")


def _automation_job_label(value: str) -> str:
    return AUTOMATION_JOB_LABELS.get(str(value).upper(), "其他自动化方案")


def _automation_status_label(value: str) -> str:
    return {
        "QUEUED": "等待运行",
        "RUNNING": "运行中",
        "SUCCESS": "成功",
        "PARTIAL": "部分完成",
        "FAILED": "失败",
        "MISSED": "已错过",
        "CANCELLED": "已取消",
    }.get(value, "状态未知")


def _run_state(value: str) -> ReadState:
    if value == "SUCCESS":
        return ReadState.READY
    if value in {"FAILED", "MISSED"}:
        return ReadState.FAILED
    if value == "PARTIAL":
        return ReadState.INCOMPLETE
    return ReadState.EMPTY


def _execution_status(value: bool | None) -> str:
    return "成功" if value is True else ("失败" if value is False else "结果未知")


def _incident_status_label(value: str) -> str:
    return {
        "OPEN": "待处理",
        "WAITING_HUMAN": "等待人工",
        "AUTO_PROTECTING": "保护处理中",
        "RESOLVED": "已解决",
        "CLOSED": "已关闭",
    }.get(value, "状态未知")


def _incident_detail(severity: str, count: int) -> str:
    return f"{severity} · 已出现 {count} 次"


def _notification_type_label(value: str) -> str:
    return NOTIFICATION_TYPE_TITLES.get(str(value), "其他通知")


def _notification_channel_label(value: str) -> str:
    return {
        "feishu": "飞书",
        "mock": "模拟通知",
        "fake": "模拟通知",
        "scripted": "模拟通知",
        "unconfigured": "未配置",
    }.get(str(value).lower(), "其他通道")


def _executor_label(value: str) -> str:
    normalized = str(value).lower()
    if "shadowbot" in normalized or "影刀" in normalized:
        return "影刀执行端"
    if "mock" in normalized or "fake" in normalized:
        return "模拟执行端"
    return "执行端"


def _notification_status_label(value: str) -> str:
    return {
        "PENDING": "待发送",
        "LEASED": "已领取",
        "SENDING": "发送中",
        "RETRY_WAIT": "等待重试",
        "SENT": "已发送",
        "UNKNOWN_DELIVERY": "发送结果未知",
        "FAILED": "发送失败",
        "EXPIRED": "已过期",
        "CANCELLED": "已取消",
    }.get(value, "状态未知")


def _origin_label(value: str) -> str:
    return {
        "MANUAL": "人工创建",
        "AUTOMATION": "自动化生成",
        "SYSTEM_EMERGENCY": "系统紧急保护",
        "LEGACY": "历史来源",
    }.get(value, "来源未知")


def _review_type_label(value: str) -> str:
    labels = {
        **REVIEW_TYPE_LABELS,
        "incident_emergency": "紧急情况复核",
        "inventory_shortage": "库存偏低复核",
        "mapping": "商品映射复核",
        "execution_failure": "执行失败复核",
    }
    return labels.get(str(value).lower(), "人工复核")


def _mobile_review_title(item: ReviewTask) -> str:
    if (
        item.review_type == "emergency_protection"
        and str(item.review_payload.get("severity") or "").upper() == "S4"
    ):
        return "极端低价处理"
    return _review_type_label(item.review_type)


def _review_scope(item: ReviewTask) -> str:
    parts = [item.internal_sku or item.scope_key or "全局"]
    if item.platform_name:
        parts.append(item.platform_name)
    return " · ".join(parts)


def _task_state(item: Task) -> StateReadModel:
    value = item.task_status.value
    if value == "success":
        state = ReadState.READY
    elif value == "failed":
        state = ReadState.FAILED
    elif value in {"cancelled", "expired", "skipped"}:
        state = ReadState.EMPTY
    else:
        state = ReadState.INCOMPLETE
    return StateReadModel(state, TASK_STATUS_LABELS.get(value, "状态未知"), _task_result_detail(item))


def _price_execution_display(continuation):
    """Explain a closed execution attempt without changing the durable Task fact.

    ``execution_continuations.COMPLETE`` closes one authorization lifecycle.  It
    does not by itself prove that the business Task succeeded.  In particular,
    a failed batch may leave the Task pending so an operator can correct the
    cause and explicitly authorize a new attempt.
    """

    if continuation is None or continuation["closed_at"] is None:
        return None
    if continuation["batch_status"] not in {"FAILED", "PARTIAL"}:
        return None
    if continuation["item_status"] == "VERIFIED":
        return None

    error_code = str(continuation["item_error_code"] or "")
    submit_attempted = bool(continuation["submit_attempted"])
    side_effect_state = str(continuation["side_effect_state"] or "")
    if error_code:
        reason = PRICE_EXECUTION_FAILURE_LABELS.get(error_code, "平台操作未完成")
    elif continuation["preflight_row"] is None and not submit_attempted:
        reason = "执行准备阶段未完成"
    else:
        reason = "平台操作未完成"
    if not submit_attempted and side_effect_state == "NOT_STARTED":
        effect = "平台价格未开始修改"
    elif side_effect_state == "NOT_APPLIED":
        effect = "平台确认没有应用本次修改"
    else:
        effect = "平台结果需要人工核对"

    result = f"本次执行未完成：{reason}；{effect}。"
    progress = "本次授权执行已经结束，任务仍待重新处理。"
    responsibility = "管理员 / 待重新处理"
    state = StateReadModel(ReadState.INCOMPLETE, "待重新处理", result)
    return result, progress, responsibility, state


def _execution_responsibility(outcome: str, *, is_closed: bool) -> str:
    if not is_closed:
        return "管理员" if outcome == "HUMAN" else "执行服务"
    if outcome == "RECONFIRM":
        return "管理员 / 待重新确认"
    if outcome == "EXPIRED":
        return "管理员 / 待重新决定"
    return "无需处理"


def _task_result_detail(item: Task) -> str:
    value = item.task_status.value
    if value == "success":
        return "任务已完成"
    if value == "failed":
        return "任务执行失败，技术原因请由管理员在系统诊断中查看。"
    if value in {"cancelled", "expired", "skipped"}:
        return TASK_STATUS_LABELS.get(value, "任务未执行")
    return "任务正在等待或处理中"


def _automation_result_detail(status: str) -> str:
    if status == "SUCCESS":
        return "自动化运行已完成"
    if status in {"FAILED", "MISSED"}:
        return "自动化运行未完成，技术原因请由管理员在系统诊断中查看。"
    if status == "PARTIAL":
        return "自动化运行部分完成"
    return "自动化运行状态已记录"


def _execution_result_detail(success_flag: bool | None) -> str:
    if success_flag is True:
        return "执行成功"
    if success_flag is False:
        return "执行失败，技术原因请由管理员在系统诊断中查看。"
    return "执行结果尚未确认"


def _inventory_error_state(error_code: str) -> StateReadModel | None:
    messages = {
        "INVALID_ADJUSTMENT": "调整值、来源或调整后库存不符合要求，请检查后重试。",
        "INVENTORY_CONFLICT": "库存已变化，请刷新页面后重新确认。",
        "INVENTORY_UNAVAILABLE": "数据库库存服务暂不可用，本次没有修改库存。",
        "INVENTORY_WRITE_FAILED": "库存流水回读失败，本次结果未确认，请联系管理员。",
    }
    message = messages.get(str(error_code).strip().upper())
    if message is None:
        return None
    return StateReadModel(ReadState.FAILED, "库存调整未完成", message)


def _detail_back_link(kind: str, context: dict[str, str]) -> tuple[str, str]:
    source = str(context.get("source") or "").strip()
    allowed_query = {
        key: str(context.get(key) or "").strip()
        for key in ("dataset", "trade_date", "platform")
        if str(context.get(key) or "").strip()
    }
    if source == "today":
        return "/today", "返回今日"
    if source == "sales-analysis":
        return (
            "/database/sales-analysis"
            + ("?" + urlencode(allowed_query) if allowed_query else ""),
            "返回销售分析",
        )
    if source == "project":
        return (
            "/database/project"
            + ("?" + urlencode(allowed_query) if allowed_query else ""),
            "返回项目运行数据",
        )
    if source == "business":
        return (
            "/database" + ("?" + urlencode(allowed_query) if allowed_query else ""),
            "返回业务数据",
        )
    if kind in {"task", "review"}:
        return "/management", "返回业务管理"
    return "/database", "返回数据库"
