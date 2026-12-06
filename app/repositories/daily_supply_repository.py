"""Append-only farm supply revisions, separate from physical inventory."""

from __future__ import annotations

import hashlib
import json
from contextlib import closing
from uuid import uuid4


SCHEMA_V20_SQL = (
    """CREATE TABLE IF NOT EXISTS daily_supply_revisions (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        revision_id TEXT NOT NULL UNIQUE,
        fact_date TEXT NOT NULL CHECK(length(fact_date) = 10),
        variety TEXT NOT NULL CHECK(length(variety) > 0),
        grade TEXT NOT NULL CHECK(length(grade) > 0),
        unit TEXT NOT NULL CHECK(length(unit) > 0),
        stage TEXT NOT NULL CHECK(stage IN (
            'PRODUCTION_FORECAST','HARVEST_ESTIMATE','PACKAGED_ACTUAL','CARRYOVER_CONFIRMED'
        )),
        quantity INTEGER CHECK(quantity IS NULL OR (typeof(quantity) = 'integer' AND quantity >= 0)),
        supersedes_revision_id TEXT REFERENCES daily_supply_revisions(revision_id),
        created_at TEXT NOT NULL,
        created_by TEXT NOT NULL CHECK(length(created_by) > 0),
        reason TEXT NOT NULL CHECK(length(reason) > 0),
        idempotency_key_sha256 TEXT NOT NULL CHECK(length(idempotency_key_sha256) = 64),
        request_sha256 TEXT NOT NULL CHECK(length(request_sha256) = 64)
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_daily_supply_idempotency
       ON daily_supply_revisions(created_by, idempotency_key_sha256)""",
    """CREATE INDEX IF NOT EXISTS ix_daily_supply_scope
       ON daily_supply_revisions(fact_date, variety, grade, unit, stage, sequence)""",
    """CREATE TRIGGER IF NOT EXISTS daily_supply_revisions_no_update
       BEFORE UPDATE ON daily_supply_revisions
       BEGIN SELECT RAISE(ABORT, 'daily supply revision is immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS daily_supply_revisions_no_delete
       BEFORE DELETE ON daily_supply_revisions
       BEGIN SELECT RAISE(ABORT, 'daily supply revision is immutable'); END""",
)


class SupplyConflict(ValueError):
    pass


class DailySupplyRepository:
    def __init__(self, runtime):
        self.runtime = runtime

    def append(self, payload: dict, *, actor: str, idempotency_key: str, now) -> dict:
        key = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        with closing(self.runtime.connect_write()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                prior = connection.execute(
                    "SELECT * FROM daily_supply_revisions WHERE created_by=? AND idempotency_key_sha256=?",
                    (actor, key),
                ).fetchone()
                if prior is not None:
                    if prior["request_sha256"] != digest:
                        raise SupplyConflict("相同提交编号已用于不同内容，请刷新页面。")
                    connection.rollback()
                    return dict(prior)
                scope = tuple(payload[name] for name in ("fact_date", "variety", "grade", "unit", "stage"))
                previous = connection.execute(
                    """SELECT revision_id FROM daily_supply_revisions
                       WHERE fact_date=? AND variety=? AND grade=? AND unit=? AND stage=?
                       ORDER BY sequence DESC LIMIT 1""", scope,
                ).fetchone()
                latest_id = previous[0] if previous else None
                if payload["supersedes_revision_id"] != latest_id:
                    raise SupplyConflict("该阶段已被其他人修订，请刷新后查看最新记录。")
                if payload["quantity"] is None and latest_id is None:
                    raise SupplyConflict("当前阶段没有可撤销的记录。")
                revision_id = "SUPPLY-" + uuid4().hex
                connection.execute(
                    """INSERT INTO daily_supply_revisions(
                        revision_id, fact_date, variety, grade, unit, stage, quantity,
                        supersedes_revision_id, created_at, created_by, reason,
                        idempotency_key_sha256, request_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (revision_id, *scope, payload["quantity"], latest_id, now.isoformat(),
                     actor, payload["reason"], key, digest),
                )
                row = connection.execute(
                    "SELECT * FROM daily_supply_revisions WHERE revision_id=?", (revision_id,)
                ).fetchone()
                connection.commit()
                return dict(row)
            except BaseException:
                connection.rollback()
                raise

    def current(self, *, fact_date, variety, grade, unit) -> dict[str, dict]:
        with closing(self.runtime.connect_read()) as connection:
            rows = connection.execute(
                """SELECT * FROM daily_supply_revisions
                   WHERE fact_date=? AND variety=? AND grade=? AND unit=?
                   ORDER BY sequence DESC""", (fact_date.isoformat(), variety, grade, unit),
            ).fetchall()
        current = {}
        for row in rows:
            current.setdefault(row["stage"], dict(row))
        return current

    def history(self, *, fact_date, variety, grade, unit, before_sequence=None) -> tuple[dict, ...]:
        with closing(self.runtime.connect_read()) as connection:
            rows = connection.execute(
                """SELECT * FROM daily_supply_revisions
                   WHERE fact_date=? AND variety=? AND grade=? AND unit=?
                     AND (? IS NULL OR sequence < ?)
                   ORDER BY sequence DESC LIMIT 50""",
                (fact_date.isoformat(), variety, grade, unit, before_sequence, before_sequence),
            ).fetchall()
        return tuple(dict(row) for row in rows)
