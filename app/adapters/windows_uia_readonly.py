"""Minimal public-SDK desktop port extracted/adapted from F2 4c8ce4c.

Source: mayi_huatuan_windows_uia.py desktop check, _Node, traversal and focus.
No URI launch, credentials, write Executor or arbitrary script interface.
"""

from __future__ import annotations

import ctypes
import re
import sys
import time
from dataclasses import dataclass

from app.adapters.uia_sales import JINCHENG_EMPTY_LABELS, RANGES, ReadFailure, _common
from app.uia_process import activate_window_foreground


def require_interactive_desktop():
    if sys.platform != "win32":
        raise ReadFailure("WINDOWS_REQUIRED", stop_round=True)
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    wts.WTSQuerySessionInformationW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    wts.WTSQuerySessionInformationW.restype = ctypes.c_int
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    state, size = ctypes.c_void_p(), ctypes.c_uint32()
    try:
        if (
            not wts.WTSQuerySessionInformationW(
                None, 0xFFFFFFFF, 8, ctypes.byref(state), ctypes.byref(size)
            )
            or not state.value
            or size.value < ctypes.sizeof(ctypes.c_int)
        ):
            raise ReadFailure("DESKTOP_UNAVAILABLE", stop_round=True)
        if ctypes.cast(state, ctypes.POINTER(ctypes.c_int)).contents.value != 0:
            raise ReadFailure("DESKTOP_UNAVAILABLE", stop_round=True)
    finally:
        if state.value:
            wts.WTSFreeMemory(state)
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.OpenInputDesktop.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    user.OpenInputDesktop.restype = ctypes.c_void_p
    user.GetUserObjectInformationW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    user.CloseDesktop.argtypes = [ctypes.c_void_p]
    desktop = user.OpenInputDesktop(0, False, 1)
    if not desktop:
        raise ReadFailure("DESKTOP_UNAVAILABLE", stop_round=True)
    try:
        name, needed = ctypes.create_unicode_buffer(256), ctypes.c_uint32()
        if (
            not user.GetUserObjectInformationW(
                desktop, 2, name, ctypes.sizeof(name), ctypes.byref(needed)
            )
            or name.value.casefold() != "default"
        ):
            raise ReadFailure("DESKTOP_UNAVAILABLE", stop_round=True)
    finally:
        user.CloseDesktop(desktop)


@dataclass(frozen=True)
class Node:
    control: object
    depth: int
    name: str
    kind: str
    rect: tuple
    visible: bool

    @property
    def center(self):
        left, top, right, bottom = self.rect
        return (left + right) / 2, (top + bottom) / 2


