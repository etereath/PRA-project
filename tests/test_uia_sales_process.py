"""Actual Windows processes and locks, with no UI SDK or desktop navigation."""

import json
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.uia_sales import ReadFailure  # noqa: E402
from app.uia_process import DESKTOP_MUTEX, Mutex, _kernel, bounded_child  # noqa: E402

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

    api = _kernel()
    handle = api.OpenProcess(0x00100000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 87
    try:
        return api.WaitForSingleObject(handle, 0) == 0
    finally:
        api.CloseHandle(handle)


@contextmanager
def mutex_holder(name, tmp_path):
    ready = tmp_path / "owner.ready"
    with subprocess.Popen(
        command("hold", name, ready), stdin=subprocess.PIPE,
        text=True, encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as owner:
        try:
            owner.stdin.write("GO\n")
            owner.stdin.flush()
            wait_file(ready)
            yield owner
        finally:
            if owner.poll() is None:
                owner.kill()
            owner.wait(timeout=3)


def test_real_desktop_mutex_contention_and_bounded_wait(tmp_path):
    with mutex_holder(DESKTOP_MUTEX, tmp_path) as owner:
        for timeout in (0.0, 0.1):
            with pytest.raises(ReadFailure, match="^RECORDER_BUSY$") as error:
                with Mutex(DESKTOP_MUTEX, timeout_seconds=timeout):
                    pytest.fail("entered another process's mutex")
            assert error.value.stop_round

        pulses = []

        def release_after_one_poll():
            pulses.append(True)
            if len(pulses) == 2:
                owner.stdin.close()  # EOF lets the owner release normally.

        with Mutex(DESKTOP_MUTEX, timeout_seconds=3, poll_seconds=0.02,
                   heartbeat=release_after_one_poll) as lock:
            assert not lock.abandoned and len(pulses) >= 2
        assert owner.wait(timeout=3) == 0


def test_lost_heartbeat_aborts_mutex_wait(tmp_path):
    name = "Local\\PRA.Test.Claim." + tmp_path.name
    pulses = iter([True, False])
    with mutex_holder(name, tmp_path):
        lock = Mutex(name, timeout_seconds=5, poll_seconds=0.02,
                     heartbeat=lambda: next(pulses), claim_lost_error_code="CLAIM_LOST")
        with pytest.raises(ReadFailure, match="^CLAIM_LOST$") as error:
            with lock:
                pytest.fail("entered after losing claim")
        assert error.value.stop_round and lock.handle is None and not lock.owned


@pytest.mark.parametrize("reset_fails", [False, True])
def test_abandoned_mutex_resets_once_after_owner_killed(tmp_path, reset_fails):
    name = "Local\\PRA.Test.Abandoned." + tmp_path.name
    api = _kernel()
    # Keep the named object alive across the owner's death and reacquisition.
    keeper = api.CreateMutexW(None, False, name)
    assert keeper
    resets = []

    def reset():
        resets.append(True)
        if reset_fails:
            raise ValueError("reset failed")

    try:
        with mutex_holder(name, tmp_path) as owner:
            owner.kill()
            owner.wait(timeout=3)
        lock = Mutex(name, on_abandoned=reset)
        if reset_fails:
            with pytest.raises(ValueError, match="reset failed"), lock:
                pytest.fail("reset failure must abort entry")
        else:
            with lock:
                assert lock.abandoned
        assert lock.abandoned and not lock.owned and lock.handle is None
        assert bounded_child(command("mutex", name), seconds=5) == {"entered": True}
        with Mutex(name, on_abandoned=reset) as next_lock:
            assert not next_lock.abandoned
        assert resets == [True]
    finally:
        api.CloseHandle(keeper)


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
        if mode == "hold":
            with Mutex(sys.argv[2]):
                Path(sys.argv[3]).touch()
                sys.stdin.readline()
        elif mode == "hang":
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
