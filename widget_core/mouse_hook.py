"""Hover-armed Windows low-level mouse hook for WorkerW-pinned click-through cards.

Handles left clicks (zones), drag, 8-direction edge/corner resize, mouse wheel,
AND right-click context menus (with optional widget-specific right-click handler,
such as Desktop Monitor's disk row menu).

Safety guarantees:
- Never intercepts mouse events outside the card rectangle.
- Never intercepts clicks when a foreign application window covers the card.
- Never intercepts clicks while any Qt popup menu is active.
- Uninstalls itself whenever the cursor leaves the card (zero game overhead).
"""

from __future__ import annotations

import ctypes
from typing import Callable

from PySide6 import QtGui, QtWidgets
from PySide6.QtCore import QPoint, QTimer

from .config import is_windows

WH_MOUSE_LL = 14
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MOUSEWHEEL = 0x020A
GA_ROOT = 2
VK_LBUTTON = 0x01
DESKTOP_SURFACE_CLASSES = frozenset({"SysListView32", "SHELLDLL_DefView", "WorkerW", "Progman"})


class MSLLHOOKSTRUCT(ctypes.Structure):
    """Win32 WH_MOUSE_LL event payload."""

    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
        ("mouseData", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("extra", ctypes.c_size_t),
    ]


class DesktopCardHook:
    """Hover-armed mouse hook shared by WorkerW-pinned desktop widgets."""

    def __init__(
        self,
        widget: QtWidgets.QWidget,
        *,
        on_context_menu: Callable[[QPoint], None] | None = None,
        custom_right_click: Callable[[float, float, QPoint], bool] | None = None,
        on_wheel: Callable[[int], None] | None = None,
        log_fn: Callable[[str], None] | None = None,
        user32_override: object | None = None,
    ) -> None:
        self.widget = widget
        self._on_context_menu = on_context_menu
        self._custom_right_click = custom_right_click
        self._on_wheel = on_wheel
        self._log = log_fn
        self._hook = None
        self._grab: tuple[int, int] | None = None
        self._press: tuple[int, int] | None = None
        self._rpress: tuple[int, int] | None = None
        self._moved = False
        self._zone: str | None = None
        self._rs: tuple[str, tuple[int, int, int, int]] | None = None
        self._failed = False
        self._timer: QTimer | None = None

        self._u = user32_override
        self._callback = None
        if self._u is None and is_windows():
            import ctypes.wintypes

            self._u = ctypes.WinDLL("user32", use_last_error=True)
            self._proc_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t
            )
            self._u.SetWindowsHookExW.argtypes = [
                ctypes.c_int,
                self._proc_type,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ]
            self._u.SetWindowsHookExW.restype = ctypes.c_void_p
            self._u.CallNextHookEx.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_size_t,
                ctypes.c_ssize_t,
            ]
            self._u.CallNextHookEx.restype = ctypes.c_ssize_t
            self._u.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            self._u.WindowFromPoint.argtypes = [ctypes.wintypes.POINT]
            self._u.WindowFromPoint.restype = ctypes.c_void_p
            self._u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            self._u.GetAncestor.restype = ctypes.c_void_p
            self._u.GetWindowRect.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.wintypes.RECT),
            ]
            self._u.GetCursorPos.argtypes = [ctypes.POINTER(ctypes.wintypes.POINT)]
            self._u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            self._u.GetClassNameW.restype = ctypes.c_int
            self._u.GetAsyncKeyState.argtypes = [ctypes.c_int]
            self._u.GetAsyncKeyState.restype = ctypes.c_short
            self._callback = self._proc_type(self._proc)

    def start(self) -> None:
        if not is_windows() or self._u is None:
            return
        self._timer = QTimer()
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        if self._log:
            self._log("desktop card hook enabled (armed on hover)")

    def _popup_open(self) -> bool:
        return QtWidgets.QApplication.activePopupWidget() is not None

    def _tick(self) -> None:
        if self._grab is not None or self._rs is not None or self._rpress is not None:
            return
        if self._popup_open():
            self.uninstall()
            return
        if not is_windows() or self._u is None:
            return
        import ctypes.wintypes

        pt = ctypes.wintypes.POINT()
        over = (
            self.widget.desktop_hook_allowed()
            and self._u.GetCursorPos(ctypes.byref(pt))
            and self._hit(pt.x, pt.y)
        )
        if over and not self._hook:
            self.install()
        elif not over and self._hook:
            self.uninstall()

    def install(self) -> None:
        if not is_windows() or self._u is None or self._hook or self._callback is None:
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        mod = kernel32.GetModuleHandleW(None)
        self._hook = self._u.SetWindowsHookExW(WH_MOUSE_LL, self._callback, mod, 0)
        if not self._hook and not self._failed:
            self._failed = True
            if self._log:
                self._log(f"desktop card hook failed (error {ctypes.get_last_error()})")

    def uninstall(self) -> None:
        if self._hook and self._u is not None:
            self._u.UnhookWindowsHookEx(self._hook)
            self._hook = None

    def _notify_widget_cancel(self) -> None:
        if hasattr(self.widget, "cancel_interaction"):
            self.widget.cancel_interaction()
        elif hasattr(self.widget, "_cancel_interaction"):
            self.widget._cancel_interaction()
        elif hasattr(self.widget, "end_resize"):
            self.widget.end_resize()

    def _cancel_gestures(self, *, notify_widget: bool = True) -> None:
        had_active = bool(self._rs is not None or (self._grab is not None and self._moved))
        self._rpress = None
        self._grab = None
        self._rs = None
        self._press = None
        self._moved = False
        self._zone = None
        if notify_widget and had_active:
            QTimer.singleShot(0, self._notify_widget_cancel)

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self._cancel_gestures(notify_widget=True)
        self.uninstall()

    def _card_rect(self):
        if self._u is None:
            return None
        import ctypes.wintypes

        rect = ctypes.wintypes.RECT()
        if not self._u.GetWindowRect(int(self.widget.winId()), ctypes.byref(rect)):
            return None
        return rect

    def _window_class(self, hwnd: int) -> str:
        if self._u is None or not hwnd or not hasattr(self._u, "GetClassNameW"):
            return ""
        buf = ctypes.create_unicode_buffer(256)
        try:
            length = self._u.GetClassNameW(hwnd, buf, 256)
            return buf.value if length else ""
        except Exception:
            return ""

    def _hit(self, x: int, y: int) -> bool:
        """True iff ``(x, y)`` is inside the card and only the desktop surface is above it."""
        rect = self._card_rect()
        if rect is None or not (rect.left <= x < rect.right and rect.top <= y < rect.bottom):
            return False
        if self._u is None:
            return False
        import ctypes.wintypes

        card = int(self.widget.winId())
        under = self._u.WindowFromPoint(ctypes.wintypes.POINT(x, y)) or 0
        if under == card:
            return True
        if not under:
            return False
        desktop_root = self._u.GetAncestor(card, GA_ROOT) or 0
        if not desktop_root or (self._u.GetAncestor(under, GA_ROOT) or 0) != desktop_root:
            return False
        if under == desktop_root:
            return True
        return self._window_class(under) in DESKTOP_SURFACE_CLASSES

    def _dispatch_right_click(self, screen_x: int, screen_y: int) -> None:
        rect = self._card_rect()
        if rect is None:
            return
        if not (rect.left <= screen_x < rect.right and rect.top <= screen_y < rect.bottom):
            return
        dpr = self.widget.devicePixelRatio() or 1.0
        local_x = (screen_x - rect.left) / dpr
        local_y = (screen_y - rect.top) / dpr
        global_pt = QPoint(int(round(screen_x / dpr)), int(round(screen_y / dpr)))
        if self._custom_right_click is not None:
            if self._custom_right_click(local_x, local_y, global_pt):
                return
        if self._on_context_menu is not None:
            self._on_context_menu(global_pt)
            return
        menu = getattr(self.widget, "context_menu", None)
        if menu is not None:
            from .menu import popup_card_menu

            popup_card_menu(menu, global_pt)

    def _call_next(self, code: int, wparam: int, lparam: int) -> int:
        if self._u is None:
            return 0
        return int(self._u.CallNextHookEx(None, code, wparam, lparam))

    def _proc(self, code: int, wparam: int, lparam: int) -> int:
        try:
            # Never intercept while an application popup menu is open.
            if self._popup_open():
                self._cancel_gestures()
                return self._call_next(code, wparam, lparam)

            # Cancel any in-flight drag/resize if left mouse button is no longer held.
            if (
                wparam == WM_MOUSEMOVE
                and (self._rs is not None or self._grab is not None)
                and self._u is not None
                and hasattr(self._u, "GetAsyncKeyState")
                and (int(self._u.GetAsyncKeyState(VK_LBUTTON)) & 0x8000) == 0
            ):
                self._cancel_gestures()
                return self._call_next(code, wparam, lparam)

            if code == 0 and self.widget.desktop_hook_allowed():
                info = MSLLHOOKSTRUCT.from_address(lparam)

                # Right-click handling on pinned click-through card
                if wparam == WM_RBUTTONDOWN and self._hit(info.x, info.y):
                    self._rpress = (info.x, info.y)
                    return 1
                if wparam == WM_RBUTTONUP and self._rpress is not None:
                    self._rpress = None
                    sx, sy = int(info.x), int(info.y)
                    QTimer.singleShot(0, lambda x=sx, y=sy: self._dispatch_right_click(x, y))
                    return 1

                # Wheel scrolling (Usage Monitor, etc.)
                if wparam == WM_MOUSEWHEEL and self._hit(info.x, info.y):
                    delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                    if delta != 0:
                        step = 54 if delta < 0 else -54
                        if self._on_wheel is not None:
                            QTimer.singleShot(0, lambda s=step: self._on_wheel(s))
                            return 1
                        if hasattr(self.widget, "scroll_by"):
                            QTimer.singleShot(0, lambda s=step: self.widget.scroll_by(s))
                            return 1

                # Left button press inside card -> resize, zone click, or drag
                if wparam == WM_LBUTTONDOWN and self._hit(info.x, info.y):
                    rect = self._card_rect()
                    if rect is not None:
                        dpr = self.widget.devicePixelRatio() or 1.0
                        drag_ok = bool(self.widget.desktop_drag_allowed())
                        edges = (
                            self.widget.edges_at(
                                info.x - rect.left,
                                info.y - rect.top,
                                rect.right - rect.left,
                                rect.bottom - rect.top,
                            )
                            if drag_ok and hasattr(self.widget, "edges_at")
                            else ""
                        )
                        if edges:
                            self._rs = (edges, (rect.left, rect.top, rect.right, rect.bottom))
                            self._press = (info.x, info.y)
                            return 1
                        zone = (
                            self.widget.zone_at(
                                (info.x - rect.left) / dpr,
                                (info.y - rect.top) / dpr,
                            )
                            if hasattr(self.widget, "zone_at")
                            else None
                        )
                        if zone or drag_ok:
                            self._grab = (info.x - rect.left, info.y - rect.top)
                            self._press = (info.x, info.y)
                            self._moved = False
                            self._zone = zone
                            return 1

                # Active resize sequence
                if self._rs is not None:
                    if wparam == WM_MOUSEMOVE and self._press is not None:
                        edges, (left, top, right, bottom) = self._rs
                        dx, dy = info.x - self._press[0], info.y - self._press[1]
                        if "L" in edges:
                            left += dx
                        if "R" in edges:
                            right += dx
                        if "T" in edges:
                            top += dy
                        if "B" in edges:
                            bottom += dy
                        self.widget.queue_resize(left, top, right, bottom, edges)
                    elif wparam == WM_LBUTTONUP:
                        self._rs = None
                        QTimer.singleShot(0, self.widget.end_resize)
                        return 1

                # Active drag or zone click sequence
                elif self._grab is not None:
                    if wparam == WM_MOUSEMOVE and self._press is not None:
                        if not self._moved and (
                            abs(info.x - self._press[0]) + abs(info.y - self._press[1]) > 4
                        ):
                            self._moved = True
                        if self._moved and self.widget.desktop_drag_allowed():
                            self.widget.drag_to_physical(
                                info.x - self._grab[0], info.y - self._grab[1]
                            )
                    elif wparam == WM_LBUTTONUP:
                        self._grab = None
                        if self._moved:
                            if self.widget.desktop_drag_allowed():
                                QTimer.singleShot(0, self.widget.finish_drag)
                        elif self._zone:
                            zone = self._zone
                            QTimer.singleShot(0, lambda z=zone: self.widget.handle_zone(z))
                        return 1

            elif self._grab is not None or self._rs is not None or self._rpress is not None:
                self._cancel_gestures()
        except Exception as exc:
            if not self._failed:
                self._failed = True
                if self._log:
                    self._log(f"desktop card hook error: {exc}")
        return self._call_next(code, wparam, lparam)
