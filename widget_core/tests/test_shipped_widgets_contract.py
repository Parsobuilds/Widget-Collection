"""Cross-widget end-to-end contract tests for all shipped widgets + CompanionServer.

Each widget runs inside an isolated temporary APPDATA/XDG subprocess so module-level
data-path constants never collide or touch the real user profile.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _run_probe(code: str, appdata: Path, extra_env: dict[str, str] | None = None) -> dict:
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["APPDATA"] = str(appdata)
    env["XDG_CONFIG_HOME"] = str(appdata)
    env["USERPROFILE"] = str(appdata)
    env["LOCALAPPDATA"] = str(appdata)
    env["HOME"] = str(appdata)
    env["DESKTOP_LAYOUT_LOCK_DIR"] = ""
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Probe failed (rc={proc.returncode}).\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT_JSON:")]
    if not lines:
        raise AssertionError(f"Probe printed no RESULT_JSON line.\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(lines[-1].split("RESULT_JSON:", 1)[1])


class ShippedWidgetsContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wc_shipped_contract_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_todo_widget_contract_roundtrip(self) -> None:
        code = r"""
import json, os, sys
from pathlib import Path
from unittest import mock
from PySide6 import QtCore, QtWidgets
sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "todo-widget", "app"))
import todo_widget
from widget_core.contract import extract_menu_labels, trigger_context_menu, validate_menu_contract, validate_unknown_key_survival
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
root = Path(os.environ["APPDATA"]) / "DesktopWidgets" / "TodoWidget"
todo_file = root / "todo" / "To Do List.txt"
goals_file = root / "Goals.json"
cfg_file = root / "widget_config.json"
todo_file.parent.mkdir(parents=True, exist_ok=True)
todo_file.write_text("TO DO LIST\n==========\n\n[ ] 1. Keep me\n", encoding="utf-8")
goals_file.write_text("[]", encoding="utf-8")
cfg_file.write_text(json.dumps({"x": -767, "y": 947, "w": 452, "h": 448, "opacity": 0.5, "locked": True, "_keep": "todo"}), encoding="utf-8")
w = todo_widget.DesktopTodoWidget(str(todo_file), str(goals_file), str(cfg_file))
menu_errs = validate_menu_contract(w.tray_menu)
labels = extract_menu_labels(w.tray_menu)
with mock.patch.object(w.tray_menu, "popup") as pop:
    trigger_context_menu(w, QtCore.QPoint(120, 220))
    w._toggle_locked(False)
    trigger_context_menu(w, QtCore.QPoint(120, 220))
    pop_count = pop.call_count
unknown_errs = validate_unknown_key_survival(cfg_file, w._save_config)
saved = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
assert todo_file.read_text(encoding="utf-8").count("Keep me") == 1
assert goals_file.read_text(encoding="utf-8") == "[]"
print("RESULT_JSON:" + json.dumps({
    "menu_errs": menu_errs,
    "has_clear": "Clear Completed Tasks" in labels,
    "pop_count": pop_count,
    "unknown_errs": unknown_errs,
    "keep": saved.get("_keep"),
    "opacity": saved.get("opacity"),
}))
w.close()
"""
        res = _run_probe(code, self.tmp / "todo")
        self.assertEqual(res["menu_errs"], [])
        self.assertTrue(res["has_clear"])
        self.assertEqual(res["pop_count"], 2)
        self.assertEqual(res["unknown_errs"], [])
        self.assertEqual(res["keep"], "todo")
        self.assertAlmostEqual(res["opacity"], 0.5)

    def test_usage_monitor_contract_roundtrip_and_secret_safety(self) -> None:
        code = r"""
import json, os, sys
from pathlib import Path
from unittest import mock
from PySide6 import QtCore, QtWidgets
sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "usage-monitor"))
import keyring
from keyring.backend import KeyringBackend
import provider_config
import secrets_store
import usage_monitor
from widget_core.contract import extract_menu_labels, trigger_context_menu, validate_menu_contract, validate_unknown_key_survival

