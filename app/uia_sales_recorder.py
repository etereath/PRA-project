"""Independent local sales sampler: JSON records, rebuildable CSV, one-shot CLI."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import sys
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.adapters.uia_sales import DEFAULT_RANGES, PLATFORMS, RANGES, ReadFailure

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Asia/Shanghai")


def now():
    return datetime.now(TZ).isoformat(timespec="milliseconds")


def version():
    paths = [
        Path(__file__),
        ROOT / "app/uia_sales_child.py",
        ROOT / "app/uia_process.py",
        *(
            ROOT / "app/adapters" / p
            for p in (
                "uia_sales.py",
                "windows_uia_readonly.py",
                "windows_sales_readers.py",
            )
        ),
    ]
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes())
    return "mp-ro1-v1+" + digest.hexdigest()


def load_config(path):
    path = Path(path).resolve()
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or set(config) - {
        "platforms",
        "output",
        "timeout_seconds",
        "interval_minutes",
        "start_time",
        "end_time",
    }:
        raise ValueError("CONFIG_INVALID")
    platforms = config.get("platforms", DEFAULT_RANGES)
    if (
        not isinstance(platforms, dict)
        or not platforms
        or any(k not in PLATFORMS or v not in RANGES[k] for k, v in platforms.items())
    ):
        raise ValueError("PLATFORM_RANGE_INVALID")
    seconds = config.get("timeout_seconds", 90)
    interval = config.get("interval_minutes", 30)
    if (
        type(seconds) is not int
        or not 5 <= seconds <= 300
        or type(interval) is not int
        or not 1 <= interval <= 1440
    ):
        raise ValueError("CONFIG_TIME_INVALID")
    start, end = config.get("start_time", "00:00"), config.get("end_time", "23:59")
    for text in (start, end):
        if not isinstance(text, str) or len(text) != 5:
            raise ValueError("CONFIG_WINDOW_INVALID")
        datetime.strptime(text, "%H:%M")
    if start >= end:
        raise ValueError("CONFIG_WINDOW_INVALID")
    output = (path.parent / config.get("output", "data/uia_sales")).resolve()
    # Local business snapshots must not land among trackable source files.
    if output.is_relative_to(ROOT) and not output.is_relative_to(
        ROOT / "data/uia_sales"
    ):
        raise ValueError("OUTPUT_MUST_BE_OUTSIDE_REPO_OR_DATA_UIA_SALES")
    return {
        "platforms": platforms,
        "output": output,
        "timeout_seconds": seconds,
        "interval_minutes": interval,
        "start_time": start,
        "end_time": end,
    }


def publish_json(path, value):
    """Publish a complete, fsynced file without ever replacing an old record."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # NTFS/local filesystems support hard links; failure leaves no published
        # success. Do not fall back to overwriting an existing destination.
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def record_attempt(
    output,
    platform,
    requested,
    collector,
    seconds,
    *,
    skip=None,
    run_id=None,
    trigger="manual",
):
    started = now()
    record = {
        "schema_version": 1,
        "record_id": uuid.uuid4().hex,
        "run_id": run_id,
        "platform": platform,
        "platform_name": PLATFORMS[platform],
        "requested_range": requested,
        "started_at": started,
        "program_version": version(),
        "trigger": trigger,
    }
    stop_round = False
    try:
        if skip:
            record.update(status="SKIPPED", reason=skip)
        else:
            record.update(collector(platform, requested, seconds))
    except ReadFailure as exc:
        record.update(status="FAILED", reason=exc.code)
        stop_round = exc.stop_round
    except Exception:
        record.update(status="FAILED", reason="COLLECTOR_FAILED")
        stop_round = True
    record["finished_at"] = now()
    local = datetime.fromisoformat(started)
    path = (
        Path(output)
        / "runs"
        / platform
        / local.date().isoformat()
        / (local.strftime("%H%M%S_%f") + "_" + record["record_id"] + ".json")
    )
    publish_json(path, record)
    return record, path, stop_round


