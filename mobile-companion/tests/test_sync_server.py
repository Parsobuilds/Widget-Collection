"""Unit tests for the portable Desktop Widgets Mobile Companion sync server."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

COMPANION_DIR = Path(__file__).resolve().parent.parent
if str(COMPANION_DIR) not in sys.path:
    sys.path.insert(0, str(COMPANION_DIR))

import sync_server  # noqa: E402


class SyncServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_token = sync_server.WIDGET_SYNC_TOKEN
        self._orig_config = sync_server.SYNC_CONFIG
        sync_server.WIDGET_SYNC_TOKEN = ""
        sync_server.SYNC_CONFIG = {}

    def tearDown(self) -> None:
        sync_server.WIDGET_SYNC_TOKEN = self._orig_token
        sync_server.SYNC_CONFIG = self._orig_config

    def test_allowed_client_ips(self) -> None:
        self.assertTrue(sync_server.is_allowed_client_ip("127.0.0.1"))
        self.assertTrue(sync_server.is_allowed_client_ip("::1"))
        self.assertTrue(sync_server.is_allowed_client_ip("192.168.1.42"))
        self.assertTrue(sync_server.is_allowed_client_ip("10.0.0.5"))
        self.assertTrue(sync_server.is_allowed_client_ip("172.16.0.9"))
        self.assertTrue(sync_server.is_allowed_client_ip("100.80.12.34"))
        self.assertFalse(sync_server.is_allowed_client_ip("8.8.8.8"))
        self.assertFalse(sync_server.is_allowed_client_ip(""))

    def test_status_desktop_monitor_and_pair_endpoints(self) -> None:
        client = sync_server.app.test_client()
        r = client.get("/api/status", environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["status"], "online")
        self.assertTrue(body["pc_name"])

        m = client.get("/api/desktop-monitor", environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(m.status_code, 200)
        mdata = m.get_json()
        self.assertTrue(mdata["online"])
        self.assertIn("cpu_name", mdata)
        self.assertIn("ram_type", mdata)
        self.assertIsInstance(mdata["disks"], list)

        pair = client.get("/pair", environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(pair.status_code, 200)
        self.assertIn(b"Pair Your Phone", pair.data)

    def test_pair_page_displays_tailscale_url_alongside_lan(self) -> None:
        client = sync_server.app.test_client()
        original_port = sync_server.SERVER_PORT
        sync_server.SERVER_PORT = 8888
        try:
            with mock.patch.object(
                sync_server,
                "get_network_ips",
                return_value={"lan": "192.168.1.50", "tailscale": "100.64.0.10"},
            ):
                resp = client.get("/pair", environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn("http://192.168.1.50:8888", html)
            self.assertIn("http://100.64.0.10:8888", html)
            self.assertIn("Tailscale", html)

            with mock.patch.object(
                sync_server,
                "get_network_ips",
                return_value={"lan": "192.168.1.50", "tailscale": None},
            ):
                resp_lan_only = client.get("/pair", environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(resp_lan_only.status_code, 200)
            html_lan_only = resp_lan_only.get_data(as_text=True)
            self.assertIn("http://192.168.1.50:8888", html_lan_only)
            self.assertNotIn("Tailscale", html_lan_only)
        finally:
            sync_server.SERVER_PORT = original_port

    def test_selftest_and_qr_renderer(self) -> None:
        self.assertEqual(sync_server.run_selftest(), 0)
        sync_server.WIDGET_SYNC_TOKEN = "live-config-token"
        self.assertEqual(sync_server.run_selftest(), 0)
        qr = sync_server.render_terminal_qr("http://127.0.0.1:8888")
        # Empty string only if optional segno is not installed; non-empty when installed
        self.assertIsInstance(qr, str)

    def test_unknown_api_route_returns_404_json(self) -> None:
        client = sync_server.app.test_client()
        for route in ("/api/does-not-exist", "/api/nested/missing", "/api/", "/api"):
            resp = client.get(route, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(resp.status_code, 404, f"Expected 404 for {route}")
            self.assertEqual(resp.get_json(), {"error": "Not found"})

    def test_load_sync_config_respects_empty_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "sync_config.json"
            cfg_path.write_text(json.dumps({"token": "disk-secret"}), encoding="utf-8")
            with mock.patch.object(sync_server, "BASE_DIR", Path(tmp)), \
                    mock.patch.object(sync_server, "SUITE_DATA_DIR", Path(tmp)):
                with mock.patch.dict(os.environ, {"WIDGET_SYNC_CONFIG": ""}, clear=False):
                    self.assertEqual(sync_server.load_sync_config(), {})
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("WIDGET_SYNC_CONFIG", None)
                    self.assertEqual(sync_server.load_sync_config(), {"token": "disk-secret"})

    def test_api_services_quotes_remote_ssh_unit_names(self) -> None:
        injected_unit = "foo.service; touch /tmp/pwned"
        normal_unit = "nginx.service"
        sync_server.SYNC_CONFIG = {
            "remote_hosts": [
                {
                    "id": "box1",
                    "name": "Box 1",
                    "ssh_target": "user@box1",
                    "services": [
                        {"unit": injected_unit, "name": "Injected"},
                        {"unit": normal_unit, "name": "Nginx"},
                    ],
                }
            ]
        }
        fake_proc = subprocess.CompletedProcess(
            args=["ssh"], returncode=0, stdout="active\ninactive\n", stderr=""
        )
        client = sync_server.app.test_client()
        with mock.patch.object(sync_server, "get_network_ips", return_value={"lan": None, "tailscale": None}), \
                mock.patch.object(sync_server, "_collect_local_services", return_value=[]), \
                mock.patch.object(sync_server.subprocess, "run", return_value=fake_proc) as mock_run:
            resp = client.get("/api/services", environ_base={"REMOTE_ADDR": "127.0.0.1"})

        self.assertEqual(resp.status_code, 200)
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        expected_remote_cmd = (
            "systemctl is-active "
            + shlex.quote(injected_unit)
            + " "
            + shlex.quote(normal_unit)
            + "; true"
        )
        self.assertEqual(cmd[-1], expected_remote_cmd)
        body = resp.get_json()
        self.assertTrue(body["remotes"]["box1"]["reachable"])
        self.assertEqual(body["remotes"]["box1"]["healthy_count"], 1)

    def test_usage_monitor_endpoint_with_populated_rows(self) -> None:
        from unittest import mock

        usage_dir = COMPANION_DIR.parent / "usage-monitor"
        if str(usage_dir) not in sys.path:
            sys.path.insert(0, str(usage_dir))
        from models import UsageRow

        sample_rows = [
            UsageRow(
                provider_id="p1",
                provider_label="Demo Claude",
                provider_kind="claude_code",
                model_id="five_hour",
                model_label="5-hour limit",
                percent_used=42.0,
                reset_text="2h 10m",
                status="ok",
            ),
            UsageRow(
                provider_id="p1",
                provider_label="Demo Claude",
                provider_kind="claude_code",
                model_id="opus_weekly",
                model_label="Opus weekly",
                percent_used=18.5,
                reset_text="4d 1h",
                status="ok",
            ),
            UsageRow(
                provider_id="p2",
                provider_label="Demo API",
                provider_kind="custom_json",
                model_id="credits",
                model_label="Balance",
                credit_balance_usd=12.50,
                credit_spent_usd=7.50,
                credit_cap_usd=20.00,
                status="ok",
            ),
        ]
        client = sync_server.app.test_client()
        with mock.patch.object(sync_server, "_wc_collect_rows", return_value=(sample_rows, False, "19:00")), \
                mock.patch.object(sync_server, "_usage_cache", object()), \
                mock.patch.object(sync_server, "load_usage_config", return_value={"favourites": ["p1:opus_weekly"]}):
            resp = client.get("/api/usage-monitor", environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(len(body["rows"]), 3)
        self.assertEqual(body["rows"][0]["provider_id"], "p1")
        self.assertTrue(body["rows"][0]["header_window"])
        self.assertEqual(body["rows"][1]["star_key"], "p1:opus_weekly")
        self.assertEqual(body["rows"][1]["display_name"], "Opus weekly")
        self.assertEqual(len(body["credits"]), 1)
        self.assertAlmostEqual(body["credits"][0]["balance_usd"], 12.50)
        self.assertEqual(len(body["summaries"]), 2)
        self.assertEqual(body["favourites"], ["p1:opus_weekly"])

    def test_blocks_untrusted_origin_and_host(self) -> None:
        client = sync_server.app.test_client()
        r = client.get(
            "/api/status",
            headers={"Origin": "https://evil.example"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )
        self.assertEqual(r.status_code, 403)

        r2 = client.get(
            "/api/status",
            headers={"Host": "evil.example:8888"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )
        self.assertEqual(r2.status_code, 403)

    def test_optional_bearer_token_enforcement(self) -> None:
        original = sync_server.WIDGET_SYNC_TOKEN
        sync_server.WIDGET_SYNC_TOKEN = "secret-test-token"
        try:
            client = sync_server.app.test_client()
            r_unauth = client.get("/api/status", environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_unauth.status_code, 401)

            r_ok = client.get(
                "/api/status",
                headers={"Authorization": "Bearer secret-test-token"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_ok.status_code, 200)
        finally:
            sync_server.WIDGET_SYNC_TOKEN = original

    def test_read_cpu_temp_reads_helper_format_and_rejects_stale(self) -> None:
        poller = sync_server.HardwarePoller.__new__(sync_server.HardwarePoller)
        with tempfile.TemporaryDirectory() as tmp:
            suite_dir = Path(tmp)
            temp_file = suite_dir / "DesktopMonitor" / "cpu_temp.json"
            temp_file.parent.mkdir(parents=True, exist_ok=True)
            temp_file.write_text(
                json.dumps({"cpu_temp": 54.3, "sensor": "CPU Package", "time": time.time()}),
                encoding="utf-8",
            )
            with mock.patch.object(sync_server.sys, "platform", "win32"), \
                    mock.patch.object(sync_server, "SUITE_DATA_DIR", suite_dir):
                self.assertEqual(poller._read_cpu_temp(), 54.3)
                temp_file.write_text(
                    json.dumps({"cpu_temp": 54.3, "sensor": "CPU Package", "time": time.time() - 60}),
                    encoding="utf-8",
                )
                self.assertIsNone(poller._read_cpu_temp())

    def test_is_allowed_origin_matches_updated_server_port(self) -> None:
        original_port = sync_server.SERVER_PORT
        sync_server.SERVER_PORT = 9123
        try:
            self.assertTrue(sync_server.is_allowed_origin("http://127.0.0.1:9123"))
        finally:
            sync_server.SERVER_PORT = original_port

    def test_widget_background_canonical_post_preserves_metadata_and_drops_dark_tint(self) -> None:
        client = sync_server.app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            bg_path = Path(tmp) / "widget_background.json"
            bg_path.write_text(
                json.dumps(
                    {
                        "image_path": "wallpaper.png",
                        "fit_mode": "span_all",
                        "dark_tint": 40,
                        "custom_extra": "keep",
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(sync_server, "SUITE_BG_CONFIG", bg_path):
                resp = client.post(
                    "/api/widget-background",
                    json={
                        "blur_radius": 7.0,
                        "tint_opacity": 0.36,
                        "brightness": 0.88,
                        "saturation": 0.92,
                    },
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(resp.status_code, 200)
                body = resp.get_json()
                self.assertTrue(body["success"])
                self.assertEqual(body["blur_radius"], 7.0)
                self.assertEqual(body["tint_opacity"], 0.36)
                self.assertEqual(body["brightness"], 0.88)
                self.assertEqual(body["saturation"], 0.92)
                self.assertEqual(body["image_path"], "wallpaper.png")
                self.assertEqual(body["fit_mode"], "span_all")
                self.assertNotIn("dark_tint", body)

                saved = json.loads(bg_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["blur_radius"], 7.0)
                self.assertEqual(saved["tint_opacity"], 0.36)
                self.assertEqual(saved["brightness"], 0.88)
                self.assertEqual(saved["saturation"], 0.92)
                self.assertEqual(saved["image_path"], "wallpaper.png")
                self.assertEqual(saved["fit_mode"], "span_all")
                self.assertEqual(saved["custom_extra"], "keep")
                self.assertNotIn("dark_tint", saved)
                bak_path = bg_path.with_name(bg_path.name + ".bak")
                self.assertTrue(bak_path.is_file())
                bak_data = json.loads(bak_path.read_text(encoding="utf-8"))
                self.assertEqual(bak_data["image_path"], "wallpaper.png")
                self.assertEqual(bak_data["dark_tint"], 40)

                get_resp = client.get("/api/widget-background", environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(get_resp.status_code, 200)
                get_body = get_resp.get_json()
                self.assertEqual(get_body["tint_opacity"], 0.36)
                self.assertNotIn("dark_tint", get_body)

    def test_widget_background_legacy_percent_conversion(self) -> None:
        client = sync_server.app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            bg_path = Path(tmp) / "widget_background.json"
            with mock.patch.object(sync_server, "SUITE_BG_CONFIG", bg_path):
                resp = client.post(
                    "/api/widget-background",
                    json={
                        "blur_radius": 3.5,
                        "dark_tint": 28,
                        "brightness": 92,
                        "saturation": 95,
                    },
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(resp.status_code, 200)
                body = resp.get_json()
                self.assertEqual(body["blur_radius"], 3.5)
                self.assertEqual(body["tint_opacity"], 0.28)
                self.assertEqual(body["brightness"], 0.92)
                self.assertEqual(body["saturation"], 0.95)
                self.assertNotIn("dark_tint", body)

                saved = json.loads(bg_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["tint_opacity"], 0.28)
                self.assertEqual(saved["brightness"], 0.92)
                self.assertEqual(saved["saturation"], 0.95)
                self.assertNotIn("dark_tint", saved)

                bg_path.write_text(
                    json.dumps({"dark_tint": 44, "brightness": 86, "saturation": 90}),
                    encoding="utf-8",
                )
                get_resp = client.get("/api/widget-background", environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(get_resp.status_code, 200)
                get_body = get_resp.get_json()
                self.assertEqual(get_body["tint_opacity"], 0.44)
                self.assertEqual(get_body["brightness"], 0.86)
                self.assertEqual(get_body["saturation"], 0.9)
                self.assertNotIn("dark_tint", get_body)

    def test_widget_background_invalid_value_returns_400_without_writing(self) -> None:
        client = sync_server.app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            bg_path = Path(tmp) / "widget_background.json"
            initial_text = json.dumps(
                {
                    "image_path": "keep.png",
                    "blur_radius": 6.0,
                    "tint_opacity": 0.35,
                    "brightness": 0.85,
                    "saturation": 0.9,
                    "fit_mode": "per_widget",
                },
                indent=2,
            )
            bg_path.write_text(initial_text, encoding="utf-8")
            with mock.patch.object(sync_server, "SUITE_BG_CONFIG", bg_path):
                resp = client.post(
                    "/api/widget-background",
                    json={"brightness": "banana"},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(resp.status_code, 400)
                self.assertIn("error", resp.get_json())
                self.assertEqual(bg_path.read_text(encoding="utf-8"), initial_text)

                resp_bool = client.post(
                    "/api/widget-background",
                    json={"tint_opacity": True},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(resp_bool.status_code, 400)
                self.assertEqual(bg_path.read_text(encoding="utf-8"), initial_text)

    def test_get_network_ips_caches_tailscale_probe(self) -> None:
        sync_server._network_ips_cache = None
        try:
            with mock.patch.object(sync_server.shutil, "which", return_value="tailscale"), \
                    mock.patch.object(sync_server.subprocess, "check_output", return_value="100.64.0.10\n") as mock_check:
                first = sync_server.get_network_ips()
                second = sync_server.get_network_ips()
                self.assertEqual(first["tailscale"], "100.64.0.10")
                self.assertEqual(second["tailscale"], "100.64.0.10")
                self.assertEqual(mock_check.call_count, 1)

                refreshed = sync_server.get_network_ips(force=True)
                self.assertEqual(refreshed["tailscale"], "100.64.0.10")
                self.assertEqual(mock_check.call_count, 2)
        finally:
            sync_server._network_ips_cache = None

    def test_kill_process_requires_configured_token(self) -> None:
        original = sync_server.WIDGET_SYNC_TOKEN
        client = sync_server.app.test_client()
        try:
            sync_server.WIDGET_SYNC_TOKEN = ""
            with mock.patch.object(sync_server.psutil, "process_iter") as mock_iter:
                r_no_token = client.post(
                    "/api/desktop-monitor/kill-process",
                    json={"name": "notepad.exe"},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_no_token.status_code, 403)
                self.assertIn("token", (r_no_token.get_json().get("error") or "").lower())
                mock_iter.assert_not_called()

            sync_server.WIDGET_SYNC_TOKEN = "kill-test-token"
            r_unauth = client.post(
                "/api/desktop-monitor/kill-process",
                json={"name": "notepad.exe"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_unauth.status_code, 401)

            r_protected = client.post(
                "/api/desktop-monitor/kill-process",
                json={"name": "explorer.exe"},
                headers={"Authorization": "Bearer kill-test-token"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_protected.status_code, 403)
            self.assertIn("protected process", (r_protected.get_json().get("error") or "").lower())
        finally:
            sync_server.WIDGET_SYNC_TOKEN = original

    def test_no_hardcoded_private_ips_or_personal_paths(self) -> None:
        """Guardrail: runtime code & web assets must stay 100% generic/portable."""
        # Concrete LAN/Tailscale host IPv4 literals should never appear in runtime code
        # (standard CIDR network prefixes like 192.168.0.0/16 and 100.64.0.0/10 are allowed).
        ip_pattern = re.compile(
            r"\b(?:192\.168\.\d+\.\d+|100\.(?:6[4-9]|[7-9]\d|1[0-1]\d|12[0-7])\.\d+\.\d+)(?!/\d)"
        )
        dev_path_pattern = re.compile(r"[A-Za-z]:\\\\Users\\\\|[A-Za-z]:\\\\AI_Work", re.IGNORECASE)
        allowed_example_files = {"sync_config.example.json", "sync_config.json", "test_sync_server.py"}
        ignored_dirs = {"android", "node_modules", "__pycache__"}

        for path in COMPANION_DIR.rglob("*"):
            rel_parts = path.relative_to(COMPANION_DIR).parts
            if any(part in ignored_dirs for part in rel_parts):
                continue
            if not path.is_file() or path.name in allowed_example_files:
                continue
            if path.suffix.lower() not in (".py", ".js", ".html", ".css", ".json", ".md", ".txt"):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(
                ip_pattern.search(text),
                f"Hardcoded private/Tailscale IP found in {path.relative_to(COMPANION_DIR)}",
            )
            self.assertIsNone(
                dev_path_pattern.search(text),
                f"Hardcoded local developer path found in {path.relative_to(COMPANION_DIR)}",
            )

    def test_privileged_routes_require_configured_token_and_valid_bearer(self) -> None:
        client = sync_server.app.test_client()
        privileged_endpoints = [
            ("/api/local-models/toggle", {"host_id": "local", "backend": "ollama", "model_id": "m", "action": "on"}),
            ("/api/local-models/daemon", {"host_id": "local", "backend": "ollama", "action": "on"}),
            ("/api/local-models/unload-all", {"host_id": "local"}),
            ("/api/prep/gaming", {}),
            ("/api/prep/obs", {}),
            ("/api/keepawake", {"enabled": True}),
            ("/api/desktop-widgets/DesktopMonitor/restart", {}),
            ("/api/layout-lock", {"locked": True}),
            ("/api/layout-lock/rearrange", {}),
            ("/api/services/restart", {"host_id": "local", "service": "DesktopMonitor"}),
            ("/api/services/heal", {"host_id": "local"}),
            ("/api/now-playing/command", {"action": "play"}),
            ("/api/desktop-monitor/recording", {"enabled": True}),
            ("/api/desktop-monitor/snapshot", {}),
        ]
        sync_server.WIDGET_SYNC_TOKEN = ""
        for path, payload in privileged_endpoints:
            resp = client.post(path, json=payload, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(resp.status_code, 403, f"Expected 403 without token on {path}")
            self.assertIn("token", (resp.get_json().get("error") or "").lower())

        sync_server.WIDGET_SYNC_TOKEN = "secret-admin-token"
        for path, payload in privileged_endpoints:
            resp_bad = client.post(
                path,
                json=payload,
                headers={"Authorization": "Bearer wrong-token"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(resp_bad.status_code, 401, f"Expected 401 with wrong token on {path}")

    def test_goals_and_todo_full_crud_with_real_managers(self) -> None:
        client = sync_server.app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            todo_path = tmp_dir / "To Do List.txt"
            todo_bak = tmp_dir / "To Do List.txt.bak"
            goals_path = tmp_dir / "Goals.json"
            goals_bak = tmp_dir / "Goals.json.bak"
            with mock.patch.object(sync_server, "SUITE_TODO_PATH", todo_path), \
                    mock.patch.object(sync_server, "SUITE_TODO_BAK", todo_bak), \
                    mock.patch.object(sync_server, "SUITE_GOALS_PATH", goals_path), \
                    mock.patch.object(sync_server, "SUITE_GOALS_BAK", goals_bak):
                # Add two goals
                r_add1 = client.post(
                    "/api/goals/add",
                    json={
                        "title": "Ship Rust Theme",
                        "target": "100% pass",
                        "deadline": "2026-12-31",
                        "priority": 1,
                    },
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_add1.status_code, 201)
                g1_id = r_add1.get_json()["goal"]["id"]

                r_add2 = client.post(
                    "/api/goals/add",
                    json={"title": "Second Goal", "priority": 2},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_add2.status_code, 201)
                g2_id = r_add2.get_json()["goal"]["id"]

                # Add step + update goal fields
                r_step = client.post(
                    "/api/goals/add-step",
                    json={"goal_id": g1_id, "text": "Wire all routes"},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_step.status_code, 201)

                r_upd = client.post(
                    "/api/goals/update",
                    json={"goal_id": g1_id, "fields": {"why": "Better mobile UX"}},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_upd.status_code, 200)
                self.assertEqual(r_upd.get_json()["goal"]["why"], "Better mobile UX")

                # GET /api/goals verifies todays_focus + today_focus + deadline/target
                r_get = client.get("/api/goals", environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_get.status_code, 200)
                gdata = r_get.get_json()
                self.assertEqual(gdata["count"], 2)
                self.assertIsNotNone(gdata["todays_focus"])
                self.assertIsNotNone(gdata["today_focus"])
                self.assertEqual(gdata["todays_focus"]["goal_id"], g1_id)
                first_goal = next(g for g in gdata["goals"] if g["id"] == g1_id)
                self.assertEqual(first_goal["deadline"], "2026-12-31")
                self.assertEqual(first_goal["target"], "100% pass")

                # Step stuck, note, log, send-to-tasks, toggle-step
                r_stuck = client.post(
                    "/api/goals/step-stuck",
                    json={"goal_id": g1_id, "step_number": 1, "stuck": True},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_stuck.status_code, 200)
                self.assertTrue(r_stuck.get_json()["stuck"])

                r_note = client.post(
                    "/api/goals/step-note",
                    json={"goal_id": g1_id, "step_number": 1, "text": "Check IPC"},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_note.status_code, 200)

                r_log = client.post(
                    "/api/goals/step-log",
                    json={"goal_id": g1_id, "step_number": 1, "note_text": "Verified", "done": False},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_log.status_code, 200)

                r_send = client.post(
                    "/api/goals/send-to-tasks",
                    json={"goal_id": g1_id, "step_number": 1},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_send.status_code, 200)
                self.assertTrue(r_send.get_json()["success"])

                r_toggle = client.post(
                    "/api/goals/toggle-step",
                    json={"goal_id": g1_id, "step_number": 1, "done": True, "learned": "All clean"},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_toggle.status_code, 200)
                self.assertTrue(r_toggle.get_json()["done"])

                # Reorder, finish, include_done, log-target (invalid target -> 400), undo
                r_reord = client.post(
                    "/api/goals/reorder",
                    json={"goal_ids": [g2_id, g1_id]},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_reord.status_code, 200)

                r_fin = client.post(
                    "/api/goals/finish",
                    json={"goal_id": g1_id},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_fin.status_code, 200)
                self.assertEqual(r_fin.get_json()["goal"]["status"], "done")

                r_with_done = client.get("/api/goals?include_done=true", environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_with_done.get_json()["count"], 2)

                r_tlog = client.post(
                    "/api/goals/log-target",
                    json={"goal_id": g2_id, "target_name": "missing", "value": "bad"},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_tlog.status_code, 400)

                r_gundo = client.post("/api/goals/undo", json={}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_gundo.status_code, 200)
                self.assertTrue(r_gundo.get_json()["undone"])

                # To-Do CRUD: add another, reorder, toggle, clear-done, undo, convert-notes
                r_tadd = client.post("/api/todo/add", json={"text": "Second task"}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_tadd.status_code, 200)

                r_treord = client.post(
                    "/api/todo/reorder",
                    json={"id": 2, "to_position": 1},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_treord.status_code, 200)
                self.assertTrue(r_treord.get_json()["success"])

                client.post("/api/todo/toggle", json={"id": 1, "done": True}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                r_clear = client.post("/api/todo/clear-done", json={}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_clear.status_code, 200)
                self.assertEqual(r_clear.get_json()["cleared_count"], 1)

                r_tundo = client.post("/api/todo/undo", json={}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_tundo.status_code, 200)
                self.assertTrue(r_tundo.get_json()["undone"])

                r_conv = client.post("/api/todo/convert-notes", json={}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_conv.status_code, 200)
                self.assertIn("converted_count", r_conv.get_json())

    def test_now_playing_ipc_proxy(self) -> None:
        import urllib.error

        client = sync_server.app.test_client()
        sync_server.WIDGET_SYNC_TOKEN = "np-token"
        auth = {"Authorization": "Bearer np-token"}

        with tempfile.TemporaryDirectory() as tmp:
            suite_dir = Path(tmp)
            ipc_file = suite_dir / "NowPlaying" / "ipc.json"
            ipc_file.parent.mkdir(parents=True, exist_ok=True)

            with mock.patch.object(sync_server, "SUITE_DATA_DIR", suite_dir):
                # 1. Offline when ipc.json missing
                r_off = client.get("/api/now-playing", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_off.status_code, 200)
                self.assertEqual(r_off.get_json(), {"available": False, "status": "offline"})

                # 2. Reject non-127.0.0.1 host
                ipc_file.write_text(
                    json.dumps({"host": "192.168.1.99", "port": 51234, "token": "abc"}),
                    encoding="utf-8",
                )
                r_badhost = client.get("/api/now-playing", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_badhost.status_code, 200)
                self.assertFalse(r_badhost.get_json()["available"])
                r_cmd_badhost = client.post(
                    "/api/now-playing/command",
                    json={"action": "play"},
                    headers=auth,
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_cmd_badhost.status_code, 503)

                # 3. Valid ipc.json
                ipc_file.write_text(
                    json.dumps({"host": "127.0.0.1", "port": 51234, "token": "ipc-secret"}),
                    encoding="utf-8",
                )

                class _FakeResp:
                    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
                        self._body = body
                        self.status = status
                        self.headers = headers or {}

                    def read(self) -> bytes:
                        return self._body

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return False

                def _fake_urlopen(req, timeout=2.0):
                    self.assertEqual(req.headers.get("Authorization"), "Bearer ipc-secret")
                    if req.full_url.endswith("/state"):
                        return _FakeResp(json.dumps({"status": "playing", "title": "Track 1"}).encode("utf-8"))
                    if req.full_url.endswith("/art"):
                        if req.headers.get("If-none-match") == '"etag-1"' or req.headers.get("If-None-Match") == '"etag-1"':
                            raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {"ETag": '"etag-1"'}, None)
                        return _FakeResp(b"\xff\xd8\xff", 200, {"Content-Type": "image/jpeg", "ETag": '"etag-1"'})
                    if req.full_url.endswith("/command"):
                        return _FakeResp(json.dumps({"ok": True, "action": "toggle_play"}).encode("utf-8"), 200)
                    raise AssertionError(f"Unexpected URL: {req.full_url}")

                with mock.patch.object(sync_server.urllib.request, "urlopen", side_effect=_fake_urlopen):
                    r_on = client.get("/api/now-playing", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                    self.assertEqual(r_on.status_code, 200)
                    self.assertTrue(r_on.get_json()["available"])
                    self.assertEqual(r_on.get_json()["title"], "Track 1")

                    r_art = client.get("/api/now-playing/art", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                    self.assertEqual(r_art.status_code, 200)
                    self.assertEqual(r_art.data, b"\xff\xd8\xff")
                    self.assertEqual(r_art.headers.get("ETag"), '"etag-1"')

                    r_art304 = client.get(
                        "/api/now-playing/art",
                        headers={**auth, "If-None-Match": '"etag-1"'},
                        environ_base={"REMOTE_ADDR": "127.0.0.1"},
                    )
                    self.assertEqual(r_art304.status_code, 304)

                    r_cmd = client.post(
                        "/api/now-playing/command",
                        json={"action": "toggle_play"},
                        headers=auth,
                        environ_base={"REMOTE_ADDR": "127.0.0.1"},
                    )
                    self.assertEqual(r_cmd.status_code, 200)
                    self.assertTrue(r_cmd.get_json()["ok"])

                    r_bad_act = client.post(
                        "/api/now-playing/command",
                        json={"action": "exec_shell"},
                        headers=auth,
                        environ_base={"REMOTE_ADDR": "127.0.0.1"},
                    )
                    self.assertEqual(r_bad_act.status_code, 400)

    def test_local_models_prep_and_keepawake_routes(self) -> None:
        client = sync_server.app.test_client()
        sync_server.WIDGET_SYNC_TOKEN = "lm-token"
        auth = {"Authorization": "Bearer lm-token"}

        fake_ctrl = mock.MagicMock()
        fake_ctrl.get_status.return_value = {"hosts": [], "game_active": None, "obs_running": False}
        fake_ctrl.toggle_model.return_value = (202, {"status": "loading", "model_id": "llama3"})
        fake_ctrl.toggle_daemon.return_value = (200, {"status": "started", "backend": "ollama"})
        fake_ctrl.unload_all_host.return_value = {"host_id": "local", "unloaded_models": ["llama3"], "llama_stopped": True, "stopped_pids": [], "errors": []}

        with mock.patch.object(sync_server, "get_local_model_controller", return_value=fake_ctrl), \
                mock.patch.object(sync_server.prep_keepawake, "prep_for_mode", return_value=(200, {"success": True, "mode": "gaming"})) as mock_prep, \
                mock.patch.object(sync_server.prep_keepawake, "get_keepawake_status", return_value={"active": False, "running": False, "pids": []}), \
                mock.patch.object(sync_server.prep_keepawake, "set_keepawake", return_value=(200, {"success": True, "active": True})):
            r_stat = client.get("/api/local-models?refresh=true", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_stat.status_code, 200)
            fake_ctrl.get_status.assert_called_once_with(refresh_vault=True)

            r_tog = client.post(
                "/api/local-models/toggle",
                json={"host_id": "local", "backend": "ollama", "model_id": "llama3", "action": "on", "force_swap": True},
                headers=auth,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_tog.status_code, 202)
            fake_ctrl.toggle_model.assert_called_once_with(
                host_id="local", backend="ollama", model_id="llama3", action="on", force_swap=True, confirm_paseo=False
            )

            r_dae = client.post(
                "/api/local-models/daemon",
                json={"host_id": "local", "backend": "ollama", "action": "on"},
                headers=auth,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_dae.status_code, 200)

            r_unl = client.post(
                "/api/local-models/unload-all",
                json={"host_id": "local", "include_llama": False},
                headers=auth,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_unl.status_code, 200)
            fake_ctrl.unload_all_host.assert_called_once_with("local", include_llama=False)

            r_game = client.post("/api/prep/gaming", json={}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_game.status_code, 200)
            self.assertEqual(mock_prep.call_args[0][0], "gaming")

            r_obs = client.post(
                "/api/prep/obs",
                json={"stop_llama": True, "min_free_mb": 6144},
                headers=auth,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_obs.status_code, 200)
            self.assertEqual(mock_prep.call_args[0][0], "obs")
            self.assertTrue(mock_prep.call_args[1]["stop_llama"])
            self.assertEqual(mock_prep.call_args[1]["min_free_mb"], 6144)

            r_ka_get = client.get("/api/keepawake", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_ka_get.status_code, 200)
            self.assertFalse(r_ka_get.get_json()["active"])

            r_ka_set = client.post("/api/keepawake", json={"enabled": True}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_ka_set.status_code, 200)
            self.assertTrue(r_ka_set.get_json()["active"])

    def test_desktop_widgets_layout_lock_services_and_usage_routes(self) -> None:
        client = sync_server.app.test_client()
        sync_server.WIDGET_SYNC_TOKEN = "ctl-token"
        auth = {"Authorization": "Bearer ctl-token"}

        with mock.patch.object(sync_server.desktop_control, "list_desktop_widgets", return_value=[{"id": "DesktopMonitor", "running": True}]), \
                mock.patch.object(sync_server.desktop_control, "get_layout_lock_status", return_value={"available": True, "locked": False}), \
                mock.patch.object(sync_server.desktop_control, "control_desktop_widget", return_value=(200, {"success": True, "action": "restart"})), \
                mock.patch.object(sync_server.desktop_control, "set_layout_lock", return_value=(200, {"success": True, "locked": True})), \
                mock.patch.object(sync_server.desktop_control, "open_rearrange", return_value=(200, {"success": True})), \
                mock.patch.object(sync_server.desktop_control, "restart_service", return_value=(200, {"success": True, "service": "DesktopMonitor"})), \
                mock.patch.object(sync_server.desktop_control, "heal_services", return_value=(200, {"success": True, "healed": ["NowPlaying"]})), \
                mock.patch.object(sync_server.desktop_control, "usage_toggle_star", return_value=(200, {"success": True, "starred": True, "favourites": ["p1:m1"]})), \
                mock.patch.object(sync_server.desktop_control, "usage_reorder_favourite", return_value=(200, {"success": True, "favourites": ["p1:m1"]})), \
                mock.patch.object(sync_server.desktop_control, "usage_set_provider_enabled", return_value=(200, {"success": True, "instance_id": "p1", "enabled": False})):
            r_dw = client.get("/api/desktop-widgets", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_dw.status_code, 200)
            self.assertIn("widgets", r_dw.get_json())
            self.assertIn("layout_lock", r_dw.get_json())

            r_ctrl = client.post("/api/desktop-widgets/DesktopMonitor/restart", json={}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_ctrl.status_code, 200)

            r_ll_get = client.get("/api/layout-lock", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_ll_get.status_code, 200)

            r_ll_set = client.post("/api/layout-lock", json={"locked": True}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_ll_set.status_code, 200)
            self.assertTrue(r_ll_set.get_json()["locked"])

            r_rearr = client.post("/api/layout-lock/rearrange", json={}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_rearr.status_code, 200)

            r_sres = client.post("/api/services/restart", json={"service": "DesktopMonitor"}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_sres.status_code, 200)

            r_sheal = client.post("/api/services/heal", json={}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_sheal.status_code, 200)

            r_star = client.post("/api/usage-monitor/star", json={"star_key": "p1:m1"}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_star.status_code, 200)
            self.assertTrue(r_star.get_json()["starred"])

            r_fav = client.post("/api/usage-monitor/favourite-reorder", json={"star_key": "p1:m1", "delta": -1}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_fav.status_code, 200)

            r_prov = client.post("/api/usage-monitor/provider-enabled", json={"instance_id": "p1", "enabled": False}, headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_prov.status_code, 200)

        # Verify default _collect_local_services includes NowPlaying and marks allowlisted widgets restartable
        with mock.patch.object(sync_server.psutil, "process_iter", return_value=[]):
            svcs = sync_server._collect_local_services()
        by_id = {s["id"]: s for s in svcs}
        self.assertIn("NowPlaying", by_id)
        for wid in ("DesktopMonitor", "TodoWidget", "UsageMonitor", "NowPlaying"):
            self.assertTrue(by_id[wid]["restartable"])

    def test_wallpapers_and_background_fit_mode_image_path_validation(self) -> None:
        client = sync_server.app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wp_dir = tmp_dir / "wallpapers"
            other_dir = tmp_dir / "outside"
            wp_dir.mkdir()
            other_dir.mkdir()
            good_img = wp_dir / "rust.png"
            bad_img = other_dir / "secret.png"
            good_img.write_bytes(b"\x89PNG\r\n\x1a\n")
            bad_img.write_bytes(b"\x89PNG\r\n\x1a\n")
            bg_path = tmp_dir / "widget_background.json"

            sync_server.SYNC_CONFIG = {"wallpaper_dirs": [str(wp_dir)]}
            with mock.patch.object(sync_server, "SUITE_BG_CONFIG", bg_path):
                r_wp = client.get("/api/wallpapers", environ_base={"REMOTE_ADDR": "127.0.0.1"})
                self.assertEqual(r_wp.status_code, 200)
                wps = r_wp.get_json()["wallpapers"]
                self.assertEqual(len(wps), 1)
                self.assertEqual(wps[0]["name"], "rust.png")

                # Valid fit_mode + image_path inside wallpaper_dirs
                r_ok = client.post(
                    "/api/widget-background",
                    json={"fit_mode": "desktop", "image_path": str(good_img)},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok.get_json()["fit_mode"], "desktop")
                self.assertEqual(r_ok.get_json()["image_path"], str(good_img.resolve()))

                # Clear image_path with empty string
                r_clr = client.post(
                    "/api/widget-background",
                    json={"image_path": ""},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_clr.status_code, 200)
                self.assertEqual(r_clr.get_json()["image_path"], "")

                # Reject invalid fit_mode
                r_bad_fit = client.post(
                    "/api/widget-background",
                    json={"fit_mode": "stretch_weird"},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_bad_fit.status_code, 400)

                # Reject image_path outside wallpaper_dirs
                r_bad_img = client.post(
                    "/api/widget-background",
                    json={"image_path": str(bad_img)},
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(r_bad_img.status_code, 400)

    def test_desktop_monitor_hidden_drives_gpu_temp_recording_and_snapshot(self) -> None:
        client = sync_server.app.test_client()
        sync_server.WIDGET_SYNC_TOKEN = "dm-token"
        auth = {"Authorization": "Bearer dm-token"}

        fake_poller = mock.MagicMock()
        fake_poller.get_snapshot.return_value = {
            "online": True,
            "host": "test-pc",
            "cpu_load": 12.0,
            "cpu_temp": 48.0,
            "gpu_load": 20.0,
            "gpu_temp": 55.0,
            "vram_used": 2.0,
            "ram_used": 8.0,
            "ram_pct": 50.0,
            "disks": [
                {"mount": "C:\\", "total_gb": 500.0, "free_gb": 100.0, "used_pct": 80.0},
                {"mount": "D:\\", "total_gb": 1000.0, "free_gb": 400.0, "used_pct": 60.0},
            ],
            "disk_io": [{"drive": "PhysicalDrive0", "read_mb_s": 1.2, "write_mb_s": 0.4}],
        }
        fake_poller.get_history.return_value = [
            {"timestamp": "12:00:00", "cpu_load": 12.0, "cpu_temp": 48.0, "gpu_load": 20.0, "gpu_temp": 55.0, "ram_pct": 50.0}
        ]

        dm_cfg = {
            "hidden_drives": ["d:/"],
            "log_recording": True,
            "disk_alert_enabled": True,
            "disk_alert_gb": 25.0,
            "show_disk_io": True,
        }
        with mock.patch.object(sync_server, "get_poller", return_value=fake_poller), \
                mock.patch.object(sync_server.desktop_control, "desktop_monitor_config_get", return_value=dm_cfg), \
                mock.patch.object(sync_server.desktop_control, "desktop_monitor_set_recording", return_value=(200, {"success": True, "log_recording": True})), \
                mock.patch.object(sync_server.desktop_control, "desktop_monitor_snapshot_now", return_value=(200, {"success": True, "row": {"gpu_temp": 55.0}})):
            r_dm = client.get("/api/desktop-monitor", headers=auth, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_dm.status_code, 200)
            body = r_dm.get_json()
            self.assertEqual([d["mount"] for d in body["disks"]], ["C:\\"])
            self.assertEqual(body["disk_io"][0]["drive"], "PhysicalDrive0")
            self.assertTrue(body["log_recording"])
            self.assertTrue(body["disk_alert_enabled"])
            self.assertEqual(body["disk_alert_gb"], 25.0)
            self.assertTrue(body["show_disk_io"])
            self.assertEqual(body["stats_log"][0]["gpu_temp"], 55.0)

            r_rec = client.post(
                "/api/desktop-monitor/recording",
                json={"enabled": True},
                headers=auth,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_rec.status_code, 200)
            self.assertTrue(r_rec.get_json()["log_recording"])

            r_snap = client.post(
                "/api/desktop-monitor/snapshot",
                json={},
                headers=auth,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(r_snap.status_code, 200)
            self.assertTrue(r_snap.get_json()["success"])

        # Verify HardwarePoller._sample_disk_io first-sample zero delta and subsequent positive delta
        poller = sync_server.HardwarePoller.__new__(sync_server.HardwarePoller)
        poller._prev_disk_io = None
        poller._prev_disk_io_ts = None
        c1 = {"Disk0": mock.Mock(read_bytes=1024 * 1024, write_bytes=2 * 1024 * 1024)}
        c2 = {"Disk0": mock.Mock(read_bytes=3 * 1024 * 1024, write_bytes=4 * 1024 * 1024)}
        with mock.patch.object(sync_server.psutil, "disk_io_counters", side_effect=[c1, c2]), \
                mock.patch.object(sync_server.time, "monotonic", side_effect=[100.0, 102.0]):
            first = poller._sample_disk_io()
            second = poller._sample_disk_io()
        self.assertEqual(first, [{"drive": "Disk0", "read_mb_s": 0.0, "write_mb_s": 0.0}])
        self.assertEqual(second, [{"drive": "Disk0", "read_mb_s": 1.0, "write_mb_s": 1.0}])

    def test_pair_page_uses_rust_theme_palette(self) -> None:
        client = sync_server.app.test_client()
        resp = client.get("/pair", environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Pair Your Phone", html)
        self.assertIn("#101218", html)
        self.assertIn("#171A22", html)
        self.assertIn("#E0662B", html)
        self.assertIn("#F59A63", html)


if __name__ == "__main__":
    unittest.main()