class MemKR(KeyringBackend):
    priority = 1
    def __init__(self): self.d = {}
    def get_password(self, s, u): return self.d.get((s, u))
    def set_password(self, s, u, p): self.d[(s, u)] = p
    def delete_password(self, s, u): self.d.pop((s, u), None)

kr = MemKR()
keyring.set_keyring(kr)
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
cfg_dir = provider_config.data_dir()
p_cfg = provider_config.load_config()
p_cfg["_top_unknown"] = {"v": 7}
inst = provider_config.ProviderInstance("abcd1234", "custom_json", "Demo", True, {"url": "http://127.0.0.1:9/u", "used_path": "u", "limit_path": "l"})
provider_config.add_instance(p_cfg, inst)
secrets_store.set_secret("abcd1234", "sk-test-never-disk-12345")
provider_config.save_config(p_cfg)
raw_cfg_text = provider_config.config_path().read_text(encoding="utf-8-sig")
assert "sk-test-never-disk-12345" not in raw_cfg_text
reloaded_p = provider_config.load_config()
assert reloaded_p.get("_top_unknown") == {"v": 7}
assert secrets_store.get_secret("abcd1234") == "sk-test-never-disk-12345"

usage_monitor.STATE_PATH.write_text(json.dumps({"x": -1080, "y": 950, "w": 320, "h": 443, "opacity": 75, "locked": True, "_keep": "usage"}), encoding="utf-8")
state = usage_monitor.load_config()
w = usage_monitor.UsageMonitorWidget(state, initial_rows=[])
worker = usage_monitor.CollectorWorker()
menu = usage_monitor.build_menu(w, worker, lambda: None)
w.context_menu = menu
menu_errs = validate_menu_contract(menu)
labels = extract_menu_labels(menu)
with mock.patch.object(menu, "popup") as pop:
    trigger_context_menu(w, QtCore.QPoint(100, 100))
    w.config["locked"] = False
    trigger_context_menu(w, QtCore.QPoint(100, 100))
    pop_count = pop.call_count
unknown_errs = validate_unknown_key_survival(usage_monitor.STATE_PATH, lambda: usage_monitor.save_config(w.config))
after_state = json.loads(usage_monitor.STATE_PATH.read_text(encoding="utf-8-sig"))
print("RESULT_JSON:" + json.dumps({
    "menu_errs": menu_errs,
    "has_refresh": "Refresh usage now" in labels,
    "pop_count": pop_count,
    "unknown_errs": unknown_errs,
    "keep": after_state.get("_keep"),
    "opacity": after_state.get("opacity"),
    "secret_safe": True,
}))
w.close()
"""
        res = _run_probe(code, self.tmp / "usage")
        self.assertEqual(res["menu_errs"], [])
        self.assertTrue(res["has_refresh"])
        self.assertEqual(res["pop_count"], 2)
        self.assertEqual(res["unknown_errs"], [])
        self.assertEqual(res["keep"], "usage")
        self.assertEqual(res["opacity"], 75)
        self.assertTrue(res["secret_safe"])

    def test_desktop_monitor_contract_and_disk_menu(self) -> None:
        code = r"""
import json, os, sys
from pathlib import Path
from unittest import mock
from PySide6 import QtCore, QtWidgets
sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "desktop-monitor"))
import desktop_monitor as dm
from widget_core.contract import extract_menu_labels, trigger_context_menu, validate_menu_contract, validate_unknown_key_survival
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
dm.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
dm.CONFIG_PATH.write_text(json.dumps({"x": -322, "y": 947, "w": 321, "opacity": 0.5, "locked": True, "service_port": 50778, "_keep": "desktop"}), encoding="utf-8")
cfg = dm.normalise_config(dm.load_config())
w = dm.MonitorWidget(cfg)
with mock.patch.object(dm.QSystemTrayIcon, "isSystemTrayAvailable", return_value=False):
    dm.build_tray(w)
