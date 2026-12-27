from __future__ import annotations

import csv
import datetime
import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

COMPANION_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = COMPANION_DIR.parent
TODO_APP_DIR = REPO_ROOT / "todo-widget" / "app"
USAGE_DIR = REPO_ROOT / "usage-monitor"
for _p in (COMPANION_DIR, REPO_ROOT, TODO_APP_DIR, USAGE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from goals_manager import GoalsManager
from todo_manager import TodoListManager
import provider_config
from widget_core.layout_lock import GlobalLockStatus

from server_modules import desktop_control, goals_todo, local_models, prep_keepawake


class _FakeProc:
    def __init__(self, pid: int, name: str, cmdline=None, exe: str = "", create_time: float = 1700000000.0):
        self.pid = pid
        self.info = {
            "pid": pid,
            "name": name,
            "cmdline": cmdline if cmdline is not None else [],
            "exe": exe,
            "create_time": create_time,
        }
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True


class LocalModelsTest(unittest.TestCase):
    def _make_config(self, vault_root: str = "", runner_script: str = "") -> dict:
        return {
            "local_models": {
                "hosts": [
                    {
                        "id": "local",
                        "label": "This PC",
                        "is_local": True,
                        "vram_gb": 16,
                        "ollama": {
                            "enabled": True,
                            "base_url": "http://127.0.0.1:11434",
                            "start_command": ["ollama.exe", "serve"],
                            "process_names": ["ollama.exe", "ollama app.exe"],
                        },
                        "llama_server": {
                            "enabled": True,
                            "base_url": "http://127.0.0.1:8080",
                            "vault_root": vault_root,
                            "runner_script": runner_script,
                            "python_exe": sys.executable,
                            "default_args": ["--port", "8080", "--ctx", "81920"],
                            "paseo_lane": True,
                        },
                    },
                    {
                        "id": "remote_box",
                        "label": "Remote Server",
                        "is_local": False,
                        "vram_gb": 8,
                        "ssh_target": "svc@remote-box",
                        "ollama_service": "ollama.service",
                        "ollama": {
                            "enabled": True,
                            "base_url": "http://remote-box:11434",
                            "auto_start_on_load": True,
                            "paseo_lane": True,
                        },
                    },
                ]
            }
        }

    def test_dynamic_ollama_and_vault_gguf_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            model_dir = vault / "llms" / "sample-model-q4"
            model_dir.mkdir(parents=True)
            (model_dir / "sample-model-00001-of-00002.gguf").write_bytes(b"a" * 1024)
            (model_dir / "sample-model-00002-of-00002.gguf").write_bytes(b"b" * 1024)
            (model_dir / "sample-model-00010-of-00012.gguf").write_bytes(b"c" * 1024)
            (model_dir / "mmproj-sample-f16.gguf").write_bytes(b"m" * 512)
            emb_dir = vault / "embeddings"
            emb_dir.mkdir(parents=True)
            (emb_dir / "embed-tiny.gguf").write_bytes(b"e" * 2048)

            cfg = self._make_config(vault_root=str(vault), runner_script=str(Path(tmp) / "run.py"))
            fake_poller = SimpleNamespace(
                get_snapshot=lambda: {"vram_used": 6.0, "vram_total": 16.0, "vram_pct": 37.5}
            )
            ctrl = local_models.LocalModelController(lambda: cfg, hardware_poller_getter=lambda: fake_poller)

            def fake_http(url: str, method: str = "GET", payload=None, timeout: float = 3.0):
                if url == "http://127.0.0.1:11434/api/version":
                    return 200, {"version": "0.6.1"}, None
                if url == "http://127.0.0.1:11434/api/tags":
                    return 200, {"models": [{"name": "alpha:7b", "size": 4 * (1024**3)}]}, None
                if url == "http://127.0.0.1:11434/api/ps":
                    return 200, {"models": [{"name": "alpha:7b", "size_vram": 4 * (1024**3), "expires_at": "never"}]}, None
                if url == "http://127.0.0.1:8080/health":
                    return 200, {"status": "ok"}, None
                if url == "http://127.0.0.1:8080/v1/models":
                    return 200, {"data": [{"id": "sample-model-00001-of-00002.gguf"}]}, None
                if url == "http://remote-box:11434/api/version":
                    return 200, {"version": "0.6.0"}, None
                if url == "http://remote-box:11434/api/tags":
                    return 200, {"models": [{"name": "beta:3b", "size": 2 * (1024**3)}]}, None
                if url == "http://remote-box:11434/api/ps":
                    return 200, {"models": []}, None
                return None, None, "unreachable"

            with mock.patch.object(local_models, "_http_json", side_effect=fake_http), \
                    mock.patch.object(prep_keepawake, "detect_active_game", return_value=None), \
                    mock.patch.object(prep_keepawake, "is_obs_running", return_value=False):
                status = ctrl.get_status(refresh_vault=True)

            self.assertEqual(len(status["hosts"]), 2)
            local_host = status["hosts"][0]
            self.assertTrue(local_host["online"])
            self.assertEqual(local_host["vram"]["total_mb"], 16384.0)
            self.assertEqual(local_host["vram"]["used_mb"], 6144.0)
            self.assertEqual(local_host["vram"]["used_gb"], 6.0)
            self.assertEqual(local_host["vram"]["total_gb"], 16.0)
            active_names = [m["id"] for m in local_host["active_models"]]
            self.assertIn("alpha:7b", active_names)
            self.assertIn("llms/sample-model-q4/sample-model-00001-of-00002", active_names)

            ollama_models = local_host["backends"]["ollama"]["models"]
            self.assertEqual(len(ollama_models), 1)
            self.assertEqual(ollama_models[0]["id"], "alpha:7b")
            self.assertTrue(ollama_models[0]["loaded"])

            llama_models = local_host["backends"]["llama_server"]["models"]
            ids = [m["id"] for m in llama_models]
            self.assertIn("llms/sample-model-q4/sample-model-00001-of-00002", ids)
            self.assertIn("embeddings/embed-tiny", ids)
            self.assertFalse(any("00002-of-" in i for i in ids))
            self.assertFalse(any("00010-of-" in i for i in ids))
            self.assertFalse(any("mmproj" in i for i in ids))
            sample = next(m for m in llama_models if "sample-model-00001-of-00002" in m["id"])
            self.assertTrue(sample["has_mmproj"])
            self.assertTrue(sample["loaded"])
            self.assertTrue(sample["paseo_active"])
            self.assertEqual(sample["query"], "sample-model-q4/sample-model-00001-of-00002.gguf")
            emb = next(m for m in llama_models if m["id"] == "embeddings/embed-tiny")
            self.assertEqual(emb["query"], "embed-tiny.gguf")

    def test_local_alias_and_llama_query_and_embeddings_arg(self) -> None:
        cfg = self._make_config(vault_root="/vault", runner_script="/runner/run_vault_model.py")
        cfg["local_models"]["hosts"][0]["id"] = "big_fella"
        ctrl = local_models.LocalModelController(lambda: cfg)
        self.assertEqual(ctrl._get_host_cfg("local")["id"], "big_fella")
        self.assertEqual(ctrl._get_host_cfg("this_pc")["id"], "big_fella")

        llama_cfg = cfg["local_models"]["hosts"][0]["llama_server"]
        with mock.patch.object(local_models.subprocess, "Popen") as mock_popen:
            ctrl._load_llama_bg(
                "big_fella",
                dict(llama_cfg),
                {
                    "id": "llms/sample-dir/model.gguf",
                    "stem": "model",
                    "query": "sample-dir/model.gguf",
                    "path": "/vault/llms/sample-dir/model.gguf",
                    "category": "llms",
                },
            )
            argv_llm = mock_popen.call_args[0][0]
            self.assertEqual(argv_llm[2], "sample-dir/model.gguf")
            self.assertNotIn("--embeddings", argv_llm)

            ctrl._load_llama_bg(
                "big_fella",
                dict(llama_cfg),
                {
                    "id": "embeddings/embed-tiny",
                    "stem": "embed-tiny",
                    "query": "embed-tiny.gguf",
                    "path": "/vault/embeddings/embed-tiny.gguf",
                    "category": "embeddings",
                },
            )
            argv_emb = mock_popen.call_args[0][0]
            self.assertEqual(argv_emb[2], "embed-tiny.gguf")
            self.assertIn("--embeddings", argv_emb)

    def test_vault_unreachable_does_not_crash(self) -> None:
        cfg = self._make_config(vault_root="/nonexistent/unreachable/vault/path")
        ctrl = local_models.LocalModelController(lambda: cfg)
        with mock.patch.object(local_models, "_http_json", return_value=(None, None, "err")), \
                mock.patch.object(prep_keepawake, "detect_active_game", return_value=None), \
                mock.patch.object(prep_keepawake, "is_obs_running", return_value=False):
            status = ctrl.get_status(refresh_vault=True)
        self.assertEqual(status["hosts"][0]["backends"]["llama_server"]["models"], [])

    def test_game_mode_blocks_local_model_start(self) -> None:
        cfg = self._make_config()
        ctrl = local_models.LocalModelController(lambda: cfg)

        def fake_http(url: str, method: str = "GET", payload=None, timeout: float = 3.0):
            if url.endswith("/api/version"):
                return 200, {"version": "0.6.1"}, None
            if url.endswith("/api/tags"):
                return 200, {"models": [{"name": "alpha:7b", "size": 1000}]}, None
            if url.endswith("/api/ps"):
                return 200, {"models": []}, None
            return None, None, "offline"

        with mock.patch.object(local_models, "_http_json", side_effect=fake_http), \
                mock.patch.object(prep_keepawake, "detect_active_game", return_value="Deadlock"):
            code, payload = ctrl.toggle_model("local", "ollama", "alpha:7b", "on")

        self.assertEqual(code, 409)
        self.assertEqual(payload["code"], "game_active")
        self.assertEqual(payload["game"], "Deadlock")

    def test_vram_conflict_and_force_swap(self) -> None:
        cfg = self._make_config()
        ctrl = local_models.LocalModelController(lambda: cfg)
        unloaded_calls: list[dict] = []
        bg_started = threading.Event()

        def fake_http(url: str, method: str = "GET", payload=None, timeout: float = 3.0):
            if url == "http://127.0.0.1:11434/api/version":
                return 200, {"version": "0.6.1"}, None
            if url == "http://127.0.0.1:11434/api/tags":
                return 200, {"models": [{"name": "m1:latest", "size": 1000}, {"name": "m2:latest", "size": 1000}]}, None
            if url == "http://127.0.0.1:11434/api/ps":
                return 200, {"models": [{"name": "m1:latest", "size_vram": 4 * (1024**3)}]}, None
            if url == "http://127.0.0.1:11434/api/generate" and method == "POST":
                if payload and payload.get("keep_alive") == 0:
                    unloaded_calls.append(payload)
                else:
                    bg_started.set()
                return 200, {"done": True}, None
            return None, None, "offline"

        with mock.patch.object(local_models, "_http_json", side_effect=fake_http), \
                mock.patch.object(prep_keepawake, "detect_active_game", return_value=None), \
                mock.patch.object(prep_keepawake, "is_obs_running", return_value=True):
            code_conflict, body_conflict = ctrl.toggle_model("local", "ollama", "m2:latest", "on", force_swap=False)
            self.assertEqual(code_conflict, 409)
            self.assertEqual(body_conflict["code"], "vram_conflict")
            self.assertTrue(body_conflict["can_swap"])
            self.assertEqual(body_conflict["conflicting_models"][0]["model_id"], "m1:latest")

            code_swap, body_swap = ctrl.toggle_model("local", "ollama", "m2:latest", "on", force_swap=True)
            self.assertEqual(code_swap, 202)
            self.assertEqual(body_swap["status"], "loading")
            self.assertTrue(body_swap["obs_warning"])
            self.assertTrue(bg_started.wait(timeout=2.0))
            self.assertEqual(unloaded_calls, [{"model": "m1:latest", "keep_alive": 0}])

    def test_paseo_confirm_required_and_port_targeted_llama_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "llms").mkdir()
            (vault / "llms" / "primary.gguf").write_bytes(b"x" * 1024)
            cfg = self._make_config(vault_root=str(vault), runner_script=str(vault / "run.py"))
            ctrl = local_models.LocalModelController(lambda: cfg)

            p8080 = _FakeProc(101, "llama-server.exe", ["llama-server.exe", "-m", "primary.gguf", "--port", "8080"])
            p8090 = _FakeProc(202, "llama-server.exe", ["llama-server.exe", "-m", "other.gguf", "--port", "8090"])

            def fake_http(url: str, method: str = "GET", payload=None, timeout: float = 3.0):
                if url == "http://127.0.0.1:8080/health":
                    return 200, {"status": "ok"}, None
                if url == "http://127.0.0.1:8080/v1/models":
                    return 200, {"data": [{"id": "primary.gguf"}]}, None
                return None, None, "offline"

            with mock.patch.object(local_models, "_http_json", side_effect=fake_http), \
                    mock.patch.object(local_models.psutil, "process_iter", return_value=[p8080, p8090]):
                code_409, body_409 = ctrl.toggle_model("local", "llama_server", "llms/primary", "off", confirm_paseo=False)
                self.assertEqual(code_409, 409)
                self.assertEqual(body_409["code"], "paseo_active")
                self.assertTrue(body_409["requires_confirm"])
                self.assertFalse(p8080.terminated)

                code_ok, body_ok = ctrl.toggle_model("local", "llama_server", "llms/primary", "off", confirm_paseo=True)
                self.assertEqual(code_ok, 200)
                self.assertEqual(body_ok["status"], "unloaded")
                self.assertTrue(p8080.terminated)
                self.assertFalse(p8090.terminated)

    def test_unknown_model_rejected_and_remote_autostart(self) -> None:
        cfg = self._make_config()
        ctrl = local_models.LocalModelController(lambda: cfg)
        remote_online = {"up": False}
        bg_loaded = threading.Event()

        def fake_http(url: str, method: str = "GET", payload=None, timeout: float = 3.0):
            if url.startswith("http://remote-box:11434"):
                if not remote_online["up"]:
                    return None, None, "refused"
                if url.endswith("/api/version"):
                    return 200, {"version": "0.6.1"}, None
                if url.endswith("/api/tags"):
                    return 200, {"models": [{"name": "remote-coder:7b", "size": 1000}]}, None
                if url.endswith("/api/ps"):
                    return 200, {"models": []}, None
                if url.endswith("/api/generate"):
                    bg_loaded.set()
                    return 200, {"done": True}, None
            return None, None, "offline"

        def fake_ssh_run(cmd, **kwargs):
            remote_online["up"] = True
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with mock.patch.object(local_models, "_http_json", side_effect=fake_http), \
                mock.patch.object(local_models.subprocess, "run", side_effect=fake_ssh_run) as mock_ssh:
            code_bad, body_bad = ctrl.toggle_model("remote_box", "ollama", "injected; rm -rf /", "on")
            self.assertEqual(code_bad, 404)
            self.assertEqual(body_bad["code"], "unknown_model")

            remote_online["up"] = False
            code_ok, body_ok = ctrl.toggle_model("remote_box", "ollama", "remote-coder:7b", "on")
            self.assertEqual(code_ok, 202)
            self.assertEqual(body_ok["status"], "loading")
            self.assertTrue(bg_loaded.wait(timeout=2.0))
            self.assertIn("sudo -n /usr/bin/systemctl start ollama.service", mock_ssh.call_args[0][0][-1])

    def test_toggle_daemon_remote_graceful_sudoers_stop(self) -> None:
        cfg = self._make_config()
        ctrl = local_models.LocalModelController(lambda: cfg)
        unloaded: list[str] = []

        def fake_http(url: str, method: str = "GET", payload=None, timeout: float = 3.0):
            if url.endswith("/api/version"):
                return 200, {"version": "0.6.1"}, None
            if url.endswith("/api/tags"):
                return 200, {"models": [{"name": "remote-coder:7b", "size": 1000}]}, None
            if url.endswith("/api/ps"):
                return 200, {"models": [{"name": "remote-coder:7b", "size_vram": 1000}]}, None
            if url.endswith("/api/generate") and payload and payload.get("keep_alive") == 0:
                unloaded.append(payload["model"])
                return 200, {"done": True}, None
            return None, None, "offline"

        blocked_stop = subprocess.CompletedProcess(args=["ssh"], returncode=1, stdout="", stderr="sudo: a password is required")
        with mock.patch.object(local_models, "_http_json", side_effect=fake_http), \
                mock.patch.object(local_models.subprocess, "run", return_value=blocked_stop):
            code, payload = ctrl.toggle_daemon("remote_box", "ollama", "off", confirm_paseo=True)

        self.assertEqual(code, 200)
        self.assertTrue(payload["models_unloaded"])
        self.assertFalse(payload["daemon_stopped"])
        self.assertEqual(unloaded, ["remote-coder:7b"])


