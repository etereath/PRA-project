"""Prepare an exclusive acceptance copy, or run the stock F1/F2 host on that copy."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from app.repositories.automation_repository import AutomationRepository
from app.repositories.master_data_repository import RuntimeMasterDataRepository
from app.repositories.sqlite_runtime_repository import SQLiteRuntimeRepository
from app.services.current_sales_recovery import current_sales_recovery_jobs
from app.services.daily_closing import closing_jobs
from app.services.uia_listing_runtime import uia_listing_jobs


def required_jobs():
    return (*current_sales_recovery_jobs(enabled=True), *closing_jobs(), *uia_listing_jobs())


def validate(runtime):
    repo = AutomationRepository(runtime)
    if not runtime.check_schema_health().ok or RuntimeMasterDataRepository(runtime).authority_state().authority_mode != "DB_AUTHORITY":
        raise ValueError("CROSSDAY_RUNTIME_NOT_READY")
    for expected in required_jobs():
        repo.validate_job_static_identity(expected)
    enabled = {job.job_id for job in repo.list_jobs(enabled_only=True)}
    if enabled != {job.job_id for job in required_jobs() if job.enabled}:
        raise ValueError("CROSSDAY_JOB_CONFIGURATION_MISMATCH")


def prepare(source, directory, now):
    directory.mkdir(parents=False, exist_ok=False)
    db = directory / "isolated-runtime.sqlite3"
    with closing(sqlite3.connect(source.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as origin:
        with closing(sqlite3.connect(db)) as dest:
            origin.backup(dest)
    runtime = SQLiteRuntimeRepository(db)
    repo = AutomationRepository(runtime)
    expected = {job.job_id: job for job in required_jobs()}
    for job in repo.list_jobs():
        if job.job_id in expected:
            repo.validate_job_static_identity(expected[job.job_id])
        elif job.enabled:
            repo.upsert_job(replace(job, enabled=False), now=now)
    for job in expected.values():
        repo.upsert_job(job, now=now)
    validate(runtime)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    prep = modes.add_parser("prepare")
    prep.add_argument("--source", type=Path, required=True)
    prep.add_argument("--directory", type=Path, required=True)
    prep.add_argument("--start-at", type=datetime.fromisoformat, required=True)
    prep.add_argument("--stop-at", type=datetime.fromisoformat, required=True)
    prep.add_argument("--products", type=Path, required=True)
    prep.add_argument("--mappings", type=Path, required=True)
    prep.add_argument("--sdk-directory", type=Path)
    prep.add_argument("--credential-config", type=Path)
    prep.add_argument("--shadowbot-queue", type=Path)
    prep.add_argument("--account-id", required=True)
    for name in ("check", "run"):
        modes.add_parser(name).add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    directory = args.directory.resolve()
    manifest = directory / "prepared.json"
    now = datetime.now(timezone.utc)
    if args.mode == "prepare":
        if args.start_at.utcoffset() is None or args.stop_at.utcoffset() is None or args.stop_at <= args.start_at:
            raise ValueError("CROSSDAY_INVALID_WINDOW")
        settings = {k: str(getattr(args, k).resolve(strict=True)) for k in
                    ("products", "mappings", "sdk_directory", "credential_config", "shadowbot_queue") if getattr(args, k)}
        prepare(args.source, directory, now)
        settings.update(start_at=args.start_at.isoformat(), stop_at=args.stop_at.isoformat(),
                        prepared_at=now.isoformat(), account_id=args.account_id)
        manifest.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        return 0
    if not manifest.is_file():
        raise ValueError("CROSSDAY_COPY_NOT_PREPARED")
    settings = json.loads(manifest.read_text(encoding="utf-8"))
    try:
        code = launch(directory, settings, now, check=args.mode == "check")
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("CROSSDAY_") else type(exc).__name__
        result = {"exit_code": 2, "reason": reason}
    else:
        result = {"exit_code": code}
    result["ended_at"] = datetime.now(timezone.utc).isoformat()
    (directory / (args.mode + "-result.json")).write_text(json.dumps(result), encoding="utf-8")
    return result["exit_code"]


def launch(directory, settings, now, *, check):
    start, stop = (datetime.fromisoformat(settings[k]) for k in ("start_at", "stop_at"))
    if (not check and not start <= now < min(start + timedelta(minutes=5), stop)) or (directory / "stop.request").exists():
        raise ValueError("CROSSDAY_START_WINDOW_CLOSED")
    db = directory / "isolated-runtime.sqlite3"
    validate(SQLiteRuntimeRepository(db))
    if settings.get("shadowbot_queue"):
        queue = Path(settings["shadowbot_queue"])
        heartbeat = json.loads((queue / "heartbeat.json").read_text(encoding="utf-8-sig"))
        if heartbeat.get("status") != "STOPPED" or any(
            any((queue / name).glob("*.json")) for name in ("inbox", "working")
        ):
            raise ValueError("CROSSDAY_DESKTOP_QUEUE_IN_USE")
    prefix = "preflight" if check else "host"
    command = [sys.executable, "-m", "scripts.run_automation_service", "--windows-uia-read-only",
               "--enable-uia-listing-read-only", "--runtime-db", str(db),
               "--heartbeat", str(directory / (prefix + "-heartbeat.json")), "--stop-file", str(directory / "stop.request"),
               "--stop-at", (now if check else stop).isoformat(), "--products", settings["products"],
               "--platform-mappings", settings["mappings"], "--listing-locator", str(directory / "listing-locator.json"),
               "--order-timeout-seconds", "115"]
    if settings.get("credential_config"):
        command.extend(["--uia-credential-config", settings["credential_config"]])
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
           "DEFAULT_NOTIFICATION_CHANNEL": "fake", "PRA_ENABLE_DAILY_CLOSING": "1",
           "PRA_CURRENT_SALES_CADENCE_SECONDS": "600", "PRA_ACCOUNT_ID": settings["account_id"]}
    if settings.get("sdk_directory"):
        env["PYTHONPATH"] = settings["sdk_directory"] + os.pathsep + env.get("PYTHONPATH", "")
    with (directory / (prefix + ".log")).open("a" if check else "x", encoding="utf-8") as log:
        return subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=env,
                              stdout=log, stderr=subprocess.STDOUT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
