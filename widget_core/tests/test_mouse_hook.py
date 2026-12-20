"""Tests for widget_core.mouse_hook right-click, disk menu, and pass-through safety."""

from __future__ import annotations

import ctypes
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtWidgets  # noqa: E402
from PySide6.QtCore import QPoint  # noqa: E402

from widget_core.mouse_hook import (  # noqa: E402
    DesktopCardHook,
    MSLLHOOKSTRUCT,
    VK_LBUTTON,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MOUSEMOVE,
    WM_RBUTTONDOWN,
    WM_RBUTTONUP,
)

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class FakeRect:
    def __init__(self, left: int, top: int, right: int, bottom: int) -> None:
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class FakeUser32:
    def __init__(self, card_hwnd: int, desktop_root: int, window_at_fn, classes: dict[int, str] | None = None) -> None:
        self.card_hwnd = card_hwnd
        self.desktop_root = desktop_root
        self.window_at_fn = window_at_fn
        self.classes = dict(classes or {})
        self.left_down = True
        self.next_calls = 0

    def WindowFromPoint(self, pt) -> int:
        return int(self.window_at_fn(pt.x, pt.y))

    def GetAncestor(self, hwnd: int, _flag: int) -> int:
        if hwnd in (self.card_hwnd, self.desktop_root) or hwnd in self.classes:
            return self.desktop_root
        return 99999  # foreign window

    def GetClassNameW(self, hwnd: int, buf, _max_len: int) -> int:
        cls = self.classes.get(hwnd, "")
        buf.value = cls
        return len(cls)

    def GetAsyncKeyState(self, vk: int) -> int:
        if vk == VK_LBUTTON and self.left_down:
            return -32768
        return 0

    def CallNextHookEx(self, _h, _c, _w, _l) -> int:
        self.next_calls += 1
        return 0


