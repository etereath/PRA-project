"""Read current sales evidence without Settlement or inventory side effects.

Both sources must pass their persisted date, completeness and content contracts.
The frozen-period Reader still needs field qualification before live activation.
"""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Iterable, Literal

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
from app.repositories.automation_repository import (
    AutomationRepository,
    read_order_scan_target_trade_date,
)
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.repositories.master_data_repository import RuntimeMasterDataRepository
from app.services.operational_time import OperationalTimeService
from app.services.order_observation import (
    OrderObservationBatchInput,
    OrderObservationInput,
    normalize_order_observation_batch,
    order_batch_content_sha256,
    zero_refund_items_from_metadata,
)
from app.services.product_mapping import CompiledProductMappings, normalize_mapping_text
from app.services.current_sales_observation import CURRENT_SALES_LIGHT_JOB_ID, SALES_OBSERVATION_EVENT, qualify_sales_event


@dataclass(frozen=True, slots=True)
class CurrentSalesScope:
    platform_name: str
    platform_trade_date: date
    platform_product_name: str | None
    grade: str | None
    unit: str

    def __post_init__(self) -> None:
        if (self.platform_product_name is None) != (self.grade is None):
            raise ValueError("platform scope requires both product dimensions absent")


@dataclass(frozen=True, slots=True)
class DirectSalesEvidence:
    """One admitted cumulative observation, never an incremental sale event.

    Callers must qualify provenance before constructing this selection input.
    A time interval is retained because a multi-row read is not instantaneous.
    """

    scope: CurrentSalesScope
    provider: Literal["CURRENT_DAY_ORDERS", "CURRENT_TRADE_DAY_SALES"]
    quantity: int
    coverage_started_at: datetime
    observed_at: datetime
    observed_through: datetime
    received_at: datetime
    expected_cadence: timedelta
    source_ref: str
    content_sha256: str

    def __post_init__(self) -> None:
        if self.provider not in {"CURRENT_DAY_ORDERS", "CURRENT_TRADE_DAY_SALES"}:
            raise ValueError("unsupported direct sales provider")
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int):
            raise ValueError("quantity must be an integer")
        if self.quantity < 0 or self.expected_cadence <= timedelta(0):
            raise ValueError("invalid quantity or provider cadence")
        for value in (
            self.coverage_started_at,
            self.observed_at,
            self.observed_through,
            self.received_at,
        ):
            _utc(value)
        if not (
            self.coverage_started_at
            <= self.observed_at
            <= self.observed_through
            <= self.received_at
        ):
            raise ValueError("invalid source observation interval")
        if not self.source_ref or not self.content_sha256:
            raise ValueError("source reference and digest are required")


@dataclass(frozen=True, slots=True)
class CurrentSalesState:
    scope: CurrentSalesScope
    quantity: int | None
    quality: str
    freshness: str
    selected: DirectSalesEvidence | None
    evidence: tuple[DirectSalesEvidence, ...]
    rejected_sources: tuple[tuple[str, str], ...] = ()

    @property
    def granularity(self) -> str:
        return (
            "PLATFORM" if self.scope.platform_product_name is None else "VARIETY_GRADE"
        )


@dataclass(frozen=True, slots=True)
class CurrentSalesSkuProjection:
    source: CurrentSalesState
    internal_sku: str | None
    quantity: int | None
    reason: str
    mapping_snapshot_sha256: str = ""
    authority_event_ref: str = ""


@dataclass(frozen=True, slots=True)
class CurrentSalesView:
    total: CurrentSalesState
    groups: tuple[CurrentSalesState, ...]
    sku_projections: tuple[CurrentSalesSkuProjection, ...] = ()


@dataclass(frozen=True, slots=True)
class _MappingContext:
    mappings: CompiledProductMappings | None = None
    units: tuple[tuple[str, str], ...] = ()
    digest: str = ""
    authority_event_ref: str = ""


@dataclass(frozen=True, slots=True)
class _QualifiedOrders:
    batch: OrderObservationBatchInput
    content_sha256: str
    received_at: datetime


@dataclass(frozen=True, slots=True)
class _QualifiedCumulative:
    observation: dict
    source_ref: str
    content_sha256: str
    received_at: datetime


