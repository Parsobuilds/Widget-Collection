"""
Tests for To-Do List Widget & Frosted-Glass Card Theme
=====================================================
Verifies theme constants, glass math, manager operations, widget setup, the per-user
data paths, the first-run state, the shared-background fallback and window snapping.
Every test runs inside the temporary sandbox from sandbox_env.py.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

# Must come first: points APPDATA at a temporary folder and Qt at its offscreen platform.
import sandbox_env  # noqa: F401

from PySide6 import QtWidgets, QtCore
from PySide6.QtCore import Qt, QPoint, QPointF
from PySide6.QtGui import QImage, QMouseEvent

import glass_theme
import paths
import setup_startup
import snap_widgets
import todo_settings_dialog
import todo_widget
from todo_manager import TodoListManager, TodoItem
import widget_core.contract
import widget_core.layout_lock
import widget_core.registry

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class GlassThemeTests(unittest.TestCase):
    """Verifies frosted glass calculations and color recipes."""

    def test_opacity_fraction_normalization(self) -> None:
        self.assertAlmostEqual(glass_theme.opacity_fraction(0.5), 0.5)
        self.assertAlmostEqual(glass_theme.opacity_fraction(50), 0.5)
        self.assertAlmostEqual(glass_theme.opacity_fraction("35"), 0.35)
        # Clamped bounds
        self.assertAlmostEqual(glass_theme.opacity_fraction(0.05), 0.2)
        self.assertAlmostEqual(glass_theme.opacity_fraction(150), 1.0)
        # Invalid fallback
        self.assertAlmostEqual(glass_theme.opacity_fraction("invalid"), glass_theme.DEFAULT_TINT_OPACITY)

    def test_card_body_rect_and_path(self) -> None:
        rect = glass_theme.card_body_rect(380, 520)
        self.assertEqual(rect.x(), glass_theme.GLOW + 0.5)
        self.assertEqual(rect.y(), glass_theme.GLOW + 0.5)
        self.assertEqual(rect.width(), 380 - 2 * glass_theme.GLOW - 1)
        self.assertEqual(rect.height(), 520 - 2 * glass_theme.GLOW - 1)

        path = glass_theme.card_path(380, 520)
        self.assertFalse(path.isEmpty())

    def test_tone_curve_lengths(self) -> None:
        self.assertEqual(len(glass_theme.TONE_CURVE), 256)
        self.assertGreater(glass_theme.TONE_CURVE[-1], 0)
        self.assertLessEqual(glass_theme.TONE_CURVE[-1], 255)


class TodoManagerTests(unittest.TestCase):
    """Verifies item reading, parsing, saving, and toggle actions."""

    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile("w+", delete=False, encoding="utf-8")
        self.tmp.write("TO DO LIST\n==========\n\n[ ] 1. Buy milk   (added 2026-11-12)\n\n\n[X] 2. Call dentist   (added 2026-11-10)\n\n\nNotes line\n")
        self.tmp.close()
        # Keep the backup beside the temp file, never in the app's data folder.
        self.mgr = TodoListManager(file_path=self.tmp.name, backup_path=self.tmp.name + ".bak")

    def tearDown(self) -> None:
        if os.path.exists(self.tmp.name):
            os.remove(self.tmp.name)
        if os.path.exists(self.mgr.backup_path):
            os.remove(self.mgr.backup_path)

    def test_read_items(self) -> None:
        items, trailing = self.mgr.read_items()
        self.assertEqual(len(items), 2)
        self.assertFalse(items[0].is_done)
        self.assertTrue(items[1].is_done)
        self.assertIn("Notes line", trailing)

    def test_add_and_renumber(self) -> None:
        self.mgr.add_item("Test new item")
        items, _ = self.mgr.read_items()
        self.assertEqual(len(items), 3)
        self.assertEqual(items[2].index, 3)
        self.assertIn("Test new item", items[2].text)

    def test_clear_done(self) -> None:
        self.mgr.clear_done()
        items, _ = self.mgr.read_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].index, 1)
        self.assertEqual(items[0].text, "Buy milk")


class TodoReorderTests(unittest.TestCase):
    """Verifies drag-to-reorder slot maths and renumbering."""

    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile("w+", delete=False, encoding="utf-8")
        self.tmp.close()
        # Keep the backup beside the temp file, never in the app's data folder.
        self.mgr = TodoListManager(file_path=self.tmp.name, backup_path=self.tmp.name + ".bak")
        self._write(["Alpha", "Bravo", "Charlie", "Delta"])

    def tearDown(self) -> None:
        if os.path.exists(self.tmp.name):
            os.remove(self.tmp.name)
        if os.path.exists(self.mgr.backup_path):
            os.remove(self.mgr.backup_path)

    def _write(self, texts: list[str]) -> None:
        """Replaces the file with the given task texts."""
        items = [TodoItem(index=i, text=text) for i, text in enumerate(texts, start=1)]
        self.mgr.save_items(items)

    def _texts(self) -> list[str]:
        items, _ = self.mgr.read_items()
        return [item.text for item in items]

    def test_drag_bottom_to_top(self) -> None:
        self.assertTrue(self.mgr.move_item(4, 0))
        self.assertEqual(self._texts(), ["Delta", "Alpha", "Bravo", "Charlie"])

    def test_drag_top_to_bottom(self) -> None:
        self.assertTrue(self.mgr.move_item(1, 4))
        self.assertEqual(self._texts(), ["Bravo", "Charlie", "Delta", "Alpha"])

    def test_drag_middle_down_uses_post_removal_slot(self) -> None:
        self.assertTrue(self.mgr.move_item(2, 3))
        self.assertEqual(self._texts(), ["Alpha", "Charlie", "Bravo", "Delta"])

    def test_renumbers_after_move(self) -> None:
        self.mgr.move_item(4, 1)
        items, _ = self.mgr.read_items()
        self.assertEqual([item.index for item in items], [1, 2, 3, 4])

    def test_drop_in_place_is_noop(self) -> None:
        before = self.mgr.read_items()
        self.assertFalse(self.mgr.move_item(2, 1))
        self.assertFalse(self.mgr.move_item(2, 2))
        after = self.mgr.read_items()
        self.assertEqual([i.text for i in before[0]], [i.text for i in after[0]])


class PathTests(unittest.TestCase):
    """Verifies the per-user data folders sit under %APPDATA%\\DesktopWidgets\\TodoWidget."""

    def test_data_paths_are_under_the_app_folder(self) -> None:
        # Windows keeps its data under %APPDATA%; Linux under $XDG_CONFIG_HOME.
        appdata = os.environ["XDG_CONFIG_HOME" if sys.platform.startswith("linux") else "APPDATA"]
        expected = os.path.join(appdata, "DesktopWidgets", "TodoWidget")
        self.assertEqual(paths.data_dir(), expected)
        self.assertTrue(os.path.isdir(expected))
        self.assertEqual(paths.todo_file(), os.path.join(expected, "todo", "To Do List.txt"))
        self.assertTrue(os.path.isdir(os.path.dirname(paths.todo_file())))
        self.assertEqual(paths.goals_file(), os.path.join(expected, "Goals.json"))
        self.assertEqual(paths.backup_file(), os.path.join(expected, "To Do List.txt.bak"))
        self.assertEqual(paths.goals_backup_file(), os.path.join(expected, "Goals.json.bak"))
        self.assertEqual(paths.config_file(), os.path.join(expected, "widget_config.json"))
        self.assertEqual(
            paths.widget_background_file(), os.path.join(appdata, "DesktopWidgets", "widget_background.json")
        )

    def test_suite_names(self) -> None:
        self.assertEqual(paths.INSTANCE_KEY, "DesktopWidgets.TodoWidget")
        self.assertEqual(paths.RUN_VALUE_NAME, "DesktopWidgets.TodoWidget")
        self.assertEqual(todo_widget.WINDOW_TITLE, "To-Do Widget")


class FirstRunTests(unittest.TestCase):
    """A brand-new profile gets the example tasks and an empty Goals tab."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="todo_widget_firstrun_")
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.todo_path = os.path.join(self.tmp_dir, "todo", "To Do List.txt")
        self.goals_path = os.path.join(self.tmp_dir, "Goals.json")

    def test_seed_copies_the_example_list_once(self) -> None:
        todo_widget.seed_first_run_files(self.todo_path)
        items, trailing = TodoListManager(self.todo_path, self.todo_path + ".bak").read_items()
        self.assertEqual(len(items), 3)
        self.assertTrue(all(not item.is_done for item in items))
        self.assertEqual(trailing, [])
        # A second call must never overwrite what the user has since changed.
        TodoListManager(self.todo_path, self.todo_path + ".bak").add_item("My own task")
        todo_widget.seed_first_run_files(self.todo_path)
        items, _ = TodoListManager(self.todo_path, self.todo_path + ".bak").read_items()
        self.assertEqual(len(items), 4)

    def test_fresh_profile_has_empty_goals(self) -> None:
        todo_widget.seed_first_run_files(self.todo_path)
        widget = todo_widget.DesktopTodoWidget(
            self.todo_path, self.goals_path, os.path.join(self.tmp_dir, "widget_config.json")
        )
        self.addCleanup(widget.deleteLater)
        self.assertEqual(widget.goals_manager.load_goals(), [])
        self.assertFalse(os.path.exists(self.goals_path))
        self.assertEqual(widget.lbl_stats.text(), "3 open / 3 total")

    def test_selftest_writes_both_pictures(self) -> None:
        widget = todo_widget.DesktopTodoWidget(
            self.todo_path, self.goals_path, os.path.join(self.tmp_dir, "widget_config.json")
        )
        self.addCleanup(widget.deleteLater)
        self.assertEqual(todo_widget.run_selftest(widget), 0)
        self.assertTrue(os.path.getsize(os.path.join(paths.data_dir(), "selftest_card.png")) > 0)
        self.assertTrue(os.path.getsize(os.path.join(paths.data_dir(), "selftest_card_goals.png")) > 0)


