"""Local Windows process bounds for the independent recorder only.

Two OS mutexes protect the round and the actual navigation process. The child
waits for a parent gate until assigned to a kill-on-close Job. A parent crash
therefore cannot leave a navigating child; a newly started round must also
acquire the still-living child's navigation mutex before touching the desktop.
No existing PRA/ShadowBot locks are changed or claimed to participate.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from contextlib import AbstractContextManager
from ctypes import wintypes as w

from app.adapters.uia_sales import WINDOWS, ReadFailure

ROUND_MUTEX = r"Local\PRA.MP-RO1.Round.v1"
NAV_MUTEX = r"Local\PRA.MP-RO1.Navigation.v1"


def _kernel():
    if sys.platform != "win32":
        raise ReadFailure("WINDOWS_REQUIRED", stop_round=True)
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, args, result in [
        ("CreateMutexW", [ctypes.c_void_p, w.BOOL, w.LPCWSTR], w.HANDLE),
        ("WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD),
        ("ReleaseMutex", [w.HANDLE], w.BOOL),
        ("CloseHandle", [w.HANDLE], w.BOOL),
        ("CreateJobObjectW", [ctypes.c_void_p, w.LPCWSTR], w.HANDLE),
        (
            "SetInformationJobObject",
            [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD],
            w.BOOL,
        ),
        ("AssignProcessToJobObject", [w.HANDLE, w.HANDLE], w.BOOL),
        ("OpenProcess", [w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
    ]:
        fn = getattr(api, name)
        fn.argtypes, fn.restype = args, result
    return api


class Mutex(AbstractContextManager):
    def __init__(self, name):
        self.api = _kernel()
        self.handle = self.api.CreateMutexW(None, False, name)
        if not self.handle:
            raise ReadFailure("MUTEX_UNAVAILABLE", stop_round=True)
        self.owned = False

    def __enter__(self):
        result = self.api.WaitForSingleObject(self.handle, 0)
        if result not in {0, 0x80}:  # WAIT_OBJECT_0 / WAIT_ABANDONED
            self.api.CloseHandle(self.handle)
            self.handle = None
            raise ReadFailure("RECORDER_BUSY", stop_round=True)
        self.owned = True
        return self

    def __exit__(self, *exc):
        if self.handle:
            if self.owned:
                self.api.ReleaseMutex(self.handle)
            self.api.CloseHandle(self.handle)
            self.handle = None


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64),
        ("job_time", ctypes.c_int64),
        ("flags", w.DWORD),
        ("min_ws", ctypes.c_size_t),
        ("max_ws", ctypes.c_size_t),
        ("active_limit", w.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", w.DWORD),
        ("scheduling", w.DWORD),
    ]


class _IO(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_uint64)
        for name in (
            "read_ops",
            "write_ops",
            "other_ops",
            "read_bytes",
            "write_bytes",
            "other_bytes",
        )
    ]


class _Limits(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimits),
        ("io", _IO),
        ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t),
        ("peak_process", ctypes.c_size_t),
        ("peak_job", ctypes.c_size_t),
    ]


class ChildJob(AbstractContextManager):
    def __init__(self):
        self.api = _kernel()
        self.handle = self.api.CreateJobObjectW(None, None)
        limits = _Limits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.handle or not self.api.SetInformationJobObject(
            self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            self.__exit__()
            raise ReadFailure("PROCESS_BOUNDARY_UNAVAILABLE", stop_round=True)

    def attach(self, pid):
        handle = self.api.OpenProcess(
            0x0100 | 0x0001, False, pid
        )  # SET_QUOTA | TERMINATE
        try:
            if not handle or not self.api.AssignProcessToJobObject(self.handle, handle):
                raise ReadFailure("PROCESS_BOUNDARY_UNAVAILABLE", stop_round=True)
        finally:
            if handle:
                self.api.CloseHandle(handle)

    def __exit__(self, *exc):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


def bounded_child(command, *, seconds, cwd=None):
    """Private launcher used by fixed Reader composition and real process tests.

    Child must read stdin 'GO' before any desktop access. Stderr is discarded:
    SDK exceptions may contain private page text. stdout is a small JSON reply.
    """
    process = None
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    with ChildJob() as job:
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="strict",
                cwd=cwd,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            job.attach(process.pid)
            try:
                output, _ = process.communicate("GO\n", timeout=seconds)
            except subprocess.TimeoutExpired:
                raise ReadFailure("SCAN_TIMEOUT") from None
            if process.returncode or len(output) > 8_000_000:
                raise ReadFailure("CHILD_FAILED")
            try:
                value = json.loads(output)
            except (ValueError, TypeError):
                raise ReadFailure("CHILD_RESULT_INVALID") from None
            if not isinstance(value, dict):
                raise ReadFailure("CHILD_RESULT_INVALID")
            return value
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    raise ReadFailure(
                        "CHILD_STOP_UNCONFIRMED", stop_round=True
                    ) from None
                for stream in (process.stdin, process.stdout):
                    if stream:
                        stream.close()


def collect_in_child(platform, requested, seconds):
    deadline = time.monotonic() + seconds
    value = bounded_child(
        [sys.executable, "-m", "app.uia_sales_child", platform, requested],
        seconds=seconds,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    if value.get("error") == "WINDOW_MISSING":
        # Shell launch belongs outside the kill-on-close Job: WeChat is the
        # user's application and must never become a disposable Reader child.
        with Mutex(NAV_MUTEX):
            launch_shortcut(platform)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ReadFailure("SCAN_TIMEOUT")
        value = bounded_child([sys.executable, "-m", "app.uia_sales_child", platform, requested, "wait-open"],
                              seconds=remaining, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if value.get("error"):
        raise ReadFailure(value["error"], stop_round=value.get("stop_round") is True)
    if value.get("status") not in {"SUCCESS", "PARTIAL"} or not isinstance(
        value.get("viewports"), list
    ):
        raise ReadFailure("CHILD_RESULT_INVALID")
    return value


def collect_jincheng_scan(mode, argument, *, seconds=120):
    with Mutex(ROUND_MUTEX):
        return bounded_child(
            [
                sys.executable, "-m", "app.uia_sales_child", "jincheng-scan",
                mode, argument, str(seconds - 10),
            ],
            seconds=seconds,
            cwd=Path(__file__).resolve().parents[1],
        )


def launch_shortcut(platform):
    """Only a known platform's user-created Desktop shortcut, no URI guessing."""
    if platform not in WINDOWS:
        raise ReadFailure("CONFIG_INVALID")
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.SHGetFolderPathW.argtypes = [w.HWND, ctypes.c_int, w.HANDLE, w.DWORD, w.LPWSTR]
    buffer = ctypes.create_unicode_buffer(32768)
    if shell.SHGetFolderPathW(None, 0x10, None, 0, buffer) != 0:
        raise ReadFailure("DESKTOP_SHORTCUT_UNAVAILABLE")
    shortcut = Path(buffer.value) / (WINDOWS[platform] + ".lnk")
    if not shortcut.is_file():
        raise ReadFailure("DESKTOP_SHORTCUT_MISSING")
    os.startfile(str(shortcut))