def _source_dimensions(source):
    if isinstance(source, _QualifiedCumulative):
        return tuple((row["platform_product_name"], row["grade"]) for row in source.observation["rows"])
    return tuple((normalize_mapping_text(item.platform_product_name), normalize_mapping_text(item.grade))
                 for item in source.batch.items)


def select_current_sales(
    scope: CurrentSalesScope,
    observations: Iterable[DirectSalesEvidence],
    *,
    now: datetime,
    coverage_started_at: datetime,
) -> CurrentSalesState:
    """Select one compatible cumulative source; arrival order never adds sales."""
    current = _utc(now)
    start = _utc(coverage_started_at)
    eligible = tuple(
        sorted(
            (
                item
                for item in observations
                if item.scope == scope
                and item.coverage_started_at == start
                and item.received_at <= current
            ),
            key=lambda item: (
                item.observed_at,
                item.observed_through,
                item.provider == "CURRENT_DAY_ORDERS",
                item.source_ref,
            ),
        )
    )
    if not eligible:
        return CurrentSalesState(scope, None, "UNAVAILABLE", "MISSING", None, ())
    selected = eligible[-1]
    # Concurrent scans do not establish which conflicting cumulative value is
    # later. Keep both references instead of inventing an exact interval delta.
    if any(
        item.quantity != selected.quantity
        and item.observed_through >= selected.observed_at
        for item in eligible[:-1]
    ):
        return CurrentSalesState(scope, None, "CONFLICT", "UNKNOWN", None, eligible)
    freshness = (
        "FRESH"
        if current < selected.observed_at + selected.expected_cadence
        else "STALE"
    )
    return CurrentSalesState(
        scope,
        selected.quantity,
        "CONFIRMED",
        freshness,
        selected,
        eligible,
    )