class GoalsTodoTest(unittest.TestCase):
    def test_goals_serialization_and_all_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gpath = Path(tmp) / "Goals.json"
            gbak = Path(tmp) / "Goals.json.bak"
            tpath = Path(tmp) / "ToDo.txt"
            tbak = Path(tmp) / "ToDo.txt.bak"
            gmgr = GoalsManager(str(gpath), str(gbak))
            gmgr.today_func = lambda: datetime.date(2026, 6, 10)
            tmgr = TodoListManager(str(tpath), str(tbak))

            code, added = goals_todo.add_goal(gmgr, {
                "title": "Ship Companion",
                "why": "Mobile control",
                "specific": "Build modules",
                "measurable": "100% tested",
                "end": "2026-07-01",
                "priority": 1,
            })
            self.assertEqual(code, 201)
            gid = added["goal"]["id"]
            self.assertEqual(added["goal"]["deadline"], "2026-07-01")
            self.assertEqual(added["goal"]["target"], "100% tested")
            self.assertEqual(added["goal"]["time_bound"]["end"], "2026-07-01")

            code2, added2 = goals_todo.add_goal(gmgr, {"title": "Second Goal", "priority": 2})
            self.assertEqual(code2, 201)
            gid2 = added2["goal"]["id"]

            c_step, _ = goals_todo.add_step(gmgr, gid, "Write server modules")
            self.assertEqual(c_step, 201)
            c_step2, _ = goals_todo.add_step(gmgr, gid, "Write tests")
            self.assertEqual(c_step2, 201)

            c_stuck, r_stuck = goals_todo.set_step_stuck(gmgr, gid, 1, True)
            self.assertEqual(c_stuck, 200)
            self.assertTrue(r_stuck["stuck"])

            c_note, r_note = goals_todo.add_step_note(gmgr, gid, 1, "Halfway done")
            self.assertEqual(c_note, 200)
            self.assertEqual(r_note["note"]["text"], "Halfway done")

            c_log, r_log = goals_todo.update_step_log(gmgr, gid, 1, note_text="Finished!", done=True)
            self.assertEqual(c_log, 200)
            self.assertTrue(r_log["step"]["done"])

            payload = goals_todo.serialize_goals_payload(gmgr)
            self.assertEqual(payload["count"], 2)
            self.assertEqual(payload["todays_focus"]["goal_id"], gid)
            self.assertEqual(payload["todays_focus"]["step_number"], 2)
            self.assertEqual(payload["today_focus"]["title"], "Ship Companion")
            self.assertEqual(payload["today_focus"]["text"], "Ship Companion \u00b7 Write tests")
            self.assertEqual(payload["goals"][0]["progress_pct"], 50)
            self.assertFalse(payload["goals"][0]["is_stale"])

            gmgr.today_func = lambda: datetime.date(2026, 6, 20)
            stale_payload = goals_todo.serialize_goals_payload(gmgr)
            self.assertTrue(stale_payload["goals"][0]["is_stale"])

            c_send, r_send = goals_todo.send_step_to_tasks(gmgr, gid, 2, todo_manager=tmgr)
            self.assertEqual(c_send, 200)
            self.assertIn("Write tests", r_send["added"]["text"])

            c_upd, r_upd = goals_todo.update_goal_fields(gmgr, gid, {"why": "Updated reason", "priority": 2})
            self.assertEqual(c_upd, 200)
            self.assertEqual(r_upd["goal"]["why"], "Updated reason")

            c_reord, r_reord = goals_todo.reorder_goals(gmgr, [gid2, gid])
            self.assertEqual(c_reord, 200)
            self.assertEqual(r_reord["goals"][0]["id"], gid2)

            gmgr.add_target(gid, "commits", 5, "commits", "week")
            c_tgt, r_tgt = goals_todo.log_target_entry(gmgr, gid, "commits", 2, note="Wave 1-A")
            self.assertEqual(c_tgt, 200)
            self.assertEqual(r_tgt["entry"]["value"], 2.0)

            c_tog, r_tog = goals_todo.toggle_step(gmgr, gid, 2, done=True)
            self.assertEqual(c_tog, 200)
            self.assertTrue(r_tog["done"])

            c_fin, r_fin = goals_todo.finish_goal(gmgr, gid)
            self.assertEqual(c_fin, 200)
            self.assertEqual(r_fin["goal"]["status"], "done")

            c_undo, r_undo = goals_todo.undo_goals(gmgr)
            self.assertEqual(c_undo, 200)
            self.assertTrue(r_undo["undone"])
            self.assertEqual(gmgr.get_goal(gid).status, "active")

    def test_priority_label_coercion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gmgr = GoalsManager(str(Path(tmp) / "Goals.json"), str(Path(tmp) / "Goals.json.bak"))
            c_lbl, added_lbl = goals_todo.add_goal(gmgr, {"title": "Priority label test", "priority": "high"})
            self.assertEqual(c_lbl, 201)
            self.assertEqual(added_lbl["goal"]["priority"], 1)
            gid = added_lbl["goal"]["id"]

            c_upd_med, r_upd_med = goals_todo.update_goal_fields(gmgr, gid, {"priority": "medium"})
            self.assertEqual(c_upd_med, 200)
            self.assertEqual(r_upd_med["goal"]["priority"], 3)

            c_upd_low, r_upd_low = goals_todo.update_goal_fields(gmgr, gid, {"priority": "low"})
            self.assertEqual(c_upd_low, 200)
            self.assertEqual(r_upd_low["goal"]["priority"], 5)

            c_bad, _ = goals_todo.add_goal(gmgr, {"title": "Bad priority", "priority": "urgent"})
            self.assertEqual(c_bad, 400)

    def test_todo_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "ToDo.txt"
            tbak = Path(tmp) / "ToDo.txt.bak"
            tmgr = TodoListManager(str(tpath), str(tbak))
            tmgr.add_item("First task")
            tmgr.add_item("Second task")
            tmgr.add_item("Third task")

            c_move, r_move = goals_todo.reorder_todo(tmgr, 3, 0)
            self.assertEqual(c_move, 200)
            self.assertTrue(r_move["moved"])
            items, _ = tmgr.read_items()
            self.assertEqual(items[0].text, "Third task")

            tmgr.mark_done(1)
            c_clear, r_clear = goals_todo.clear_done_todo(tmgr)
            self.assertEqual(c_clear, 200)
            self.assertEqual(r_clear["cleared_count"], 1)

            c_undo, r_undo = goals_todo.undo_todo(tmgr)
            self.assertEqual(c_undo, 200)
            self.assertTrue(r_undo["undone"])
            items_after, _ = tmgr.read_items()
            self.assertEqual(len(items_after), 3)

            tmgr.save_items(items_after, trailing_lines=["loose note one", "loose note two"])
            c_conv, r_conv = goals_todo.convert_notes_todo(tmgr)
            self.assertEqual(c_conv, 200)
            self.assertEqual(r_conv["converted_count"], 2)


