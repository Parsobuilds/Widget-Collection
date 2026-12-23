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


if __name__ == "__main__":
    unittest.main()