class CurrentSalesQueryService:
    """Rebuild current sales from qualified orders and cumulative observations.

    No new projection table, no account dimension, and no current-SKU mapping
    shortcut: imported SKU labels alone do not prove whole-day attribution.
    """

    def __init__(self, runtime_repository: SQLiteRuntimeRepository) -> None:
        self.runtime = runtime_repository

    def read(
        self,
        *,
        platform_name: str,
        platform_product_name: str,
        grade: str,
        now: datetime,
        expected_cadence: timedelta,
    ) -> CurrentSalesState:
        name, level = map(normalize_mapping_text, (platform_product_name, grade))
        if not name or not level:
            raise ValueError("product name and grade are required")
        scope, start, admitted, rejected, _ = self._load_orders(
            platform_name, now, expected_cadence
        )
        return _select_orders(
            replace(scope, platform_product_name=name, grade=level),
            start,
            admitted,
            rejected,
            now=now,
            expected_cadence=expected_cadence,
        )

    def read_all(
        self,
        *,
        platform_name: str,
        now: datetime,
        expected_cadence: timedelta,
    ) -> CurrentSalesView:
        scope, start, admitted, rejected, mapping = self._load_orders(
            platform_name, now, expected_cadence, include_mapping=True
        )
        dimensions = sorted(
            {
                dimensions
                for source in admitted
                for dimensions in _source_dimensions(source)
            }
        )
        total = _select_orders(
            scope,
            start,
            admitted,
            rejected,
            now=now,
            expected_cadence=expected_cadence,
        )
        groups = tuple(
            _select_orders(
                replace(scope, platform_product_name=name, grade=grade),
                start,
                admitted,
                rejected,
                now=now,
                expected_cadence=expected_cadence,
            )
            for name, grade in dimensions
        )
        if total.quantity is not None and (
            any(group.quantity is None for group in groups)
            or sum(group.quantity for group in groups if group.quantity is not None)
            != total.quantity
        ):
            total = replace(
                total,
                quantity=None,
                quality="CONFLICT",
                freshness="UNKNOWN",
                selected=None,
            )
        return CurrentSalesView(
            total, groups, tuple(_project_sku(group, mapping) for group in groups)
        )

    def _load_orders(
        self, platform_name, now, expected_cadence, *, include_mapping=False
    ):
        current = _utc(now)
        if platform_name != MAYI_HUATUAN_PLATFORM:
            raise ValueError("order quantity unit is only qualified for Mayi Huatuan")
        if expected_cadence <= timedelta(0):
            raise ValueError("provider expected cadence must be positive")
        admitted: list[_QualifiedOrders | _QualifiedCumulative] = []
        rejected: list[tuple[str, str]] = []
        with closing(self.runtime.connect_read()) as connection:
            # Date policy, batch metadata and rows share one SQLite snapshot.
            connection.execute("BEGIN")
            policies = AutomationRepository(
                self.runtime
            ).load_operational_time_policies(
                connection=connection,
            )
            time_service = OperationalTimeService(policies=policies)
            context = time_service.classify(current)
            scope = CurrentSalesScope(
                platform_name,
                context.platform_trade_date,
                None,
                None,
                "扎",
            )
            start, _ = time_service.platform_trade_day_window(
                scope.platform_trade_date,
                policy_version=context.time_policy_version,
            )
            batches = connection.execute(
                """SELECT * FROM order_observation_batches
                   WHERE platform_name = ? AND requested_platform_trade_date = ?
                   ORDER BY scan_completed_at, observation_batch_id""",
                (platform_name, scope.platform_trade_date.isoformat()),
            ).fetchall()
            uia_mode = connection.execute(
                "SELECT 1 FROM automation_jobs WHERE job_id=? AND job_type='ONLINE_PULSE'",
                (CURRENT_SALES_LIGHT_JOB_ID,),
            ).fetchone() is not None
            # Installing the explicit UIA composition retires current-order
            # authority; immutable orders remain available to Closing/history.
            for stored in (() if uia_mode else batches):
                ref = str(stored["observation_batch_id"])
                try:
                    observation = _qualify_order_batch(
                        connection,
                        stored,
                        scope=scope,
                        time_service=time_service,
                    )
                except (ValueError, TypeError, KeyError, ArithmeticError):
                    rejected.append((ref, "SOURCE_NOT_QUALIFIED"))
                    continue
                if observation.received_at > current:
                    rejected.append((ref, "SOURCE_NOT_YET_AVAILABLE"))
                    continue
                admitted.append(observation)
            cumulative_events = connection.execute(
                """SELECT e.* FROM automation_run_events e JOIN automation_runs r ON r.run_id=e.run_id
                   WHERE e.event_type=? AND r.platform_name=? AND r.platform_trade_date=?""",
                (SALES_OBSERVATION_EVENT, platform_name, scope.platform_trade_date.isoformat()),
            ).fetchall()
            counts = {}
            for event in cumulative_events:
                counts[event["run_id"]] = counts.get(event["run_id"], 0) + 1
            for event in cumulative_events:
                ref = event["event_id"]
                try:
                    if counts[event["run_id"]] != 1:
                        raise ValueError("duplicate cumulative source for one run")
                    value, digest = qualify_sales_event(connection, event, time_service=time_service)
                    received = _timestamp(event["created_at"])
                except (ValueError, TypeError, KeyError, ArithmeticError):
                    rejected.append((ref, "SOURCE_NOT_QUALIFIED"))
                    continue
                if received > current:
                    rejected.append((ref, "SOURCE_NOT_YET_AVAILABLE"))
                    continue
                admitted.append(_QualifiedCumulative(value, ref, digest, received))
            mapping = (
                _stable_mapping_context(self.runtime, connection, start)
                if include_mapping
                else _MappingContext()
            )
        return scope, start, tuple(admitted), tuple(rejected), mapping


def _stable_mapping_context(runtime, connection, start) -> _MappingContext:
    """Prove today's snapshot was already authoritative for the whole range.

    Old imports retain digests, not complete historical rows. Consequently any
    relevant change after range start prevents projection; current rows cannot
    be used to reconstruct a pre-change mapping. No workbook or account fallback.
    """
    try:
        repository = RuntimeMasterDataRepository(runtime)
        authority = repository.authority_state(connection=connection)
        if (
            authority.authority_mode != "DB_AUTHORITY"
            or not authority.cutover_at
            or _timestamp(authority.cutover_at) >= start
        ):
            return _MappingContext()
        event = connection.execute(
            "SELECT event_id, event_type, created_at FROM master_data_authority_events WHERE event_sequence = ?",
            (authority.cutover_event_sequence,),
        ).fetchone()
        if (
            event is None
            or event["event_type"] not in {"CUTOVER", "RECUTOVER"}
            or _timestamp(event["created_at"]) >= start
        ):
            return _MappingContext()
        changes = connection.execute(
            """SELECT created_at FROM master_data_authority_events
               WHERE event_sequence >= ? AND event_type IN
               ('IMPORT','CANDIDATE_REFRESH','CUTOVER','RECUTOVER','ROLLBACK','MAPPING_MUTATION','PRODUCT_MUTATION')""",
            (authority.cutover_event_sequence,),
        ).fetchall()
        if any(_timestamp(change["created_at"]) >= start for change in changes):
            return _MappingContext()
        if (
            repository.mapping_snapshot_sha256(connection=connection)
            != authority.mapping_snapshot_sha256
            or repository.product_snapshot_sha256(connection=connection)
            != authority.product_snapshot_sha256
        ):
            return _MappingContext()
        return _MappingContext(
            repository.compiled_mappings(connection=connection),
            tuple(
                (item.internal_sku, item.unit)
                for item in repository.list_products(connection=connection)
            ),
            authority.mapping_snapshot_sha256,
            event["event_id"],
        )
    except Exception:
        # Mapping cannot invalidate already qualified aggregate sales.
        return _MappingContext()