class DesktopControlTest(unittest.TestCase):
    def test_widget_deck_list_and_control(self) -> None:
        procs = [
            _FakeProc(10, "DesktopMonitor.exe", ["DesktopMonitor.exe"]),
            _FakeProc(20, "pythonw.exe", ["pythonw.exe", "todo_widget.pyw"]),
            _FakeProc(30, "python.exe", ["python.exe", "sync_server.py"]),
        ]
        with mock.patch.object(desktop_control.psutil, "process_iter", return_value=procs):
            widgets = desktop_control.list_desktop_widgets({})
        by_id = {w["id"]: w for w in widgets}
        self.assertTrue(by_id["DesktopMonitor"]["running"])
        self.assertTrue(by_id["TodoWidget"]["running"])
        self.assertFalse(by_id["UsageMonitor"]["running"])

        code_bad, _ = desktop_control.control_desktop_widget("UnknownWidget", "start", {})
        self.assertEqual(code_bad, 404)

        fake_stop = _FakeProc(10, "DesktopMonitor.exe", ["DesktopMonitor.exe"])
        with mock.patch.object(desktop_control.psutil, "process_iter", return_value=[fake_stop]), \
                mock.patch.object(desktop_control.psutil, "Process", return_value=fake_stop):
            code_stop, res_stop = desktop_control.control_desktop_widget("DesktopMonitor", "stop", {})
        self.assertEqual(code_stop, 200)
        self.assertTrue(fake_stop.terminated)
        self.assertEqual(res_stop["stopped_pids"], [10])

    def test_custom_desktop_widgets_from_config(self) -> None:
        cfg = {
            "desktop_widgets": {
                "CustomCal": {
                    "name": "Calendar Widget",
                    "script_names": ["calendar_card.py"],
                    "command": [sys.executable, "/opt/widgets/calendar_card.py"],
                }
            }
        }
        procs = [_FakeProc(77, "pythonw.exe", ["pythonw.exe", "/opt/widgets/calendar_card.py"])]
        with mock.patch.object(desktop_control.psutil, "process_iter", return_value=procs):
            widgets = desktop_control.list_desktop_widgets(cfg)
        by_id = {w["id"]: w for w in widgets}
        self.assertIn("CustomCal", by_id)
        self.assertEqual(by_id["CustomCal"]["name"], "Calendar Widget")
        self.assertTrue(by_id["CustomCal"]["running"])
        self.assertTrue(by_id["CustomCal"]["can_control"])

        with mock.patch.object(desktop_control.psutil, "process_iter", return_value=procs):
            code_start, res_start = desktop_control.control_desktop_widget("CustomCal", "start", cfg)
        self.assertEqual(code_start, 200)
        self.assertTrue(res_start["already_running"])

        with mock.patch.object(desktop_control.psutil, "process_iter", return_value=procs), \
                mock.patch.object(desktop_control.psutil, "Process", return_value=procs[0]), \
                mock.patch.object(desktop_control.subprocess, "Popen", return_value=SimpleNamespace(pid=99)):
            code_r, res_r = desktop_control.restart_service("local", "CustomCal", cfg)
        self.assertEqual(code_r, 200)
        self.assertTrue(res_r["success"])
        self.assertEqual(res_r["pid"], 99)

    def test_layout_lock_wrappers(self) -> None:
        fake_status = GlobalLockStatus(
            available=True,
            running=True,
            locked=True,
            profile_exists=True,
            controller_dir="/tmp/ctrl",
            reason="",
            saved_locked=True,
        )
        fake_client = mock.MagicMock()
        fake_client.status.return_value = fake_status
        fake_client.set_global_locked.return_value = True
        fake_client.open_rearrange.return_value = True

        st = desktop_control.get_layout_lock_status(client=fake_client)
        self.assertTrue(st["available"])
        self.assertTrue(st["enforcing"])

        c_set, r_set = desktop_control.set_layout_lock(False, client=fake_client)
        self.assertEqual(c_set, 200)
        self.assertTrue(r_set["success"])
        fake_client.set_global_locked.assert_called_once_with(False)

        c_arr, r_arr = desktop_control.open_rearrange(client=fake_client)
        self.assertEqual(c_arr, 200)
        self.assertTrue(r_arr["success"])

    def test_services_restart_and_heal(self) -> None:
        cfg = {
            "remote_hosts": [
                {
                    "id": "box1",
                    "ssh_target": "svc@box1",
                    "services": [
                        {"unit": "app.service", "restartable": True},
                        {"unit": "locked.service", "restartable": False},
                    ],
                }
            ]
        }
        code_denied, _ = desktop_control.restart_service("box1", "locked.service", cfg)
        self.assertEqual(code_denied, 403)

        code_unlisted, _ = desktop_control.restart_service("box1", "evil.service; id", cfg)
        self.assertEqual(code_unlisted, 403)

        with mock.patch.object(
            desktop_control.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(args=["ssh"], returncode=0, stdout="", stderr=""),
        ) as mock_run:
            code_ok, res_ok = desktop_control.restart_service("box1", "app.service", cfg)
        self.assertEqual(code_ok, 200)
        self.assertTrue(res_ok["success"])
        self.assertIn("sudo -n /usr/bin/systemctl restart app.service", mock_run.call_args[0][0][-1])

        def fake_heal_ssh(cmd, **kwargs):
            remote_cmd = cmd[-1]
            if remote_cmd.startswith("systemctl is-active"):
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="inactive\n", stderr="")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with mock.patch.object(desktop_control.subprocess, "run", side_effect=fake_heal_ssh):
            c_heal, r_heal = desktop_control.heal_services("box1", cfg)
        self.assertEqual(c_heal, 200)
        self.assertEqual(r_heal["healed"], ["app.service"])

    def test_wallpapers_and_background_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wp_dir = Path(tmp) / "wallpapers"
            wp_dir.mkdir()
            img = wp_dir / "rust.png"
            img.write_bytes(b"\x89PNG\r\n")
            outside = Path(tmp) / "outside.png"
            outside.write_bytes(b"\x89PNG\r\n")
            bg_cfg = Path(tmp) / "widget_background.json"
            sync_cfg = {"wallpaper_dirs": [str(wp_dir)]}

            wps = desktop_control.list_wallpapers(sync_cfg)
            self.assertEqual(len(wps), 1)
            self.assertEqual(wps[0]["name"], "rust.png")

            c_ok, r_ok = desktop_control.update_background(
                {"image_path": str(img), "fit_mode": "desktop", "blur_radius": 8.0, "dark_tint": 40},
                sync_cfg,
                bg_config_path=bg_cfg,
            )
            self.assertEqual(c_ok, 200)
            self.assertEqual(r_ok["fit_mode"], "desktop")
            self.assertEqual(r_ok["tint_opacity"], 0.4)
            self.assertEqual(Path(r_ok["image_path"]), img.resolve())

            c_trav, _ = desktop_control.update_background(
                {"image_path": str(outside)},
                sync_cfg,
                bg_config_path=bg_cfg,
            )
            self.assertEqual(c_trav, 400)

            c_fit, _ = desktop_control.update_background(
                {"fit_mode": "invalid_mode"},
                sync_cfg,
                bg_config_path=bg_cfg,
            )
            self.assertEqual(c_fit, 400)

            c_clr, r_clr = desktop_control.update_background(
                {"image_path": ""},
                sync_cfg,
                bg_config_path=bg_cfg,
            )
            self.assertEqual(c_clr, 200)
            self.assertEqual(r_clr["image_path"], "")

    def test_usage_favourites_and_provider_enable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "widget_state.json"
            state_path.write_text(json.dumps({"x": 100, "favourites": ["p1:m1", "p2:m2"]}), encoding="utf-8")

            c1, r1 = desktop_control.usage_toggle_star("p3:m3", state_path=state_path)
            self.assertEqual(c1, 200)
            self.assertTrue(r1["starred"])
            self.assertEqual(r1["favourites"], ["p1:m1", "p2:m2", "p3:m3"])

            c2, r2 = desktop_control.usage_reorder_favourite("p3:m3", -1, state_path=state_path)
            self.assertEqual(c2, 200)
            self.assertEqual(r2["favourites"], ["p1:m1", "p3:m3", "p2:m2"])

            saved_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_state["x"], 100)

            cfg_path = Path(tmp) / "config.json"
            cfg = provider_config.default_config()
            cfg["providers"] = [{"instance_id": "abc12345", "kind": "claude_code", "label": "Demo", "enabled": True, "settings": {}}]
            provider_config.save_config(cfg, cfg_path)

            c3, r3 = desktop_control.usage_set_provider_enabled("abc12345", False, config_path=cfg_path)
            self.assertEqual(c3, 200)
            self.assertFalse(r3["enabled"])
            reloaded = provider_config.load_config(cfg_path)
            self.assertFalse(reloaded["providers"][0]["enabled"])

    def test_desktop_monitor_config_and_snapshot_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({"x": 10, "hidden_drives": ["E:\\"], "disk_alert_gb": 15}), encoding="utf-8")
            csv_path = Path(tmp) / "stats_log.csv"

            got = desktop_control.desktop_monitor_config_get(config_path=cfg_path)
            self.assertEqual(got["hidden_drives"], ["E:\\"])
            self.assertEqual(got["disk_alert_gb"], 15.0)
            self.assertFalse(got["log_recording"])

            c_rec, r_rec = desktop_control.desktop_monitor_set_recording(True, config_path=cfg_path)
            self.assertEqual(c_rec, 200)
            self.assertTrue(r_rec["log_recording"])
            raw_saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw_saved["x"], 10)
            self.assertTrue(raw_saved["log_recording"])

            c_snap, r_snap = desktop_control.desktop_monitor_snapshot_now(
                {
                    "cpu_load": 23.45,
                    "cpu_temp": 55.2,
                    "gpu_load": 41.0,
                    "gpu_temp": 62.7,
                    "vram_used": 4.25,
                    "ram_used": 12.84,
                    "ram_pct": 40.1,
                },
                stats_csv_path=csv_path,
            )
            self.assertEqual(c_snap, 200)
            self.assertEqual(r_snap["row"]["gpu_temp"], 62.7)
            with csv_path.open("r", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1)
            self.assertEqual(list(rows[0].keys()), desktop_control.LOG_FIELDS)
            self.assertEqual(rows[0]["gpu_temp"], "62.7")


