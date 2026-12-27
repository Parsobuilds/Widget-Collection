from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

_loaded_modules = None


def _load_modules():
    """Import usage_monitor lazily with a throwaway profile when not yet loaded."""
    global _loaded_modules
    if _loaded_modules is None:
        if "usage_monitor" not in sys.modules:
            tmp = tempfile.mkdtemp(prefix="um_reload_test_")
            os.environ["APPDATA"] = tmp
            os.environ["XDG_CONFIG_HOME"] = tmp
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets
        import provider_config
        import usage_monitor

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        _loaded_modules = (app, provider_config, usage_monitor)
    return _loaded_modules


def _bump_write_json(path: Path, data: dict, offset_s: float = 5.0) -> float:
    path.parent.mkdir(parents=True, exist_ok=True)
    prev = path.stat().st_mtime if path.exists() else 0.0
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    new_mtime = max(path.stat().st_mtime, prev) + offset_s
    os.utime(path, (new_mtime, new_mtime))
    return path.stat().st_mtime


class UsageMonitorExternalReloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self._app, self.provider_config, self.usage_monitor = _load_modules()
        self.tmp = Path(tempfile.mkdtemp(prefix="um_state_reload_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state_path = self.tmp / "DesktopWidgets" / "UsageMonitor" / "widget_state.json"
        self.config_path = self.tmp / "DesktopWidgets" / "UsageMonitor" / "config.json"
        self.state_path.parent.mkdir(parents=True, exist_ok=True)

        self._patches = [
            mock.patch.object(self.usage_monitor, "STATE_PATH", self.state_path),
            mock.patch.object(self.provider_config, "config_path", return_value=self.config_path),
            mock.patch.object(self.provider_config, "data_dir", return_value=self.state_path.parent),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

        self.initial_state = {
            "x": 120,
            "y": 140,
            "w": 320,
            "h": 448,
            "opacity": 75,
            "locked": True,
            "autostart": False,
            "drag_on_desktop": True,
            "tab": "all",
            "favourites": ["codex:5h"],
        }
        self.state_path.write_text(json.dumps(self.initial_state), encoding="utf-8")
        self.provider_config.save_config(self.provider_config.default_config(), self.config_path)

    def _make_widget(self):
        cfg = self.usage_monitor.load_config()
        w = self.usage_monitor.UsageMonitorWidget(cfg, initial_rows=[])
        self.addCleanup(w.close)
        return w

    def test_external_state_change_reloads_favourites_and_tab_without_touching_geometry(self) -> None:
        w = self._make_widget()
        self.assertEqual(w.config["favourites"], ["codex:5h"])
        self.assertEqual(w.config["tab"], "all")

        updated_disk = dict(self.initial_state)
        updated_disk["favourites"] = ["claude:5h", "codex:5h"]
        updated_disk["tab"] = "favourites"
        updated_disk["x"] = 999
        updated_disk["y"] = 888
        updated_disk["locked"] = False
        new_mtime = _bump_write_json(self.state_path, updated_disk)

        with mock.patch.object(w, "update") as upd:
            changed = w.check_external_changes(force=True)
            self.assertTrue(changed)
            upd.assert_called_once()

        self.assertEqual(w.config["favourites"], ["claude:5h", "codex:5h"])
        self.assertEqual(w.config["tab"], "favourites")
        self.assertEqual(w.config["x"], 120)
        self.assertEqual(w.config["y"], 140)
        self.assertTrue(w.config["locked"])
        self.assertEqual(w._state_mtime, new_mtime)

        # Second check with no newer mtime must not reload or repaint.
        with mock.patch.object(w, "update") as upd:
            self.assertFalse(w.check_external_changes(force=True))
            upd.assert_not_called()

    def test_own_save_updates_mtime_and_does_not_self_trigger(self) -> None:
        w = self._make_widget()
        w.toggle_star("claude:7d")
        self.assertEqual(w.config["favourites"], ["codex:5h", "claude:7d"])
        self.assertEqual(w._state_mtime, self.state_path.stat().st_mtime)

        with mock.patch.object(w, "update") as upd:
            self.assertFalse(w.check_external_changes(force=True))
            upd.assert_not_called()

    def test_pre_save_sync_preserves_external_favourites_on_desktop_save(self) -> None:
        w = self._make_widget()

        # Phone edits favourites on disk while desktop widget hasn't polled yet.
        external = dict(self.initial_state)
        external["favourites"] = ["claude:5h", "nanogpt:daily"]
        external["tab"] = "credits"
        _bump_write_json(self.state_path, external)

        # Desktop drags the card and saves its new position.
        w._pos = (250, 300)
        w.finish_drag()

        saved = json.loads(self.state_path.read_text(encoding="utf-8-sig"))
        self.assertEqual(saved["x"], 250)
        self.assertEqual(saved["y"], 300)
        self.assertEqual(saved["favourites"], ["claude:5h", "nanogpt:daily"])
        self.assertEqual(saved["tab"], "credits")

    def test_toggle_star_merges_external_favourites_before_toggling(self) -> None:
        w = self._make_widget()

        external = dict(self.initial_state)
        external["favourites"] = ["claude:5h"]
        _bump_write_json(self.state_path, external)

        w.toggle_star("codex:5h")
        saved = json.loads(self.state_path.read_text(encoding="utf-8-sig"))
        self.assertEqual(saved["favourites"], ["claude:5h", "codex:5h"])

    def test_throttle_respects_two_second_interval(self) -> None:
        clock = [100.0]
        with mock.patch.object(self.usage_monitor.time, "monotonic", side_effect=lambda: clock[0]):
            w = self._make_widget()
            external = dict(self.initial_state)
            external["favourites"] = ["claude:5h"]
            _bump_write_json(self.state_path, external)

            clock[0] = 100.5
            self.assertFalse(w.check_external_changes(force=False))
            self.assertEqual(w.config["favourites"], ["codex:5h"])

            clock[0] = 102.5
            self.assertTrue(w.check_external_changes(force=False))
            self.assertEqual(w.config["favourites"], ["claude:5h"])

    def test_external_provider_config_change_triggers_refresh_signal(self) -> None:
        w = self._make_widget()
        refreshes: list[bool] = []
        w.refresh_requested.connect(lambda: refreshes.append(True))

        pcfg = self.provider_config.default_config()
        self.provider_config.add_instance(
            pcfg,
            self.provider_config.ProviderInstance("p1", "manual_budget", "Budget", True, {}),
        )
        _bump_write_json(self.config_path, pcfg)

        changed = w.check_external_changes(force=True)
        self.assertTrue(changed)
        self.assertEqual(len(refreshes), 1)
        self.assertEqual(w._provider_count, 1)

        # No double-trigger on next check.
        self.assertFalse(w.check_external_changes(force=True))
        self.assertEqual(len(refreshes), 1)

    def test_corrupt_state_file_is_ignored_safely(self) -> None:
        w = self._make_widget()
        prev_mtime = w._state_mtime
        self.state_path.write_text("{broken json", encoding="utf-8")
        os.utime(self.state_path, (prev_mtime + 10.0, prev_mtime + 10.0))

        self.assertFalse(w.check_external_changes(force=True))
        self.assertEqual(w.config["favourites"], ["codex:5h"])
        self.assertEqual(w._state_mtime, prev_mtime)

    def test_external_background_change_invalidates_blur_and_updates(self) -> None:
        bg_path = self.tmp / "DesktopWidgets" / "widget_background.json"
        img_path = self.tmp / "terminal.png"
        img_path.write_bytes(b"\x89PNG\r\n\x1a\n")
        bg_path.write_text(
            json.dumps({
                "image_path": str(img_path),
                "blur_radius": 1.0,
                "tint_opacity": 0.35,
                "brightness": 0.85,
                "saturation": 1.0,
                "fit_mode": "desktop",
            }),
            encoding="utf-8",
        )
        with mock.patch.object(self.usage_monitor, "BG_CONFIG_PATH", bg_path):
            w = self._make_widget()
            w._blurred = object()
            w._blur_key = ("old",)

            _bump_write_json(
                bg_path,
                {
                    "image_path": str(img_path),
                    "blur_radius": 6.0,
                    "tint_opacity": 0.4,
                    "brightness": 0.9,
                    "saturation": 0.95,
                    "fit_mode": "desktop",
                },
            )
            with mock.patch.object(w, "update") as upd:
                changed = w.check_external_changes(force=True)
                self.assertTrue(changed)
                upd.assert_called_once()
            self.assertIsNone(w._blurred)
            self.assertIsNone(w._blur_key)
            self.assertEqual(w._custom_bg[3], 6.0)

            with mock.patch.object(w, "update") as upd:
                self.assertFalse(w.check_external_changes(force=True))
                upd.assert_not_called()


if __name__ == "__main__":
    unittest.main()