def _project_sku(
    source: CurrentSalesState, context: _MappingContext
) -> CurrentSalesSkuProjection:
    def result(reason, sku=None):
        return CurrentSalesSkuProjection(
            source,
            sku,
            source.quantity if sku else None,
            reason,
            context.digest,
            context.authority_event_ref,
        )

    if source.selected is None or source.quantity is None:
        return result("SALES_UNAVAILABLE")
    if context.mappings is None:
        return result("MAPPING_HISTORY_UNPROVEN")
    key = tuple(
        map(
            normalize_mapping_text,
            (
                source.scope.platform_name,
                source.scope.platform_product_name,
                source.scope.grade,
            ),
        )
    )
    records = tuple(
        record for record in context.mappings.records if record.identity_key == key
    )
    start, end = source.selected.coverage_started_at, source.selected.observed_through
    boundaries = {start, end}
    boundaries.update(
        value
        for record in records
        for value in (record.effective_from, record.effective_to)
        if value is not None and start < value < end
    )
    skus = set()
    for point in boundaries:
        matches = tuple(record for record in records if record.is_effective_at(point))
        if not matches or any(
            record.mapping_status.value != "VERIFIED" or not record.internal_sku
            for record in matches
        ):
            return result("MAPPING_RANGE_NOT_UNIQUE")
        skus.update(record.internal_sku for record in matches)
    if len(skus) != 1:
        return result("MAPPING_RANGE_NOT_UNIQUE")
    sku = next(iter(skus))
    if dict(context.units).get(sku) != source.scope.unit:
        return result("UNIT_MISMATCH")
    return result("CONFIRMED", sku)


def _select_orders(scope, start, admitted, rejected, *, now, expected_cadence):
    result = select_current_sales(
        scope,
        (
            _order_evidence(source, scope, start, expected_cadence)
            for source in admitted
        ),
        now=now,
        coverage_started_at=start,
    )
    return replace(result, rejected_sources=rejected)