class LinuxBehaviourTests(unittest.TestCase):
    """Linux paths, autostart file and single-instance lock.

    These run on every platform: ``sys.platform`` and the environment are patched, and every
    file goes to a temporary folder.
    """

    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="todo_widget_linux_")
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.config_home = os.path.join(self.tmp_dir, "config")
        self.runtime_dir = os.path.join(self.tmp_dir, "runtime")
        os.makedirs(self.runtime_dir)
        patches = [
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.config_home, "XDG_RUNTIME_DIR": self.runtime_dir}),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    # --- paths ---------------------------------------------------------------------------
    def test_data_and_background_paths_follow_xdg_config_home(self) -> None:
        self.assertEqual(paths.data_dir(), os.path.join(self.config_home, "DesktopWidgets", "TodoWidget"))
        self.assertTrue(os.path.isdir(paths.data_dir()))
        self.assertEqual(
            paths.widget_background_file(), os.path.join(self.config_home, "DesktopWidgets", "widget_background.json")
        )

    def test_config_home_defaults_to_dot_config_in_home(self) -> None:
        home = os.path.join(self.tmp_dir, "home")
        with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
            os.environ.pop("XDG_CONFIG_HOME")
            self.assertEqual(paths.appdata_dir(), os.path.join(home, ".config"))

    def test_lock_file_uses_runtime_dir_and_falls_back_to_data_dir(self) -> None:
        self.assertEqual(paths.lock_file(), os.path.join(self.runtime_dir, "desktopwidgets-todo.lock"))
        os.environ.pop("XDG_RUNTIME_DIR")
        self.assertEqual(paths.lock_file(), os.path.join(paths.data_dir(), "desktopwidgets-todo.lock"))

    # --- autostart -----------------------------------------------------------------------
    def test_autostart_file_is_written_and_removed(self) -> None:
        target = os.path.join(self.config_home, "autostart", "desktopwidgets-todo.desktop")
        self.assertEqual(paths.autostart_file(), target)
        self.assertFalse(todo_widget.is_startup_enabled())
        self.assertTrue(todo_widget.set_startup_enabled(True))
        self.assertTrue(os.path.isfile(target))
        self.assertTrue(todo_widget.is_startup_enabled())
        with open(target, encoding="utf-8") as handle:
            text = handle.read()
        self.assertTrue(text.startswith("[Desktop Entry]\n"))
        self.assertIn("Type=Application\n", text)
        self.assertIn("Exec=" + setup_startup._quote_exec_arg(sys.executable), text)
        self.assertTrue(todo_widget.set_startup_enabled(False))
        self.assertFalse(os.path.exists(target))
        self.assertTrue(todo_widget.set_startup_enabled(False))  # removing twice is fine

    def test_setup_startup_script_adds_and_removes_the_file(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):  # the script prints a status line
            self.assertEqual(setup_startup.main([]), 0)
            self.assertTrue(os.path.isfile(paths.autostart_file()))
            self.assertEqual(setup_startup.main(["--remove"]), 0)
        self.assertFalse(os.path.exists(paths.autostart_file()))

    def test_exec_arguments_are_quoted(self) -> None:
        self.assertEqual(setup_startup._quote_exec_arg("/opt/my app/run"), '"/opt/my app/run"')
        self.assertEqual(setup_startup._quote_exec_arg('a"b$c%d'), '"a\\"b\\$c%%d"')

    def test_frozen_exec_line_is_just_the_binary(self) -> None:
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertEqual(setup_startup.linux_exec_line(), setup_startup._quote_exec_arg(sys.executable))

    # --- single instance -----------------------------------------------------------------
    def test_second_copy_cannot_take_the_lock(self) -> None:
        """With a stand-in for ``fcntl`` (which Windows lacks) the first caller wins, the second loses."""
        held: list[bool] = []

        def fake_flock(_fileno: int, _operation: int) -> None:
            if held:
                raise BlockingIOError("locked")
            held.append(True)

        fake_fcntl = mock.Mock(flock=fake_flock, LOCK_EX=2, LOCK_NB=4)
        with mock.patch.dict(sys.modules, {"fcntl": fake_fcntl}):
            self.addCleanup(setattr, todo_widget, "_single_instance_lock", None)
            self.assertTrue(todo_widget.acquire_linux_lock())
            first = todo_widget._single_instance_lock
            self.assertFalse(todo_widget.acquire_linux_lock())
            first.close()
        self.assertTrue(os.path.isfile(paths.lock_file()))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs the real fcntl.flock")
    def test_real_flock_blocks_a_second_holder(self) -> None:
        self.addCleanup(setattr, todo_widget, "_single_instance_lock", None)
        self.assertTrue(todo_widget.acquire_linux_lock())
        first = todo_widget._single_instance_lock
        self.assertFalse(todo_widget.acquire_linux_lock())
        first.close()  # closing the file frees the lock
        self.assertTrue(todo_widget.acquire_linux_lock())
        todo_widget._single_instance_lock.close()

    # --- the card without a tray ---------------------------------------------------------
    def test_menu_is_reachable_without_a_tray(self) -> None:
        todo_path = os.path.join(self.tmp_dir, "todo", "To Do List.txt")
        with mock.patch.object(QtWidgets.QSystemTrayIcon, "isSystemTrayAvailable", return_value=False):
            widget = todo_widget.DesktopTodoWidget(
                todo_path, os.path.join(self.tmp_dir, "Goals.json"), os.path.join(self.tmp_dir, "widget_config.json")
            )
        self.addCleanup(widget.deleteLater)
        self.assertIsNone(widget.tray)
        self.assertIsNotNone(widget.tray_menu)
        self.assertEqual(widget.act_startup.text(), "Start when I sign in")
        self.assertEqual(widget.lbl_stats.text().split()[0], "0")  # empty first run

    def test_snapping_is_a_quiet_no_op(self) -> None:
        # IS_WINDOWS is read when the module loads, so patching sys.platform is not
        # enough: without this, a Windows test run snaps the real cards on screen.
        with mock.patch.object(snap_widgets, "IS_WINDOWS", False):
            self.assertFalse(snap_widgets.snap_widget_to_edge())