menu_errs = validate_menu_contract(w.context_menu)
labels = extract_menu_labels(w.context_menu)
w._disk_zones = [(QtCore.QRectF(0, 260, 320, 40), "C:\\")]
with mock.patch.object(w, "show_disk_menu") as disk_mock, mock.patch.object(w.context_menu, "popup") as pop_mock:
    # Disk row right-click -> disk menu
    w.mousePressEvent(dm.QtGui.QMouseEvent(QtCore.QEvent.MouseButtonPress, QtCore.QPointF(50, 280), QtCore.QPointF(50, 280), QtCore.Qt.RightButton, QtCore.Qt.RightButton, QtCore.Qt.NoModifier))
    # Body right-click -> unified card menu
    trigger_context_menu(w, QtCore.QPoint(50, 50))
    disk_calls = disk_mock.call_count
    pop_calls = pop_mock.call_count
unknown_errs = validate_unknown_key_survival(dm.CONFIG_PATH, lambda: dm.save_config(w.config))
after = json.loads(dm.CONFIG_PATH.read_text(encoding="utf-8-sig"))
print("RESULT_JSON:" + json.dumps({
    "menu_errs": menu_errs,
    "has_io": "Show disk I/O" in labels,
    "has_record": "Record stats every 30 min" in labels,
    "disk_calls": disk_calls,
    "pop_calls": pop_calls,
    "unknown_errs": unknown_errs,
    "keep": after.get("_keep"),
    "service_port": after.get("service_port"),
    "opacity": after.get("opacity"),
}))
w.close()
"""
        res = _run_probe(code, self.tmp / "desktop")
        self.assertEqual(res["menu_errs"], [])
        self.assertTrue(res["has_io"])
        self.assertTrue(res["has_record"])
        self.assertEqual(res["disk_calls"], 1)
        self.assertEqual(res["pop_calls"], 1)
        self.assertEqual(res["unknown_errs"], [])
        self.assertEqual(res["keep"], "desktop")
        self.assertEqual(res["service_port"], 50778)
        self.assertAlmostEqual(res["opacity"], 0.5)

    def test_companion_server_imports_and_api_endpoints(self) -> None:
        code = r"""
import json, os, sys
sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "mobile-companion"))
import sync_server
client = sync_server.app.test_client()
codes = {}
for ep in ("/api/status", "/api/desktop-monitor", "/api/todo", "/api/goals", "/api/usage-monitor", "/api/widget-background"):
    r = client.get(ep, environ_base={"REMOTE_ADDR": "127.0.0.1"})
    codes[ep] = r.status_code
print("RESULT_JSON:" + json.dumps({"codes": codes, "selftest": sync_server.run_selftest()}))
"""
        res = _run_probe(code, self.tmp / "companion")
        self.assertEqual(res["selftest"], 0)
        for ep, code_num in res["codes"].items():
            self.assertEqual(code_num, 200, f"{ep} returned {code_num}")

    def test_sample_future_widget_full_lifecycle_with_lock_controller(self) -> None:
        code = r"""
import importlib.util, json, os, sys
from pathlib import Path
from unittest import mock
from PySide6 import QtCore, QtWidgets
sys.path.insert(0, os.getcwd())
from widget_core.contract import trigger_context_menu, validate_menu_contract, validate_resize_bounds, validate_unknown_key_survival, validate_widget_registration
from widget_core.examples.sample_widget import SampleNoteWidget
from widget_core.layout_lock import LayoutLockClient