def read_history(output, *, platform=None, since=None, until=None):
    records, corrupt = [], 0
    for path in sorted((Path(output) / "runs").glob("*/*/*.json")):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if (
                value.get("schema_version") != 1
                or value.get("platform") not in PLATFORMS
                or value.get("status")
                not in {"SUCCESS", "PARTIAL", "FAILED", "SKIPPED"}
            ):
                raise ValueError()
            for key in ("record_id", "platform_name", "finished_at"):
                if not isinstance(value.get(key), str) or not value[key]:
                    raise ValueError()
            stamp = datetime.fromisoformat(value["started_at"])
            if stamp.tzinfo is None:
                raise ValueError()
            if value["status"] in {"SUCCESS", "PARTIAL"} and not isinstance(
                value.get("viewports"), list
            ):
                raise ValueError()
            if not isinstance(value.get("limitations", []), list) or not all(
                isinstance(x, str) for x in value.get("limitations", [])
            ):
                raise ValueError()
            for view in value.get("viewports", []):
                if (
                    not isinstance(view, dict)
                    or not isinstance(view.get("rows"), list)
                    or not all(isinstance(row, dict) for row in view["rows"])
                ):
                    raise ValueError()
            if platform and value["platform"] != platform:
                continue
            if (
                since
                and stamp.date().isoformat() < since
                or until
                and stamp.date().isoformat() > until
            ):
                continue
            records.append((value, path))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            corrupt += 1
    records.sort(key=lambda pair: (pair[0]["started_at"], pair[0]["record_id"]))
    return records, corrupt


def latest_state(records, max_age_minutes):
    state = {}
    for value, path in records:
        entry = state.setdefault(
            value["platform"], {"last_success_at": "", "last_success_path": ""}
        )
        entry.update(
            last_attempt_at=value["started_at"],
            last_status=value["status"],
            last_reason=value.get("reason", ""),
        )
        if value["status"] in {"SUCCESS", "PARTIAL"}:
            entry.update(
                last_success_at=value["started_at"],
                last_success_path=str(path),
                last_success_status=value["status"],
            )
    for entry in state.values():
        stamp = entry["last_success_at"]
        entry["freshness"] = (
            "NO_SUCCESS"
            if not stamp
            else (
                "STALE"
                if datetime.now(TZ) - datetime.fromisoformat(stamp)
                > timedelta(minutes=max_age_minutes)
                else "RECENT_SAMPLE"
            )
        )
    return state


def _csv_safe(value):
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def export_csv(output, *, platform=None, since=None, until=None, max_age_minutes=60):
    records, corrupt = read_history(output, platform=platform, since=since, until=until)
    state = latest_state(records, max_age_minutes)
    buffer = io.StringIO(newline="")
    fields = [
        "platform",
        "record_id",
        "started_at",
        "finished_at",
        "source",
        "range",
        "channel",
        "status",
        "reason",
        "viewport",
        "kind",
        "name",
        "grade",
        "specification",
        "quantity",
        "unit",
        "amount",
        "order_status",
        "endpoint",
        "limitations",
        "last_attempt_at",
        "last_status",
        "last_success_at",
        "freshness",
        "path",
    ]
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for value, path in records:
        common = {
            "platform": value["platform_name"],
            "record_id": value["record_id"],
            "started_at": value["started_at"],
            "finished_at": value["finished_at"],
            "source": value.get("source", ""),
            "range": value.get("range_text", ""),
            "channel": value.get("channel", ""),
            "status": value["status"],
            "reason": value.get("reason", ""),
            "endpoint": value.get("endpoint", ""),
            "limitations": "; ".join(value.get("limitations", [])),
            "path": str(path),
        }
        common.update(
            {
                k: state[value["platform"]][k]
                for k in (
                    "last_attempt_at",
                    "last_status",
                    "last_success_at",
                    "freshness",
                )
            }
        )
        views = value.get("viewports", [])
        rows = []
        for i, view in enumerate(views, 1):
            for unit, quantity in view.get("displayed_rows_totals", {}).items():
                rows.append(
                    {
                        "viewport": i,
                        "kind": "VIEWPORT_ROW_SUM_ONLY",
                        "quantity": quantity,
                        "unit": unit,
                    }
                )
            rows.append(
                {
                    "viewport": i,
                    "kind": "PAGE_HEADER",
                    "quantity": view.get("header_quantity"),
                    "unit": view.get("header_unit"),
                    "amount": view.get("header_amount"),
                }
            )
            for row in view.get("rows", []):
                rows.append(
                    {
                        "viewport": i,
                        "kind": "DISPLAYED_ROW",
                        **{
                            k: row.get(k)
                            for k in (
                                "name",
                                "grade",
                                "specification",
                                "quantity",
                                "unit",
                                "amount",
                                "order_status",
                            )
                        },
                    }
                )
        for row in rows or [{"kind": "ATTEMPT"}]:
            writer.writerow({k: _csv_safe(v) for k, v in (common | row).items()})
    # Export gets a unique name: never overwrite a CSV open in Excel/WPS.
    target = Path(output) / "exports" / ("sales_" + uuid.uuid4().hex + ".csv")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8-sig", newline="") as stream:
        stream.write(buffer.getvalue())
    return target, state, corrupt


