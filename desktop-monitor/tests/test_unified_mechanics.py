"""Integration checks for the monitor's shared mechanics."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import support
from PySide6 import QtCore, QtGui
dm = support.import_monitor()
from widget_core.contract import validate_menu_contract


class UnifiedMechanicsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = support.qapp()

    def setUp(self):
        self.widget = dm.MonitorWidget(dict(dm.DEFAULT_CONFIG))
        self.addCleanup(self.widget.close)

    def test_menu_contract_and_dynamic_actions(self):
        menu = dm.build_card_menu(self.widget)
        self.assertEqual(validate_menu_contract(menu), [])
        actions = {a.text(): a for a in menu.actions()}
        self.assertIn("Show disk I/O", actions)
        self.assertIn("Record stats every 30 min", actions)
        feed = actions["Open status feed"]
        self.widget.menu_handles.sync()
        self.assertFalse(feed.isVisible())
        self.widget.config["feed_path"] = "feed.log"
        self.widget.menu_handles.sync()
        self.assertTrue(feed.isVisible())

    def test_right_click_disk_and_body_both_lock_states(self):
        for locked in (False, True):
            self.widget.config["locked"] = locked
            with mock.patch.object(self.widget, "disk_at", side_effect=["C:", None]), \
                 mock.patch.object(self.widget, "show_disk_menu") as disk, \
                 mock.patch.object(self.widget, "show_card_menu") as menu:
                for _ in range(2):
                    event = QtGui.QMouseEvent(QtCore.QEvent.MouseButtonPress, QtCore.QPointF(25, 25),
                        QtCore.QPointF(25, 25), QtCore.Qt.RightButton, QtCore.Qt.RightButton,
                        QtCore.Qt.NoModifier)
                    self.widget.mousePressEvent(event)
                disk.assert_called_once_with("C:")
                menu.assert_called_once()

    def test_shared_hook_dispatch(self):
        with mock.patch.object(self.widget, "disk_at", side_effect=["C:", None]), \
             mock.patch.object(self.widget, "show_disk_menu") as disk, \
             mock.patch.object(self.widget, "show_card_menu") as menu:
            hook = dm.build_desktop_hook(self.widget)
            rect = mock.Mock(left=0, top=0, right=400, bottom=500)
            with mock.patch.object(hook, "_card_rect", return_value=rect):
                hook._dispatch_right_click(30, 30)
                hook._dispatch_right_click(30, 30)
            disk.assert_called_once_with("C:")
            menu.assert_called_once()

    def test_eight_edges_and_bounds(self):
        w, h = self.widget._w, self.widget._height
        for x, y, expected in ((0, 0, "LT"), (w // 2, 0, "T"), (w-1, 0, "RT"),
                               (0, h // 2, "L"), (w-1, h // 2, "R"),
                               (0, h-1, "LB"), (w // 2, h-1, "B"), (w-1, h-1, "RB")):
            self.assertEqual(self.widget.edges_at(x, y, w, h), expected)
        self.widget.resize_physical(0, 0, 1, 1, "RB")
        self.assertEqual(self.widget._w, dm.MIN_W)
        self.assertEqual(self.widget._height, self.widget._min_h)
        self.widget.resize_physical(0, 0, 10000, 10000, "RB")
        self.assertEqual(self.widget._w, dm.MAX_W)
        self.assertGreater(self.widget._extra, 0)

    def test_mouse_resize_all_directions_in_move_mode(self):
        for linux in (False, True):
            for fx, fy in ((0, 0), (0.5, 0), (1, 0), (0, 0.5), (1, 0.5),
                           (0, 1), (0.5, 1), (1, 1)):
                widget = dm.MonitorWidget(dict(dm.DEFAULT_CONFIG, locked=False))
                widget.layout_lock = mock.Mock()
                x, y = round((widget.width() - 1) * fx), round((widget.height() - 1) * fy)
                local = QtCore.QPointF(x, y)
                global_pos = QtCore.QPointF(widget._pos[0] + x, widget._pos[1] + y)
                def event(kind, position, button, buttons):
                    return QtGui.QMouseEvent(kind, local, position, button, buttons, QtCore.Qt.NoModifier)
                with mock.patch.object(dm, "IS_LINUX", linux), mock.patch.object(dm, "wayland_session", return_value=False), \
                     mock.patch.object(dm, "save_config"):
                    widget.mousePressEvent(event(QtCore.QEvent.MouseButtonPress, global_pos, QtCore.Qt.LeftButton, QtCore.Qt.LeftButton))
                    self.assertIsNotNone(widget._resize_start)
                    delta = QtCore.QPointF(-40 if fx == 0 else 40, -40 if fy == 0 else 40)
                    widget.mouseMoveEvent(event(QtCore.QEvent.MouseMove, global_pos + delta, QtCore.Qt.NoButton, QtCore.Qt.LeftButton))
                    widget.mouseReleaseEvent(event(QtCore.QEvent.MouseButtonRelease, global_pos + delta, QtCore.Qt.LeftButton, QtCore.Qt.NoButton))
                    self.assertGreaterEqual(widget._w, dm.MIN_W)
                    self.assertLessEqual(widget._w, dm.MAX_W)
                    self.assertGreaterEqual(widget._height, widget._min_h)
                    expected_key = widget._lock_key()
                    self.assertIn(
                        expected_key,
                        (
                            "desktopmonitor.exe|desktop monitor",
                            "python.exe|desktop monitor",
                            "pythonw.exe|desktop monitor",
                        ),
                    )
                    widget.layout_lock.begin_local_edit.assert_called_once_with(expected_key)
                    widget.layout_lock.sync_widget_geometry.assert_called_once_with(
                        expected_key, *widget._pos, widget._w, widget._height
                    )
                    widget.layout_lock.end_local_edit.assert_called_once_with(expected_key)
                widget.close()

    def test_unknown_config_keys_survive(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(dm, "CONFIG_PATH", Path(tmp) / "config.json"):
            dm.CONFIG_PATH.write_text(json.dumps({"future_key": {"a": 1}, "feed_path": "abc"}), encoding="utf-8-sig")
            config = dm.load_config()
            dm.save_config(config)
            self.assertEqual(json.loads(dm.CONFIG_PATH.read_text(encoding="utf-8"))["future_key"], {"a": 1})

    def test_settings_tabs_and_unavailable_controller(self):
        import settings_dialog
        with mock.patch("widget_core.settings_shell.LayoutLockClient") as client:
            status = client.return_value.status.return_value
            status.available = False
            status.locked = False
            status.profile_exists = False
            status.summary_text.return_value = "Unavailable"
            dialog = settings_dialog.SettingsDialog(dict(dm.DEFAULT_CONFIG), [])
        self.assertEqual([dialog.tabs.tabText(i) for i in range(dialog.tabs.count())],
                         ["Monitor", "Appearance", "Layout & Startup"])
        self.assertIn("Unavailable", dialog.behavior.global_status_label.text())
        self.assertFalse(dialog.behavior.save_lock_btn.isEnabled())
        dialog.close()
