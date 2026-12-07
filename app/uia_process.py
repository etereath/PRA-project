"""Parent-owned Windows desktop mutex and kill-on-close UIA worker job."""

from __future__ import annotations

import ctypes
import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from contextlib import AbstractContextManager
from ctypes import wintypes as w

from app.adapters.uia_sales import WINDOWS, ReadFailure

DESKTOP_MUTEX = r"Local\PRA.Desktop.UIA.v1"
ROUND_MUTEX = DESKTOP_MUTEX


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
    def __init__(
        self, name, *, timeout_seconds: float = 0.0, poll_seconds: float = 0.1,
        heartbeat: Callable[[], bool | None] | None = None,
        on_abandoned: Callable[[], None] | None = None,
        busy_error_code: str = "RECORDER_BUSY",
        claim_lost_error_code: str = "DESKTOP_LOCK_CLAIM_LOST",
    ):
        if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
            raise ValueError("timeout_seconds must be finite and nonnegative")
        if not math.isfinite(poll_seconds) or poll_seconds <= 0:
            raise ValueError("poll_seconds must be finite and positive")
        self.name = name
        self.timeout_seconds = timeout_seconds
        self.poll_seconds = poll_seconds
        self.heartbeat = heartbeat
        self.on_abandoned = on_abandoned
        self.busy_error_code = busy_error_code
        self.claim_lost_error_code = claim_lost_error_code
        self.abandoned: bool = False
        self.handle = None
        self.owned = False

    def __enter__(self):
        self.api = _kernel()
        self.handle = self.api.CreateMutexW(None, False, self.name)
        if not self.handle:
            raise ReadFailure("MUTEX_UNAVAILABLE", stop_round=True)
        try:
            deadline = time.monotonic() + self.timeout_seconds
            while True:
                wait_ms = 0
                if self.timeout_seconds:
                    if self.heartbeat is not None and self.heartbeat() is False:
                        raise ReadFailure(self.claim_lost_error_code, stop_round=True)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    # 0xffffffff is Win32 INFINITE, never a valid slice.
                    wait_ms = math.ceil(min(self.poll_seconds, remaining, 0xfffffffe / 1000) * 1000)
                result = self.api.WaitForSingleObject(self.handle, wait_ms)
                if result in (0, 0x80):  # WAIT_OBJECT_0 / WAIT_ABANDONED
                    self.owned = True
                    self.abandoned = result == 0x80
                    if self.abandoned and self.on_abandoned is not None:
                        self.on_abandoned()
                    return self
                if result != 0x102:  # WAIT_TIMEOUT
                    raise ReadFailure("MUTEX_UNAVAILABLE", stop_round=True)
                if time.monotonic() >= deadline:
                    break
            raise ReadFailure(self.busy_error_code, stop_round=True)
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *exc):
        if self.handle:
            if self.owned:
                self.api.ReleaseMutex(self.handle)
                self.owned = False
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
            self.close()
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
        self.close()

    def close(self):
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
                    # The kernel terminates all members on the last job close.
                    # Reap the terminated child before unwinding the desktop lock.
                    job.close()
                    process.wait()
                    raise ReadFailure(
                        "CHILD_STOP_UNCONFIRMED", stop_round=True
                    ) from None
                finally:
                    for stream in (process.stdin, process.stdout):
                        if stream:
                            stream.close()


def collect_in_child(platform, requested, seconds):
    with Mutex(DESKTOP_MUTEX):
        deadline = time.monotonic() + seconds
        command = [sys.executable, "-m", "app.uia_sales_child", platform, requested]
        cwd = Path(__file__).resolve().parents[1]
        value = bounded_child(command, seconds=seconds, cwd=cwd)
        if value.get("error") == "WINDOW_MISSING":
            # The previous child has exited. Keep the user's app outside its Job.
            launch_shortcut(platform)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ReadFailure("SCAN_TIMEOUT")
            value = bounded_child([*command, "wait-open"], seconds=remaining, cwd=cwd)
    if value.get("error"):
        raise ReadFailure(value["error"], stop_round=value.get("stop_round") is True)
    if value.get("status") not in {"SUCCESS", "PARTIAL"} or not isinstance(
        value.get("viewports"), list
    ):
        raise ReadFailure("CHILD_RESULT_INVALID")
    return value


def collect_jincheng_scan(mode, argument, *, seconds=120):
    with Mutex(DESKTOP_MUTEX):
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


def activate_window_foreground(handle: int) -> bool:
    """Bring a real Win32 window to foreground from a background Session-1 worker.

    Windows 11 foreground-lock blocks bare SetForegroundWindow/SwitchToThisWindow
    when another process owns the foreground window. Temporarily attaching thread
    input to the foreground and target UI threads lets the worker bring the target
    forward without synthesizing keyboard or mouse input. Callers MUST still verify
    GetForegroundWindow() == handle and fail closed otherwise.
    """
    if sys.platform != "win32" or isinstance(handle, bool) or not isinstance(handle, int) or handle <= 0:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.IsWindow.argtypes = [w.HWND]
    user32.IsWindow.restype = w.BOOL
    if not user32.IsWindow(handle):
        return False
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = w.HWND
    user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user32.GetWindowThreadProcessId.restype = w.DWORD
    user32.IsIconic.argtypes = [w.HWND]
    user32.IsIconic.restype = w.BOOL
    user32.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
    user32.ShowWindow.restype = w.BOOL
    user32.AttachThreadInput.argtypes = [w.DWORD, w.DWORD, w.BOOL]
    user32.AttachThreadInput.restype = w.BOOL
    user32.BringWindowToTop.argtypes = [w.HWND]
    user32.BringWindowToTop.restype = w.BOOL
    user32.SetForegroundWindow.argtypes = [w.HWND]
    user32.SetForegroundWindow.restype = w.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = w.DWORD

    foreground = int(user32.GetForegroundWindow() or 0)
    if foreground == handle:
        return True
    current_tid = int(kernel32.GetCurrentThreadId())
    foreground_tid = int(user32.GetWindowThreadProcessId(foreground, None)) if foreground else 0
    target_tid = int(user32.GetWindowThreadProcessId(handle, None))
    if not target_tid:
        return False
    attached_fg = False
    attached_target = False
    try:
        if foreground_tid and foreground_tid != current_tid:
            attached_fg = bool(user32.AttachThreadInput(current_tid, foreground_tid, True))
        if target_tid != current_tid and target_tid != foreground_tid:
            attached_target = bool(user32.AttachThreadInput(current_tid, target_tid, True))
        user32.ShowWindow(handle, 9 if user32.IsIconic(handle) else 5)
        user32.BringWindowToTop(handle)
        return bool(user32.SetForegroundWindow(handle))
    finally:
        if attached_target:
            user32.AttachThreadInput(current_tid, target_tid, False)
        if attached_fg:
            user32.AttachThreadInput(current_tid, foreground_tid, False)