def _qualify_order_batch(
    connection,
    stored,
    *,
    scope: CurrentSalesScope,
    time_service: OperationalTimeService,
) -> _QualifiedOrders:
    metadata = json.loads(stored["requested_range_json"])
    if not isinstance(metadata, dict):
        raise ValueError("source metadata must be an object")
    if (
        metadata.get("source_batch_status") != "ACCEPTED"
        or stored["batch_status"] not in {"ACCEPTED", "PARTIAL"}
        or stored["trade_day_status"] != "OPEN"
        or metadata.get("actual_platform_trade_date")
        != scope.platform_trade_date.isoformat()
    ):
        raise ValueError("source page must be complete and current")
    run = connection.execute(
        "SELECT * FROM automation_runs WHERE run_id = ?",
        (stored["automation_run_id"],),
    ).fetchone()
    if (
        run is None
        or run["job_type"] != "ORDER_SCAN"
        or run["platform_name"] != scope.platform_name
        or run["platform_trade_date"] != scope.platform_trade_date.isoformat()
        or run["time_policy_version"] != stored["time_policy_version"]
        or read_order_scan_target_trade_date(connection, run["run_id"])
        != scope.platform_trade_date
    ):
        raise ValueError("source run binding does not match")
    rows = connection.execute(
        "SELECT * FROM order_observation_items WHERE observation_batch_id = ?",
        (stored["observation_batch_id"],),
    ).fetchall()
    if metadata.get("source_row_count") != len(rows):
        raise ValueError("source row count does not match")
    items = tuple(
        OrderObservationInput(
            order_created_at=_timestamp(row["order_created_at"]),
            platform_product_name=row["platform_product_name"],
            grade=row["grade"],
            order_qty=row["order_qty"],
            order_transaction_amount=Decimal(row["order_transaction_amount"]),
            observed_at=_timestamp(row["observed_at"]),
            purchase_sequence=row["purchase_sequence"],
        )
        for row in rows
    )
    batch = normalize_order_observation_batch(
        OrderObservationBatchInput(
            observation_batch_id=stored["observation_batch_id"],
            automation_run_id=stored["automation_run_id"],
            platform_name=scope.platform_name,
            requested_platform_trade_date=scope.platform_trade_date,
            trade_day_status=stored["trade_day_status"],
            capability_result=stored["capability_result"],
            batch_status=metadata["source_batch_status"],
            scan_started_at=_timestamp(stored["scan_started_at"]),
            scan_completed_at=_timestamp(stored["scan_completed_at"]),
            scope_complete=bool(stored["scope_complete"]),
            end_marker_verified=bool(stored["end_marker_verified"]),
            end_marker_kind=metadata["end_marker_kind"],
            page_count=metadata["page_count"],
            adapter_capabilities=metadata["adapter_capabilities"],
            items=items,
            zero_refund_items=zero_refund_items_from_metadata(metadata),
        )
    )
    if (
        batch.capability_result != "SUCCEEDED"
        or not batch.adapter_capabilities["supports_current_trade_day"]
        or order_batch_content_sha256(batch) != stored["content_sha256"]
    ):
        raise ValueError("source content or capability does not match")
    for timestamp in (batch.scan_started_at, batch.scan_completed_at):
        classified = time_service.classify(timestamp)
        if (
            classified.platform_trade_date != scope.platform_trade_date
            or classified.time_policy_version != stored["time_policy_version"]
        ):
            raise ValueError("source scan crossed its trade-day boundary")
    for row, item in zip(rows, items, strict=True):
        if (
            row["platform_name"] != scope.platform_name
            or row["platform_trade_date"] != scope.platform_trade_date.isoformat()
            or time_service.classify(item.order_created_at).platform_trade_date
            != scope.platform_trade_date
        ):
            raise ValueError("order row belongs to another trade day")
    return _QualifiedOrders(
        batch,
        stored["content_sha256"],
        max(batch.scan_completed_at, _timestamp(stored["created_at"])),
    )


def _order_evidence(source, scope, coverage_started_at, expected_cadence):
    if isinstance(source, _QualifiedCumulative):
        observation = source.observation
        quantity = sum(row["quantity"] for row in observation["rows"]
                       if scope.platform_product_name is None or
                       (row["platform_product_name"], row["grade"]) == (scope.platform_product_name, scope.grade))
        return DirectSalesEvidence(
            scope, "CURRENT_TRADE_DAY_SALES", quantity,
            _timestamp(observation["coverage_started_at"]),
            _timestamp(observation["scan_started_at"]), _timestamp(observation["scan_completed_at"]),
            source.received_at, expected_cadence, source.source_ref, source.content_sha256)
    batch = source.batch
    matched = tuple(
        item
        for item in batch.items
        if (
            scope.platform_product_name is None
            or (
                normalize_mapping_text(item.platform_product_name)
                == scope.platform_product_name
                and normalize_mapping_text(item.grade) == scope.grade
            )
        )
    )
    # Absence is zero only because the WHOLE page passed the source contract.
    # Completion/ACK time never renews the freshness of earlier observed rows.
    observed = min(
        (item.observed_at for item in matched), default=batch.scan_started_at
    )
    through = max(
        (item.observed_at for item in matched), default=batch.scan_completed_at
    )
    return DirectSalesEvidence(
        scope=scope,
        provider="CURRENT_DAY_ORDERS",
        quantity=sum(item.order_qty for item in matched),
        coverage_started_at=coverage_started_at,
        observed_at=observed,
        observed_through=through,
        received_at=source.received_at,
        expected_cadence=expected_cadence,
        source_ref=batch.observation_batch_id,
        content_sha256=source.content_sha256,
    )


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("current sales timestamps must include timezone")
    return value.astimezone(timezone.utc)


def _timestamp(value: str) -> datetime:
    return _utc(datetime.fromisoformat(value))
