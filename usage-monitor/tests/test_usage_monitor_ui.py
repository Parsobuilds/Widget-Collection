"""Tests for the card wiring in usage_monitor.py (offscreen Qt, temp profile).

APPDATA is pointed at a temporary folder *before* usage_monitor is imported,
because the module works out its data folder at import time. Nothing here
touches the real user profile or the network.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="um_ui_test_")
os.environ["APPDATA"] = _TMP
os.environ["XDG_CONFIG_HOME"] = _TMP
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PySide6 import QtWidgets  # noqa: E402

import provider_config  # noqa: E402
import usage_monitor  # noqa: E402
from models import UsageRow  # noqa: E402

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

STATE = {
    "x": 0, "y": 0, "w": 320, "h": 453, "opacity": 75, "locked": True,
    "autostart": False, "drag_on_desktop": True, "tab": None, "favourites": [],
}


def make_row(pid: str, label: str, model: str, **kw) -> UsageRow:
    return UsageRow(provider_id=pid, provider_label=label, model_id=model,
                    model_label=model.title(), **kw)


class TestPaths(unittest.TestCase):
    def test_data_folder_is_under_desktopwidgets(self) -> None:
        self.assertEqual(usage_monitor.APP_DIR, Path(_TMP) / "DesktopWidgets" / "UsageMonitor")
        self.assertEqual(usage_monitor.STATE_PATH.name, "widget_state.json")
        self.assertNotEqual(usage_monitor.STATE_PATH, provider_config.config_path())

    @unittest.skipUnless(sys.platform == "win32", "the legacy background file is Windows only")
    def test_background_prefers_new_file_and_falls_back_to_legacy(self) -> None:
        self.assertIsNone(usage_monitor.LEGACY_BG_CONFIG_PATH)
        self.assertEqual(usage_monitor.background_config_path(), usage_monitor.BG_CONFIG_PATH)
        legacy = Path(_TMP) / "legacy_bg" / "widget_background.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text("{}", encoding="utf-8")
        try:
            with mock.patch.object(usage_monitor, "LEGACY_BG_CONFIG_PATH", legacy):
                self.assertEqual(usage_monitor.background_config_path(), legacy)
                usage_monitor.BG_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
                usage_monitor.BG_CONFIG_PATH.write_text("{}", encoding="utf-8")
                self.assertEqual(usage_monitor.background_config_path(), usage_monitor.BG_CONFIG_PATH)
        finally:
            legacy.unlink(missing_ok=True)
            usage_monitor.BG_CONFIG_PATH.unlink(missing_ok=True)

    def test_save_background_config_merges_and_resets(self) -> None:
        target = usage_monitor.BG_CONFIG_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"blur_radius": 12.0}', encoding="utf-8")
        try:
            usage_monitor.save_background_config({"image_path": "C:/pics/a.png"})
            saved = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(saved, {"blur_radius": 12.0, "image_path": "C:/pics/a.png"})
            usage_monitor.save_background_config({"image_path": ""})
            saved = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(saved["image_path"], "")
            self.assertEqual(saved["blur_radius"], 12.0)
        finally:
            target.unlink(missing_ok=True)

    @unittest.skipUnless(sys.platform == "win32", "Windows exe path")
    def test_autostart_command_frozen_uses_exe(self) -> None:
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", r"X:\Apps\UsageMonitor.exe"):
            self.assertEqual(usage_monitor.autostart_command(), '"X:\\Apps\\UsageMonitor.exe"')
        self.assertEqual(usage_monitor.RUN_VALUE_NAME, "DesktopWidgets.UsageMonitor")

    def test_background_file_has_no_legacy_fallback_on_linux(self) -> None:
        self.assertIsNone(usage_monitor.LEGACY_BG_CONFIG_PATH)
        legacy = Path(_TMP) / "legacy_bg" / "widget_background.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text("{}", encoding="utf-8")
        try:
            with mock.patch.object(usage_monitor, "IS_WINDOWS", False), \
                    mock.patch.object(usage_monitor, "LEGACY_BG_CONFIG_PATH", legacy):
                self.assertEqual(usage_monitor.background_config_path(), usage_monitor.BG_CONFIG_PATH)
        finally:
            legacy.unlink(missing_ok=True)


class TestLinuxAutostartAndLock(unittest.TestCase):
    """The Linux autostart file, single-instance lock and menu label (run on any OS)."""

    def setUp(self) -> None:
        self.addCleanup(usage_monitor.linux_autostart_path().unlink, missing_ok=True)

    def test_file_and_label_names(self) -> None:
        self.assertEqual(usage_monitor.AUTOSTART_FILE_NAME, "desktopwidgets-usage.desktop")
        self.assertEqual(usage_monitor.LOCK_FILE_NAME, "desktopwidgets-usage.lock")
        with mock.patch.object(usage_monitor, "IS_WINDOWS", False):
            self.assertEqual(
                usage_monitor.linux_autostart_path(),
                Path(_TMP) / "autostart" / "desktopwidgets-usage.desktop",
            )

    def test_autostart_label_matches_platform(self) -> None:
        expected = "Start with Windows" if sys.platform == "win32" else "Start when I sign in"
        self.assertEqual(usage_monitor.AUTOSTART_LABEL, expected)

    def test_enable_and_disable_writes_a_desktop_file(self) -> None:
        path = usage_monitor.linux_autostart_path()
        self.assertFalse(usage_monitor.linux_autostart_enabled())
        self.assertTrue(usage_monitor.set_linux_autostart(True))
        text = path.read_text(encoding="utf-8")
        self.assertIn("[Desktop Entry]", text)
        self.assertIn("Type=Application", text)
        self.assertIn("Exec=", text)
        self.assertIn("Terminal=false", text)
        self.assertTrue(usage_monitor.linux_autostart_enabled())
        self.assertTrue(usage_monitor.set_linux_autostart(False))
        self.assertFalse(path.exists())
        self.assertFalse(usage_monitor.linux_autostart_enabled())

    def test_file_switched_off_inside_counts_as_disabled(self) -> None:
        path = usage_monitor.linux_autostart_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[Desktop Entry]\nType=Application\nExec=x\nHidden=true\n", encoding="utf-8")
        self.assertFalse(usage_monitor.linux_autostart_enabled())

    def test_exec_quote(self) -> None:
        self.assertEqual(usage_monitor.desktop_exec_quote("python3"), "python3")
        self.assertEqual(usage_monitor.desktop_exec_quote("100%"), "100%%")
        quoted = usage_monitor.desktop_exec_quote("/opt/my app/run.py")
        self.assertTrue(quoted.startswith('"') and quoted.endswith('"'))
        self.assertIn("my app", quoted)

    def test_linux_command_uses_launcher_when_installed(self) -> None:
        with mock.patch.object(usage_monitor, "IS_WINDOWS", False), \
                mock.patch.object(usage_monitor.shutil, "which", return_value="/usr/bin/desktopwidgets-usage"):
            self.assertEqual(usage_monitor.autostart_command(), "/usr/bin/desktopwidgets-usage")

    def test_lock_path_prefers_runtime_dir(self) -> None:
        runtime = tempfile.mkdtemp(prefix="um_runtime_")
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}):
            self.assertEqual(usage_monitor.lock_file_path(), Path(runtime) / "desktopwidgets-usage.lock")
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": ""}):
            self.assertEqual(usage_monitor.lock_file_path(), provider_config.data_dir() / "desktopwidgets-usage.lock")

    @unittest.skipIf(sys.platform == "win32", "fcntl locks are Linux/macOS only")
    def test_second_lock_is_refused_until_the_first_is_released(self) -> None:
        lock_path = Path(tempfile.mkdtemp(prefix="um_lock_")) / "test.lock"
        first = usage_monitor.acquire_instance_lock(lock_path)
        self.assertIsNotNone(first)
        self.assertIsNone(usage_monitor.acquire_instance_lock(lock_path))
        first.close()
        again = usage_monitor.acquire_instance_lock(lock_path)
        self.assertIsNotNone(again)
        again.close()


class TestCollect(unittest.TestCase):
    def test_no_providers_gives_no_rows(self) -> None:
        rows, stale, stamp = usage_monitor.collect_rows(force=True)
        self.assertEqual(rows, [])
        self.assertFalse(stale)
        self.assertRegex(stamp, r"^\d\d:\d\d$")


class TestWidget(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch("usage_monitor.save_config")
        patcher.start()
        self.addCleanup(patcher.stop)

    def widget(self, rows=None) -> usage_monitor.UsageMonitorWidget:
        w = usage_monitor.UsageMonitorWidget(dict(STATE), initial_rows=rows or [])
        w.grab()  # runs paintEvent, which fills the click zones
        return w

    def zones(self, w) -> list[str]:
        return [name for _rect, name in w._zones]

    def test_bar_color_thresholds(self) -> None:
        bar_color = usage_monitor.bar_color
        self.assertEqual(bar_color(59.9).name().upper(), "#34D399")
        self.assertEqual(bar_color(60.0).name().upper(), "#F59E0B")
        self.assertEqual(bar_color(85.1).name().upper(), "#EF4444")

    def test_first_run_shows_add_a_provider_button_and_gear(self) -> None:
        w = self.widget()
        self.assertEqual(w._provider_count, 0)
        names = self.zones(w)
        self.assertIn("settings", names)
        self.assertEqual(names.count("settings"), 2)  # gear + "Add a provider" button

    def test_settings_zone_emits_signal(self) -> None:
        w = self.widget()
        seen: list[bool] = []
        w.settings_requested.connect(lambda: seen.append(True))
        w.handle_zone("settings")
        self.assertEqual(seen, [True])

    def test_rows_grouped_by_instance_in_order(self) -> None:
        rows = [
            make_row("bbbb0002", "SECOND", "primary", percent_used=40.0),
            make_row("aaaa0001", "FIRST", "session", percent_used=10.0),
            make_row("bbbb0002", "SECOND", "secondary", percent_used=70.0),
        ]
        w = self.widget(rows)
        names = self.zones(w)
        self.assertEqual(names.count("settings"), 1)  # gear only, no empty state
        stars = [n for n in names if n.startswith("star:")]
        self.assertEqual(stars, ["star:bbbb0002:primary", "star:bbbb0002:secondary",
                                 "star:aaaa0001:session"])

    def test_error_row_paints_without_raising(self) -> None:
        rows = [make_row("cccc0003", "BROKEN", "error", status="error",
                         reason="The service rejected the key (HTTP 401).")]
        w = self.widget(rows)
        self.assertIn("star:cccc0003:error", self.zones(w))

    def test_credits_tab_budget_and_empty(self) -> None:
        w = self.widget([make_row("dddd0004", "PLAIN", "session", percent_used=5.0)])
        w.config["tab"] = "credits"
        w.grab()  # no money rows: "No balances yet." and no crash
        budget = make_row("eeee0005", "BUDGET", "budget", percent_used=50.0,
                          secondary_label="£5.00 left", credit_balance_usd=5.0,
                          credit_cap_usd=10.0, credit_spent_usd=5.0,
                          provider_kind="manual_budget")
        w.on_snapshot([budget], False, "12:00")
        w.grab()
        self.assertEqual(len(w._credits), 1)

    def test_favourites_default_tab_and_order(self) -> None:
        w = self.widget()
        self.assertEqual(w.active_tab(), "all")
        w.config["favourites"] = ["inst0002:primary", "inst0001:session"]
        self.assertEqual(w.active_tab(), "favourites")
        w.move_favourite("inst0001:session", -1)
        self.assertEqual(w.config["favourites"], ["inst0001:session", "inst0002:primary"])

    def test_paired_windows_star_grouping_reorder_and_7d_label(self) -> None:
        rows = [
            make_row("cccc1111", "CLAUDE", "session", percent_used=12.0,
                     provider_kind="claude_code", reset_text="resets in 3h 10m"),
            make_row("cccc1111", "CLAUDE", "weekly_all", percent_used=68.0,
                     provider_kind="claude_code", reset_text="resets in 4d 2h"),
            make_row("dddd2222", "CODEX", "primary", percent_used=4.0,
                     provider_kind="codex", reset_text="resets in 4h"),
            make_row("dddd2222", "CODEX", "secondary", percent_used=1.0,
                     provider_kind="codex", reset_text="resets in 6d"),
            make_row("cccc1111", "CLAUDE", "window:extra", percent_used=55.0,
                     provider_kind="claude_code", reset_text="resets in 2d"),
            make_row("eeee3333", "SINGLE", "session", percent_used=20.0,
                     provider_kind="claude_code", reset_text="resets in 1h"),
        ]
        # ALL tab: paired providers emit 1 star_pair zone and 0 per-column star zones; extra/single keep star:.
        w = self.widget(rows)
        all_zones = self.zones(w)
        self.assertIn("star_pair:cccc1111:session|cccc1111:weekly_all", all_zones)
        self.assertIn("star_pair:dddd2222:primary|dddd2222:secondary", all_zones)
        self.assertNotIn("star:cccc1111:session", all_zones)
        self.assertNotIn("star:cccc1111:weekly_all", all_zones)
        self.assertNotIn("star:dddd2222:primary", all_zones)
        self.assertNotIn("star:dddd2222:secondary", all_zones)
        self.assertIn("star:cccc1111:window:extra", all_zones)
        self.assertIn("star:eeee3333:session", all_zones)

        # 3-state toggle_star_pair: unstarred -> add pair; partial -> complete adjacent [5h, 7d]; both -> remove both.
        a, b = "cccc1111:session", "cccc1111:weekly_all"
        c, d = "dddd2222:primary", "dddd2222:secondary"
        extra = "cccc1111:window:extra"
        other = "eeee3333:session"
        w.config["favourites"] = [extra]
        w.toggle_star_pair(a, b)
        self.assertEqual(w.config["favourites"], [extra, a, b])
        w.toggle_star_pair(a, b)
        self.assertEqual(w.config["favourites"], [extra])
        w.config["favourites"] = [extra, b, other]
        w.toggle_star_pair(a, b)
        self.assertEqual(w.config["favourites"], [extra, a, b, other])
        w.config["favourites"] = [extra, a, other]
        w.toggle_star_pair(a, b)
        self.assertEqual(w.config["favourites"], [extra, a, b, other])

        # _favourite_entries: reversed [7d, 5h] anchor, hidden key ignored, window:* stays independent.
        w.config["favourites"] = [b, "hidden:x", a, extra]
        entries = w._favourite_entries()
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["type"], "pair")
        self.assertEqual(entries[0]["keys"], [a, b])
        self.assertEqual(entries[1]["type"], "row")
        self.assertEqual(entries[1]["keys"], [extra])

        # FAV tab renders paired card zones cleanly.
        w.config["tab"] = "favourites"
        w.grab()
        fav_zones = self.zones(w)
        self.assertIn(f"star_pair:{a}|{b}", fav_zones)
        self.assertIn(f"up:{a}", fav_zones)
        self.assertIn(f"down:{a}", fav_zones)

        # move_favourite preserves hidden slot indices across pair<->single, pair<->pair, partial pair, split pair.
        for initial, key, delta, expected in (
            ([a, "h", b, extra], a, 1, [extra, "h", a, b]),
            ([a, "h", b, c, d], a, 1, [c, "h", d, a, b]),
            ([a, "h", extra], a, 1, [extra, "h", a]),
            ([b, "h", a, extra], a, 1, [extra, "h", a, b]),
            ([a, "h", b, extra], a, -1, [a, "h", b, extra]),
        ):
            with self.subTest(initial=initial, delta=delta):
                w.config["favourites"] = list(initial)
                w.move_favourite(key, delta)
                self.assertEqual(w.config["favourites"], expected)

        # Null percent on a starred window falls back to single row instead of pairing.
        rows_null = [
            make_row("cccc1111", "CLAUDE", "session", percent_used=None, provider_kind="claude_code"),
            make_row("cccc1111", "CLAUDE", "weekly_all", percent_used=68.0, provider_kind="claude_code"),
        ]
        w2 = self.widget(rows_null)
        w2.config["favourites"] = [a, b]
        self.assertEqual([e["type"] for e in w2._favourite_entries()], ["row", "row"])

        # CLAUDE and CODEX 7-day rows never receive "5h " prefix when show_reorder=True.
        captured: list[str] = []
        orig_text = w._text
        def spy_text(painter, x, baseline, text, *args, **kwargs):
            captured.append(text)
            return orig_text(painter, x, baseline, text, *args, **kwargs)
        with mock.patch.object(w, "_text", side_effect=spy_text):
            w2.config["tab"] = "favourites"
            w2._text = spy_text
            w2.grab()
        self.assertFalse(any("5h 68%" in t for t in captured), f"Unexpected 5h prefix in {captured}")
        captured.clear()
        w3 = self.widget(rows)
        w3.config["favourites"] = [a, b, d]
        w3._text = spy_text
        from PySide6 import QtGui
        img = QtGui.QImage(320, 443, QtGui.QImage.Format_ARGB32)
        p = QtGui.QPainter(img)
        w3._draw_model_row(p, 0.0, rows[3], show_reorder=True)
        p.end()
        self.assertFalse(any("5h " in t for t in captured), f"Unexpected 5h prefix on CODEX 7d: {captured}")


class TestLinuxDragAndCorners(unittest.TestCase):
    """Linux: drag from anywhere on the card (Wayland and X11); corners stay clear."""

    def setUp(self) -> None:
        patcher = mock.patch("usage_monitor.save_config")
        self.save = patcher.start()
        self.addCleanup(patcher.stop)
        # Pretend to be Linux so the non-Windows branches run on any OS.
        for patcher in (mock.patch.object(usage_monitor, "IS_WINDOWS", False),):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.w = usage_monitor.UsageMonitorWidget(dict(STATE), initial_rows=[])
        self.addCleanup(self.w.close)

    def mouse(self, kind, x: float, y: float, button=None):
        from PySide6 import QtCore, QtGui
        point = QtCore.QPointF(x, y)
        buttons = QtCore.Qt.LeftButton if kind != QtCore.QEvent.MouseButtonRelease else QtCore.Qt.NoButton
        return QtGui.QMouseEvent(kind, point, point, QtCore.Qt.LeftButton, buttons,
                                 QtCore.Qt.NoModifier)

    def test_wayland_drag_is_handed_to_the_compositor(self) -> None:
        from PySide6 import QtCore
        handle = mock.Mock()
        with mock.patch.object(usage_monitor, "wayland_session", return_value=True), \
                mock.patch.object(self.w, "windowHandle", return_value=handle):
            self.w.mousePressEvent(self.mouse(QtCore.QEvent.MouseButtonPress, 50, 50))
            self.w.mouseMoveEvent(self.mouse(QtCore.QEvent.MouseMove, 80, 90))
        handle.startSystemMove.assert_called_once_with()

    def test_small_movement_is_still_a_click(self) -> None:
        from PySide6 import QtCore
        handle = mock.Mock()
        with mock.patch.object(usage_monitor, "wayland_session", return_value=True), \
                mock.patch.object(self.w, "windowHandle", return_value=handle):
            self.w.mousePressEvent(self.mouse(QtCore.QEvent.MouseButtonPress, 50, 50))
            self.w.mouseMoveEvent(self.mouse(QtCore.QEvent.MouseMove, 52, 51))
        handle.startSystemMove.assert_not_called()

    def test_x11_drag_moves_the_card_and_saves_the_position(self) -> None:
        from PySide6 import QtCore
        start = self.w._pos
        with mock.patch.object(usage_monitor, "wayland_session", return_value=False):
            self.w.mousePressEvent(self.mouse(QtCore.QEvent.MouseButtonPress, 50, 50))
            self.w.mouseMoveEvent(self.mouse(QtCore.QEvent.MouseMove, 130, 150))
            self.w.mouseReleaseEvent(self.mouse(QtCore.QEvent.MouseButtonRelease, 130, 150))
        self.assertEqual(self.w._pos, (start[0] + 80, start[1] + 100))
        self.save.assert_called()

    def test_drag_can_be_switched_off(self) -> None:
        from PySide6 import QtCore
        self.w.config["drag_on_desktop"] = False
        handle = mock.Mock()
        with mock.patch.object(usage_monitor, "wayland_session", return_value=True), \
                mock.patch.object(self.w, "windowHandle", return_value=handle):
            self.w.mousePressEvent(self.mouse(QtCore.QEvent.MouseButtonPress, 50, 50))
            self.w.mouseMoveEvent(self.mouse(QtCore.QEvent.MouseMove, 120, 120))
        handle.startSystemMove.assert_not_called()

    def test_corners_are_transparent(self) -> None:
        image = self.w.grab().toImage()
        # The very corner pixel lies outside the rounded card, so it must not be
        # an opaque black square.
        self.assertLess(image.pixelColor(0, 0).alpha(), 40)


class TestUnifiedMechanics(unittest.TestCase):
    """Tests covering Usage Monitor integration with widget_core."""

    def _mouse_event(self, kind, local_x: float, local_y: float, global_x: float, global_y: float):
        from PySide6 import QtCore, QtGui

        buttons = (
            QtCore.Qt.LeftButton
            if kind != QtCore.QEvent.MouseButtonRelease
            else QtCore.Qt.NoButton
        )
        return QtGui.QMouseEvent(
            kind,
            QtCore.QPointF(local_x, local_y),
            QtCore.QPointF(global_x, global_y),
            QtCore.Qt.LeftButton,
            buttons,
            QtCore.Qt.NoModifier,
        )

    def _resize_drag(
        self,
        w: usage_monitor.UsageMonitorWidget,
        local_x: float,
        local_y: float,
        dx: float,
        dy: float,
    ) -> None:
        from PySide6 import QtCore

        gx0, gy0 = 500.0 + local_x, 300.0 + local_y
        w.mousePressEvent(
            self._mouse_event(QtCore.QEvent.MouseButtonPress, local_x, local_y, gx0, gy0)
        )
        w.mouseMoveEvent(
            self._mouse_event(
                QtCore.QEvent.MouseMove, local_x + dx, local_y + dy, gx0 + dx, gy0 + dy
            )
        )
        w.mouseReleaseEvent(
            self._mouse_event(
                QtCore.QEvent.MouseButtonRelease, local_x + dx, local_y + dy, gx0 + dx, gy0 + dy
            )
        )

    def test_canonical_menu_contract_and_actions(self) -> None:
        from widget_core.contract import extract_menu_labels, validate_menu_contract

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"DESKTOP_LAYOUT_LOCK_DIR": ""}), \
                mock.patch.object(usage_monitor, "save_config") as save_cfg, \
                mock.patch.object(usage_monitor, "BG_CONFIG_PATH", Path(tmp) / "widget_background.json"), \
                mock.patch.object(usage_monitor, "LEGACY_BG_CONFIG_PATH", Path(tmp) / "legacy_bg.json"):
            w = usage_monitor.UsageMonitorWidget(dict(STATE), initial_rows=[])
            self.addCleanup(w.close)
            worker = mock.Mock()
            stopped: list[bool] = []
            menu = usage_monitor.build_menu(w, worker, lambda: stopped.append(True))
            self.addCleanup(menu.deleteLater)

            self.assertEqual(validate_menu_contract(menu), [])
            self.assertTrue(hasattr(menu, "_handles"))
            handles = menu._handles
            labels = extract_menu_labels(menu)
            self.assertIn("Refresh usage now", labels)
            self.assertIn("Drag on Desktop", labels)

            # Absent controller reports honestly as unavailable.
            self.assertFalse(handles.rearrange.isEnabled())
            self.assertIn("Unavailable", handles.global_status.text())

            # Drag on Desktop toggles and persists config.
            drag_act = handles.custom["drag_on_desktop"]
            self.assertTrue(drag_act.isCheckable())
            self.assertTrue(drag_act.isChecked())
            drag_act.trigger()
            self.assertFalse(w.config["drag_on_desktop"])
            save_cfg.assert_called()

            # Opacity submenu preserves (60, 75, 90) ints.
            op_actions = handles.opacity_menu.actions()
            self.assertEqual([a.text() for a in op_actions], ["60%", "75%", "90%"])
            op_actions[2].trigger()
            self.assertIs(type(w.config["opacity"]), int)
            self.assertEqual(w.config["opacity"], 90)

            # Lock Position / Move Widget stay in sync.
            with mock.patch.object(w, "unpin_from_desktop"), mock.patch.object(w, "pin_to_desktop"):
                handles.move.trigger()
                self.assertFalse(w.config["locked"])
                self.assertTrue(handles.move.isChecked())
                self.assertFalse(handles.lock.isChecked())
                handles.lock.trigger()
                self.assertTrue(w.config["locked"])
                self.assertTrue(handles.lock.isChecked())
                self.assertFalse(handles.move.isChecked())

            # Blur preset writes shared background JSON and refreshes blur.
            with mock.patch.object(w, "refresh_blur") as refresh_blur:
                blur_act = next(a for a in handles.bg_menu.actions() if "12px" in a.text())
                blur_act.trigger()
                saved_bg = json.loads((Path(tmp) / "widget_background.json").read_text(encoding="utf-8"))
                self.assertEqual(saved_bg["blur_radius"], 12.0)
                refresh_blur.assert_called_with(force=True)

    def test_unknown_keys_preserved_in_widget_state_and_provider_config(self) -> None:
        from widget_core.contract import validate_unknown_key_survival

        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "widget_state.json"
            cfg_file = Path(tmp) / "config.json"

            # widget_state.json unknown keys survive load/save and contract helper.
            initial_state = dict(STATE)
            initial_state["future_widget_flag"] = {"enabled": True, "level": 3}
            state_file.write_text(json.dumps(initial_state), encoding="utf-8-sig")
            with mock.patch.object(usage_monitor, "STATE_PATH", state_file):
                loaded_state = usage_monitor.load_config()
                self.assertEqual(loaded_state["future_widget_flag"], {"enabled": True, "level": 3})
                loaded_state["opacity"] = 90
                usage_monitor.save_config(loaded_state)
                reloaded_state = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertEqual(reloaded_state["future_widget_flag"], {"enabled": True, "level": 3})
                self.assertEqual(reloaded_state["opacity"], 90)
                self.assertEqual(
                    validate_unknown_key_survival(
                        state_file, lambda: usage_monitor.save_config(dict(STATE))
                    ),
                    [],
                )

            # provider_config config.json keeps unknown top-level & entry keys while stripping secrets.
            raw_provider_cfg = {
                "version": provider_config.CONFIG_VERSION,
                "poll_minutes": 10,
                "future_top_level": {"note": "keep-me"},
                "providers": [
                    {
                        "instance_id": "abcd1234",
                        "kind": "custom_json",
                        "label": "Custom",
                        "enabled": True,
                        "future_entry_meta": {"color": "orange"},
                        "settings": {
                            "url": "https://example.com/u",
                            "api_key": "sk-must-be-stripped",
                            "token": "tok-must-be-stripped",
                        },
                    }
                ],
            }
            cfg_file.write_text(json.dumps(raw_provider_cfg), encoding="utf-8")
            loaded_pc = provider_config.load_config(cfg_file)
            self.assertEqual(loaded_pc["future_top_level"], {"note": "keep-me"})
            self.assertEqual(loaded_pc["providers"][0]["future_entry_meta"], {"color": "orange"})
            self.assertNotIn("api_key", loaded_pc["providers"][0]["settings"])
            self.assertNotIn("token", loaded_pc["providers"][0]["settings"])
            self.assertEqual(loaded_pc["providers"][0]["settings"]["url"], "https://example.com/u")
            provider_config.save_config(loaded_pc, cfg_file)
            saved_text = cfg_file.read_text(encoding="utf-8")
            self.assertNotIn("sk-must-be-stripped", saved_text)
            self.assertNotIn("tok-must-be-stripped", saved_text)
            saved_pc = json.loads(saved_text)
            self.assertEqual(saved_pc["future_top_level"], {"note": "keep-me"})
            self.assertEqual(saved_pc["providers"][0]["future_entry_meta"], {"color": "orange"})

            # Future config version refusal still intact.
            future_file = Path(tmp) / "future_config.json"
            future_file.write_text(
                json.dumps({"version": 99, "future_key": True, "providers": []}),
                encoding="utf-8",
            )
            future_loaded = provider_config.load_config(future_file)
            self.assertEqual(future_loaded["version"], 99)
            self.assertEqual(future_loaded["providers"], [])
            with self.assertRaises(ValueError):
                provider_config.save_config(future_loaded, future_file)

    def test_instance_key_isolation(self) -> None:
        fake_sock = mock.Mock()
        fake_sock.waitForConnected.return_value = False
        fake_srv = mock.Mock()
        fake_srv.listen.return_value = True
        with mock.patch.object(usage_monitor, "IS_WINDOWS", True), \
                mock.patch.dict(os.environ, {"DESKTOP_WIDGETS_INSTANCE_SUFFIX": "iso42"}), \
                mock.patch.object(usage_monitor, "QLocalSocket", return_value=fake_sock), \
                mock.patch.object(usage_monitor, "QLocalServer") as srv_cls:
            srv_cls.return_value = fake_srv
            result = usage_monitor.ensure_single_instance()
        expected = "DesktopWidgets.UsageMonitor.iso42"
        self.assertIs(result, fake_srv)
        fake_sock.connectToServer.assert_called_once_with(expected)
        srv_cls.removeServer.assert_called_once_with(expected)
        fake_srv.listen.assert_called_once_with(expected)

    def test_context_menu_locked_unlocked_and_pinned_hook(self) -> None:
        import ctypes
        from PySide6.QtCore import QPoint
        from widget_core.contract import trigger_context_menu
        from widget_core.mouse_hook import (
            DesktopCardHook,
            MSLLHOOKSTRUCT,
            WM_RBUTTONDOWN,
            WM_RBUTTONUP,
        )

        self.assertIs(usage_monitor.DesktopDragHook, DesktopCardHook)

        with mock.patch.object(usage_monitor, "save_config"):
            w = usage_monitor.UsageMonitorWidget(dict(STATE), initial_rows=[])
            self.addCleanup(w.close)
            w.context_menu = QtWidgets.QMenu()
            self.addCleanup(w.context_menu.deleteLater)

            with mock.patch("usage_monitor.popup_card_menu") as popup:
                w.config["locked"] = True
                trigger_context_menu(w, QPoint(120, 220))
                w.config["locked"] = False
                trigger_context_menu(w, QPoint(120, 220))
                self.assertEqual(popup.call_count, 2)

            # Simulate DesktopCardHook right-click while pinned & locked (drag disabled).
            class _Rect:
                left, top, right, bottom = 100, 100, 420, 553

            class _FakeU32:
                def __init__(self, card_hwnd: int) -> None:
                    self.card_hwnd = card_hwnd

                def WindowFromPoint(self, _pt) -> int:
                    return self.card_hwnd

                def GetAncestor(self, _hwnd: int, _flag: int) -> int:
                    return 900

                def CallNextHookEx(self, _h, _c, _w, _l) -> int:
                    return 0

            w.config["locked"] = True
            w.config["drag_on_desktop"] = False
            w._pinned = True
            with mock.patch.object(usage_monitor, "IS_WINDOWS", True):
                self.assertTrue(w.desktop_hook_allowed())
                self.assertFalse(w.desktop_drag_allowed())
                opened: list[QPoint] = []
                hook = DesktopCardHook(
                    w,
                    on_context_menu=lambda pt: opened.append(pt),
                    on_wheel=w.scroll_by,
                    user32_override=_FakeU32(int(w.winId())),
                )
                hook._card_rect = lambda: _Rect()
                down = MSLLHOOKSTRUCT(x=200, y=250, mouseData=0, flags=0, time=0, extra=0)
                up = MSLLHOOKSTRUCT(x=200, y=250, mouseData=0, flags=0, time=0, extra=0)
                self.assertEqual(hook._proc(0, WM_RBUTTONDOWN, ctypes.addressof(down)), 1)
                self.assertEqual(hook._proc(0, WM_RBUTTONUP, ctypes.addressof(up)), 1)
                QtWidgets.QApplication.processEvents()
                self.assertEqual(len(opened), 1)

    def test_eight_direction_resize_and_clamping_unlocked_and_linux(self) -> None:
        from PySide6 import QtCore, QtGui
        from widget_core.contract import validate_resize_bounds
        from widget_core.geometry import cursor_for_edges

        fake_lock = mock.Mock()
        with mock.patch.object(usage_monitor, "save_config") as save_cfg, \
                mock.patch.object(usage_monitor, "IS_WINDOWS", True):
            cfg = dict(STATE)
            cfg.update({"locked": False, "x": 200, "y": 200, "w": 360, "h": 500})
            w = usage_monitor.UsageMonitorWidget(cfg, initial_rows=[], layout_lock=fake_lock)
            self.addCleanup(w.close)
            w.show()

            self.assertEqual(
                validate_resize_bounds(
                    w,
                    (usage_monitor.MIN_W, usage_monitor.MIN_H),
                    (usage_monitor.MAX_W, usage_monitor.MAX_H),
                    w.logical_edges_at,
                ),
                [],
            )

            # Hover cursor updates for corners and edges.
            w.mouseMoveEvent(
                QtGui.QMouseEvent(
                    QtCore.QEvent.MouseMove,
                    QtCore.QPointF(2, 2),
                    QtCore.QPointF(202, 202),
                    QtCore.Qt.NoButton,
                    QtCore.Qt.NoButton,
                    QtCore.Qt.NoModifier,
                )
            )
            self.assertEqual(w.cursor().shape(), cursor_for_edges("LT"))

            # Test all 8 edge/corner resize directions.
            cases = [
                ("L", (2, 250), (-30, 0), (170, 200, 390, 500)),
                ("R", (358, 250), (40, 0), (200, 200, 400, 500)),
                ("T", (180, 2), (0, -30), (200, 170, 360, 530)),
                ("B", (180, 498), (0, 50), (200, 200, 360, 550)),
                ("LT", (2, 2), (-20, -20), (180, 180, 380, 520)),
                ("RT", (358, 2), (20, -20), (200, 180, 380, 520)),
                ("LB", (2, 498), (-20, 20), (180, 200, 380, 520)),
                ("RB", (358, 498), (20, 20), (200, 200, 380, 520)),
            ]
            for name, (lx, ly), (dx, dy), expected in cases:
                with self.subTest(edge=name):
                    w._pos = (200, 200)
                    w._w, w._height = 360, 500
                    w.setFixedSize(360, 500)
                    w.move(200, 200)
                    save_cfg.reset_mock()
                    fake_lock.reset_mock()
                    self._resize_drag(w, lx, ly, dx, dy)
                    self.assertEqual((w._pos[0], w._pos[1], w._w, w._height), expected)
                    self.assertEqual(
                        (w.config["x"], w.config["y"], w.config["w"], w.config["h"]),
                        expected,
                    )
                    save_cfg.assert_called()
                    fake_lock.begin_local_edit.assert_called_once()
                    fake_lock.end_local_edit.assert_called_once()
                    fake_lock.sync_widget_geometry.assert_called_once()

            # Clamp to MIN_W..MAX_W and MIN_H..MAX_H.
            w._pos = (200, 200)
            w._w, w._height = 360, 500
            w.setFixedSize(360, 500)
            w.move(200, 200)
            self._resize_drag(w, 358, 498, -500, -500)
            self.assertEqual((w._w, w._height), (usage_monitor.MIN_W, usage_monitor.MIN_H))
            self._resize_drag(w, w._w - 2, w._height - 2, 1000, 1000)
            self.assertEqual((w._w, w._height), (usage_monitor.MAX_W, usage_monitor.MAX_H))

            # hideEvent cancels an active resize and releases the lease.
            fake_lock.reset_mock()
            w.mousePressEvent(
                self._mouse_event(QtCore.QEvent.MouseButtonPress, 2, 2, 202, 202)
            )
            self.assertTrue(w._edit_lease_active)
            w.hideEvent(QtGui.QHideEvent())
            self.assertEqual(w._resize_edges, "")
            self.assertFalse(w._edit_lease_active)
            fake_lock.end_local_edit.assert_called_once()

        # Linux allows 8-direction resize even when locked=True (if drag_on_desktop=True).
        with mock.patch.object(usage_monitor, "save_config") as save_cfg, \
                mock.patch.object(usage_monitor, "IS_WINDOWS", False):
            cfg = dict(STATE)
            cfg.update({"locked": True, "drag_on_desktop": True, "x": 100, "y": 100, "w": 360, "h": 500})
            wl = usage_monitor.UsageMonitorWidget(cfg, initial_rows=[], layout_lock=mock.Mock())
            self.addCleanup(wl.close)
            self._resize_drag(wl, 358, 498, 40, 30)
            self.assertEqual((wl._w, wl._height), (400, 530))
            self._resize_drag(wl, 2, 2, -20, -10)
            self.assertEqual((wl._pos[0], wl._pos[1], wl._w, wl._height), (80, 90, 420, 540))
            save_cfg.assert_called()

    def test_spec_and_banned_paths(self) -> None:
        from widget_core.registry import usage_monitor_spec, validate_widget_spec

        spec = usage_monitor_spec(usage_monitor.STATE_PATH)
        validate_widget_spec(spec)
        self.assertTrue(spec.pinned_restart)
        self.assertEqual(spec.executable_name, "UsageMonitor.exe")

        banned = ("C:\\Users\\", "D:\\", "C:\\AI_Work")
        for filename in ("usage_monitor.py", "provider_config.py", "settings_window.py"):
            src = (ROOT_DIR / filename).read_text(encoding="utf-8")
            for token in banned:
                self.assertNotIn(token, src, f"Found banned path {token!r} in {filename}")

    def test_provider_config_strips_secrets_everywhere_and_protects_bom_future_version(self) -> None:
        import tempfile
        import provider_config

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            raw = {
                "version": 2,
                "poll_minutes": 5,
                "api_key": "top-secret-1",
                "secret": "top-secret-2",
                "token": "top-secret-3",
                "password": "top-secret-4",
                "access_token": "top-secret-5",
                "unknown_safe": {"keep": True, "API_KEY": "nested-secret", "token": "nested-tok"},
                "providers": [
                    {
                        "instance_id": "aaaa1111",
                        "kind": "custom_json",
                        "label": "Demo",
                        "enabled": True,
                        "token": "entry-top-secret",
                        "extra_meta": {"ok": 1, "password": "entry-nested-secret"},
                        "settings": {"url": "http://127.0.0.1:9/u", "access_token": "settings-secret"},
                    }
                ],
            }
            cfg_path.write_text(json.dumps(raw), encoding="utf-8-sig")
            loaded = provider_config.load_config(cfg_path)
            provider_config.save_config(loaded, cfg_path)
            dumped = cfg_path.read_text(encoding="utf-8")
            for leaked in (
                "top-secret-",
                "nested-secret",
                "nested-tok",
                "entry-top-secret",
                "entry-nested-secret",
                "settings-secret",
            ):
                self.assertNotIn(leaked, dumped)
            reloaded = provider_config.load_config(cfg_path)
            self.assertEqual(reloaded["unknown_safe"], {"keep": True})
            self.assertEqual(reloaded["providers"][0]["extra_meta"], {"ok": 1})

            # BOM-prefixed version-99 file MUST be refused on save (never downgraded/overwritten).
            future = Path(td) / "future.json"
            future.write_text(json.dumps({"version": 99, "future_field": "stay"}), encoding="utf-8-sig")
            with self.assertRaises(ValueError):
                provider_config.save_config(provider_config.default_config(), future)
            self.assertIn('"version": 99', future.read_text(encoding="utf-8-sig"))

    def test_resize_and_drag_sync_before_releasing_lease(self) -> None:
        events: list[str] = []
        fake_lock = mock.Mock(
            begin_local_edit=lambda _k: events.append("begin"),
            sync_widget_geometry=lambda *_a: events.append("sync"),
            end_local_edit=lambda _k: events.append("end"),
        )
        cfg = dict(STATE)
        cfg.update({"locked": False, "x": 200, "y": 200, "w": 360, "h": 500})
        with mock.patch.object(usage_monitor, "save_config"):
            w = usage_monitor.UsageMonitorWidget(cfg, initial_rows=[], layout_lock=fake_lock)
            self.addCleanup(w.close)
            self._resize_drag(w, 358, 498, 20, 20)
        self.assertEqual(events, ["begin", "sync", "end"])

    def test_cancelled_pinned_resize_stops_timer_and_set_locked_syncs_before_release(self) -> None:
        events: list[str] = []
        fake_lock = mock.Mock(
            begin_local_edit=lambda _k: events.append("begin"),
            sync_widget_geometry=lambda *_a: events.append("sync"),
            end_local_edit=lambda _k: events.append("end"),
        )
        cfg = dict(STATE)
        cfg.update({"locked": False, "x": 200, "y": 200, "w": 360, "h": 500})
        with mock.patch.object(usage_monitor, "save_config"):
            w = usage_monitor.UsageMonitorWidget(cfg, initial_rows=[], layout_lock=fake_lock)
            self.addCleanup(w.close)
            with mock.patch.object(w, "resize_physical") as resize_mock:
                w.queue_resize(0, 0, 500, 500, "RB")
                self.assertTrue(w._resize_timer.isActive())
                self.assertIsNotNone(w._pending_resize)
                w.cancel_interaction()
                self.assertFalse(w._resize_timer.isActive())
                self.assertIsNone(w._pending_resize)
                w._apply_pending_resize()
                resize_mock.assert_not_called()

            events.clear()
            w._edit_lease_active = False
            w._acquire_edit_lease()
            self.assertEqual(events, ["begin"])
            with mock.patch.object(usage_monitor, "save_config", side_effect=lambda _c: events.append("save")), \
                    mock.patch.object(usage_monitor, "IS_WINDOWS", False):
                w.set_locked(True)
            self.assertEqual(events, ["begin", "save", "sync", "end"])

            # Visible Windows relock: start from unlocked Move-mode flags so setWindowFlags
            # genuinely triggers synchronous hideEvent; lease must NOT release early.
            events.clear()
            w.setWindowFlags(
                usage_monitor.Qt.FramelessWindowHint
                | usage_monitor.Qt.Tool
                | usage_monitor.Qt.WindowStaysOnTopHint
            )
            w.show()
            QtWidgets.QApplication.processEvents()
            orig_hide = w.hideEvent

            def _tracked_hide(ev):
                events.append("hide")
                orig_hide(ev)

            w._edit_lease_active = False
            w._acquire_edit_lease()
            self.assertEqual(events, ["begin"])
            with mock.patch.object(w, "hideEvent", side_effect=_tracked_hide), \
                    mock.patch.object(usage_monitor, "save_config", side_effect=lambda _c: events.append("save")), \
                    mock.patch.object(w, "pin_to_desktop", side_effect=lambda: events.append("pin")), \
                    mock.patch.object(usage_monitor, "IS_WINDOWS", True):
                w.set_locked(True)
            self.assertEqual(events, ["begin", "save", "hide", "pin", "sync", "end"])
            self.assertFalse(getattr(w, "_in_lock_transition", False))


if __name__ == "__main__":
    unittest.main()