class SharedBackgroundTests(unittest.TestCase):
    """The shared background file is read and written; the legacy file is only ever read."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="todo_widget_bg_")
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.new_path = os.path.join(self.tmp_dir, "DesktopWidgets", "widget_background.json")
        self.legacy_path = os.path.join(self.tmp_dir, "OldFolder", "widget_background.json")
        os.makedirs(os.path.dirname(self.legacy_path))
        # A real (tiny) picture, because the loader only accepts an existing image file.
        self.image_path = os.path.join(self.tmp_dir, "picture.png")
        image = QImage(4, 4, QImage.Format.Format_RGB32)
        image.fill(0x336699)
        self.assertTrue(image.save(self.image_path))
        with open(self.legacy_path, "w", encoding="utf-8") as handle:
            json.dump({"image_path": self.image_path, "blur_radius": 11.0}, handle)

    def test_legacy_file_is_read_when_the_new_one_is_missing(self) -> None:
        settings = glass_theme.load_widget_bg_config(self.new_path, self.legacy_path)
        self.assertIsNotNone(settings)
        self.assertEqual(settings.image_path, self.image_path)
        self.assertEqual(settings.blur_radius, 11.0)

    def test_saving_writes_only_the_new_file(self) -> None:
        with open(self.legacy_path, "rb") as handle:
            legacy_before = handle.read()
        data = glass_theme.save_widget_bg_config({"brightness": 0.7}, self.new_path, self.legacy_path)
        self.assertTrue(os.path.isfile(self.new_path))
        self.assertEqual(data["brightness"], 0.7)
        self.assertEqual(data["blur_radius"], 11.0)  # carried over from the legacy file
        with open(self.legacy_path, "rb") as handle:
            self.assertEqual(handle.read(), legacy_before)  # legacy file untouched

    def test_new_file_wins_once_it_exists(self) -> None:
        glass_theme.save_widget_bg_config({"blur_radius": 3.0}, self.new_path, self.legacy_path)
        settings = glass_theme.load_widget_bg_config(self.new_path, self.legacy_path)
        self.assertEqual(settings.blur_radius, 3.0)

    def test_no_files_means_no_custom_background(self) -> None:
        missing = os.path.join(self.tmp_dir, "nothing", "widget_background.json")
        self.assertIsNone(glass_theme.load_widget_bg_config(missing, missing + ".legacy"))

    def test_default_locations_live_in_the_sandbox(self) -> None:
        sandbox = os.environ["TODOWIDGET_TEST_SANDBOX"]
        self.assertTrue(glass_theme.WIDGET_BG_CONFIG_PATH.startswith(sandbox))
        if sys.platform.startswith("linux"):
            self.assertIsNone(glass_theme.LEGACY_BG_CONFIG_PATH)  # no legacy fallback on Linux
        else:
            self.assertTrue(glass_theme.LEGACY_BG_CONFIG_PATH.startswith(sandbox))
            self.assertNotEqual(glass_theme.WIDGET_BG_CONFIG_PATH, glass_theme.LEGACY_BG_CONFIG_PATH)


class SnapLayoutTests(unittest.TestCase):
    """The snap layout is plain arithmetic on the screen's work area."""

    def test_cards_line_up_from_the_bottom_right(self) -> None:
        area = (0, 0, 1920, 1040)
        positions = snap_widgets.plan_row(area, [(320, 448), (320, 448), (300, 400)])
        gap = snap_widgets.GAP
        self.assertEqual(positions[0], (1920 - 320, 1040 - 448))
        self.assertEqual(positions[1], (1920 - 320 - gap - 320, 1040 - 448))
        self.assertEqual(positions[2], (positions[1][0] - gap - 300, 1040 - 400))

    def test_negative_coordinate_screens_and_tiny_areas_stay_inside(self) -> None:
        area = (-1080, 100, 0, 700)
        positions = snap_widgets.plan_row(area, [(320, 448), (320, 448), (320, 448), (320, 448)])
        for x, y in positions:
            self.assertGreaterEqual(x, -1080)
            self.assertGreaterEqual(y, 100)
        self.assertEqual(positions[0][0], -320)


