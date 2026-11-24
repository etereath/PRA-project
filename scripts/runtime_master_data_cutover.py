"""Offline control surface for Runtime Product/Mapping import and authority switch."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.repositories.master_data_repository import RuntimeMasterDataRepository  # noqa: E402
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository  # noqa: E402
from app.services.master_data_management import (  # noqa: E402
    CUTOVER_CONFIRMATION,
    ROLLBACK_CONFIRMATION,
    MasterDataManagementService,
)
from app.services.runtime_master_data import RuntimeMasterDataProvider  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Preview/import Product and Mapping data, then explicitly switch authority."
    )
    parser.add_argument("--runtime-db", type=Path, required=True)
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare-copy", help="Stage the known v18 legacy schema into a new private candidate; never activate it.")
    prepare.add_argument("--source-runtime-db", type=Path, required=True)
    prepare.add_argument("--evidence-directory", type=Path, required=True)
    _add_import_sources(prepare)
    _add_actor_and_key(prepare)

    preview = subparsers.add_parser("preview")
    _add_import_sources(preview)

    refresh_preview = subparsers.add_parser("refresh-preview")
    _add_import_sources(refresh_preview)

    import_command = subparsers.add_parser("import")
    _add_import_sources(import_command)
    _add_actor_and_key(import_command)
    import_command.add_argument("--expected-request-sha256", required=True)

    refresh = subparsers.add_parser("refresh")
    _add_import_sources(refresh)
    _add_actor_and_key(refresh)
    refresh.add_argument("--expected-request-sha256", required=True)

    compare = subparsers.add_parser("shadow-compare")
    _add_import_sources(compare)
    _add_actor_and_key(compare)

    cutover = subparsers.add_parser("cutover")
    _add_import_sources(cutover)
    _add_actor_and_key(cutover)
    cutover.add_argument("--expected-product-snapshot-sha256", required=True)
    cutover.add_argument("--expected-mapping-snapshot-sha256", required=True)
    cutover.add_argument("--expected-shadow-compare-receipt-sha256", required=True)
    cutover.add_argument("--confirmation", required=True, help=CUTOVER_CONFIRMATION)

    rollback = subparsers.add_parser("rollback")
    _add_import_sources(rollback)
    _add_actor_and_key(rollback)
    rollback.add_argument("--confirmation", required=True, help=ROLLBACK_CONFIRMATION)

    subparsers.add_parser("status")
    locator = subparsers.add_parser("derive-locator")
    locator.add_argument("--account-id", required=True)
    locator.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    if args.command == "prepare-copy":
        result = prepare_legacy_copy(
            source=args.source_runtime_db, target=args.runtime_db,
            evidence_directory=args.evidence_directory,
            products=args.products, mappings=args.platform_mappings,
            accounts=_accounts(args.account), actor=args.actor,
            idempotency_key=args.idempotency_key,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    repository = SQLiteRuntimeRepository(args.runtime_db)
    repository.init_schema()
    service = MasterDataManagementService(repository)

    if args.command == "preview":
        result = service.preview_workbook_import(
            products_workbook=args.products,
            platform_mappings_workbook=args.platform_mappings,
            account_id_by_platform=_accounts(args.account),
        )
    elif args.command == "refresh-preview":
        result = service.preview_candidate_refresh(
            products_workbook=args.products,
            platform_mappings_workbook=args.platform_mappings,
            account_id_by_platform=_accounts(args.account),
        )
    elif args.command == "import":
        result = service.import_from_workbooks(
            products_workbook=args.products,
            platform_mappings_workbook=args.platform_mappings,
            account_id_by_platform=_accounts(args.account),
            expected_request_sha256=args.expected_request_sha256,
            actor=args.actor,
            idempotency_key=args.idempotency_key,
        )
    elif args.command == "refresh":
        result = service.refresh_candidate_from_workbooks(
            products_workbook=args.products,
            platform_mappings_workbook=args.platform_mappings,
            account_id_by_platform=_accounts(args.account),
            expected_request_sha256=args.expected_request_sha256,
            actor=args.actor,
            idempotency_key=args.idempotency_key,
        )
    elif args.command == "shadow-compare":
        result = service.shadow_compare_workbooks(
            products_workbook=args.products,
            platform_mappings_workbook=args.platform_mappings,
            account_id_by_platform=_accounts(args.account),
            actor=args.actor,
            idempotency_key=args.idempotency_key,
        )
    elif args.command == "cutover":
        result = service.activate_runtime_authority(
            expected_product_snapshot_sha256=args.expected_product_snapshot_sha256,
            expected_mapping_snapshot_sha256=args.expected_mapping_snapshot_sha256,
            products_workbook=args.products,
            platform_mappings_workbook=args.platform_mappings,
            account_id_by_platform=_accounts(args.account),
            expected_shadow_compare_receipt_sha256=(
                args.expected_shadow_compare_receipt_sha256
            ),
            actor=args.actor,
            idempotency_key=args.idempotency_key,
            confirmation=args.confirmation,
        )
    elif args.command == "rollback":
        result = service.rollback_to_workbook_authority(
            products_workbook=args.products,
            platform_mappings_workbook=args.platform_mappings,
            account_id_by_platform=_accounts(args.account),
            actor=args.actor,
            idempotency_key=args.idempotency_key,
            confirmation=args.confirmation,
        )
    elif args.command == "derive-locator":
        output = RuntimeMasterDataProvider(
            repository,
            configured_account_id=args.account_id,
        ).ensure_shadowbot_locator(args.output)
        result = {"status": "DERIVED", "output": str(output.resolve())}
    else:
        result = RuntimeMasterDataRepository(repository).authority_state()
    print(json.dumps(asdict(result) if hasattr(result, "__dataclass_fields__") else result,
                     ensure_ascii=False, sort_keys=True))
    return 0


LEGACY_MASTER_COLUMNS = {
    "product_catalog": ("internal_sku product_name grade stem_length unit base_cost sale_enabled remark source_type source_ref source_sha256 version created_at updated_at").split(),
    "platform_product_mappings": ("mapping_id mapping_kind platform_name platform_product_id platform_product_name normalized_platform_product_name grade internal_sku candidate_internal_sku search_keyword mapping_status effective_from effective_to last_verified_at remark source_type source_ref source_sha256 version created_at updated_at").split(),
}


def _quoted(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _rows_digest(rows):
    encoded = [json.dumps(list(row), ensure_ascii=False, separators=(",", ":"), default=str) for row in rows]
    return hashlib.sha256("\n".join(sorted(encoded)).encode("utf-8")).hexdigest()


def _table_evidence(connection):
    result = {}
    for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        columns = [row[1] for row in connection.execute("PRAGMA table_info(" + _quoted(name) + ")")]
        rows = connection.execute("SELECT * FROM " + _quoted(name)).fetchall()
        result[name] = {"columns": columns, "count": len(rows), "sha256": _rows_digest(rows)}
    return result


def prepare_legacy_copy(*, source, target, evidence_directory, products, mappings, accounts, actor, idempotency_key):
    """Known v18 candidate repair using the existing import/compare authority.

    A failed preparation leaves its new copy and evidence for diagnosis. There
    is no overwrite, in-place repair, automatic job retirement or activation.
    """
    source, target, evidence_directory = source.resolve(), target.resolve(), evidence_directory.resolve()
    if source == target or target.exists() or evidence_directory.exists():
        raise ValueError("Preparation needs a new database and a new private evidence directory")
    if target in {products.resolve(), mappings.resolve()}:
        raise ValueError("Candidate output must differ from business inputs")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        if connection.execute("SELECT MAX(schema_version) FROM runtime_schema_migrations").fetchone()[0] != 18:
            raise ValueError("Preparation supports only the observed v18 legacy schema")
        for table, expected in LEGACY_MASTER_COLUMNS.items():
            if [row[1] for row in connection.execute("PRAGMA table_info(" + _quoted(table) + ")")] != expected:
                raise ValueError("Legacy master schema differs from the verified preparation input")
        # Exclusive create avoids replacing another candidate or the live DB.
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb"):
            pass
        evidence_directory.mkdir(parents=True, exist_ok=False)
        with closing(sqlite3.connect(target)) as candidate:
            connection.backup(candidate)
    with closing(sqlite3.connect(target)) as candidate:
        before = _table_evidence(candidate)
        legacy = {table: {"columns": columns, "rows": candidate.execute("SELECT * FROM " + _quoted(table)).fetchall()}
                  for table, columns in LEGACY_MASTER_COLUMNS.items()}
        archive = evidence_directory / "legacy-master-rows.json"
        archive.write_text(json.dumps(legacy, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        if json.loads(archive.read_text(encoding="utf-8")) != json.loads(json.dumps(legacy, ensure_ascii=False)):
            raise ValueError("Legacy archive readback failed")
        with candidate:
            for table in LEGACY_MASTER_COLUMNS:
                candidate.execute("DROP TABLE " + _quoted(table))
    runtime = SQLiteRuntimeRepository(target)
    runtime.init_schema()
    schema = runtime.check_schema_health()
    if not schema.ok:
        raise ValueError("Candidate schema is unhealthy")
    service = MasterDataManagementService(runtime)
    inputs = {"products_workbook": products, "platform_mappings_workbook": mappings,
              "account_id_by_platform": accounts}
    preview = service.preview_workbook_import(**inputs)
    receipt = service.import_from_workbooks(**inputs, expected_request_sha256=preview.request_sha256,
                                            actor=actor, idempotency_key=idempotency_key)
    replay = service.import_from_workbooks(**inputs, expected_request_sha256=preview.request_sha256,
                                           actor=actor, idempotency_key=idempotency_key)
    compare = service.shadow_compare_workbooks(**inputs, actor=actor, idempotency_key=idempotency_key + ":compare")
    preserved = {}
    with closing(runtime.connect_read()) as candidate:
        for table, expected in before.items():
            if table in {*LEGACY_MASTER_COLUMNS, "runtime_schema_migrations"}:
                continue
            columns = ",".join(_quoted(name) for name in expected["columns"])
            rows = candidate.execute("SELECT " + columns + " FROM " + _quoted(table)).fetchall()
            preserved[table] = len(rows) == expected["count"] and _rows_digest(rows) == expected["sha256"]
    if not all(preserved.values()):
        raise ValueError("Candidate altered existing business history")
    authority = RuntimeMasterDataRepository(runtime).authority_state()
    if authority.authority_mode != "PRE_CUTOVER" or not compare.matched or replay.status != "REPLAYED":
        raise ValueError("Candidate import/compare/replay did not qualify")
    result = {"status": "PREPARED_COPY", "production_cutover_executed": False,
              "source_opened_read_only": True, "authority_mode": authority.authority_mode,
              "schema_version": schema.actual_version, "candidate": str(target),
              "legacy_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
              "preserved_original_tables": preserved, "import": asdict(receipt), "replay_status": replay.status,
              "shadow_compare": asdict(compare), "source_table_evidence": before}
    evidence = evidence_directory / "preparation.json"
    evidence.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    json.loads(evidence.read_text(encoding="utf-8"))
    # Keep row/schema fingerprints in private evidence; console is a summary.
    return {key: value for key, value in result.items() if key not in {"source_table_evidence", "import", "shadow_compare", "preserved_original_tables"}}


def _add_import_sources(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--products", type=Path, required=True)
    parser.add_argument("--platform-mappings", type=Path, required=True)
    parser.add_argument(
        "--account",
        action="append",
        required=True,
        metavar="PLATFORM=ACCOUNT_ID",
    )


def _add_actor_and_key(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--actor", required=True)
    parser.add_argument("--idempotency-key", required=True)


def _accounts(values: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        platform, separator, account_id = value.partition("=")
        if not separator or not platform.strip() or not account_id.strip():
            raise ValueError("--account must use PLATFORM=ACCOUNT_ID")
        if platform.strip() in result:
            raise ValueError("--account contains a duplicate platform")
        result[platform.strip()] = account_id.strip()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
