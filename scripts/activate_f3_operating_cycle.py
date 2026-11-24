"""Activate the F1/F2 jobs and the single operating day on a prepared Runtime."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from app.adapters.mayi_huatuan_order import MAYI_HUATUAN_PLATFORM
from app.repositories.automation_repository import AutomationRepository
from app.repositories.inventory_repository import InventoryRepository
from app.repositories.master_data_repository import RuntimeMasterDataRepository
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.automation import default_automation_jobs
from app.services.current_sales_recovery import current_sales_recovery_jobs
from app.services.daily_closing import REVIEW_MAINTENANCE_JOB, closing_jobs, first_inventory_closing_date
from app.services.operational_time import F3_TIME_POLICY_VERSION, OperationalTimePolicyRegistry
from app.services.uia_listing_runtime import uia_listing_jobs


def activate(runtime, *, now, actor):
    if not actor.strip() or not runtime.check_schema_health().ok:
        raise ValueError("启用需要操作人及健康的 Runtime")
    platform = MAYI_HUATUAN_PLATFORM
    jobs = (*current_sales_recovery_jobs(enabled=True), *closing_jobs(), *uia_listing_jobs())
    repo = AutomationRepository(runtime)
    with closing(runtime.connect_write()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        first_date = first_inventory_closing_date(connection)
        master = RuntimeMasterDataRepository(runtime)
        authority = master.authority_state(connection=connection)
        if (authority.authority_mode != "DB_AUTHORITY"
                or master.mapping_snapshot_sha256(connection=connection) != authority.mapping_snapshot_sha256
                or master.product_snapshot_sha256(connection=connection) != authority.product_snapshot_sha256
                or InventoryRepository(runtime).get_authority_state(connection=connection).authority_mode != "DB_AUTHORITY"):
            raise ValueError("正式商品、映射和库存必须已完成核对并启用")
        policies = repo.load_operational_time_policies(connection=connection)
        policy = OperationalTimePolicyRegistry(policies).select(now)
        legacy = {job.job_id: job for job in default_automation_jobs(platform_name=platform, policy=policy)}
        new_ids = {job.job_id for job in jobs}
        existing = {row["job_id"]: row for row in connection.execute("SELECT * FROM automation_jobs")}
        preserved = existing.get(REVIEW_MAINTENANCE_JOB)
        if preserved is None or preserved["job_type"] != legacy[REVIEW_MAINTENANCE_JOB].job_type:
            raise ValueError("缺少原复核超时维护作业")
        for key, row in existing.items():
            if not row["enabled"] or key == REVIEW_MAINTENANCE_JOB or key in new_ids:
                continue
            if first_date or key not in legacy or row["job_type"] != legacy[key].job_type:
                raise ValueError("存在未交接的活动自动化作业")
        if first_date:
            if not new_ids <= existing.keys() or policy.policy_version != F3_TIME_POLICY_VERSION:
                raise ValueError("已切换 Runtime 的作业或时间策略不一致")
            return {"status": "ALREADY_ACTIVE", "first_stock_trade_date": first_date.isoformat()}
        if connection.execute("SELECT 1 FROM automation_runs WHERE run_status IN ('SCHEDULED','RUNNING') LIMIT 1").fetchone():
            raise ValueError("先由原宿主处理未完成的自动化任务")
        if connection.execute("SELECT 1 FROM execution_continuations WHERE closed_at IS NULL LIMIT 1").fetchone():
            raise ValueError("存在尚未交接的旧执行授权，请保留原执行和锁")
        if connection.execute("SELECT 1 FROM shadowbot_write_locks WHERE status != 'RELEASED' LIMIT 1").fetchone():
            raise ValueError("旧执行仍持有写锁")
        retired = set(legacy) - {REVIEW_MAINTENANCE_JOB}
        connection.executemany("UPDATE automation_jobs SET enabled=0,updated_at=? WHERE job_id=? AND enabled=1",
                               [(now.isoformat(), key) for key in sorted(retired)])
        for job in jobs:
            row = existing.get(job.job_id)
            if row and (row["job_type"] != job.job_type or row["schedule_kind"] != job.schedule_kind
                        or row["schedule_expression"] != job.schedule_expression
                        or json.loads(row["config_json"]) != job.config):
                raise ValueError("已有新作业的配置与验收版本不一致")
            connection.execute(
                "INSERT INTO automation_jobs(job_id,job_type,display_name,enabled,schedule_kind,schedule_expression,"
                "priority,config_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(job_id) DO UPDATE SET enabled=excluded.enabled,updated_at=excluded.updated_at",
                (job.job_id, job.job_type, job.display_name, int(job.enabled), job.schedule_kind,
                 job.schedule_expression, job.priority, json.dumps(job.config, ensure_ascii=True),
                 now.isoformat(), now.isoformat()))
        runtime.replace_current_operational_time_policy_on_connection(
            connection, expected_current_policy_version=policy.policy_version, successor_policy_version=F3_TIME_POLICY_VERSION,
            effective_from=now, platform_cutoff_local_time=policy.platform_cutoff_local_time.isoformat(),
            seller_cutoff_local_time=policy.seller_cutoff_local_time.isoformat(),
            peak_start_local_time=policy.peak_start_local_time.isoformat(), created_at=now, created_by=actor)
        first_date = first_inventory_closing_date(connection)
        return {"status": "ACTIVATED", "first_stock_trade_date": first_date.isoformat()}


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-db", required=True, type=Path)
    parser.add_argument("--actor", required=True)
    args = parser.parse_args()
    print(json.dumps(activate(SQLiteRuntimeRepository(args.runtime_db), now=datetime.now(timezone.utc),
                              actor=args.actor), ensure_ascii=False))