# Portable stub controller so standalone Windows/Linux checkouts run without external _shared/.
stub_dir = Path(os.environ["APPDATA"]) / "_stub_controller"
stub_dir.mkdir(parents=True, exist_ok=True)
lock_script = stub_dir / "desktop_layout_lock.py"
lock_script.write_text(
    '''import json, os, sys
from pathlib import Path
def _store_path(): return Path(os.environ["DESKTOP_LAYOUT_LOCK_DIR"]) / "profiles.json"
def _load(): return json.loads(_store_path().read_text(encoding="utf-8-sig"))
def _save(d): _store_path().write_text(json.dumps(d, indent=2), encoding="utf-8")
def widget_key(proc, title):
    p, t = proc.strip().lower(), title.strip().lower()
    if p in ("python.exe", "pythonw.exe", "samplefuturewidget.exe") and t == "sample future widget":
        return f"{p}|{t}"
    return None
def sync_widget_spot(key, x, y, w, h):
    s = _load()
    topo = next(iter(s["profiles"]))
    s["profiles"][topo]["widgets"][key.strip().lower()] = [int(x), int(y), int(w), int(h)]
    _save(s)
    return True
if __name__ == "__main__":
    if len(sys.argv) >= 7 and sys.argv[1] == "update-widget":
        sync_widget_spot(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6])
''',
    encoding="utf-8",
)
spec = importlib.util.spec_from_file_location("_portable_lock_stub", lock_script)
lock_mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = lock_mod
spec.loader.exec_module(lock_mod)

lock_dir = Path(os.environ["APPDATA"]) / "DesktopLayoutLock"
os.environ["DESKTOP_LAYOUT_LOCK_DIR"] = str(lock_dir)
topo = "SAM#1"
lock_dir.mkdir(parents=True, exist_ok=True)
(lock_dir / "profiles.json").write_text(json.dumps({
    "locked": True,
    "profiles": {
        topo: {
            "saved_at": "2026-12-20 00:00:00",
            "displays": {},
            "icons": {},
            "widgets": {"pythonw.exe|flipper zero live": [20, 20, 600, 270]},
        }
    },
}), encoding="utf-8")

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
cfg = Path(os.environ["APPDATA"]) / "DesktopWidgets" / "SampleFutureWidget" / "config.json"
client = LayoutLockClient(controller_dir=stub_dir, data_dir=lock_dir)
w = SampleNoteWidget(config_path=cfg, layout_lock=client, register=True)
w.show()
menu_errs = validate_menu_contract(w.context_menu)
reg_errs = validate_widget_registration(w.spec, lock_mod)
resize_errs = validate_resize_bounds(w, (260, 150), (640, 520), lambda x, y: w.interaction.hit_test(QtCore.QPoint(x, y)))
unknown_errs = validate_unknown_key_survival(cfg, w.save_config)
with mock.patch.object(w.context_menu, "popup") as pop:
    w.set_locked(True)
    trigger_context_menu(w, QtCore.QPoint(40, 40))
    w.set_locked(False)
    trigger_context_menu(w, QtCore.QPoint(40, 40))
    pop_count = pop.call_count

assert client.set_global_locked(False)
assert not client.status().locked
key = w._lock_key()
assert lock_mod.sync_widget_spot(key, 200, 220, 340, 210)
st = lock_mod._load()
st["locked"] = True
lock_mod._save(st)
fresh_client = LayoutLockClient(controller_dir=stub_dir, data_dir=lock_dir)
with mock.patch("widget_core.layout_lock._probe_daemon_mutex", return_value=False):
    st_down = fresh_client.status()
with mock.patch("widget_core.layout_lock._probe_daemon_mutex", return_value=True):
    st_up = fresh_client.status()