class TodoWidgetImportTests(unittest.TestCase):
    """Verifies that todo_widget loads cleanly and defines its classes."""

    def test_widget_classes_available(self) -> None:
        import todo_widget
        self.assertTrue(hasattr(todo_widget, "DesktopTodoWidget"))
        self.assertTrue(hasattr(todo_widget, "TaskItemWidget"))
        self.assertTrue(hasattr(todo_widget, "PillButton"))


class TodoWidgetResizeTests(unittest.TestCase):
    """Verifies edge/corner resizing, mouse grab behavior, and header window dragging."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="todo_widget_resize_test_")
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.todo_path = os.path.join(self.tmp_dir, "To Do List.txt")
        self.goals_path = os.path.join(self.tmp_dir, "Goals.json")
        self.config_path = os.path.join(self.tmp_dir, "widget_config.json")

        with open(self.todo_path, "w", encoding="utf-8") as f:
            f.write("TO DO LIST\n==========\n\n[ ] 1. Test task\n")
        with open(self.goals_path, "w", encoding="utf-8") as f:
            f.write("[]")

        self.widget = todo_widget.DesktopTodoWidget(self.todo_path, self.goals_path, self.config_path)
        self.addCleanup(self.widget.deleteLater)
        self.widget.setGeometry(100, 100, 400, 500)
        self.widget.show()
        APP.processEvents()

    def _drag(self, start_pos: QPoint, end_pos: QPoint) -> None:
        """Simulates a complete mouse drag from start_pos to end_pos in widget coordinates."""
        start_glob = self.widget.mapToGlobal(start_pos)
        end_glob = self.widget.mapToGlobal(end_pos)

        press = QMouseEvent(
            QtCore.QEvent.Type.MouseButtonPress,
            QPointF(start_pos),
            QPointF(start_glob),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.widget.mousePressEvent(press)

        move = QMouseEvent(
            QtCore.QEvent.Type.MouseMove,
            QPointF(end_pos),
            QPointF(end_glob),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.widget.mouseMoveEvent(move)

        release = QMouseEvent(
            QtCore.QEvent.Type.MouseButtonRelease,
            QPointF(end_pos),
            QPointF(end_glob),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.widget.mouseReleaseEvent(release)
        APP.processEvents()

    def test_resize_right_edge_expands_width(self) -> None:
        """Dragging the right edge outward expands width while keeping (x, y) fixed."""
        start_geo = self.widget.geometry()
        w, h = start_geo.width(), start_geo.height()
        # Drag right edge outward by 50 px
        self._drag(QPoint(w - 10, h // 2), QPoint(w + 40, h // 2))
        new_geo = self.widget.geometry()
        self.assertEqual(new_geo.x(), start_geo.x())
        self.assertEqual(new_geo.y(), start_geo.y())
        self.assertEqual(new_geo.width(), w + 50)
        self.assertEqual(new_geo.height(), h)

    def test_resize_left_edge_on_visible_border(self) -> None:
        """Grabbing the visible card border on the left (x=15) resizes width and moves x."""
        start_geo = self.widget.geometry()
        w, h = start_geo.width(), start_geo.height()
        # x = 15 sits between GLOW (8 px) and EDGE_PAD (22 px), right on the visible glass border
        self._drag(QPoint(15, h // 2), QPoint(-35, h // 2))
        new_geo = self.widget.geometry()
        # Right edge must stay anchored: x + width must equal original start_geo.x() + w (500)
        self.assertEqual(new_geo.x() + new_geo.width(), start_geo.x() + w)
        self.assertEqual(new_geo.x(), start_geo.x() - 50)
        self.assertEqual(new_geo.width(), w + 50)
        self.assertEqual(new_geo.y(), start_geo.y())
        self.assertEqual(new_geo.height(), h)

    def test_resize_bottom_edge_expands_height(self) -> None:
        """Dragging the bottom edge downward expands height while keeping (x, y) fixed."""
        start_geo = self.widget.geometry()
        w, h = start_geo.width(), start_geo.height()
        self._drag(QPoint(w // 2, h - 15), QPoint(w // 2, h + 35))
        new_geo = self.widget.geometry()
        self.assertEqual(new_geo.x(), start_geo.x())
        self.assertEqual(new_geo.y(), start_geo.y())
        self.assertEqual(new_geo.width(), w)
        self.assertEqual(new_geo.height(), h + 50)

    def test_resize_top_edge_on_visible_border(self) -> None:
        """Dragging the top visible card border (y <= 8) expands height while bottom edge stays anchored."""
        start_geo = self.widget.geometry()
        w, h = start_geo.width(), start_geo.height()
        # Top card edge sits at y = 6..8
        self._drag(QPoint(w // 2, 6), QPoint(w // 2, -44))
        new_geo = self.widget.geometry()
        # Bottom edge must stay anchored: y + height must equal original start_geo.y() + h (600)
        self.assertEqual(new_geo.y() + new_geo.height(), start_geo.y() + h)
        self.assertEqual(new_geo.y(), start_geo.y() - 50)
        self.assertEqual(new_geo.height(), h + 50)
        self.assertEqual(new_geo.x(), start_geo.x())
        self.assertEqual(new_geo.width(), w)

    def test_resize_bottom_right_corner_grip(self) -> None:
        """Dragging the painted bottom-right corner grip marks (w - 18, h - 18) resizes diagonally."""
        start_geo = self.widget.geometry()
        w, h = start_geo.width(), start_geo.height()
        # Coordinates of the visible diagonal grip tick marks painted in paintEvent
        rx = w - glass_theme.EDGE_PAD + 4  # w - 18
        ry = h - glass_theme.EDGE_PAD + 4  # h - 18
        self._drag(QPoint(rx, ry), QPoint(rx + 40, ry + 30))
        new_geo = self.widget.geometry()
        self.assertEqual(new_geo.x(), start_geo.x())
        self.assertEqual(new_geo.y(), start_geo.y())
        self.assertEqual(new_geo.width(), w + 40)
        self.assertEqual(new_geo.height(), h + 30)

    def test_header_drag_moves_window_without_resizing(self) -> None:
        """Dragging anywhere inside the header bar (above pills, between pills, or on title) moves window."""
        start_geo = self.widget.geometry()
        w, h = start_geo.width(), start_geo.height()
        # Dragging at y = 15 (above pills in the header) moves the window
        self._drag(QPoint(w // 2, 15), QPoint(w // 2 + 30, 15 + 20))
        geo1 = self.widget.geometry()
        self.assertEqual(geo1.x(), start_geo.x() + 30)
        self.assertEqual(geo1.y(), start_geo.y() + 20)
        self.assertEqual(geo1.width(), w)
        self.assertEqual(geo1.height(), h)

        # Dragging at y = 42 (between pills) moves the window
        self._drag(QPoint(w // 2, 42), QPoint(w // 2 - 20, 42 - 10))
        geo2 = self.widget.geometry()
        self.assertEqual(geo2.x(), geo1.x() - 20)
        self.assertEqual(geo2.y(), geo1.y() - 10)
        self.assertEqual(geo2.width(), w)
        self.assertEqual(geo2.height(), h)

        # Dragging at y = 60 (title row) moves the window
        self._drag(QPoint(w // 2, 60), QPoint(w // 2 + 10, 60 + 15))
        geo3 = self.widget.geometry()
        self.assertEqual(geo3.x(), geo2.x() + 10)
        self.assertEqual(geo3.y(), geo2.y() + 15)
        self.assertEqual(geo3.width(), w)
        self.assertEqual(geo3.height(), h)

    def test_left_border_near_header_resizes_rather_than_moves(self) -> None:
        """Grabbing the left border at header height (x=15, y=42) triggers resize, not window move."""
        start_geo = self.widget.geometry()
        w, h = start_geo.width(), start_geo.height()
        # x = 15 is on the left edge band; even though y = 42 is in the header y-range,
        # edge resizing must take precedence over window dragging.
        self._drag(QPoint(15, 42), QPoint(-35, 42))
        new_geo = self.widget.geometry()
        self.assertEqual(new_geo.x(), start_geo.x() - 50)
        self.assertEqual(new_geo.width(), w + 50)
        self.assertEqual(new_geo.y(), start_geo.y())
        self.assertEqual(new_geo.height(), h)

    def test_scrollbar_area_is_not_intercepted_by_resize(self) -> None:
        """Hit test on the scrollbar (at w - 25) must not claim right edge resize."""
        w, h = self.widget.width(), self.widget.height()
        # Scrollbar sits at [w - 27, w - 22]
        left, right, top, bottom = self.widget._hit_test(QPoint(w - 25, h // 2))
        self.assertFalse(right, "Scrollbar area at w - 25 must not be intercepted by resize hit test")

    def test_mouse_grab_and_release_during_resize(self) -> None:
        """Widget grabs the mouse when resize begins and releases it when mouse is released."""
        w, h = self.widget.width(), self.widget.height()
        press_pos = QPoint(w - 10, h // 2)
        press = QMouseEvent(
            QtCore.QEvent.Type.MouseButtonPress,
            QPointF(press_pos),
            QPointF(self.widget.mapToGlobal(press_pos)),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.widget.mousePressEvent(press)
        self.assertIsNotNone(self.widget._resizing_edges)
        self.assertEqual(QtWidgets.QWidget.mouseGrabber(), self.widget)

        release = QMouseEvent(
            QtCore.QEvent.Type.MouseButtonRelease,
            QPointF(press_pos),
            QPointF(self.widget.mapToGlobal(press_pos)),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.widget.mouseReleaseEvent(release)
        self.assertIsNone(self.widget._resizing_edges)
        self.assertIsNone(QtWidgets.QWidget.mouseGrabber())


def _make_sample_goals_json() -> list[dict]:
    return [
        {
            "id": "g1",
            "title": "Goal One",
            "status": "active",
            "priority": 1,
            "created": "2026-01-01",
            "last_touched": "2026-12-20",
            "steps": [{"text": "Step 1", "done": False, "stuck": False, "notes": []}],
        }
    ]


class _WidgetTestBase(unittest.TestCase):
    """Creates an isolated DesktopTodoWidget inside a temp directory."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="todo_widget_unified_")
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.todo_path = os.path.join(self.tmp_dir, "To Do List.txt")
        self.goals_path = os.path.join(self.tmp_dir, "Goals.json")
        self.config_path = os.path.join(self.tmp_dir, "widget_config.json")
        with open(self.todo_path, "w", encoding="utf-8") as handle:
            handle.write("TO DO LIST\n==========\n\n[ ] 1. Test task\n")
        with open(self.goals_path, "w", encoding="utf-8") as handle:
            json.dump(_make_sample_goals_json(), handle)

    def _make_widget(self) -> todo_widget.DesktopTodoWidget:
        widget = todo_widget.DesktopTodoWidget(self.todo_path, self.goals_path, self.config_path)
        self.addCleanup(widget.deleteLater)
        widget.setGeometry(100, 100, 400, 500)
        widget.show()
        APP.processEvents()
        return widget


