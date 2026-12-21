"""Tests for widget_core.config, widget_core.registry, and negative contract checks."""

from __future__ import annotations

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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtWidgets  # noqa: E402

from widget_core import (  # noqa: E402
    WidgetSpec,
    app_data_dir,
    desktop_monitor_spec,
    instance_key,
    legacy_background_path,
    load_json_config,
    load_registry,
    merge_save_json,
    read_background_config,
    register_widget,
    save_background_config,
    save_json_config,
    todo_widget_spec,
    unregister_widget,
    usage_monitor_spec,
    validate_widget_spec,
)
from widget_core.contract import (  # noqa: E402
    validate_menu_contract,
    validate_unknown_key_survival,
    validate_widget_registration,
)
from widget_core.examples.sample_widget import SampleNoteWidget  # noqa: E402

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wc_cfg_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = mock.patch.dict(
            os.environ,
            {"APPDATA": str(self.tmp), "XDG_CONFIG_HOME": str(self.tmp)},
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_unknown_keys_and_bom_survive_load_and_save(self) -> None:
        cfg = self.tmp / "DesktopWidgets" / "TestWidget" / "config.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(
            json.dumps({"w": 400, "unknown_key": {"alpha": 1}, "future_flag": True}),
            encoding="utf-8-sig",
        )
        loaded = load_json_config(cfg, {"w": 320, "h": 448})
        self.assertEqual(loaded["w"], 400)
        self.assertEqual(loaded["h"], 448)
        self.assertEqual(loaded["unknown_key"], {"alpha": 1})
        loaded["w"] = 420
        save_json_config(cfg, loaded)
        reloaded = load_json_config(cfg)
        self.assertEqual(reloaded["unknown_key"], {"alpha": 1})
        self.assertTrue(reloaded["future_flag"])
        self.assertEqual(reloaded["w"], 420)

    def test_preserve_disk_unknown_keeps_unloaded_keys(self) -> None:
        cfg = app_data_dir("PreserveTest") / "config.json"
        cfg.write_text(json.dumps({"a": 1, "keep_me": "yes"}), encoding="utf-8")
        save_json_config(cfg, {"a": 2}, preserve_disk_unknown=True)
        self.assertEqual(load_json_config(cfg), {"a": 2, "keep_me": "yes"})
        merged = merge_save_json(cfg, {"b": 3})
        self.assertEqual(merged, {"a": 2, "keep_me": "yes", "b": 3})

    def test_shared_background_merges_without_touching_legacy(self) -> None:
        self.assertIsNone(legacy_background_path())
        primary = self.tmp / "DesktopWidgets" / "widget_background.json"
        legacy = self.tmp / "legacy_bg" / "widget_background.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        orig_legacy = json.dumps({"image_path": "old.png", "blur_radius": 9.0})
        legacy.write_text(orig_legacy, encoding="utf-8")
        loaded = read_background_config(primary, legacy)
        self.assertEqual(loaded["blur_radius"], 9.0)
        save_background_config({"tint_opacity": 0.45}, primary, legacy)
        saved = json.loads(primary.read_text(encoding="utf-8"))
        self.assertEqual(saved["tint_opacity"], 0.45)
        self.assertEqual(saved["image_path"], "old.png")
        self.assertEqual(legacy.read_text(encoding="utf-8"), orig_legacy)

    def test_instance_key_suffix_only_when_env_set(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DESKTOP_WIDGETS_INSTANCE_SUFFIX", None)
            self.assertEqual(instance_key("DesktopWidgets.TodoWidget"), "DesktopWidgets.TodoWidget")
        with mock.patch.dict(os.environ, {"DESKTOP_WIDGETS_INSTANCE_SUFFIX": "iso-1_test"}):
            self.assertEqual(
                instance_key("DesktopWidgets.TodoWidget"),
                "DesktopWidgets.TodoWidget.iso-1_test",
            )


class RegistryAndNegativeContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wc_reg_"))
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

    def test_builtin_specs_validate_and_pinned_semantics_hold(self) -> None:
        todo = todo_widget_spec()
        usage = usage_monitor_spec()
        desktop = desktop_monitor_spec()
        for spec in (todo, usage, desktop):
            validate_widget_spec(spec)
        self.assertFalse(todo.pinned_restart)
        self.assertFalse(todo.supports_desktop_pin)
        self.assertTrue(usage.pinned_restart)
        self.assertTrue(desktop.pinned_restart)

    def test_register_reload_unregister_roundtrip(self) -> None:
        reg_path = self.tmp / "DesktopWidgets" / "widget_registry.json"
        spec = WidgetSpec(
            "sample_note",
            "Sample Note",
            "Sample Note Widget",
            ["pythonw.exe", "SampleNote.exe"],
            "config.json",
        )
        register_widget(spec, reg_path)
        loaded = load_registry(reg_path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].window_title, "Sample Note Widget")
        self.assertTrue(unregister_widget("sample_note", reg_path))
        self.assertEqual(load_registry(reg_path), [])

    def test_negative_rejects_blank_or_short_title_for_pythonw(self) -> None:
        bad_blank = WidgetSpec("bad1", "Bad", "", ["pythonw.exe"], "c.json")
        with self.assertRaises(ValueError):
            validate_widget_spec(bad_blank)
        bad_short = WidgetSpec("bad2", "Bad", "ab", ["pythonw.exe"], "c.json")
        with self.assertRaises(ValueError):
            validate_widget_spec(bad_short)

    def test_negative_rejects_invalid_pinned_restart_and_sizes(self) -> None:
        bad_pin = WidgetSpec("bad3", "Bad Pin", "My Widget", ["MyWidget.exe"], "c.json",
                             pinned_restart=True, executable_name=None, supports_desktop_pin=True)
        with self.assertRaises(ValueError):
            validate_widget_spec(bad_pin)
        bad_pin2 = WidgetSpec("bad4", "Bad Pin", "My Widget", ["MyWidget.exe"], "c.json",
                              pinned_restart=True, executable_name="MyWidget.exe", supports_desktop_pin=False)
        with self.assertRaises(ValueError):
            validate_widget_spec(bad_pin2)
        bad_size = WidgetSpec("bad5", "Bad Size", "My Widget", ["MyWidget.exe"], "c.json",
                              min_size=(500, 400), max_size=(300, 400))
        with self.assertRaises(ValueError):
            validate_widget_spec(bad_size)

    def test_negative_menu_contract_catches_missing_and_misordered_items(self) -> None:
        menu = QtWidgets.QMenu()
        menu.addAction("Quit")
        menu.addAction("Settings...")
        errs = validate_menu_contract(menu)
        self.assertTrue(any("out of canonical order" in e for e in errs))
        self.assertTrue(any("Lock Position" in e for e in errs))

    def test_negative_unknown_key_drop_detected(self) -> None:
        cfg = self.tmp / "drop.json"
        save_json_config(cfg, {"a": 1})
        errs = validate_unknown_key_survival(cfg, lambda: save_json_config(cfg, {"a": 2}))
        self.assertEqual(len(errs), 1)
        self.assertIn("_unknown_contract_key", errs[0])

    def test_negative_missing_lock_registration_detected(self) -> None:
        spec = WidgetSpec("unreg", "Unregistered", "Ghost Widget", ["Ghost.exe"], "c.json")
        fake_lock = mock.Mock(widget_key=mock.Mock(return_value=None))
        errs = validate_widget_registration(spec, fake_lock)
        self.assertEqual(len(errs), 1)
        self.assertIn("returned None", errs[0])

    def test_sample_future_widget_passes_menu_and_config_contract(self) -> None:
        cfg = self.tmp / "DesktopWidgets" / "Sample" / "config.json"
        w = SampleNoteWidget(config_path=cfg, register=True)
        self.addCleanup(w.deleteLater)
        self.assertEqual(validate_menu_contract(w.context_menu), [])
        self.assertEqual(validate_unknown_key_survival(cfg, w.save_config), [])
        self.assertFalse(w.menu_handles.rearrange.isEnabled())  # controller absent

    def test_concurrent_register_widget_preserves_all_entries(self) -> None:
        import threading

        reg_path = self.tmp / "DesktopWidgets" / "widget_registry.json"
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                spec = WidgetSpec(
                    widget_id=f"concurrent_{idx}",
                    display_name=f"Concurrent {idx}",
                    window_title=f"Concurrent Widget {idx}",
                    process_names=["pythonw.exe", f"Concurrent{idx}.exe"],
                    config_path=str(self.tmp / "DesktopWidgets" / f"c{idx}.json"),
                )
                register_widget(spec, reg_path)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        ids = {s.widget_id for s in load_registry(reg_path)}
        self.assertEqual(ids, {f"concurrent_{i}" for i in range(12)})

    def test_concurrent_merge_save_and_background_preserve_disjoint_keys(self) -> None:
        import threading
        from widget_core.config import merge_save_json, save_background_config, read_background_config

        cfg_path = self.tmp / "merge_target.json"
        bg_path = self.tmp / "bg_target.json"
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                merge_save_json(cfg_path, {f"k_{idx}": idx})
                save_background_config({f"bg_{idx}": idx}, config_path=bg_path)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        merged = load_json_config(cfg_path)
        bg = read_background_config(config_path=bg_path)
        for i in range(10):
            self.assertEqual(merged.get(f"k_{i}"), i)
            self.assertEqual(bg.get(f"bg_{i}"), i)

    def test_sample_widget_autostart_script_runs_standalone(self) -> None:
        import subprocess

        script = REPO_ROOT / "widget_core" / "examples" / "sample_widget.py"
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["QT_QPA_PLATFORM"] = "offscreen"
        proc = subprocess.run(
            [sys.executable, str(script), "--selftest"],
            cwd=str(self.tmp),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()
