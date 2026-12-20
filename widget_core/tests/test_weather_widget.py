"""Contract and behavior tests for the adopted Weather Summary widget."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6 import QtCore, QtWidgets

REPO_ROOT = Path(__file__).resolve().parents[2]
WEATHER_DIR = REPO_ROOT / "weather_widget"
for cand in (str(REPO_ROOT), str(WEATHER_DIR)):
    if cand not in sys.path:
        sys.path.insert(0, cand)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import weather_summarizer  # noqa: E402
import weather_widget  # noqa: E402
from widget_core.config import save_json_config  # noqa: E402
from widget_core.contract import (  # noqa: E402
    simulate_mouse_drag,
    trigger_context_menu,
    validate_menu_contract,
    validate_resize_bounds,
    validate_unknown_key_survival,
    validate_widget_registration,
)
from widget_core.layout_lock import LayoutLockClient  # noqa: E402
from widget_core.registry import load_registry  # noqa: E402

_APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])


def _find_lock_module():
    env_script = os.environ.get("DESKTOP_LAYOUT_LOCK_SCRIPT", "").strip()
    candidates = ([Path(env_script)] if env_script else []) + [
        REPO_ROOT.parent / "_shared" / "desktop_layout_lock.py"
    ]
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("_test_weather_lock_mod", cand)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
                return mod
    return None


class WeatherSummarizerTests(unittest.TestCase):
    def test_wmo_plain_summary_and_ollama_fallback(self) -> None:
        sample = {"temperature": 14.2, "windspeed": 11.4, "weathercode": 2, "time": "2026-12-20T12:00"}
        self.assertEqual(
            weather_summarizer.format_plain_summary(sample, location="Manchester"),
            "Manchester: 14.2°C, Partly cloudy, wind 11 km/h",
        )
        with mock.patch.object(weather_summarizer, "fetch_weather", return_value=sample):
            text, raw = weather_summarizer.get_weather_summary(location="Manchester", use_ollama=False)
            self.assertEqual(text, "Manchester: 14.2°C, Partly cloudy, wind 11 km/h")
            self.assertEqual(raw, sample)

            with mock.patch.object(weather_summarizer, "summarize_with_ollama", return_value="Mild and breezy."):
                ollama_text, _ = weather_summarizer.get_weather_summary(location="Manchester", use_ollama=True)
                self.assertEqual(ollama_text, "Mild and breezy.")

            with mock.patch.object(weather_summarizer, "summarize_with_ollama", side_effect=OSError("down")):
                fallback_text, _ = weather_summarizer.get_weather_summary(location="Manchester", use_ollama=True)
                self.assertIn("Manchester: 14.2°C, Partly cloudy", fallback_text)
                self.assertIn("Ollama unavailable", fallback_text)


class WeatherWidgetContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wc_weather_widget_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = mock.patch.dict(
            os.environ,
            {
                "APPDATA": str(self.tmp),
                "XDG_CONFIG_HOME": str(self.tmp),
                "DESKTOP_LAYOUT_LOCK_DIR": "",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def _make(self, **kwargs) -> weather_widget.WeatherWidget:
        cfg = kwargs.pop("config_path", self.tmp / "WeatherSummary" / "config.json")
        kwargs.setdefault("register", False)
        kwargs.setdefault("auto_refresh", False)
        with mock.patch.object(QtWidgets.QSystemTrayIcon, "isSystemTrayAvailable", return_value=False):
            w = weather_widget.WeatherWidget(config_path=cfg, **kwargs)
        self.addCleanup(w.close)
        return w

    def test_menu_contract_right_click_resize_and_persistence(self) -> None:
        cfg_path = self.tmp / "WeatherSummary" / "config.json"
        w = self._make(config_path=cfg_path)
        w.show()
        self.assertEqual(validate_menu_contract(w.context_menu), [])

        with mock.patch.object(w.context_menu, "popup") as pop:
            w.set_locked(False)
            trigger_context_menu(w, QtCore.QPoint(40, 40))
            w.set_locked(True)
            trigger_context_menu(w, QtCore.QPoint(40, 40))
            self.assertEqual(pop.call_count, 2)

        w.set_locked(False)
        self.assertEqual(
            validate_resize_bounds(
                w,
                weather_widget.MIN_SIZE,
                weather_widget.MAX_SIZE,
                lambda px, py: w.interaction.hit_test(QtCore.QPoint(px, py)),
            ),
            [],
        )
        sx, sy = w.x(), w.y()
        simulate_mouse_drag(w, QtCore.QPoint(80, 70), QtCore.QPoint(110, 95))
        self.assertEqual((w.x(), w.y()), (sx + 30, sy + 25))
        self.assertEqual(validate_unknown_key_survival(cfg_path, w.save_config), [])

        saved_geo = (w.x(), w.y(), w.width(), w.height())
        w.close()
        w2 = self._make(config_path=cfg_path)
        self.assertEqual((w2.x(), w2.y(), w2.width(), w2.height()), saved_geo)

    def test_settings_dialog_fields_absent_status_and_native_dpi_sync(self) -> None:
        w = self._make(layout_lock=LayoutLockClient())
        dlg = w.build_settings_dialog()
        self.addCleanup(dlg.close)
        self.assertEqual([dlg.tabs.tabText(i) for i in range(dlg.tabs.count())], ["Weather", "Appearance", "Layout & Startup"])
        self.assertIn("unavailable", dlg.behavior.global_status_label.text().lower())

        fake_lock = mock.Mock()
        st = fake_lock.status.return_value
        st.available = False
        st.running = False
        st.locked = False
        st.saved_locked = False
        st.enforcing = False
        st.profile_exists = False
        st.summary_text.return_value = "Global layout lock: Unavailable (test)"
        w2 = self._make(layout_lock=fake_lock)
        w2.setGeometry(400, 200, 320, 400)
        with mock.patch.object(QtWidgets.QDialog, "exec", return_value=QtWidgets.QDialog.DialogCode.Accepted), \
                mock.patch.object(w2, "devicePixelRatio", return_value=1.5), \
                mock.patch.object(w2, "isVisible", return_value=False), \
                mock.patch.object(w2, "update_weather"):
            w2.open_settings()
        fake_lock.sync_widget_geometry.assert_called_once()
        self.assertEqual(fake_lock.sync_widget_geometry.call_args.args, (w2._lock_key(), 600, 300, 480, 600))

    def test_registration_lock_key_and_standalone_selftest(self) -> None:
        w = self._make(register=True)
        specs = load_registry()
        reg_spec = next(s for s in specs if s.widget_id == "weather_summary")
        self.assertFalse(reg_spec.pinned_restart)
        self.assertEqual(validate_widget_registration(reg_spec), [])
        lock_mod = _find_lock_module()
        if lock_mod is not None:
            self.assertEqual(lock_mod.widget_key("pythonw.exe", "Weather Summary"), reg_spec.lock_key("pythonw.exe"))
            self.assertEqual(lock_mod.widget_key("WeatherSummary.exe", "Weather Summary"), reg_spec.lock_key("WeatherSummary.exe"))

        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [sys.executable, str(WEATHER_DIR / "weather_widget.py"), "--selftest"],
            cwd=str(self.tmp),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_config_roundtrip_preserves_custom_weather_fields(self) -> None:
        cfg_path = self.tmp / "WeatherSummary" / "config.json"
        save_json_config(cfg_path, {"location": "York", "latitude": 53.96, "longitude": -1.08, "refresh_minutes": 30, "_keep": 9})
        w = self._make(config_path=cfg_path)
        w.save_config()
        data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        self.assertEqual(data["location"], "York")
        self.assertEqual(data["refresh_minutes"], 30)
        self.assertEqual(data["_keep"], 9)


if __name__ == "__main__":
    unittest.main()