class ReadOnlyDesktop:
    def __init__(
        self,
        sdk,
        window_name,
        *,
        desktop_check=require_interactive_desktop,
        sleeper=time.sleep,
    ):
        self.sdk = sdk
        self.window_name = window_name
        self.desktop_check = desktop_check
        self.sleep = sleeper
        self.window = None
        self.activated = False

    def foreground(self):
        self.desktop_check()
        if (
            self.window is None
            or self.sdk.GetForegroundWindow() != self.window.NativeWindowHandle
        ):
            raise ReadFailure("FOCUS_CHANGED", stop_round=True)

    def activate_once(self):
        self.nodes()
        handle = self.window.NativeWindowHandle
        self.window.SetActive(waitTime=0.1)
        if self.sdk.GetForegroundWindow() != handle:
            self.window.SetFocus()
            self.sleep(0.1)
        if self.sdk.GetForegroundWindow() != handle:
            self.desktop_check()
            activate_window_foreground(handle)
            self.sleep(0.1)
        if self.sdk.GetForegroundWindow() != handle:
            raise ReadFailure("ACTIVATION_FAILED", stop_round=True)
        self.activated = True
        self.foreground()

    def nodes(self):
        self.desktop_check()
        if self.activated:
            self.foreground()
        windows = [
            x
            for x in self.sdk.GetRootControl().GetChildren()
            if x.Name == self.window_name and x.ControlTypeName == "WindowControl"
        ]
        if len(windows) != 1:
            raise ReadFailure("WINDOW_MISSING" if not windows else "WINDOW_AMBIGUOUS")
        if (
            self.window is not None
            and self.activated
            and windows[0].NativeWindowHandle != self.window.NativeWindowHandle
        ):
            raise ReadFailure("WINDOW_CHANGED", stop_round=True)
        self.window = windows[0]
        for attempt in range(3):
            try:
                result, stack = [], [(self.window, 0, True)]
                while stack:
                    control, depth, parent_visible = stack.pop()
                    if len(result) >= 7000 or depth > 60:
                        raise ReadFailure("TREE_LIMIT")
                    rect = control.BoundingRectangle
                    visible = (
                        parent_visible
                        and not control.IsOffscreen
                        and rect.right > rect.left
                        and rect.bottom > rect.top
                    )
                    result.append(
                        Node(
                            control,
                            depth,
                            control.Name,
                            control.ControlTypeName,
                            (rect.left, rect.top, rect.right, rect.bottom),
                            visible,
                        )
                    )
                    stack.extend(
                        (child, depth + 1, visible)
                        for child in reversed(control.GetChildren())
                    )
                if self.activated:
                    self.foreground()
                return result
            except Exception as exc:
                if (
                    type(exc).__name__ != "COMError"
                    and getattr(exc, "hresult", None) not in {-2147220991, 0x80040201}
                ) or attempt == 2:
                    raise
                self.sleep(0.15)
        raise ReadFailure("TREE_UNSTABLE")

    @staticmethod
    def document(nodes):
        frames = [
            i
            for i, n in enumerate(nodes)
            if n.visible and n.kind == "DocumentControl" and n.name == "Page-Frame"
        ]
        if not frames:
            raise ReadFailure("ACTIVE_DOCUMENT_MISSING")
        start = frames[-1]
        end = next(
            (
                i
                for i in range(start + 1, len(nodes))
                if nodes[i].depth <= nodes[start].depth
            ),
            len(nodes),
        )
        return nodes[start], nodes[start + 1 : end]

    @staticmethod
    def active(nodes):
        _, document = ReadOnlyDesktop.document(nodes)
        return [node for node in document if node.visible]

    def observe(self):
        nodes = self.nodes()
        active = self.active(nodes)
        tokens = [
            n.name.strip() for n in active if n.kind == "TextControl" and n.name.strip()
        ]
        if "销售统计" not in tokens and any(n.name == "销售统计" and n.kind == "TextControl" and n.visible and n not in active for n in nodes):
            tokens.insert(0, "销售统计")
        _common(tokens)  # Fail login/permission/loading before reading any input.
        # Search values may contain customer data. Inspect only emptiness, never save.
        for index, n in enumerate(active):
            if n.kind == "EditControl":
                if "选择日期" not in tokens and "销售统计" not in tokens:
                    continue  # Home/navigation/login inputs are never read.
                if index + 1 < len(active) and active[index + 1].depth > n.depth:
                    continue  # Native wrapper Value can contain provider metadata.
                if n.control.IsPassword:
                    raise ReadFailure("LOGIN_REQUIRED")
                if not any("搜索" in t for t in tokens + [n.name]):
                    raise ReadFailure("SEARCH_SCOPE_UNAVAILABLE")
                try:
                    value = n.control.GetValuePattern().Value
                except Exception:
                    raise ReadFailure("SEARCH_SCOPE_UNAVAILABLE") from None
                if not n.control.IsEnabled and (value in RANGES["xunmeng"][:-1] or re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", value or "")):
                    tokens.append(value)
                    continue
                if not isinstance(value, str) or value.strip():
                    raise ReadFailure("SEARCH_FILTER_PRESENT")
        if any(n.name == "选择器" for n in nodes if n.visible):
            raise ReadFailure("PICKER_OPEN")
        # Native title may precede Page-Frame. Do not append retained document text.
        if "销售统计" not in tokens and any(
            n.name == "销售统计"
            and n.kind == "TextControl"
            and n.visible
            and n not in active
            for n in nodes
        ):
            tokens.insert(0, "销售统计")
        self.foreground()
        return tokens

    def click_navigation(self, name, *, allowed):
        if name not in allowed:
            raise ReadFailure("NAVIGATION_NOT_ALLOWED")
        nodes = self.nodes()
        active = self.active(nodes)
        jincheng_footer = self.window_name == "锦成入驻商家" and name in {
            "商品管理",
            "销售统计",
        }
        if name in {"首页", "工作台", "订单管理"} or jincheng_footer:
            # Observed miniapp footer is a sibling of Page-Frame, not its child.
            # Match fresh visible footer geometry, as in the F2 port.
            left, top, right, bottom = nodes[0].rect
            active = [n for n in nodes if n.visible and n.center[1] > top + 0.85 * (bottom - top)]
        counted = {"自营", "今日送货", "明日送货"}
        if self.window_name == "锦成入驻商家":
            counted.add("全部")
        candidates = [
            n
            for n in active
            if (n.name == name or (name in counted and re.fullmatch(re.escape(name) + r"\([0-9]+\)", n.name))) and n.kind in {"TextControl", "ButtonControl"}
        ]
        if not candidates and name in RANGES["xunmeng"][:-1]:
            for n in active:
                if n.kind == "EditControl" and n.control.IsEnabled and not n.control.IsPassword:
                    try:
                        if n.control.GetValuePattern().Value == name:
                            candidates.append(n)
                    except Exception:
                        continue
        if len(candidates) != 1:
            raise ReadFailure("NAVIGATION_TARGET_AMBIGUOUS")
        self.click_read_only(candidates[0])

    def click_read_only(self, node):
        self.foreground()
        node.control.Click(simulateMove=False, waitTime=0)
        self.foreground()
        self.sleep(0.35)

    def scroll_read_only(self, x, y, *, upward=False, notches=1):
        self.foreground()
        self.sdk.MoveTo(int(x), int(y), moveSpeed=0, waitTime=0)
        self.foreground()
        self.sdk.mouse_event(
            self.sdk.MouseEventFlag.Wheel, 0, 0, (120 if upward else -120) * notches, 0
        )
        self.foreground()
        self.sleep(0.3)

    def scroll_sales(self, *, upward=False):
        tokens = self.observe()
        if "销售统计" not in tokens and "选择日期" not in tokens:
            raise ReadFailure("SCROLL_SCOPE_UNCONFIRMED")
        nodes = self.nodes()
        frames = [
            n
            for n in nodes
            if n.visible and n.kind == "DocumentControl" and n.name == "Page-Frame"
        ]
        left, top, right, bottom = frames[-1].rect
        self.scroll_read_only(
            (left + right) / 2, top + (bottom - top) * 0.6, upward=upward
        )

    def require_selected_channel(self, name):
        active = self.active(self.nodes())
        nodes = [n for n in active if n.name == name or re.fullmatch(re.escape(name) + r"\([0-9]+\)", n.name)]
        for node in nodes:
            candidates = [node.control, node.control.GetParentControl()]
            for control in candidates:
                try:
                    if control.GetSelectionItemPattern().IsSelected:
                        return
                except Exception:
                    continue
        # Jincheng's tab is a styled div with no SelectionItem. Verify its
        # observed row channel markers and tab/header totals instead of inventing
        # a selected state. This qualifies only the displayed self-operated view.
        tokens = [n.name for n in active if n.kind == "TextControl"]
        own = [re.fullmatch(r"自营\(([0-9]+)\)", t) for t in tokens]
        own = [m.group(1) for m in own if m]
        total = [re.fullmatch(r"总扎数[：:]([0-9]+)", t) for t in tokens]
        total = [m.group(1) for m in total if m]
        grades = [i for i, t in enumerate(tokens) if re.fullmatch(r"[A-EＯO](?:\+)?级", t)]
        rows_self = bool(grades) and all(i >= 2 and tokens[i - 2] == "自" for i in grades)
        empty_self = not grades and own == ["0"] and any(t in JINCHENG_EMPTY_LABELS for t in tokens)
        if own == total and len(own) == 1 and (rows_self or empty_self):
            return
        raise ReadFailure("CHANNEL_SELECTION_UNCONFIRMED")
