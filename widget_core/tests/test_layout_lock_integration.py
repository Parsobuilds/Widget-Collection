"""End-to-end integration tests between widget_core.LayoutLockClient and desktop_layout_lock."""

from __future__ import annotations

import importlib.util
import json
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

from widget_core.layout_lock import LayoutLockClient  # noqa: E402
from widget_core.registry import register_widget, todo_widget_spec  # noqa: E402

def _find_lock_dir() -> Path | None:
    env_script = os.environ.get("DESKTOP_LAYOUT_LOCK_SCRIPT", "").strip()
    candidates: list[Path] = []
    if env_script:
        candidates.append(Path(env_script))
    candidates.append(REPO_ROOT.parent / "_shared" / "desktop_layout_lock.py")
    for cand in candidates:
        if cand.is_file():
            return cand.parent
    return None


def _load_lock_module(lock_dir: Path):
    spec = importlib.util.spec_from_file_location("_test_desktop_layout_lock_mod", lock_dir / "desktop_layout_lock.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class LayoutLockIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wc_lock_int_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lock_data = self.tmp / "DesktopLayoutLock"
        self.env = mock.patch.dict(
            os.environ,
            {
                "APPDATA": str(self.tmp),
                "XDG_CONFIG_HOME": str(self.tmp),
                "DESKTOP_LAYOUT_LOCK_DIR": str(self.lock_data),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_absent_controller_never_reports_locked(self) -> None:
        with mock.patch.dict(os.environ, {"DESKTOP_LAYOUT_LOCK_DIR": ""}):
            client = LayoutLockClient()
            st = client.status()
            self.assertFalse(st.available)
            self.assertFalse(st.locked)
            self.assertFalse(st.running)
            self.assertFalse(client.set_global_locked(True))
            self.assertFalse(client.open_rearrange())
            self.assertFalse(client.sync_widget_geometry("todowidget.exe|to-do widget", 1, 2, 3, 4))

    def test_empty_appdata_without_profile_reports_unavailable(self) -> None:
        client = LayoutLockClient()
        st = client.status()
        self.assertFalse(st.available)
        self.assertFalse(st.locked)
        self.assertFalse(st.profile_exists)

    def test_stopped_daemon_distinguishes_saved_preference_from_enforcement(self) -> None:
        stub_dir = self.tmp / "stub_ctrl"
        stub_dir.mkdir(parents=True, exist_ok=True)
        (stub_dir / "desktop_layout_lock.py").write_text("# stub\n", encoding="utf-8")
        self.lock_data.mkdir(parents=True, exist_ok=True)
        (self.lock_data / "profiles.json").write_text(
            json.dumps({"locked": True, "profiles": {}}), encoding="utf-8"
        )
        client = LayoutLockClient(controller_dir=stub_dir, data_dir=self.lock_data)
        with mock.patch("widget_core.layout_lock._probe_daemon_mutex", return_value=False):
            st_stopped = client.status()
        self.assertTrue(st_stopped.available)
        self.assertFalse(st_stopped.running)
        self.assertFalse(st_stopped.enforcing)
        self.assertFalse(st_stopped.locked)
        self.assertTrue(st_stopped.saved_locked)
        self.assertIn("Not enforcing", st_stopped.summary_text())
        self.assertIn("daemon stopped", st_stopped.summary_text())

        with mock.patch("widget_core.layout_lock._probe_daemon_mutex", return_value=True):
            st_running = client.status()
        self.assertTrue(st_running.enforcing)
        self.assertTrue(st_running.locked)
        self.assertIn("Active (Locked)", st_running.summary_text())

    def test_lease_unlock_rearrange_relock_and_restart_persistence(self) -> None:
        lock_dir = _find_lock_dir()
        if lock_dir is None:
            self.skipTest("desktop_layout_lock.py not found alongside repo")
        lock_mod = _load_lock_module(lock_dir)
        disp = lock_mod.Display(
            device=r"\\.\DISPLAY1",
            monitor_id="SAM#1",
            adapter="NVIDIA",
            x=0,
            y=0,
            width=2560,
            height=1440,
            frequency=60,
            orientation=0,
            primary=True,
        )
        topo = lock_mod.topology_key([disp])
        self.lock_data.mkdir(parents=True, exist_ok=True)
        lock_mod.write_controller_info()
        lock_mod.save_store({
            "locked": True,
            "profiles": {
                topo: {
                    "saved_at": "2026-12-20 00:00:00",
                    "displays": {disp.monitor_id: disp.to_json()},
                    "icons": {},
                    "widgets": {
                        "todowidget.exe|to-do widget": [100, 100, 320, 448],
                        "pythonw.exe|flipper zero live": [10, 10, 600, 270],
                    },
                }
            },
        })

        client = LayoutLockClient(controller_dir=lock_dir, data_dir=self.lock_data)
        with mock.patch("widget_core.layout_lock._probe_daemon_mutex", return_value=True):
            st = client.status()
        self.assertTrue(st.available)
        self.assertTrue(st.locked)
        self.assertTrue(st.enforcing)
        self.assertTrue(st.profile_exists)

        # Register To-Do and confirm lease skips only To-Do.
        register_widget(todo_widget_spec())
        self.assertTrue(client.begin_local_edit("todowidget.exe|to-do widget", ttl_seconds=60.0))
        self.assertTrue(lock_mod.is_edit_lease_active("todowidget.exe|to-do widget"))
        self.assertFalse(lock_mod.is_edit_lease_active("pythonw.exe|flipper zero live"))
        self.assertTrue(client.end_local_edit("todowidget.exe|to-do widget"))
        self.assertFalse(lock_mod.is_edit_lease_active("todowidget.exe|to-do widget"))

        # Unlock globally -> rearrange via sync_widget_spot -> relock -> reload (simulating restart).
        self.assertTrue(client.set_global_locked(False))
        self.assertFalse(client.status().locked)
        self.assertTrue(lock_mod.sync_widget_spot("todowidget.exe|to-do widget", -720, 910, 452, 460, displays=[disp]))
        store = lock_mod.load_store()
        store["locked"] = True
        lock_mod.save_store(store)

        # Reload via fresh client instance (controller restart simulation).
        fresh_client = LayoutLockClient(controller_dir=lock_dir, data_dir=self.lock_data)
        with mock.patch("widget_core.layout_lock._probe_daemon_mutex", return_value=False):
            st_down = fresh_client.status()
        self.assertTrue(st_down.saved_locked)
        self.assertFalse(st_down.enforcing)
        with mock.patch("widget_core.layout_lock._probe_daemon_mutex", return_value=True):
            self.assertTrue(fresh_client.status().locked)
        reloaded = json.loads((self.lock_data / "profiles.json").read_text(encoding="utf-8"))
        widgets = reloaded["profiles"][topo]["widgets"]
        self.assertEqual(widgets["todowidget.exe|to-do widget"], [-720, 910, 452, 460])
        self.assertEqual(widgets["pythonw.exe|flipper zero live"], [10, 10, 600, 270])


if __name__ == "__main__":
    unittest.main()
