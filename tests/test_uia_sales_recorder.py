from contextlib import nullcontext
import csv
import json
import subprocess
import sys
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from app.adapters.uia_sales import ReadFailure
from app.uia_sales_recorder import (
    export_csv,
    load_config,
    publish_json,
    read_history,
    run_round,
    task_template,
)
from app.adapters.windows_sales_readers import SalesReader
from test_uia_sales_readers import Port, xm_tokens


def config(tmp_path):
    return {
        "platforms": {"mayi": "displayed", "xunmeng": "今日", "jincheng": "displayed"},
        "output": tmp_path,
        "timeout_seconds": 10,
        "interval_minutes": 30,
        "start_time": "00:00",
        "end_time": "23:59",
    }


def capture(qty="22"):
    return SalesReader("xunmeng", Port([xm_tokens(qty)]), sleeper=lambda _: None).read(
        "今日"
    )


def test_independent_parser_to_file_csv_chain_failure_then_recovery(tmp_path):
    cfg, calls = config(tmp_path), []

    def collector(platform, requested, seconds):
        calls.append(platform)
        if platform == "mayi":
            raise ReadFailure("SCAN_TIMEOUT")
        return capture()

    first = run_round(cfg, collector=collector, mutex=nullcontext())
    assert calls == ["mayi", "xunmeng", "jincheng"] and not first["ok"]
    assert len(read_history(tmp_path)[0]) == 3
    second = run_round(cfg, collector=lambda *a: capture("25"), mutex=nullcontext())
    assert second["ok"] and len(read_history(tmp_path)[0]) == 6
    csv_path = Path(second["csv"])
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert {r["quantity"] for r in rows if r["kind"] == "DISPLAYED_ROW"} == {"22", "25"}
    assert not list(tmp_path.rglob("*.db")) and not list(tmp_path.rglob("*.sqlite3"))


def test_latest_failure_does_not_replace_last_success_or_export_as_zero(tmp_path):
    cfg = config(tmp_path)
    cfg["platforms"] = {"xunmeng": "今日"}
    first = run_round(cfg, collector=lambda *a: capture(), mutex=nullcontext())

    def failure(*args):
        raise ReadFailure("PERMISSION_DENIED")

    second = run_round(cfg, collector=failure, mutex=nullcontext())
    state = second["latest"]["xunmeng"]
    assert (
        state["last_status"] == "FAILED"
        and state["last_success_path"] == first["records"][0]
    )
    value = json.loads(Path(second["records"][0]).read_text(encoding="utf-8"))
    assert "quantity" not in value and "viewports" not in value


def test_global_desktop_failure_skips_remaining_platforms(tmp_path):
    calls = []

    def collector(platform, *_):
        calls.append(platform)
        raise ReadFailure("FOCUS_CHANGED", stop_round=True)

    result = run_round(config(tmp_path), collector=collector, mutex=nullcontext())
    assert calls == ["mayi"]
    assert [
        json.loads(Path(p).read_text(encoding="utf-8"))["status"]
        for p in result["records"]
    ] == ["FAILED", "SKIPPED", "SKIPPED"]


def test_atomic_publish_never_overwrites_and_half_files_are_ignored(
    tmp_path, monkeypatch
):
    target = tmp_path / "record.json"
    publish_json(target, {"x": "中文"})
    with pytest.raises(FileExistsError):
        publish_json(target, {"x": "changed"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"x": "中文"}
    import app.uia_sales_recorder as module

    def crash(*a):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(module.os, "link", crash)
    with pytest.raises(OSError):
        publish_json(tmp_path / "new.json", {"x": 1})
    assert not (tmp_path / "new.json").exists()
    half = tmp_path / "runs/xunmeng/2026-10-07/.half.json.tmp"
    half.parent.mkdir(parents=True)
    half.write_text('{"unfinished":', encoding="utf-8")
    assert read_history(tmp_path) == ([], 0)


def test_export_failure_keeps_published_snapshots_and_can_rebuild(
    tmp_path, monkeypatch
):
    import app.uia_sales_recorder as module

    real = module.export_csv

    def crash(*a, **kw):
        raise OSError("synthetic interruption")

    monkeypatch.setattr(module, "export_csv", crash)
    with pytest.raises(OSError):
        run_round(config(tmp_path), collector=lambda *a: capture(), mutex=nullcontext())
    assert len(read_history(tmp_path)[0]) == 3
    monkeypatch.setattr(module, "export_csv", real)
    path, state, corrupt = export_csv(tmp_path)
    assert path.exists() and len(state) == 3 and corrupt == 0


def test_csv_formula_fields_are_escaped(tmp_path):
    value = capture()
    value["viewports"][0]["rows"][0]["name"] = "=1+1"
    result = run_round(
        config(tmp_path), collector=lambda *a: value, mutex=nullcontext()
    )
    assert "'=1+1" in Path(result["csv"]).read_text(encoding="utf-8-sig")


def test_config_and_disabled_interactive_schedule_template(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"platforms": {"xunmeng": "今日"}, "output": "records"}),
        encoding="utf-8",
    )
    cfg = load_config(path)
    output = tmp_path / "schedule.xml"
    task_template(path, cfg, "SYNTHETIC\\operator", output)
    root = ET.fromstring(output.read_text(encoding="utf-8"))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.find("t:Settings/t:Enabled", ns).text == "false"
    assert root.find("t:Settings/t:MultipleInstancesPolicy", ns).text == "IgnoreNew"
    assert root.find("t:Settings/t:StartWhenAvailable", ns).text == "false"
    assert (
        root.find("t:Principals/t:Principal/t:LogonType", ns).text == "InteractiveToken"
    )
    assert cfg["output"] == tmp_path / "records"


def test_summary_cli_standalone_without_sdk_or_runtime(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"output": "records"}), encoding="utf-8")
    command = [
        sys.executable,
        "scripts/run_uia_sales_recorder.py",
        "summary",
        "--config",
        str(cfg),
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
        timeout=10,
    )
    assert result.returncode == 0
    assert Path(json.loads(result.stdout)["csv"]).exists()


def test_missing_window_launches_only_after_child_exit_outside_job(monkeypatch):
    import app.uia_process as module
    calls = []
    def bounded(*a, **kw):
        calls.append("bounded_returned")
        return {"error": "WINDOW_MISSING"} if len(calls) == 1 else {"status": "PARTIAL", "viewports": []}
    monkeypatch.setattr(module, "bounded_child", bounded)
    monkeypatch.setattr(module, "Mutex", lambda *a: nullcontext())
    monkeypatch.setattr(module, "launch_shortcut", lambda p: calls.append("launch_" + p))
    assert module.collect_in_child("xunmeng", "今日", 90)["status"] == "PARTIAL"
    assert calls == ["bounded_returned", "launch_xunmeng", "bounded_returned"]


def test_incomplete_json_is_reported_corrupt_not_zero(tmp_path):
    target = tmp_path / "runs/xunmeng/2026-10-07/incomplete.json"
    publish_json(target, {"schema_version": 1, "platform": "xunmeng", "status": "SUCCESS"})
    records, corrupt = read_history(tmp_path)
    assert records == [] and corrupt == 1