class TodoMenuAndContextTests(_WidgetTestBase):
    """Canonical menu contract, action handles, and card-wide right-click routing."""

    def test_canonical_menu_contract_windows_and_linux(self) -> None:
        with mock.patch.dict(os.environ, {"DESKTOP_LAYOUT_LOCK_DIR": ""}):
            widget = self._make_widget()
            self.assertEqual(widget_core.contract.validate_menu_contract(widget.tray_menu), [])
            self.assertIsNotNone(widget.menu_handles)
            self.assertIs(widget.act_top, widget.menu_handles.custom["always_on_top"])
            self.assertIs(widget.act_lock, widget.menu_handles.lock)
            self.assertIs(widget.act_move, widget.menu_handles.move)
            self.assertIs(widget.act_startup, widget.menu_handles.autostart)
            self.assertFalse(widget.menu_handles.rearrange.isEnabled())
            self.assertIn("Unavailable", widget.menu_handles.global_status.text())

            with mock.patch.object(sys, "platform", "linux"):
                linux_widget = self._make_widget()
                self.assertEqual(
                    widget_core.contract.validate_menu_contract(linux_widget.tray_menu), []
                )
                self.assertEqual(linux_widget.act_startup.text(), "Start when I sign in")

    def test_menu_actions_stay_synced_with_widget_state(self) -> None:
        widget = self._make_widget()
        self.assertTrue(widget.act_top.isChecked())
        widget.act_top.trigger()
        self.assertFalse(widget.is_always_on_top)
        self.assertFalse(widget.btn_pin.isActive())

        widget.act_lock.trigger()
        self.assertTrue(widget.is_locked)
        self.assertTrue(widget.act_lock.isChecked())
        self.assertFalse(widget.act_move.isChecked())

        widget.act_move.trigger()
        self.assertFalse(widget.is_locked)
        self.assertFalse(widget.act_lock.isChecked())
        self.assertTrue(widget.act_move.isChecked())

    def test_right_click_opens_tray_menu_locked_and_unlocked_except_line_edits(self) -> None:
        from PySide6.QtGui import QContextMenuEvent

        widget = self._make_widget()
        popup_calls: list[tuple] = []

        with mock.patch(
            "widget_core.menu.popup_card_menu",
            side_effect=lambda menu, pos: popup_calls.append((menu, pos)),
        ), mock.patch.object(QtWidgets.QMenu, "popup", return_value=None):
            for locked in (False, True):
                widget._toggle_locked(locked)
                widget.show_tab("tasks", save=False)
                APP.processEvents()
                task_row = widget.task_container.rows()[0]
                for name, target in (
                    ("card_body", widget),
                    ("footer_clear", widget.btn_clear),
                    ("task_row", task_row),
                ):
                    popup_calls.clear()
                    ev = QContextMenuEvent(
                        QContextMenuEvent.Reason.Mouse,
                        QPoint(5, 5),
                        target.mapToGlobal(QPoint(5, 5)),
                    )
                    QtWidgets.QApplication.sendEvent(target, ev)
                    self.assertTrue(ev.isAccepted(), f"{name} (locked={locked}) should accept")
                    self.assertEqual(
                        len(popup_calls),
                        1,
                        f"{name} (locked={locked}) should open tray_menu",
                    )
                    self.assertIs(popup_calls[0][0], widget.tray_menu)

                popup_calls.clear()
                edit_ev = QContextMenuEvent(
                    QContextMenuEvent.Reason.Mouse,
                    QPoint(5, 5),
                    widget.input_edit.mapToGlobal(QPoint(5, 5)),
                )
                QtWidgets.QApplication.sendEvent(widget.input_edit, edit_ev)
                self.assertEqual(popup_calls, [], f"input_edit (locked={locked}) keeps own menu")

                widget.show_tab("goals", save=False)
                APP.processEvents()
                goal_card = widget.goals_panel.cards[0]
                for name, target in (
                    ("goals_panel", widget.goals_panel),
                    ("goal_card", goal_card),
                ):
                    popup_calls.clear()
                    ev = QContextMenuEvent(
                        QContextMenuEvent.Reason.Mouse,
                        QPoint(5, 5),
                        target.mapToGlobal(QPoint(5, 5)),
                    )
                    QtWidgets.QApplication.sendEvent(target, ev)
                    self.assertTrue(ev.isAccepted(), f"{name} (locked={locked}) should accept")
                    self.assertEqual(
                        len(popup_calls),
                        1,
                        f"{name} (locked={locked}) should open tray_menu",
                    )
                    self.assertIs(popup_calls[0][0], widget.tray_menu)

                popup_calls.clear()
                goal_edit_ev = QContextMenuEvent(
                    QContextMenuEvent.Reason.Mouse,
                    QPoint(5, 5),
                    widget.goals_panel.input_edit.mapToGlobal(QPoint(5, 5)),
                )
                QtWidgets.QApplication.sendEvent(widget.goals_panel.input_edit, goal_edit_ev)
                self.assertEqual(
                    popup_calls, [], f"goals input_edit (locked={locked}) keeps own menu"
                )