class PrepKeepAwakeTest(unittest.TestCase):
    def test_game_detection_explicit_and_steamapps_with_exclusions(self) -> None:
        procs_excluded = [
            _FakeProc(1, "wallpaper64.exe", exe=r"X:\SteamLibrary\steamapps\common\wallpaper_engine\wallpaper64.exe"),
            _FakeProc(2, "CrashHandler.exe", exe=r"X:\SteamLibrary\steamapps\common\SomeGame\CrashHandler.exe"),
        ]
        with mock.patch.object(prep_keepawake.psutil, "process_iter", return_value=procs_excluded):
            self.assertIsNone(prep_keepawake.detect_active_game())

        procs_steam = [
            _FakeProc(3, "game_bin.exe", exe=r"X:\SteamLibrary\steamapps\common\HollowKnight\game_bin.exe"),
        ]
        with mock.patch.object(prep_keepawake.psutil, "process_iter", return_value=procs_steam):
            self.assertEqual(prep_keepawake.detect_active_game(), "HollowKnight")

        procs_explicit = [_FakeProc(4, "cs2.exe")]
        with mock.patch.object(prep_keepawake.psutil, "process_iter", return_value=procs_explicit):
            self.assertEqual(prep_keepawake.detect_active_game(), "Counter-Strike 2")

    def test_keepawake_start_status_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "keep_awake.ps1"
            script.write_text("Start-Sleep -Seconds 5\n", encoding="utf-8")
            cfg = {"keepawake_script": str(script)}

            fake_popen = SimpleNamespace(pid=4242)
            with mock.patch.object(prep_keepawake.psutil, "process_iter", return_value=[]), \
                    mock.patch.object(prep_keepawake.subprocess, "Popen", return_value=fake_popen) as mock_popen:
                code, res = prep_keepawake.set_keepawake(True, cfg)
            self.assertEqual(code, 200)
            self.assertTrue(res["active"])
            self.assertEqual(res["pid"], 4242)
            self.assertIn("-File", mock_popen.call_args[0][0])

            ps_proc = _FakeProc(4242, "powershell.exe", ["powershell.exe", "-NoProfile", "-File", str(script)])
            with mock.patch.object(prep_keepawake.psutil, "process_iter", return_value=[ps_proc]):
                st = prep_keepawake.get_keepawake_status(cfg)
            self.assertTrue(st["active"])
            self.assertEqual(st["pids"], [4242])

            with mock.patch.object(prep_keepawake.psutil, "process_iter", return_value=[ps_proc]), \
                    mock.patch.object(prep_keepawake.psutil, "Process", return_value=ps_proc):
                c_off, r_off = prep_keepawake.set_keepawake(False, cfg)
            self.assertEqual(c_off, 200)
            self.assertFalse(r_off["active"])
            self.assertTrue(ps_proc.terminated)

    def test_prep_gaming_and_obs_never_kills_nvidia_broadcast(self) -> None:
        vram_seq = iter([
            {"used_mb": 10000.0, "total_mb": 16384.0, "free_mb": 6384.0, "pct": 61.0},
            {"used_mb": 2000.0, "total_mb": 16384.0, "free_mb": 14384.0, "pct": 12.2},
            {"used_mb": 9000.0, "total_mb": 16384.0, "free_mb": 7384.0, "pct": 54.9},
            {"used_mb": 8500.0, "total_mb": 16384.0, "free_mb": 7884.0, "pct": 51.9},
        ])
        fake_ctrl = mock.MagicMock()
        fake_ctrl.get_local_host_id.return_value = "local"
        fake_ctrl.get_local_vram_mb.side_effect = lambda: next(vram_seq)
        fake_ctrl.unload_all_host.return_value = {"unloaded_models": ["m1"], "llama_stopped": True}
        fake_ctrl.is_llama_running.return_value = True

        ollama_app = _FakeProc(501, "ollama app.exe")
        nv_broadcast = _FakeProc(502, "NVIDIA Broadcast.exe")
        obs_proc = _FakeProc(503, "obs64.exe")

        with mock.patch.object(prep_keepawake.psutil, "process_iter", return_value=[ollama_app, nv_broadcast, obs_proc]):
            c_g, r_g = prep_keepawake.prep_for_mode("gaming", fake_ctrl, {})
        self.assertEqual(c_g, 200)
        self.assertEqual(r_g["vram_freed_mb"], 8000.0)
        self.assertTrue(r_g["obs_running"])
        self.assertTrue(ollama_app.terminated)
        self.assertFalse(nv_broadcast.terminated)
        fake_ctrl.unload_all_host.assert_called_with("local", include_llama=True)

        ollama_app2 = _FakeProc(601, "ollama app.exe")
        nv_broadcast2 = _FakeProc(602, "NVIDIA Broadcast.exe")
        with mock.patch.object(prep_keepawake.psutil, "process_iter", return_value=[ollama_app2, nv_broadcast2]):
            c_o, r_o = prep_keepawake.prep_for_mode("obs", fake_ctrl, {}, stop_llama=False, min_free_mb=4096)
        self.assertEqual(c_o, 200)
        self.assertTrue(r_o["pass"])
        self.assertTrue(r_o["llama_still_running"])
        self.assertTrue(ollama_app2.terminated)
        self.assertFalse(nv_broadcast2.terminated)
        fake_ctrl.unload_all_host.assert_called_with("local", include_llama=False)


class PortabilityGuardrailTest(unittest.TestCase):
    def test_server_modules_have_no_hardcoded_private_ips_or_personal_paths(self) -> None:
        ip_pattern = re.compile(
            r"\b(?:192\.168\.\d+\.\d+|100\.(?:6[4-9]|[7-9]\d|1[0-1]\d|12[0-7])\.\d+\.\d+)(?!/\d)"
        )
        dev_path_pattern = re.compile(r"[A-Za-z]:\\\\Users\\\\|[A-Za-z]:\\\\AI_Work", re.IGNORECASE)
        target_files = list((COMPANION_DIR / "server_modules").glob("*.py")) + [Path(__file__)]
        self.assertGreaterEqual(len(target_files), 6)
        for path in target_files:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(ip_pattern.search(text), f"Private/Tailscale IP found in {path.name}")
            self.assertIsNone(dev_path_pattern.search(text), f"Personal path found in {path.name}")


if __name__ == "__main__":
    unittest.main()