def run_round(config, *, collector=None, mutex=None, trigger="manual"):
    if collector is None:
        from app.uia_process import collect_in_child

        collector = collect_in_child
    if mutex is None:
        from app.uia_process import ROUND_MUTEX, Mutex

        mutex = Mutex(ROUND_MUTEX)
    run_id, published = uuid.uuid4().hex, []
    reason = None
    try:
        with mutex:
            local_time = datetime.now(TZ).strftime("%H:%M")
            if (
                trigger == "scheduled"
                and not config["start_time"] <= local_time <= config["end_time"]
            ):
                reason = "OUTSIDE_SCHEDULE_WINDOW"
            for platform, requested in config["platforms"].items():
                record, path, stop = record_attempt(
                    config["output"],
                    platform,
                    requested,
                    collector,
                    config["timeout_seconds"],
                    skip=reason,
                    run_id=run_id,
                    trigger=trigger,
                )
                published.append((record, path))
                if stop:
                    reason = "ROUND_STOPPED_" + record["reason"]
            export, state, corrupt = export_csv(
                config["output"], max_age_minutes=config["interval_minutes"] * 2
            )
    except ReadFailure as exc:
        if exc.code != "RECORDER_BUSY":
            raise
        for platform, requested in config["platforms"].items():
            record, path, _ = record_attempt(
                config["output"],
                platform,
                requested,
                collector,
                config["timeout_seconds"],
                skip=exc.code,
                run_id=run_id,
                trigger=trigger,
            )
            published.append((record, path))
        export, state, corrupt = export_csv(
            config["output"], max_age_minutes=config["interval_minutes"] * 2
        )
    return {
        "run_id": run_id,
        "records": [str(p) for _, p in published],
        "csv": str(export),
        "latest": state,
        "corrupt_records": corrupt,
        "ok": all(v["status"] in {"SUCCESS", "PARTIAL"} for v, _ in published),
    }