class TodoSettingsDialogTests(_WidgetTestBase):
    """TodoSettingsDialog tabs, changed-only tracking, file handlers, and open_settings."""

    def test_dialog_tabs_changed_only_updates_and_unavailable_lock(self) -> None:
        with mock.patch.dict(os.environ, {"DESKTOP_LAYOUT_LOCK_DIR": ""}):
            dlg = todo_settings_dialog.TodoSettingsDialog(
                current_tab="goals",
                todo_path=self.todo_path,
                goals_path=self.goals_path,
                background={"image_path": "wall.png", "blur_radius": 6.0, "tint_opacity": 0.4},
                current_tint=0.5,
                locked=False,
                autostart=False,
                always_on_top=True,
                layout_lock=widget_core.layout_lock.LayoutLockClient(),
            )
            self.addCleanup(dlg.deleteLater)
            tab_titles = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
            self.assertEqual(tab_titles, ["To-Do", "Appearance", "Layout & Startup"])
            self.assertEqual(dlg.selected_tab(), "goals")
            self.assertEqual(dlg.background_updates(), {})
            self.assertIsNone(dlg.opacity_update())

            dlg.appearance.blur_slider.setValue(18)
            dlg.appearance.opacity_slider.setValue(80)
            self.assertEqual(dlg.background_updates(), {"blur_radius": 18.0})
            self.assertEqual(dlg.opacity_update(), 80)

            dlg.tab_combo.setCurrentIndex(dlg.tab_combo.findData("tasks"))
            self.assertEqual(dlg.selected_tab(), "tasks")

            self.assertIn("Unavailable", dlg.behavior.global_status_label.text())
            self.assertFalse(dlg.behavior.rearrange_btn.isEnabled())
            self.assertFalse(dlg.behavior.save_lock_btn.isEnabled())
            self.assertFalse(dlg.behavior.unlock_btn.isEnabled())

    def test_dialog_open_buttons_use_platform_handler(self) -> None:
        dlg = todo_settings_dialog.TodoSettingsDialog(
            todo_path=self.todo_path,
            goals_path=self.goals_path,
        )
        self.addCleanup(dlg.deleteLater)
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(
            os, "startfile", create=True
        ) as mock_start:
            dlg.open_tasks_btn.click()
            dlg.open_goals_btn.click()
            self.assertEqual(
                [c.args[0] for c in mock_start.call_args_list],
                [self.todo_path, self.goals_path],
            )

        with mock.patch.object(sys, "platform", "linux"), mock.patch(
            "todo_settings_dialog.subprocess.Popen"
        ) as mock_popen:
            dlg.open_tasks_btn.click()
            dlg.open_goals_btn.click()
            self.assertEqual(
                [c.args[0] for c in mock_popen.call_args_list],
                [["xdg-open", self.todo_path], ["xdg-open", self.goals_path]],
            )

    def test_open_settings_applies_accepted_changes_and_guards_reentry(self) -> None:
        bg_path = glass_theme.WIDGET_BG_CONFIG_PATH
        if os.path.exists(bg_path):
            with open(bg_path, "rb") as handle:
                prev_bg = handle.read()
        else:
            prev_bg = None

        def _restore_bg() -> None:
            if prev_bg is None:
                if os.path.exists(bg_path):
                    os.remove(bg_path)
            else:
                with open(bg_path, "wb") as handle:
                    handle.write(prev_bg)

        self.addCleanup(_restore_bg)

        widget = self._make_widget()
        created: list[todo_settings_dialog.TodoSettingsDialog] = []

        orig_build = widget._build_settings_dialog

        def _fake_build() -> todo_settings_dialog.TodoSettingsDialog:
            dlg = orig_build()
            created.append(dlg)
            self.addCleanup(dlg.deleteLater)

            def _fake_exec() -> int:
                # Re-entrant call while dialog is open must be ignored.
                widget.open_settings()
                dlg.tab_combo.setCurrentIndex(dlg.tab_combo.findData("goals"))
                dlg.appearance.blur_slider.setValue(12)
                dlg.appearance.opacity_slider.setValue(80)
                dlg.behavior.always_on_top_check.setChecked(False)
                dlg.behavior.lock_check.setChecked(True)
                dlg.behavior.autostart_check.setChecked(True)
                return QtWidgets.QDialog.DialogCode.Accepted

            dlg.exec = _fake_exec  # type: ignore[method-assign]
            return dlg

        with mock.patch.object(
            widget, "_build_settings_dialog", side_effect=_fake_build
        ), mock.patch.object(
            todo_widget, "set_startup_enabled", return_value=True
        ) as mock_startup_set, mock.patch.object(
            todo_widget, "is_startup_enabled", return_value=False
        ), mock.patch.object(
            widget.glass, "refresh", wraps=widget.glass.refresh
        ) as mock_refresh, mock.patch.object(
            widget.layout_lock, "sync_widget_geometry"
        ):
            widget.open_settings()
            mock_startup_set.assert_called_once_with(True)
            mock_refresh.assert_called_once()

        self.assertEqual(len(created), 1)
        self.assertFalse(widget._settings_open)
        self.assertEqual(widget.current_tab, "goals")
        self.assertAlmostEqual(widget.tint_opacity, 0.8)
        self.assertFalse(widget.is_always_on_top)
        self.assertTrue(widget.is_locked)
        with open(bg_path, "r", encoding="utf-8") as handle:
            saved_bg = json.load(handle)
        self.assertEqual(saved_bg["blur_radius"], 12.0)
        with open(self.config_path, "r", encoding="utf-8") as handle:
            saved_cfg = json.load(handle)
        self.assertEqual(saved_cfg["tab"], "goals")
        self.assertAlmostEqual(saved_cfg["opacity"], 0.8)
        self.assertFalse(saved_cfg["always_on_top"])
        self.assertTrue(saved_cfg["locked"])


