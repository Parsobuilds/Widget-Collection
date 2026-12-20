"""Shared 8-direction resizing, dragging, clamping, and DPI helpers."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import QPoint, QRect, Qt


@dataclass(frozen=True)
class EdgeMargins:
    """Hit-test margins (logical px) for edge/corner resize zones."""

    left: int = 12
    right: int = 12
    top: int = 12
    bottom: int = 12
    corner_grip: int = 24
    # Optional (inner_offset, outer_offset) from right edge reserved for scrollbar.
    exclude_right_band: tuple[int, int] | None = None


def hit_test_edges(
    x: float,
    y: float,
    width: float,
    height: float,
    margins: EdgeMargins | None = None,
    dpr: float = 1.0,
) -> str:
    """Return subset of ``'L'``, ``'R'``, ``'T'``, ``'B'`` under ``(x, y)``.

    ``x``, ``y``, ``width``, ``height`` may be logical (with ``dpr=1.0``) or
    physical (with the window's ``devicePixelRatio``).
    """
    m = margins or EdgeMargins()
    scale = dpr if dpr and dpr > 0 else 1.0
    left_m = m.left * scale
    right_m = m.right * scale
    top_m = m.top * scale
    bottom_m = m.bottom * scale
    corner_m = m.corner_grip * scale

    if x >= width - corner_m and y >= height - corner_m:
        return "RB"

    edges = ""
    in_right_excl = False
    if m.exclude_right_band is not None:
        inner_off, outer_off = m.exclude_right_band
        if (width - inner_off * scale) <= x <= (width - outer_off * scale):
            in_right_excl = True

    left = x <= left_m
    right = (not in_right_excl) and (x >= width - right_m)
    top = y <= top_m
    bottom = y >= height - bottom_m

    # Allow generous diagonal grabbing at the top corners when matching left/right edge.
    if (left or right) and y <= max(top_m, left_m):
        top = True

    if left:
        edges += "L"
    elif right:
        edges += "R"
    if top:
        edges += "T"
    elif bottom:
        edges += "B"
    return edges


def cursor_for_edges(edges: str) -> Qt.CursorShape | None:
    """Return the Qt resize cursor shape for an edge string, or None."""
    has_l = "L" in edges
    has_r = "R" in edges
    has_t = "T" in edges
    has_b = "B" in edges
    if (has_l and has_t) or (has_r and has_b):
        return Qt.CursorShape.SizeFDiagCursor
    if (has_r and has_t) or (has_l and has_b):
        return Qt.CursorShape.SizeBDiagCursor
    if has_l or has_r:
        return Qt.CursorShape.SizeHorCursor
    if has_t or has_b:
        return Qt.CursorShape.SizeVerCursor
    return None


def resize_rect_logical(
    start_rect: tuple[int, int, int, int],
    dx: int,
    dy: int,
    edges: str,
    min_size: tuple[int, int],
    max_size: tuple[int, int],
) -> tuple[int, int, int, int]:
    """Compute ``(x, y, w, h)`` keeping the opposite edge anchored."""
    sx, sy, sw, sh = start_rect
    min_w, min_h = min_size
    max_w, max_h = max_size
    nx, ny, nw, nh = sx, sy, sw, sh

    if "L" in edges:
        nw = max(min_w, min(max_w, sw - dx))
        nx = sx + (sw - nw)
    elif "R" in edges:
        nw = max(min_w, min(max_w, sw + dx))

    if "T" in edges:
        nh = max(min_h, min(max_h, sh - dy))
        ny = sy + (sh - nh)
    elif "B" in edges:
        nh = max(min_h, min(max_h, sh + dy))

    return int(nx), int(ny), int(nw), int(nh)


def resize_rect_physical(
    left: float,
    top: float,
    right: float,
    bottom: float,
    edges: str,
    min_size: tuple[int, int],
    max_size: tuple[int, int],
    dpr: float = 1.0,
) -> tuple[int, int, int, int]:
    """Compute logical ``(x, y, w, h)`` from physical bounds at ``dpr``."""
    scale = dpr if dpr and dpr > 0 else 1.0
    min_w, min_h = min_size
    max_w, max_h = max_size
    min_w_px, max_w_px = min_w * scale, max_w * scale
    min_h_px, max_h_px = min_h * scale, max_h * scale

    if "L" in edges:
        left = max(right - max_w_px, min(left, right - min_w_px))
    elif "R" in edges:
        right = min(left + max_w_px, max(right, left + min_w_px))
    if "T" in edges:
        top = max(bottom - max_h_px, min(top, bottom - min_h_px))
    elif "B" in edges:
        bottom = min(top + max_h_px, max(bottom, top + min_h_px))

    w = max(min_w, min(max_w, int(round((right - left) / scale))))
    h = max(min_h, min(max_h, int(round((bottom - top) / scale))))
    x = int(round(right / scale)) - w if "L" in edges else int(round(left / scale))
    y = int(round(bottom / scale)) - h if "T" in edges else int(round(top / scale))
    return x, y, w, h


def logical_to_native_rect(
    x: float,
    y: float,
    width: float,
    height: float,
    dpr: float = 1.0,
    screen_origin_logical: tuple[float, float] = (0.0, 0.0),
    screen_origin_native: tuple[float, float] = (0.0, 0.0),
) -> tuple[int, int, int, int]:
    """Convert a widget's logical rectangle to monitor-relative physical pixels."""
    scale = dpr if dpr and dpr > 0 else 1.0
    slx, sly = screen_origin_logical
    snx, sny = screen_origin_native
    nx = int(round(snx + (x - slx) * scale))
    ny = int(round(sny + (y - sly) * scale))
    nw = max(1, int(round(width * scale)))
    nh = max(1, int(round(height * scale)))
    return nx, ny, nw, nh


def native_window_rect(widget: QtWidgets.QWidget) -> tuple[int, int, int, int]:
    """Return ``(x, y, w, h)`` in native physical screen pixels for layout sync."""
    if (
        sys.platform.startswith("win")
        and os.environ.get("QT_QPA_PLATFORM", "").strip().lower() != "offscreen"
        and widget.isVisible()
    ):
        try:
            import ctypes
            from ctypes import wintypes

            rect = wintypes.RECT()
            hwnd = int(widget.winId())
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            if hwnd and user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                w, h = rect.right - rect.left, rect.bottom - rect.top
                if w > 0 and h > 0:
                    return int(rect.left), int(rect.top), int(w), int(h)
        except Exception:
            pass

    geo = widget.geometry()
    dpr = widget.devicePixelRatio() or 1.0
    screen = widget.screen() or QtWidgets.QApplication.primaryScreen()
    slx, sly = 0.0, 0.0
    if screen is not None:
        sg = screen.geometry()
        slx, sly = float(sg.x()), float(sg.y())
    return logical_to_native_rect(
        geo.x(), geo.y(), geo.width(), geo.height(), dpr=dpr,
        screen_origin_logical=(slx, sly),
        screen_origin_native=(slx, sly),
    )


def clamp_to_screens(
    x: int,
    y: int,
    width: int,
    height: int,
    screen_rects: Iterable[tuple[int, int, int, int]],
    fallback_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    """Return a visible ``(x, y)`` across multi-monitor (including negative) displays.

    If a saved point lies on one of ``screen_rects``, it is kept verbatim (so
    negative-origin portrait monitors like ``(-1080, -476)`` work without shifting).
    If all monitors under the saved point are gone, falls back to the bottom-right
    corner of ``fallback_rect`` (or the first available screen).
    """
    rects = list(screen_rects)
    if not rects:
        return int(x), int(y)
    probe_x = x + min(40, max(1, width // 2))
    probe_y = y + min(40, max(1, height // 2))
    for rx, ry, rw, rh in rects:
        if rx <= probe_x < rx + rw and ry <= probe_y < ry + rh:
            return int(x), int(y)
    base = fallback_rect if fallback_rect is not None else rects[0]
    bx, by, bw, bh = base
    return int(bx + bw - width - 16), int(by + bh - height - 16)


def is_wayland_session() -> bool:
    """True when Qt runs on Wayland, where apps cannot self-position windows."""
    app = QtGui.QGuiApplication.instance()
    return bool(app and app.platformName().startswith("wayland"))


class CardInteractionController:
    """Reusable drag and 8-direction resize controller for normal Qt card windows.

    Coordinates mouse grab/release, hover resize cursors, Wayland
    ``startSystemMove()``, geometry persistence callbacks, and optional
    ``LayoutLockClient`` edit leases so local edits never fight the global lock.
    """

    def __init__(
        self,
        widget: QtWidgets.QWidget,
        *,
        is_locked: Callable[[], bool],
        min_size: Callable[[], tuple[int, int]] | tuple[int, int],
        max_size: Callable[[], tuple[int, int]] | tuple[int, int],
        margins: EdgeMargins | None = None,
        on_geometry_changed: Callable[[int, int, int, int], None] | None = None,
        on_geometry_committed: Callable[[int, int, int, int], None] | None = None,
        layout_lock: Optional[object] = None,
        widget_key_fn: Callable[[], str] | None = None,
        click_threshold: int = 4,
        on_click: Callable[[float, float], None] | None = None,
        can_drag: Callable[[], bool] | None = None,
        wayland_check: Callable[[], bool] | None = None,
    ) -> None:
        self.widget = widget
        self._is_locked = is_locked
        self._min_size = min_size
        self._max_size = max_size
        self.margins = margins or EdgeMargins()
        self._on_changed = on_geometry_changed
        self._on_committed = on_geometry_committed
        self._layout_lock = layout_lock
        self._widget_key_fn = widget_key_fn
        self._click_threshold = click_threshold
        self._on_click = on_click
        self._can_drag = can_drag
        self._wayland_check = wayland_check or is_wayland_session

        self.resizing_edges: str = ""
        self._resize_start_pos = QPoint()
        self._resize_start_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._drag_offset: QPoint | None = None
        self._press_global: QPoint | None = None
        self._press_local: tuple[float, float] | None = None
        self._moved = False
        self._lease_active = False

    def _bounds(self) -> tuple[tuple[int, int], tuple[int, int]]:
        mins = self._min_size() if callable(self._min_size) else self._min_size
        maxs = self._max_size() if callable(self._max_size) else self._max_size
        return mins, maxs

    def _acquire_lease(self) -> None:
        if self._lease_active or self._layout_lock is None or self._widget_key_fn is None:
            return
        try:
            key = self._widget_key_fn()
            if key:
                self._layout_lock.begin_local_edit(key)  # type: ignore[attr-defined]
                self._lease_active = True
        except Exception:
            pass

    def _release_lease(self) -> None:
        if not self._lease_active or self._layout_lock is None or self._widget_key_fn is None:
            self._lease_active = False
            return
        try:
            key = self._widget_key_fn()
            if key:
                self._layout_lock.end_local_edit(key)  # type: ignore[attr-defined]
        except Exception:
            pass
        self._lease_active = False

    def cancel(self) -> None:
        """Abort any active drag/resize and release mouse grab and edit lease."""
        had_state = bool(self.resizing_edges or self._drag_offset is not None)
        self.resizing_edges = ""
        self._drag_offset = None
        self._press_global = None
        self._press_local = None
        self._moved = False
        if self.widget.mouseGrabber() == self.widget:
            self.widget.releaseMouse()
        if had_state:
            self.widget.unsetCursor()
        self._release_lease()

    def hit_test(self, local_pos: QPoint) -> str:
        """Return edge letters under a logical widget coordinate."""
        return hit_test_edges(
            local_pos.x(),
            local_pos.y(),
            self.widget.width(),
            self.widget.height(),
            self.margins,
            dpr=1.0,
        )

    def handle_mouse_press(self, event: QtGui.QMouseEvent) -> bool:
        """Process left mouse press; return True if consumed."""
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        local = event.position().toPoint()
        glob = event.globalPosition().toPoint()
        self._press_global = glob
        self._press_local = (event.position().x(), event.position().y())
        self._moved = False

        if self._is_locked():
            if self._can_drag and self._can_drag():
                self._drag_offset = glob - self.widget.frameGeometry().topLeft()
                return True
            return False

        edges = self.hit_test(local)
        if edges:
            self.resizing_edges = edges
            self._resize_start_pos = glob
            geo = self.widget.geometry()
            self._resize_start_rect = (geo.x(), geo.y(), geo.width(), geo.height())
            self._acquire_lease()
            if self.widget.mouseGrabber() != self.widget:
                self.widget.grabMouse()
            event.accept()
            return True

        allow_drag = True if self._can_drag is None else bool(self._can_drag())
        if not allow_drag:
            return False
        self._drag_offset = glob - self.widget.frameGeometry().topLeft()
        self._acquire_lease()
        if self.widget.mouseGrabber() != self.widget:
            self.widget.grabMouse()
        event.accept()
        return True

    def handle_mouse_move(self, event: QtGui.QMouseEvent) -> bool:
        """Process mouse move for resize, drag, or hover cursor updates."""
        glob = event.globalPosition().toPoint()
        if self.resizing_edges:
            if self._is_locked():
                self.cancel()
                return False
            dx = glob.x() - self._resize_start_pos.x()
            dy = glob.y() - self._resize_start_pos.y()
            mins, maxs = self._bounds()
            nx, ny, nw, nh = resize_rect_logical(
                self._resize_start_rect, dx, dy, self.resizing_edges, mins, maxs
            )
            self.widget.setGeometry(nx, ny, nw, nh)
            self._moved = True
            if self._on_changed:
                self._on_changed(nx, ny, nw, nh)
            event.accept()
            return True

        if (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_offset is not None:
            if self._press_global is not None and not self._moved:
                dist = abs(glob.x() - self._press_global.x()) + abs(glob.y() - self._press_global.y())
                if dist <= self._click_threshold:
                    return True
            if self._wayland_check():
                handle = self.widget.windowHandle()
                self.cancel()
                if handle is not None:
                    handle.startSystemMove()
                event.accept()
                return True
            self._moved = True
            target = glob - self._drag_offset
            self.widget.move(target)
            if self._on_changed:
                self._on_changed(target.x(), target.y(), self.widget.width(), self.widget.height())
            event.accept()
            return True

        if self._is_locked():
            self.widget.unsetCursor()
            return False

        edges = self.hit_test(event.position().toPoint())
        shape = cursor_for_edges(edges)
        if shape is not None:
            self.widget.setCursor(shape)
        else:
            self.widget.unsetCursor()
        return False

    def handle_mouse_release(self, event: QtGui.QMouseEvent) -> bool:
        """Finish drag/resize or dispatch a click callback."""
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        was_resizing = bool(self.resizing_edges)
        was_dragging = self._drag_offset is not None
        moved = self._moved
        press_local = self._press_local
        press_global = self._press_global

        self.resizing_edges = ""
        self._drag_offset = None
        self._press_global = None
        self._press_local = None
        self._moved = False

        if self.widget.mouseGrabber() == self.widget:
            self.widget.releaseMouse()
        if was_resizing:
            self.widget.unsetCursor()

        if was_resizing or (was_dragging and moved):
            geo = self.widget.geometry()
            try:
                if self._on_committed:
                    self._on_committed(geo.x(), geo.y(), geo.width(), geo.height())
            finally:
                self._release_lease()
            event.accept()
            return True

        self._release_lease()
        if (
            self._on_click is not None
            and press_local is not None
            and press_global is not None
        ):
            glob = event.globalPosition().toPoint()
            dist = abs(glob.x() - press_global.x()) + abs(glob.y() - press_global.y())
            if dist <= self._click_threshold:
                self._on_click(press_local[0], press_local[1])
                event.accept()
                return True
        return was_dragging