def task_template(config_path, config, user, target):
    """Create only a reviewable template. Registering/enabling is a separate act."""
    import subprocess

    namespace = "http://schemas.microsoft.com/windows/2004/02/mit/task"
    ET.register_namespace("", namespace)

    def add(parent, tag, text=None, **attributes):
        element = ET.SubElement(parent, "{" + namespace + "}" + tag, attributes)
        element.text = text
        return element

    root = ET.Element("{" + namespace + "}Task", {"version": "1.4"})
    info = add(root, "RegistrationInfo")
    add(
        info,
        "Description",
        "PRA MP-RO1 independent read-only sales sampling; enable only in an authorized isolated interactive desktop.",
    )
    triggers = add(root, "Triggers")
    calendar = add(triggers, "CalendarTrigger")
    repeat = add(calendar, "Repetition")
    add(repeat, "Interval", f"PT{config['interval_minutes']}M")

    def minutes(s):
        return int(s[:2]) * 60 + int(s[3:])

    add(
        repeat,
        "Duration",
        f"PT{minutes(config['end_time']) - minutes(config['start_time'])}M",
    )
    add(repeat, "StopAtDurationEnd", "false")
    add(
        calendar,
        "StartBoundary",
        datetime.now(TZ).date().isoformat() + "T" + config["start_time"] + ":00+08:00",
    )
    add(calendar, "Enabled", "true")
    add(add(calendar, "ScheduleByDay"), "DaysInterval", "1")
    principal = add(add(root, "Principals"), "Principal", id="Operator")
    add(principal, "UserId", user)
    add(principal, "LogonType", "InteractiveToken")
    add(principal, "RunLevel", "LeastPrivilege")
    settings = add(root, "Settings")
    for tag, value in {
        "MultipleInstancesPolicy": "IgnoreNew",
        "DisallowStartIfOnBatteries": "false",
        "StopIfGoingOnBatteries": "false",
        "StartWhenAvailable": "false",
        "RunOnlyIfNetworkAvailable": "false",
        "AllowStartOnDemand": "true",
        "Enabled": "false",
        "WakeToRun": "false",
        "ExecutionTimeLimit": f"PT{len(config['platforms']) * (config['timeout_seconds'] + 10) + 60}S",
    }.items():
        add(settings, tag, value)
    action = add(add(root, "Actions", Context="Operator"), "Exec")
    add(action, "Command", sys.executable)
    add(
        action,
        "Arguments",
        subprocess.list2cmdline(
            [
                str(ROOT / "scripts/run_uia_sales_recorder.py"),
                "run",
                "--config",
                str(Path(config_path).resolve()),
                "--trigger",
                "scheduled",
            ]
        ),
    )
    add(action, "WorkingDirectory", str(ROOT))
    ET.indent(root)
    with Path(target).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(
            '<?xml version="1.0"?>\n'
            + ET.tostring(root, encoding="unicode")
            + "\n"
        )


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    parser = argparse.ArgumentParser(
        description="Independent UIA sales snapshots (no PRA Runtime)"
    )
    subs = parser.add_subparsers(dest="command", required=True)
    for command in ("run", "summary", "task-template"):
        sub = subs.add_parser(command)
        sub.add_argument("--config", required=True)
        if command != "task-template":
            sub.add_argument("--platform", choices=["all", *PLATFORMS], default="all")
        if command == "run":
            sub.add_argument(
                "--trigger", choices=["manual", "scheduled"], default="manual"
            )
        elif command == "summary":
            sub.add_argument("--since")
            sub.add_argument("--until")
        else:
            sub.add_argument(
                "--user",
                required=True,
                help=r"DOMAIN\user or SID of the logged-in operator",
            )
            sub.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "task-template":
            task_template(args.config, config, args.user, args.out)
            result = {"template": str(Path(args.out).resolve()), "enabled": False}
        else:
            selected = None if args.platform == "all" else args.platform
            if args.command == "run":
                if selected:
                    if selected not in config["platforms"]:
                        raise ValueError("PLATFORM_DISABLED")
                    config["platforms"] = {selected: config["platforms"][selected]}
                result = run_round(config, trigger=args.trigger)
            else:
                for value in (args.since, args.until):
                    if value:
                        datetime.strptime(value, "%Y-%m-%d")
                path, state, corrupt = export_csv(
                    config["output"],
                    platform=selected,
                    since=args.since,
                    until=args.until,
                    max_age_minutes=config["interval_minutes"] * 2,
                )
                result = {"csv": str(path), "latest": state, "corrupt_records": corrupt}
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0 if result.get("ok", True) else 1
    except (ValueError, OSError, ReadFailure):
        # Configuration paths and SDK exception text never become public logs.
        print(
            '{"error":"RECORDER_COMMAND_FAILED_CHECK_CONFIG_AND_LOCAL_OUTPUT"}',
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