reloaded = lock_mod._load()
widgets = reloaded["profiles"][topo]["widgets"]
print("RESULT_JSON:" + json.dumps({
    "menu_errs": menu_errs,
    "reg_errs": reg_errs,
    "resize_errs": resize_errs,
    "unknown_errs": unknown_errs,
    "pop_count": pop_count,
    "fresh_saved_locked": st_down.saved_locked,
    "fresh_enforcing": st_down.enforcing,
    "fresh_enforcing_when_running": st_up.enforcing,
    "sample_spot": widgets.get(key),
    "flipper_spot": widgets.get("pythonw.exe|flipper zero live"),
}))
w.close()
"""
        res = _run_probe(code, self.tmp / "sample")
        self.assertEqual(res["menu_errs"], [])
        self.assertEqual(res["reg_errs"], [])
        self.assertEqual(res["resize_errs"], [])
        self.assertEqual(res["unknown_errs"], [])
        self.assertEqual(res["pop_count"], 2)
        self.assertTrue(res["fresh_saved_locked"])
        self.assertFalse(res["fresh_enforcing"])
        self.assertTrue(res["fresh_enforcing_when_running"])
        self.assertEqual(res["sample_spot"], [200, 220, 340, 210])
        self.assertEqual(res["flipper_spot"], [20, 20, 600, 270])

    def test_real_aiwork_layout_lock_integration(self) -> None:
        env_script = os.environ.get("DESKTOP_LAYOUT_LOCK_SCRIPT", "").strip()
        candidates = []
        if env_script:
            candidates.append(Path(env_script))
        candidates.append(REPO_ROOT.parent / "_shared" / "desktop_layout_lock.py")
        lock_script = next((p for p in candidates if p.is_file()), None)
        if lock_script is None:
            self.skipTest("External _shared/desktop_layout_lock.py not present in standalone checkout")
        code = rf"""
import importlib.util, json, os, sys
from pathlib import Path
from PySide6 import QtWidgets
sys.path.insert(0, os.getcwd())
from widget_core.contract import validate_widget_registration
from widget_core.examples.sample_widget import SampleNoteWidget
from widget_core.layout_lock import LayoutLockClient

lock_script = Path(r"{lock_script}")
spec = importlib.util.spec_from_file_location("_real_lock_mod", lock_script)
lock_mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = lock_mod
spec.loader.exec_module(lock_mod)

lock_dir = Path(os.environ["APPDATA"]) / "DesktopLayoutLock"
os.environ["DESKTOP_LAYOUT_LOCK_DIR"] = str(lock_dir)
disp = lock_mod.Display(r"\\.\DISPLAY1", "SAM#1", "NVIDIA", 0, 0, 2560, 1440, 60, 0, True)
topo = lock_mod.topology_key([disp])
lock_dir.mkdir(parents=True, exist_ok=True)
lock_mod.write_controller_info()
lock_mod.save_store({{
    "locked": True,
    "profiles": {{
        topo: {{
            "saved_at": "2026-12-20 00:00:00",
            "displays": {{disp.monitor_id: disp.to_json()}},
            "icons": {{}},
            "widgets": {{"pythonw.exe|flipper zero live": [20, 20, 600, 270]}},
        }}
    }},
}})
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
cfg = Path(os.environ["APPDATA"]) / "DesktopWidgets" / "SampleFutureWidget" / "config.json"
client = LayoutLockClient(controller_dir=lock_script.parent, data_dir=lock_dir)
w = SampleNoteWidget(config_path=cfg, layout_lock=client, register=True)
reg_errs = validate_widget_registration(w.spec, lock_mod)
key = w._lock_key()
assert lock_mod.sync_widget_spot(key, 600, 300, 480, 600, displays=[disp])
reloaded = lock_mod.load_store()["profiles"][topo]["widgets"]
print("RESULT_JSON:" + json.dumps({{
    "reg_errs": reg_errs,
    "sample_spot": reloaded.get(key),
    "flipper_spot": reloaded.get("pythonw.exe|flipper zero live"),
}}))
w.close()
"""
        res = _run_probe(code, self.tmp / "real_lock")
        self.assertEqual(res["reg_errs"], [])
        self.assertEqual(res["sample_spot"], [600, 300, 480, 600])
        self.assertEqual(res["flipper_spot"], [20, 20, 600, 270])


if __name__ == "__main__":
    unittest.main()
