"""Contract tests for the Weather Summary unified widget_core patch."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6 import QtCore, QtGui, QtWidgets

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from widget_core.config import load_json_config, save_json_config  # noqa: E402
from widget_core.contract import (  # noqa: E402
    simulate_mouse_drag,
    trigger_context_menu,
    validate_menu_contract,
    validate_resize_bounds,
    validate_unknown_key_survival,
    validate_widget_registration,
)
from widget_core.layout_lock import LayoutLockClient  # noqa: E402
from widget_core.registry import load_registry, weather_summary_spec  # noqa: E402

PATCH_PATH = REPO_ROOT / "docs" / "patches" / "weather_widget_unified.patch"


def _find_orig_weather_dir() -> Path | None:
    env_override = os.environ.get("WEATHER_WIDGET_ORIG_DIR", "").strip()
    candidates: list[Path] = []
    if env_override:
        candidates.append(Path(env_override))
    candidates.append(REPO_ROOT / "weather_widget")
    try:
        common = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--git-common-dir"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if common:
            common_path = Path(common)
            if not common_path.is_absolute():
                common_path = (REPO_ROOT / common_path).resolve()
            candidates.append(common_path.parent / "weather_widget")
    except (OSError, subprocess.SubprocessError):
        pass
    for cand in candidates:
        if cand.is_dir() and (cand / "weather_widget.py").is_file():
            return cand
    return None


ORIG_WEATHER_DIR = _find_orig_weather_dir()

_APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot_hashes(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): _sha256(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def _find_lock_module():
    env_script = os.environ.get("DESKTOP_LAYOUT_LOCK_SCRIPT", "").strip()
    candidates: list[Path] = []
    if env_script:
        candidates.append(Path(env_script))
    candidates.append(REPO_ROOT.parent / "_shared" / "desktop_layout_lock.py")
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("_test_weather_lock_mod", cand)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
                return mod
    return None


class WeatherPatchContractTests(unittest.TestCase):
    def setUp(self) -> None:
        if ORIG_WEATHER_DIR is None or not ORIG_WEATHER_DIR.is_dir() or not (ORIG_WEATHER_DIR / "weather_widget.py").is_file():
            self.skipTest("Original untracked weather_widget folder not available in this checkout")
        if not PATCH_PATH.is_file():
            self.fail(f"Patch file missing: {PATCH_PATH}")

        self.orig_hashes_before = _snapshot_hashes(ORIG_WEATHER_DIR)
        self.tmp = Path(tempfile.mkdtemp(prefix="wc_weather_patch_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

        self.appdata = self.tmp / "appdata"
        self.appdata.mkdir(parents=True, exist_ok=True)
        self.env = mock.patch.dict(
            os.environ,
            {
                "APPDATA": str(self.appdata),
                "XDG_CONFIG_HOME": str(self.appdata),
                "DESKTOP_LAYOUT_LOCK_DIR": "",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

        # Copy original weather_widget into temp git repo and apply patch cleanly.
        self.temp_repo = self.tmp / "repo"
        self.temp_weather = self.temp_repo / "weather_widget"
        shutil.copytree(ORIG_WEATHER_DIR, self.temp_weather)

        subprocess.run(["git", "init"], cwd=self.temp_repo, check=True, capture_output=True)
        subprocess.run(["git", "apply", "--check", str(PATCH_PATH)], cwd=self.temp_repo, check=True, capture_output=True)
        subprocess.run(["git", "apply", str(PATCH_PATH)], cwd=self.temp_repo, check=True, capture_output=True)

        # Dynamically import patched weather_widget.py with REPO_ROOT on sys.path.
        mod_name = f"_patched_weather_widget_{id(self)}"
        spec = importlib.util.spec_from_file_location(mod_name, self.temp_weather / "weather_widget.py")
        assert spec and spec.loader
        self.mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = self.mod
        self.addCleanup(lambda: sys.modules.pop(mod_name, None))
        spec.loader.exec_module(self.mod)

    def tearDown(self) -> None:
        orig_hashes_after = _snapshot_hashes(ORIG_WEATHER_DIR)
        self.assertEqual(
            self.orig_hashes_before,
            orig_hashes_after,
            "Original C:\\AI_Work\\WidgetCollection\\weather_widget\\ files were modified!",
        )

    def _make_widget(self, *, register: bool = False, auto_refresh: bool = True, **kwargs):
        cfg_path = kwargs.pop("config_path", self.appdata / "WeatherSummary" / "config.json")
        fake_res = subprocess.CompletedProcess(
            args=["python", "weather_summarizer.py"],
            returncode=0,
            stdout="Clear sky, 18C in Berlin.\n",
            stderr="",
        )
        with mock.patch("subprocess.run", return_value=fake_res) as run_mock:
            w = self.mod.WeatherWidget(
                config_path=cfg_path,
                register=register,
                auto_refresh=auto_refresh,
                **kwargs,
            )
        return w, run_mock

    def test_title_refresh_and_offscreen_clamping(self) -> None:
        w, run_mock = self._make_widget(register=False, auto_refresh=True)
        self.addCleanup(w.close)
        self.assertEqual(w.windowTitle(), "Weather Summary")
        self.assertEqual(w.summary_label.text(), "Clear sky, 18C in Berlin.")
        self.assertEqual(run_mock.call_count, 1)

        # Hardcoded (-5234, 1996) must be clamped onto a live screen.
        screens = [s.availableGeometry() for s in QtGui.QGuiApplication.screens()]
        self.assertTrue(screens, "Expected at least one screen in offscreen Qt")
        center = w.geometry().center()
        self.assertTrue(
            any(rect.contains(center) for rect in screens),
            f"Widget geometry {w.geometry()} was not clamped onto any live screen {screens}",
        )

    def test_menu_contract_and_right_click_when_locked_and_unlocked(self) -> None:
        w, _ = self._make_widget(register=False, auto_refresh=False)
        self.addCleanup(w.close)
        self.assertEqual(validate_menu_contract(w.context_menu), [])

        with mock.patch.object(w.context_menu, "popup") as popup_mock:
            w.set_locked(False)
            trigger_context_menu(w, QtCore.QPoint(40, 40))
            self.assertEqual(popup_mock.call_count, 1)

            w.set_locked(True)
            trigger_context_menu(w, QtCore.QPoint(40, 40))
            self.assertEqual(popup_mock.call_count, 2)

    def test_eight_edge_resize_drag_bounds_and_reload_persistence(self) -> None:
        cfg_path = self.appdata / "WeatherSummary" / "config.json"
        w, _ = self._make_widget(config_path=cfg_path, register=False, auto_refresh=False)
        w.show()
        self.addCleanup(w.close)

        errs = validate_resize_bounds(
            w,
            (260, 150),
            (700, 600),
            lambda px, py: w.interaction.hit_test(QtCore.QPoint(px, py)),
        )
        self.assertEqual(errs, [])

        # Drag from interior and resize bottom-right corner.
        start_x, start_y = w.x(), w.y()
        simulate_mouse_drag(w, QtCore.QPoint(80, 70), QtCore.QPoint(110, 95))
        self.assertEqual((w.x(), w.y()), (start_x + 30, start_y + 25))

        rb = QtCore.QPoint(w.width() - 2, w.height() - 2)
        simulate_mouse_drag(w, rb, QtCore.QPoint(rb.x() + 60, rb.y() + 50))
        self.assertGreaterEqual(w.width(), 260)
        self.assertLessEqual(w.width(), 700)
        self.assertGreaterEqual(w.height(), 150)
        self.assertLessEqual(w.height(), 600)

        saved_geo = (w.x(), w.y(), w.width(), w.height())
        w.close()

        # Reload a fresh WeatherWidget and verify persisted geometry.
        w2, _ = self._make_widget(config_path=cfg_path, register=False, auto_refresh=False)
        self.addCleanup(w2.close)
        self.assertEqual((w2.x(), w2.y(), w2.width(), w2.height()), saved_geo)

    def test_unknown_key_survival(self) -> None:
        cfg_path = self.appdata / "WeatherSummary" / "config.json"
        w, _ = self._make_widget(config_path=cfg_path, register=False, auto_refresh=False)
        self.addCleanup(w.close)
        save_json_config(cfg_path, {"x": 100, "y": 100, "w": 320, "h": 150})
        errs = validate_unknown_key_survival(cfg_path, w.save_config)
        self.assertEqual(errs, [])

    def test_settings_dialog_tabs_and_honest_absent_lock_status(self) -> None:
        w, _ = self._make_widget(layout_lock=LayoutLockClient(), register=False, auto_refresh=False)
        self.addCleanup(w.close)
        dlg = w.build_settings_dialog()
        self.addCleanup(dlg.close)

        tab_titles = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
        self.assertEqual(tab_titles, ["Weather", "Appearance", "Layout & Startup"])
        status_text = dlg.behavior.global_status_label.text().lower()
        self.assertTrue(
            "unavailable" in status_text or "not running" in status_text or "not found" in status_text,
            f"Expected honest unavailable lock status, got: {status_text!r}",
        )

    def test_registration_and_layout_lock_key(self) -> None:
        w, _ = self._make_widget(register=True, auto_refresh=False)
        self.addCleanup(w.close)

        specs = load_registry()
        ids = [s.widget_id for s in specs]
        self.assertIn("weather_summary", ids)
        reg_spec = next(s for s in specs if s.widget_id == "weather_summary")
        self.assertFalse(reg_spec.pinned_restart)

        self.assertEqual(validate_widget_registration(reg_spec), [])
        lock_mod = _find_lock_module()
        if lock_mod is not None:
            self.assertEqual(
                lock_mod.widget_key("pythonw.exe", "Weather Summary"),
                reg_spec.lock_key("pythonw.exe"),
            )
            self.assertEqual(
                lock_mod.widget_key("WeatherSummary.exe", "Weather Summary"),
                reg_spec.lock_key("WeatherSummary.exe"),
            )

    def test_open_settings_syncs_running_key_and_native_dpi_rect(self) -> None:
        fake_lock = mock.Mock()
        fake_status = fake_lock.status.return_value
        fake_status.available = False
        fake_status.running = False
        fake_status.locked = False
        fake_status.saved_locked = False
        fake_status.enforcing = False
        fake_status.profile_exists = False
        fake_status.summary_text.return_value = "Global layout lock: Unavailable (test)"
        w, _ = self._make_widget(layout_lock=fake_lock, register=False, auto_refresh=False)
        self.addCleanup(w.close)
        w.setGeometry(400, 200, 320, 400)
        with mock.patch.object(QtWidgets.QDialog, "exec", return_value=QtWidgets.QDialog.DialogCode.Accepted), \
                mock.patch.object(w, "devicePixelRatio", return_value=1.5), \
                mock.patch.object(w, "isVisible", return_value=False):
            w.open_settings()
        fake_lock.sync_widget_geometry.assert_called_once()
        key, x, y, width, height = fake_lock.sync_widget_geometry.call_args.args
        self.assertEqual(key, w._lock_key())
        self.assertEqual((x, y, width, height), (600, 300, 480, 600))


if __name__ == "__main__":
    unittest.main()