class TodoPersistenceAndRegistryTests(_WidgetTestBase):
    """Unknown config key survival and startup widget registration contract."""

    def test_unknown_config_keys_survive_load_and_save_roundtrip(self) -> None:
        seed = {
            "x": 120,
            "y": 140,
            "w": 360,
            "h": 460,
            "future_nested": {"flag": True, "items": [1, 2, 3]},
        }
        with open(self.config_path, "w", encoding="utf-8") as handle:
            json.dump(seed, handle)

        widget = self._make_widget()
        self.assertEqual(widget.config["future_nested"], {"flag": True, "items": [1, 2, 3]})
        self.assertEqual(
            widget_core.contract.validate_unknown_key_survival(
                self.config_path, widget._save_config
            ),
            [],
        )
        with open(self.config_path, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(saved["future_nested"], {"flag": True, "items": [1, 2, 3]})
        self.assertIn("_unknown_contract_key", saved)

    def test_todo_spec_is_not_pinned_and_main_registers_only_when_not_selftest(self) -> None:
        spec = widget_core.registry.todo_widget_spec(self.config_path)
        self.assertFalse(spec.pinned_restart)
        self.assertEqual(widget_core.contract.validate_widget_registration(spec), [])

        fake_widget = mock.Mock()
        with mock.patch.object(
            sys,
            "argv",
            [
                "todo_widget.py",
                "--todo-file",
                self.todo_path,
                "--goals-file",
                self.goals_path,
                "--config",
                self.config_path,
                "--selftest",
            ],
        ), mock.patch.object(
            todo_widget, "DesktopTodoWidget", return_value=fake_widget
        ), mock.patch.object(
            todo_widget, "run_selftest", return_value=0
        ), mock.patch.object(
            widget_core.registry, "register_widget"
        ) as mock_reg:
            with self.assertRaises(SystemExit) as ctx:
                todo_widget.main()
            self.assertEqual(ctx.exception.code, 0)
            mock_reg.assert_not_called()

        with mock.patch.object(
            sys,
            "argv",
            [
                "todo_widget.py",
                "--todo-file",
                self.todo_path,
                "--goals-file",
                self.goals_path,
                "--config",
                self.config_path,
            ],
        ), mock.patch.object(
            todo_widget, "DesktopTodoWidget", return_value=fake_widget
        ), mock.patch.object(
            todo_widget, "acquire_linux_lock", return_value=True
        ), mock.patch.object(
            paths, "is_linux", return_value=True
        ), mock.patch.object(
            APP, "exec", return_value=0
        ), mock.patch.object(
            widget_core.registry, "register_widget"
        ) as mock_reg:
            with self.assertRaises(SystemExit) as ctx:
                todo_widget.main()
            self.assertEqual(ctx.exception.code, 0)
            mock_reg.assert_called_once()
            registered = mock_reg.call_args.args[0]
            self.assertEqual(registered.widget_id, "todo_widget")
            self.assertFalse(registered.pinned_restart)


class TodoLayoutLockAndGeometryTests(_WidgetTestBase):
    """Edit lease lifecycle, 8-edge resize probes, min/max clamping, and multi-screen placement."""

    def _mouse_ev(self, ev_type, local_pt: QPoint, glob_pt: QPoint, btn, btns) -> QMouseEvent:
        return QMouseEvent(ev_type, QPointF(local_pt), QPointF(glob_pt), btn, btns, Qt.KeyboardModifier.NoModifier)

    def test_edit_lease_drag_resize_hide_relock_and_locked_noop(self) -> None:
        widget = self._make_widget()
        lock = widget.layout_lock
        key = widget._lock_key()

        with mock.patch.object(lock, "begin_local_edit") as mock_begin, mock.patch.object(
            lock, "end_local_edit"
        ) as mock_end, mock.patch.object(lock, "sync_widget_geometry") as mock_sync:
            # 1. Unlocked drag acquires lease, releases & syncs on release.
            start = QPoint(widget.width() // 2, 42)
            end = QPoint(widget.width() // 2 + 25, 42 + 15)
            widget.mousePressEvent(
                self._mouse_ev(
                    QtCore.QEvent.Type.MouseButtonPress,
                    start,
                    widget.mapToGlobal(start),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            mock_begin.assert_called_once_with(key)
            widget.mouseMoveEvent(
                self._mouse_ev(
                    QtCore.QEvent.Type.MouseMove,
                    end,
                    widget.mapToGlobal(end),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            widget.mouseReleaseEvent(
                self._mouse_ev(
                    QtCore.QEvent.Type.MouseButtonRelease,
                    end,
                    widget.mapToGlobal(end),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                )
            )
            mock_end.assert_called_once_with(key)
            mock_sync.assert_called_once_with(
                key, widget.x(), widget.y(), widget.width(), widget.height()
            )

            # 2. Unlocked resize acquires lease, releases & syncs on release.
            mock_begin.reset_mock()
            mock_end.reset_mock()
            mock_sync.reset_mock()
            r_start = QPoint(widget.width() - 5, widget.height() // 2)
            r_end = QPoint(widget.width() + 25, widget.height() // 2)
            widget.mousePressEvent(
                self._mouse_ev(
                    QtCore.QEvent.Type.MouseButtonPress,
                    r_start,
                    widget.mapToGlobal(r_start),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            mock_begin.assert_called_once_with(key)
            widget.mouseMoveEvent(
                self._mouse_ev(
                    QtCore.QEvent.Type.MouseMove,
                    r_end,
                    widget.mapToGlobal(r_end),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            widget.mouseReleaseEvent(
                self._mouse_ev(
                    QtCore.QEvent.Type.MouseButtonRelease,
                    r_end,
                    widget.mapToGlobal(r_end),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                )
            )
            mock_end.assert_called_once_with(key)
            mock_sync.assert_called_once_with(
                key, widget.x(), widget.y(), widget.width(), widget.height()
            )

            # 3. hideEvent during active drag releases lease WITHOUT syncing geometry.
            mock_begin.reset_mock()
            mock_end.reset_mock()
            mock_sync.reset_mock()
            widget.mousePressEvent(
                self._mouse_ev(
                    QtCore.QEvent.Type.MouseButtonPress,
                    start,
                    widget.mapToGlobal(start),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            mock_begin.assert_called_once_with(key)
            widget.hide()
            APP.processEvents()
            mock_end.assert_called_once_with(key)
            mock_sync.assert_not_called()

            # 4. Re-locking syncs geometry (and releases lease if active).
            mock_begin.reset_mock()
            mock_end.reset_mock()
            mock_sync.reset_mock()
            widget.show()
            APP.processEvents()
            widget._toggle_locked(True)
            mock_sync.assert_called_once_with(
                key, widget.x(), widget.y(), widget.width(), widget.height()
            )

            # 5. Locked press does NOT acquire lease.
            mock_begin.reset_mock()
            widget.mousePressEvent(
                self._mouse_ev(
                    QtCore.QEvent.Type.MouseButtonPress,
                    start,
                    widget.mapToGlobal(start),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            mock_begin.assert_not_called()

    def test_external_move_event_schedules_save_config(self) -> None:
        widget = self._make_widget()
        widget._save_timer.stop()
        widget.move(140, 160)
        APP.processEvents()
        self.assertTrue(widget._save_timer.isActive())

    def test_all_eight_edge_probes_corner_drags_and_min_max_clamping(self) -> None:
        widget = self._make_widget()

        def edges_fn(px: int, py: int) -> str:
            return widget._edges_to_str(widget._hit_test(QPoint(px, py)))

        self.assertEqual(
            widget_core.contract.validate_resize_bounds(
                widget,
                (todo_widget.MIN_WIDTH, todo_widget.MIN_HEIGHT),
                (todo_widget.MAX_WIDTH, todo_widget.MAX_HEIGHT),
                edges_fn,
            ),
            [],
        )

        # Diagonal drags for LT, RT, LB, RB.
        cases = [
            ("LT", QPoint(2, 2), QPoint(-28, -18), (-30, -20, 30, 20)),
            ("RT", QPoint(398, 2), QPoint(428, -18), (0, -20, 30, 20)),
            ("LB", QPoint(2, 498), QPoint(-28, 528), (-30, 0, 30, 30)),
            ("RB", QPoint(398, 498), QPoint(428, 528), (0, 0, 30, 30)),
        ]
        for label, start, end, (dx, dy, dw, dh) in cases:
            with self.subTest(corner=label):
                widget.setGeometry(100, 100, 400, 500)
                APP.processEvents()
                widget_core.contract.simulate_mouse_drag(widget, start, end)
                APP.processEvents()
                g = widget.geometry()
                self.assertEqual((g.x(), g.y(), g.width(), g.height()), (100 + dx, 100 + dy, 400 + dw, 500 + dh))

        # Clamp to MIN_WIDTH / MIN_HEIGHT.
        widget.setGeometry(100, 100, 400, 500)
        APP.processEvents()
        widget_core.contract.simulate_mouse_drag(widget, QPoint(398, 498), QPoint(50, 50))
        APP.processEvents()
        self.assertEqual((widget.width(), widget.height()), (todo_widget.MIN_WIDTH, todo_widget.MIN_HEIGHT))

        # Clamp to MAX_WIDTH / MAX_HEIGHT.
        widget.setGeometry(100, 100, 400, 500)
        APP.processEvents()
        widget_core.contract.simulate_mouse_drag(widget, QPoint(398, 498), QPoint(1600, 1800))
        APP.processEvents()
        self.assertEqual((widget.width(), widget.height()), (todo_widget.MAX_WIDTH, todo_widget.MAX_HEIGHT))

    def test_initial_position_preserves_negative_screen_and_falls_back_offscreen(self) -> None:
        widget = self._make_widget()
        primary = mock.Mock()
        primary.availableGeometry.return_value = QtCore.QRect(0, 0, 1920, 1040)
        secondary = mock.Mock()
        secondary.availableGeometry.return_value = QtCore.QRect(-1080, -200, 1080, 1920)

        with mock.patch.object(
            todo_widget.QtGui.QGuiApplication, "primaryScreen", return_value=primary
        ), mock.patch.object(
            todo_widget.QtGui.QGuiApplication, "screens", return_value=[primary, secondary]
        ):
            widget.config["x"] = -600
            widget.config["y"] = 120
            self.assertEqual(widget._initial_position(320, 448), (-600, 120))

            widget.config["x"] = -5000
            widget.config["y"] = 5000
            self.assertEqual(
                widget._initial_position(320, 448),
                (1920 - 320 - 16, 1040 - 448 - 16),
            )


if __name__ == "__main__":
    unittest.main()
