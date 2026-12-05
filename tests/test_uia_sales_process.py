"""Actual Windows processes and locks, with no UI SDK or desktop navigation."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.uia_sales import ReadFailure  # noqa: E402
from app.uia_process import Mutex, bounded_child  # noqa: E402

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows kernel lifecycle boundary"
)


def command(mode, *args):
    return [sys.executable, str(Path(__file__).resolve()), mode, *map(str, args)]


def wait_file(path, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise AssertionError("child marker missing")


def process_stopped(pid):
    import ctypes
    from app.uia_process import _kernel

    api = _kernel()
    handle = api.OpenProcess(0x00100000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 87
    try:
        return api.WaitForSingleObject(handle, 0) == 0
    finally:
        api.CloseHandle(handle)


def test_real_mutex_prevents_other_process_entry(tmp_path):
    name = "Local\\PRA.MP-RO1.Test." + tmp_path.name
    with Mutex(name):
        result = bounded_child(command("mutex", name), seconds=5)
    assert result == {"error": "RECORDER_BUSY"}
    assert bounded_child(command("mutex", name), seconds=5) == {"entered": True}


def test_timeout_confirms_child_exit_before_next_child(tmp_path):
    marker = tmp_path / "timeout.pid"
    with pytest.raises(ReadFailure, match="SCAN_TIMEOUT"):
        bounded_child(command("hang", marker), seconds=3)
    pid = int(marker.read_text(encoding="utf-8"))
    assert process_stopped(pid)
    assert bounded_child(command("reply"), seconds=5) == {"ok": True}


def test_parent_abrupt_exit_kills_gated_navigation_child(tmp_path):
    marker = tmp_path / "orphan.pid"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    supervisor = subprocess.Popen(
        command("supervisor", marker),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        wait_file(marker)
        pid = int(marker.read_text(encoding="utf-8"))
        supervisor.kill()
        supervisor.wait(timeout=3)
        deadline = time.monotonic() + 3
        while not process_stopped(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert process_stopped(pid)
    finally:
        if supervisor.poll() is None:
            supervisor.kill()
            supervisor.wait(timeout=3)


def test_child_without_parent_gate_never_starts_work(tmp_path):
    marker = tmp_path / "never.pid"
    proc = subprocess.run(
        command("hang", marker),
        input="",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
        timeout=5,
    )
    assert proc.returncode == 2 and not marker.exists()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    mode = sys.argv[1]
    if mode == "supervisor":
        bounded_child(command("hang", sys.argv[2]), seconds=30)
    else:
        if sys.stdin.readline() != "GO\n":
            raise SystemExit(2)
        if mode == "hang":
            Path(sys.argv[2]).write_text(str(os.getpid()), encoding="utf-8")
            time.sleep(30)
        elif mode == "mutex":
            try:
                with Mutex(sys.argv[2]):
                    print(json.dumps({"entered": True}))
            except ReadFailure as exc:
                print(json.dumps({"error": exc.code}))
        else:
            print(json.dumps({"ok": True}))
