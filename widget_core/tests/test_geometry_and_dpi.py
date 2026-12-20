"""Tests for widget_core.geometry (8-direction resize, DPI, multi-display)."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402

from widget_core.contract import simulate_mouse_drag, validate_resize_bounds  # noqa: E402
from widget_core.geometry import (  # noqa: E402
    CardInteractionController,
    EdgeMargins,
    clamp_to_screens,
    cursor_for_edges,
    hit_test_edges,
    logical_to_native_rect,
    resize_rect_logical,
    resize_rect_physical,
)

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class GeometryMathTests(unittest.TestCase):
    def test_all_eight_edges_and_scrollbar_exclusion(self) -> None:
        margins = EdgeMargins(left=18, right=18, top=8, bottom=20, corner_grip=26, exclude_right_band=(27, 22))
        self.assertEqual(hit_test_edges(5, 200, 320, 440, margins), "L")
        self.assertEqual(hit_test_edges(315, 200, 320, 440, margins), "R")
        self.assertEqual(hit_test_edges(160, 4, 320, 440, margins), "T")
        self.assertEqual(hit_test_edges(160, 430, 320, 440, margins), "B")
        self.assertEqual(hit_test_edges(5, 5, 320, 440, margins), "LT")
        self.assertEqual(hit_test_edges(315, 5, 320, 440, margins), "RT")
        self.assertEqual(hit_test_edges(5, 430, 320, 440, margins), "LB")
        self.assertEqual(hit_test_edges(305, 425, 320, 440, margins), "RB")
        # Scrollbar band at [w-27, w-22] stays clear of right resize.
        self.assertEqual(hit_test_edges(320 - 25, 200, 320, 440, margins), "")

    def test_cursor_shapes_for_edges(self) -> None:
        self.assertEqual(cursor_for_edges("LT"), Qt.CursorShape.SizeFDiagCursor)
        self.assertEqual(cursor_for_edges("RB"), Qt.CursorShape.SizeFDiagCursor)
        self.assertEqual(cursor_for_edges("RT"), Qt.CursorShape.SizeBDiagCursor)
        self.assertEqual(cursor_for_edges("LB"), Qt.CursorShape.SizeBDiagCursor)
        self.assertEqual(cursor_for_edges("L"), Qt.CursorShape.SizeHorCursor)
        self.assertEqual(cursor_for_edges("T"), Qt.CursorShape.SizeVerCursor)
        self.assertIsNone(cursor_for_edges(""))

    def test_resize_logical_anchors_opposite_edges_and_clamps(self) -> None:
        start = (100, 100, 320, 400)
        # Left expand -> right edge stays at 420
        x, y, w, h = resize_rect_logical(start, -50, 0, "L", (280, 300), (600, 800))
        self.assertEqual((x, y, w, h), (50, 100, 370, 400))
        self.assertEqual(x + w, 420)
        # Left shrink past min -> clamped at min width 280, right stays at 420
        x, y, w, h = resize_rect_logical(start, 200, 0, "L", (280, 300), (600, 800))
        self.assertEqual((x, y, w, h), (140, 100, 280, 400))
        # Top expand -> bottom stays at 500
        x, y, w, h = resize_rect_logical(start, 0, -40, "T", (280, 300), (600, 800))
        self.assertEqual((x, y, w, h), (100, 60, 320, 440))
        self.assertEqual(y + h, 500)
        # Bottom-right expand past max -> clamped
        x, y, w, h = resize_rect_logical(start, 500, 600, "RB", (280, 300), (600, 800))
        self.assertEqual((x, y, w, h), (100, 100, 600, 800))

    def test_resize_physical_across_dpi_scales(self) -> None:
        for dpr in (1.0, 1.25, 1.5, 2.0):
            with self.subTest(dpr=dpr):
                left = -1080 * dpr
                top = 950 * dpr
                right = (-1080 + 320) * dpr
                bottom = (950 + 400) * dpr
                # Pull right edge +60 logical px and bottom edge +40 logical px
                x, y, w, h = resize_rect_physical(
                    left, top, right + 60 * dpr, bottom + 40 * dpr,
                    "RB", (280, 350), (640, 900), dpr=dpr,
                )
                self.assertEqual((x, y, w, h), (-1080, 950, 380, 440))
                # Pull left edge past min width -> anchored right edge stays -760
                x, y, w, h = resize_rect_physical(
                    left + 200 * dpr, top, right, bottom,
                    "L", (280, 350), (640, 900), dpr=dpr,
                )
                self.assertEqual(w, 280)
                self.assertEqual(x + w, -760)

    def test_clamp_to_screens_negative_and_unplugged(self) -> None:
        screens = [
            (-1080, -476, 1080, 1920),
            (0, 0, 2560, 1440),
            (2560, 0, 1920, 1080),
        ]
        # Negative portrait monitor coordinates stay intact.
        self.assertEqual(clamp_to_screens(-767, 947, 452, 448, screens), (-767, 947))
        # Unplugged monitor coordinate falls back to primary bottom-right.
        self.assertEqual(
            clamp_to_screens(6000, 100, 320, 400, screens, fallback_rect=(0, 0, 2560, 1440)),
            (2560 - 320 - 16, 1440 - 400 - 16),
        )

    def test_logical_to_native_rect_at_150_percent_dpi(self) -> None:
        # Regression: at 150% scale, logical (400,200,320,400) -> physical (600,300,480,600).
        self.assertEqual(
            logical_to_native_rect(400, 200, 320, 400, dpr=1.5),
            (600, 300, 480, 600),
        )
        # Monitor-relative offset on a secondary display at native/logical origin (2560, 0).
        self.assertEqual(
            logical_to_native_rect(
                2660, 100, 320, 400, dpr=1.5,
                screen_origin_logical=(2560, 0),
                screen_origin_native=(2560, 0),
            ),
            (2710, 150, 480, 600),
        )


class DummyCard(QtWidgets.QWidget):
    def __init__(self, lock_client=None) -> None:
        super().__init__()
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.locked = False
        self.committed: list[tuple[int, int, int, int]] = []
        self.setMinimumSize(260, 180)
        self.setMaximumSize(600, 500)
        self.setGeometry(100, 100, 320, 240)
        self.ctrl = CardInteractionController(
            self,
            is_locked=lambda: self.locked,
            min_size=(260, 180),
            max_size=(600, 500),
            margins=EdgeMargins(left=12, right=12, top=12, bottom=12, corner_grip=20),
            on_geometry_committed=lambda *r: self.committed.append(r),
            layout_lock=lock_client,
            widget_key_fn=lambda: "pythonw.exe|dummy card",
            wayland_check=lambda: False,
        )

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self.ctrl.handle_mouse_press(event):
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self.ctrl.handle_mouse_move(event):
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if not self.ctrl.handle_mouse_release(event):
            super().mouseReleaseEvent(event)


class CardInteractionTests(unittest.TestCase):
    def test_resize_drag_lease_and_locked_guard(self) -> None:
        fake_lock = mock.Mock()
        card = DummyCard(lock_client=fake_lock)
        self.addCleanup(card.deleteLater)
        card.show()
        APP.processEvents()

        self.assertEqual(
            validate_resize_bounds(card, (260, 180), (600, 500), lambda x, y: card.ctrl.hit_test(QPoint(x, y))),
            [],
        )

        # Drag body moves card and acquires/releases edit lease.
        simulate_mouse_drag(card, QPoint(160, 120), QPoint(210, 150))
        self.assertEqual((card.x(), card.y()), (150, 130))
        fake_lock.begin_local_edit.assert_called_with("pythonw.exe|dummy card")
        fake_lock.end_local_edit.assert_called_with("pythonw.exe|dummy card")
        self.assertEqual(card.committed[-1], (150, 130, 320, 240))

        # Resize right edge expands width.
        simulate_mouse_drag(card, QPoint(316, 120), QPoint(356, 120))
        self.assertEqual(card.width(), 360)

        # Verify commit (geometry sync) occurs strictly BEFORE releasing edit lease.
        events: list[str] = []
        ordered_lock = mock.Mock(
            begin_local_edit=lambda _k: events.append("begin"),
            end_local_edit=lambda _k: events.append("end"),
        )
        ordered_card = DummyCard(lock_client=ordered_lock)
        self.addCleanup(ordered_card.deleteLater)
        ordered_card.ctrl._on_committed = lambda *_r: events.append("sync")
        ordered_card.show()
        APP.processEvents()
        simulate_mouse_drag(ordered_card, QPoint(160, 120), QPoint(210, 150))
        self.assertEqual(events, ["begin", "sync", "end"])

        # Locked card refuses drag and resize.
        card.locked = True
        pos_before = card.geometry()
        simulate_mouse_drag(card, QPoint(160, 120), QPoint(240, 200))
        self.assertEqual(card.geometry(), pos_before)


if __name__ == "__main__":
    unittest.main()
