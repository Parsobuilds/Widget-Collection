"""Tests for the portable Desktop Widgets Mobile Companion sync_server."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

COMPANION_DIR = Path(__file__).resolve().parent.parent
if str(COMPANION_DIR) not in sys.path:
    sys.path.insert(0, str(COMPANION_DIR))

import sync_server  # noqa: E402


def test_allowed_client_ips() -> None:
    assert sync_server.is_allowed_client_ip("127.0.0.1") is True
    assert sync_server.is_allowed_client_ip("::1") is True
    assert sync_server.is_allowed_client_ip("192.168.1.42") is True
    assert sync_server.is_allowed_client_ip("10.0.0.5") is True
    assert sync_server.is_allowed_client_ip("172.16.0.9") is True
    assert sync_server.is_allowed_client_ip("100.80.12.34") is True
    assert sync_server.is_allowed_client_ip("8.8.8.8") is False
    assert sync_server.is_allowed_client_ip("") is False


def test_status_and_desktop_monitor_endpoints() -> None:
    client = sync_server.app.test_client()
    r = client.get("/api/status", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["status"] == "online"
    assert body["pc_name"]

    m = client.get("/api/desktop-monitor", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert m.status_code == 200
    mdata = m.get_json()
    assert mdata["online"] is True
    assert "cpu_name" in mdata
    assert "ram_type" in mdata
    assert isinstance(mdata["disks"], list)


def test_blocks_untrusted_origin_and_host() -> None:
    client = sync_server.app.test_client()
    r = client.get(
        "/api/status",
        headers={"Origin": "https://evil.example"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r.status_code == 403

    r2 = client.get(
        "/api/status",
        headers={"Host": "evil.example:8888"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r2.status_code == 403


def test_optional_bearer_token_enforcement(monkeypatch) -> None:
    monkeypatch.setattr(sync_server, "WIDGET_SYNC_TOKEN", "secret-test-token")
    client = sync_server.app.test_client()

    r_unauth = client.get("/api/status", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r_unauth.status_code == 401

    r_ok = client.get(
        "/api/status",
        headers={"Authorization": "Bearer secret-test-token"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_ok.status_code == 200


def test_no_personal_data_leaked_in_companion() -> None:
    """Guardrail: portable public package must never contain personal hosts/IPs."""
    forbidden = (
        "big_fella",
        "billbot",
        "bill_bot",
        "192.168.1.60",
        "100.90.121.30",
        "100.105.188.96",
        "c:\\ai_work",
        "tom parso",
    )
    for path in COMPANION_DIR.rglob("*"):
        if not path.is_file() or path.name == "test_sync_server.py":
            continue
        if path.suffix.lower() not in (".py", ".js", ".html", ".css", ".json", ".md", ".txt"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        for needle in forbidden:
            assert needle not in text, f"Personal reference '{needle}' leaked in {path}"