class FakePinnedCard(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.hook_ok = True
        self.drag_ok = False
        self.zones: list[tuple[QtCore.QRectF, str]] = []
        self.clicked: list[str] = []
        self.drag_calls: list[tuple[int, int]] = []
        self.cancelled = 0

    def desktop_hook_allowed(self) -> bool:
        return self.hook_ok

    def desktop_drag_allowed(self) -> bool:
        return self.drag_ok

    def drag_to_physical(self, x: int, y: int) -> None:
        self.drag_calls.append((x, y))

    def cancel_interaction(self) -> None:
        self.cancelled += 1

    def zone_at(self, x: float, y: float):
        for r, name in self.zones:
            if r.contains(QtCore.QPointF(x, y)):
                return name
        return None

    def handle_zone(self, name: str) -> None:
        self.clicked.append(name)


def _send(hook: DesktopCardHook, wparam: int, x: int, y: int) -> int:
    info = MSLLHOOKSTRUCT(x=x, y=y, mouseData=0, flags=0, time=0, extra=0)
    return hook._proc(0, wparam, ctypes.addressof(info))


class DesktopCardHookTests(unittest.TestCase):
    def _make_hook(self, *, under_window: int = 100, custom_rc=None, on_menu=None):
        card = FakePinnedCard()
        self.addCleanup(card.deleteLater)
        card_hwnd = int(card.winId())
        desktop_root = 500
        u32 = FakeUser32(
            card_hwnd,
            desktop_root,
            lambda _x, _y: card_hwnd if under_window == 100 else under_window,
        )
        hook = DesktopCardHook(
            card,
            on_context_menu=on_menu,
            custom_right_click=custom_rc,
            user32_override=u32,
        )
        hook._card_rect = lambda: FakeRect(100, 200, 420, 600)
        return card, hook, u32

    def test_right_click_on_locked_pinned_card_opens_context_menu(self) -> None:
        opened: list[QPoint] = []
        card, hook, u32 = self._make_hook(on_menu=lambda pt: opened.append(pt))
        self.assertFalse(card.drag_ok)
        self.assertEqual(_send(hook, WM_RBUTTONDOWN, 200, 300), 1)
        self.assertEqual(_send(hook, WM_RBUTTONUP, 200, 300), 1)
        QtWidgets.QApplication.processEvents()
        self.assertEqual(len(opened), 1)
        self.assertEqual(u32.next_calls, 0)

    def test_custom_right_click_disk_row_overrides_general_menu(self) -> None:
        opened: list[QPoint] = []
        disks: list[tuple[float, float]] = []

        def disk_handler(lx: float, ly: float, _gp: QPoint) -> bool:
            if 250 <= ly <= 320:
                disks.append((lx, ly))
                return True
            return False

        _card, hook, _u32 = self._make_hook(custom_rc=disk_handler, on_menu=lambda pt: opened.append(pt))
        # On disk row (local y = 280)
        _send(hook, WM_RBUTTONDOWN, 200, 480)
        _send(hook, WM_RBUTTONUP, 200, 480)
        QtWidgets.QApplication.processEvents()
        self.assertEqual(len(disks), 1)
        self.assertEqual(len(opened), 0)

        # Outside disk row (local y = 50)
        _send(hook, WM_RBUTTONDOWN, 200, 250)
        _send(hook, WM_RBUTTONUP, 200, 250)
        QtWidgets.QApplication.processEvents()
        self.assertEqual(len(disks), 1)
        self.assertEqual(len(opened), 1)

    def test_outside_clicks_and_foreign_windows_pass_through(self) -> None:
        opened: list[QPoint] = []
        _card, hook, u32 = self._make_hook(on_menu=lambda pt: opened.append(pt))
        # Outside rect
        self.assertEqual(_send(hook, WM_RBUTTONDOWN, 10, 10), 0)
        self.assertEqual(_send(hook, WM_LBUTTONDOWN, 10, 10), 0)
        self.assertEqual(u32.next_calls, 2)
        self.assertEqual(opened, [])

        # Covered by foreign window (hwnd=99999)
        _card2, hook2, u32_2 = self._make_hook(under_window=99999, on_menu=lambda pt: opened.append(pt))
        self.assertEqual(_send(hook2, WM_RBUTTONDOWN, 200, 300), 0)
        self.assertEqual(_send(hook2, WM_LBUTTONDOWN, 200, 300), 0)
        self.assertEqual(u32_2.next_calls, 2)
        self.assertEqual(opened, [])

    def test_popup_menu_open_passes_all_events_through(self) -> None:
        opened: list[QPoint] = []
        _card, hook, u32 = self._make_hook(on_menu=lambda pt: opened.append(pt))
        with mock.patch.object(hook, "_popup_open", return_value=True):
            self.assertEqual(_send(hook, WM_RBUTTONDOWN, 200, 300), 0)
            self.assertEqual(_send(hook, WM_LBUTTONDOWN, 200, 300), 0)
        self.assertEqual(u32.next_calls, 2)
        self.assertEqual(opened, [])

    def test_right_click_dragged_off_card_does_not_open_menu(self) -> None:
        opened: list[QPoint] = []
        _card, hook, _u32 = self._make_hook(on_menu=lambda pt: opened.append(pt))
        self.assertEqual(_send(hook, WM_RBUTTONDOWN, 200, 300), 1)
        self.assertEqual(_send(hook, WM_RBUTTONUP, 10, 10), 1)
        QtWidgets.QApplication.processEvents()
        self.assertEqual(opened, [])

    def test_popup_interruption_cancels_drag_and_stops_phantom_movement(self) -> None:
        card, hook, u32 = self._make_hook()
        card.drag_ok = True
        # Start drag inside card, move slightly to arm drag.
        self.assertEqual(_send(hook, WM_LBUTTONDOWN, 200, 300), 1)
        _send(hook, WM_MOUSEMOVE, 220, 320)
        self.assertEqual(len(card.drag_calls), 1)
        # Popup opens and user releases left button over popup.
        with mock.patch.object(hook, "_popup_open", return_value=True):
            u32.left_down = False
            self.assertEqual(_send(hook, WM_LBUTTONUP, 220, 320), 0)
        QtWidgets.QApplication.processEvents()
        self.assertEqual(card.cancelled, 1)
        # Subsequent mouse moves without button held MUST NOT drag the card.
        _send(hook, WM_MOUSEMOVE, 800, 1100)
        self.assertEqual(len(card.drag_calls), 1)

    def test_unrelated_sibling_window_under_desktop_root_rejected(self) -> None:
        card, hook, u32 = self._make_hook(under_window=77777)
        u32.classes[77777] = "Qt680QWindowIcon"
        self.assertFalse(hook._hit(200, 300))
        # Genuine desktop wallpaper surface class IS accepted.
        u32.classes[77777] = "WorkerW"
        self.assertTrue(hook._hit(200, 300))
        u32.classes[77777] = "SysListView32"
        self.assertTrue(hook._hit(200, 300))


if __name__ == "__main__":
    unittest.main()
