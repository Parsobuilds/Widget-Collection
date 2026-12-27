"""Portable Mobile Companion Sync Gateway & REST API for Desktop Widgets.

Runs on Windows or Linux and pairs your phone (browser/PWA or Android APK)
with your installed Desktop Widgets suite:

  1. Desktop Monitor — CPU model/load/temp, GPU/VRAM/temp, RAM DDR spec,
     storage drives with SSD/HDD badges, top processes, and hardware history.
  2. To-Do & SMART Goals — live two-way sync with your To-Do Widget data.
  3. AI Usage Monitor — live limits, favourites, and credits from Usage Monitor.
  4. Widget Controls — live frosted-glass blur, tint, brightness, saturation.
  5. Optional Remote Linux Hosts & Services — configure optional SSH hosts or
     local services in `sync_config.json` (none required for single-PC use).

Usage:
    python sync_server.py
    python sync_server.py --port 8888 --host 0.0.0.0
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hmac
import ipaddress
import json
import math
import os
import platform
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil
from flask import Flask, Response, jsonify, request, send_from_directory

# ---------------------------------------------------------------------------
# Portable Paths & Sibling Widget Imports
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
_FROZEN_BASE = Path(getattr(sys, "_MEIPASS", "")) if getattr(sys, "frozen", False) else None
WEB_DIR = (_FROZEN_BASE / "mobile_www") if _FROZEN_BASE else (BASE_DIR / "www")
TODO_APP_DIR = REPO_ROOT / "todo-widget" / "app"
DESKTOP_MONITOR_DIR = REPO_ROOT / "desktop-monitor"
USAGE_MONITOR_DIR = REPO_ROOT / "usage-monitor"

for candidate in (BASE_DIR, REPO_ROOT, TODO_APP_DIR, DESKTOP_MONITOR_DIR, USAGE_MONITOR_DIR):
    if candidate.is_dir() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from server_modules import desktop_control, goals_todo, local_models, prep_keepawake  # noqa: E402


def get_suite_data_dir() -> Path:
    """Return the platform-standard DesktopWidgets user data directory."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "DesktopWidgets"
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "DesktopWidgets"


SUITE_DATA_DIR = get_suite_data_dir()
SUITE_TODO_PATH = SUITE_DATA_DIR / "TodoWidget" / "todo" / "To Do List.txt"
SUITE_TODO_BAK = SUITE_DATA_DIR / "TodoWidget" / "To Do List.txt.bak"
SUITE_GOALS_PATH = SUITE_DATA_DIR / "TodoWidget" / "Goals.json"
SUITE_GOALS_BAK = SUITE_DATA_DIR / "TodoWidget" / "Goals.json.bak"
SUITE_BG_CONFIG = SUITE_DATA_DIR / "widget_background.json"
SUITE_STATS_CSV = SUITE_DATA_DIR / "DesktopMonitor" / "stats_log.csv"


def load_sync_config() -> dict[str, Any]:
    """Load optional user config from ./sync_config.json or suite data folder."""
    override = os.environ.get("WIDGET_SYNC_CONFIG")
    if override is not None:
        if not override.strip():
            return {}
        candidates = (Path(override),)
    else:
        candidates = (BASE_DIR / "sync_config.json", SUITE_DATA_DIR / "sync_config.json")
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                pass
    return {}


SYNC_CONFIG: dict[str, Any] = load_sync_config()
SERVER_PORT: int = int(os.environ.get("WIDGET_SYNC_PORT") or SYNC_CONFIG.get("port") or 8888)
WIDGET_SYNC_TOKEN: str = (
    os.environ["WIDGET_SYNC_TOKEN"]
    if "WIDGET_SYNC_TOKEN" in os.environ
    else str(SYNC_CONFIG.get("token") or "")
).strip()

# Optional widget managers (gracefully degraded if a user didn't install a widget)
try:
    from todo_manager import TodoListManager  # type: ignore
except Exception:
    TodoListManager = None  # type: ignore

try:
    from goals_manager import GoalsManager  # type: ignore
except Exception:
    GoalsManager = None  # type: ignore

try:
    import provider_config as _wc_provider_config  # type: ignore
    from cache import UsageCache as _WCUsageCache  # type: ignore
    from models import (  # type: ignore
        build_credit_rows,
        build_provider_summaries,
        format_reset_countdown,
        is_compact_row,
        is_header_window_row,
        model_display_row,
        uses_inline_metrics,
    )
    from usage_monitor import (  # type: ignore
        collect_rows as _wc_collect_rows,
        load_config as load_usage_config,
        save_config as save_usage_config,
    )

    _usage_cache = _WCUsageCache()
except Exception:
    _wc_provider_config = None
    _wc_collect_rows = None
    load_usage_config = None
    save_usage_config = None
    _usage_cache = None


# ---------------------------------------------------------------------------
# Network Auto-Detection & Security Guards
# ---------------------------------------------------------------------------

PRIVATE_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # Tailscale / CGNAT
)

PROTECTED_PROCESS_NAMES: frozenset[str] = frozenset({
    "system", "smss.exe", "csrss.exe", "wininit.exe", "services.exe",
    "lsass.exe", "svchost.exe", "explorer.exe", "tailscaled.exe",
    "systemd", "init", "sshd", "tailscaled",
})

APP_WEBVIEW_ORIGINS: frozenset[str] = frozenset({
    "https://localhost",
    "http://localhost",
    "capacitor://localhost",
})


_NETWORK_IPS_TTL = 30.0
_network_ips_lock = threading.Lock()
_network_ips_cache: tuple[float, dict[str, Optional[str]]] | None = None


def get_network_ips(force: bool = False) -> dict[str, Optional[str]]:
    """Auto-detect this machine's local LAN IP and optional Tailscale IPv4."""
    global _network_ips_cache
    if not force:
        with _network_ips_lock:
            if _network_ips_cache is not None:
                ts, cached = _network_ips_cache
                if time.monotonic() - ts < _NETWORK_IPS_TTL:
                    return dict(cached)

    lan_ip: Optional[str] = None
    tailscale_ip: Optional[str] = None

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            cand = sock.getsockname()[0]
            if cand and not cand.startswith("127."):
                lan_ip = cand
    except OSError:
        pass

    if shutil.which("tailscale"):
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                ["tailscale", "ip", "-4"],
                text=True,
                timeout=2.0,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            ).strip()
            if out:
                tailscale_ip = out.splitlines()[0].strip()
        except Exception:
            pass

    result = {"lan": lan_ip, "tailscale": tailscale_ip}
    with _network_ips_lock:
        _network_ips_cache = (time.monotonic(), result)
    return dict(result)


def is_allowed_client_ip(remote_addr: Optional[str]) -> bool:
    """Allow loopback, RFC1918 private LANs, and Tailscale (100.64/10)."""
    if not remote_addr:
        return False
    try:
        addr = ipaddress.ip_address(remote_addr.strip())
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in net for net in PRIVATE_NETS)
    return False


def _allowed_hostnames() -> set[str]:
    """Dynamically allow localhost, hostname, detected IPs, and configured extras."""
    ips = get_network_ips()
    hosts = {"127.0.0.1", "localhost", socket.gethostname().lower()}
    if ips.get("lan"):
        hosts.add(ips["lan"].lower())
    if ips.get("tailscale"):
        hosts.add(ips["tailscale"].lower())
    for extra in SYNC_CONFIG.get("allowed_hostnames") or []:
        if isinstance(extra, str) and extra.strip():
            hosts.add(extra.strip().lower())
    return hosts


def _hostname_of(host_header: str) -> str:
    return host_header.rsplit(":", 1)[0].strip("[]").lower() if host_header else ""


def is_allowed_origin(origin: str) -> bool:
    if origin in APP_WEBVIEW_ORIGINS:
        return True
    for hostname in _allowed_hostnames():
        if origin in (f"http://{hostname}:{SERVER_PORT}", f"https://{hostname}:{SERVER_PORT}"):
            return True
    return False


# ---------------------------------------------------------------------------
# Flask App & Request Guards
# ---------------------------------------------------------------------------

app = Flask(__name__, static_folder=None)


@app.before_request
def guard_request():
    """Enforce private-network IP, Host header, Origin, JSON, and optional token."""
    if not is_allowed_client_ip(request.remote_addr):
        return jsonify({"ok": False, "error": "Client IP not allowed"}), 403
    if _hostname_of(request.host) not in _allowed_hostnames():
        return jsonify({"ok": False, "error": "Unknown host"}), 403
    origin = request.headers.get("Origin", "").strip().lower()
    if origin and not is_allowed_origin(origin):
        return jsonify({"ok": False, "error": "Origin not allowed"}), 403
    if WIDGET_SYNC_TOKEN and request.path.startswith("/api/") and request.method != "OPTIONS":
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or not hmac.compare_digest(
            auth[len("Bearer "):].encode("utf-8"),
            WIDGET_SYNC_TOKEN.encode("utf-8"),
        ):
            return jsonify({"ok": False, "error": "Unauthorized"}), 401
    if (
        request.path.startswith("/api/")
        and request.method in ("POST", "PUT", "DELETE")
        and (request.content_length or 0) > 0
        and not request.is_json
    ):
        return jsonify({"ok": False, "error": "Content-Type must be application/json"}), 415
    return None


@app.after_request
def add_cors_headers(response: Response) -> Response:
    origin = request.headers.get("Origin", "").strip().lower()
    if origin and is_allowed_origin(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Requested-With"
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@app.route("/api/<path:_path>", methods=["OPTIONS"])
def handle_options(_path: str):
    return "", 204


def _require_configured_token():
    if not WIDGET_SYNC_TOKEN:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "Set a companion server token before running host control actions.",
                }
            ),
            403,
        )
    return None


# ---------------------------------------------------------------------------
# Cross-Platform Local Hardware Poller
# ---------------------------------------------------------------------------

class HardwarePoller(threading.Thread):
    """Continuously samples CPU, GPU, RAM, storage drives, and temperatures."""

    def __init__(self, interval: float = 2.0):
        super().__init__(daemon=True, name="HardwarePoller")
        self.interval = interval
        self.lock = threading.Lock()
        self.latest_snapshot: dict[str, Any] = {}
        self.history: list[dict[str, Any]] = []
        self._cpu_name = "Processor"
        self._gpu_name: Optional[str] = None
        self._ram_type = "System Physical Memory"
        self._disk_media_types: dict[str, str] = {}
        self._nvml_handle = None
        self._prev_disk_io: Optional[dict[str, tuple[int, int]]] = None
        self._prev_disk_io_ts: Optional[float] = None

        psutil.cpu_percent(interval=None)
        self._prime_hardware_specs()
        self._init_nvml()
        self.poll_cycle()

    def _prime_hardware_specs(self) -> None:
        if sys.platform == "win32":
            self._prime_windows_specs()
        else:
            self._prime_linux_specs()

    def _prime_windows_specs(self) -> None:
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if isinstance(val, str) and val.strip():
                    self._cpu_name = " ".join(val.split())
        except Exception:
            self._cpu_name = platform.processor() or "Processor"

        ps_cmd = (
            "$mem = @(Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity,SMBIOSMemoryType,ConfiguredClockSpeed,Speed);"
            "$disks = @(Get-Partition | Where-Object { $_.DriveLetter } | ForEach-Object {"
            "  $dl = \"$($_.DriveLetter):\\\";"
            "  $d = Get-Disk -Number $_.DiskNumber -ErrorAction SilentlyContinue;"
            "  $pd = Get-PhysicalDisk | Where-Object { $_.DeviceId -eq [string]$d.Number -or $_.FriendlyName -eq $d.FriendlyName } | Select-Object -First 1;"
            "  [PSCustomObject]@{ Mount=$dl; Bus=[string]$d.BusType; Media=[string]$pd.MediaType }"
            "});"
            "@{ mem=$mem; disks=$disks } | ConvertTo-Json -Depth 4 -Compress"
        )
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                text=True,
                timeout=6.0,
                creationflags=creationflags,
            ).strip()
            info = json.loads(out) if out else {}
            smbios_map = {
                20: "DDR", 21: "DDR2", 24: "DDR3", 26: "DDR4",
                30: "LPDDR4", 34: "DDR5", 35: "LPDDR5",
            }
            mems = info.get("mem") or []
            if isinstance(mems, dict):
                mems = [mems]
            if mems:
                ddr = next((smbios_map[int(m.get("SMBIOSMemoryType") or 0)] for m in mems if int(m.get("SMBIOSMemoryType") or 0) in smbios_map), None)
                speed = next((int(m.get("ConfiguredClockSpeed") or m.get("Speed") or 0) for m in mems if int(m.get("ConfiguredClockSpeed") or m.get("Speed") or 0) > 0), None)
                caps = [round(int(m.get("Capacity") or 0) / (1024 ** 3)) for m in mems if int(m.get("Capacity") or 0) > 0]
                parts: list[str] = []
                if ddr:
                    parts.append(ddr)
                if speed:
                    parts.append(f"{speed} MT/s")
                if caps:
                    parts.append(f"{len(caps)}x{caps[0]} GB" if len(set(caps)) == 1 else f"{sum(caps)} GB")
                if parts:
                    self._ram_type = " · ".join(parts)

            dlist = info.get("disks") or []
            if isinstance(dlist, dict):
                dlist = [dlist]
            for d in dlist:
                mount = str(d.get("Mount") or "").upper()
                bus = str(d.get("Bus") or "").upper()
                media = str(d.get("Media") or "").upper()
                if not mount:
                    continue
                if "NVME" in bus:
                    self._disk_media_types[mount] = "NVMe SSD"
                elif "SSD" in media:
                    self._disk_media_types[mount] = "SATA SSD" if "SATA" in bus else "SSD"
                elif "HDD" in media:
                    self._disk_media_types[mount] = "HDD"
        except Exception:
            pass

    def _prime_linux_specs(self) -> None:
        try:
            with open("/proc/cpuinfo", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if line.lower().startswith("model name"):
                        self._cpu_name = line.split(":", 1)[1].strip()
                        break
        except OSError:
            self._cpu_name = platform.processor() or "Linux CPU"

        board_file = Path("/sys/devices/virtual/dmi/id/board_name")
        if board_file.is_file():
            try:
                board = board_file.read_text(encoding="utf-8", errors="ignore").strip()
                if board:
                    self._ram_type = f"System Memory · {board}"
            except OSError:
                pass

    def _init_nvml(self) -> None:
        try:
            import pynvml  # type: ignore

            pynvml.nvmlInit()
            self._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            name = pynvml.nvmlDeviceGetName(self._nvml_handle)
            self._gpu_name = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)
        except Exception:
            self._nvml_handle = None

    def _read_cpu_temp(self) -> Optional[float]:
        if sys.platform == "win32":
            temp_file = SUITE_DATA_DIR / "DesktopMonitor" / "cpu_temp.json"
            if temp_file.is_file():
                try:
                    data = json.loads(temp_file.read_text(encoding="utf-8"))
                    ts = data.get("time")
                    if ts is None:
                        ts = data.get("ts")
                    if time.time() - float(ts or 0) < 30:
                        val = data.get("cpu_temp")
                        if val is None:
                            val = data.get("temp_c")
                        if val is not None:
                            return round(float(val), 1)
                except Exception:
                    pass
            return None

        hwmon = Path("/sys/class/hwmon")
        if hwmon.is_dir():
            for entry in sorted(hwmon.iterdir()):
                try:
                    hw_name = (entry / "name").read_text(encoding="utf-8").strip().lower()
                    if any(k in hw_name for k in ("k10temp", "coretemp", "zenpower", "cpu")):
                        raw = (entry / "temp1_input").read_text(encoding="utf-8").strip()
                        return round(int(raw) / 1000.0, 1)
                except Exception:
                    continue
        return None

    def _detect_linux_media_type(self, device_path: str) -> str:
        dev = os.path.basename(device_path or "")
        if dev.startswith("nvme"):
            return "NVMe SSD"
        base = dev.rstrip("0123456789")
        rot = Path(f"/sys/block/{base}/queue/rotational")
        if rot.is_file():
            try:
                return "HDD" if rot.read_text(encoding="utf-8").strip() == "1" else "SATA SSD"
            except OSError:
                pass
        return ""

    def _sample_disk_io(self) -> list[dict[str, Any]]:
        try:
            counters = psutil.disk_io_counters(perdisk=True) or {}
        except Exception:
            return []
        if not isinstance(counters, dict) or not counters:
            return []
        now = time.monotonic()
        current: dict[str, tuple[int, int]] = {}
        for name, c in counters.items():
            try:
                current[str(name)] = (int(c.read_bytes), int(c.write_bytes))
            except Exception:
                continue
        prev = self._prev_disk_io
        prev_ts = self._prev_disk_io_ts
        self._prev_disk_io = current
        self._prev_disk_io_ts = now

        if prev is None or prev_ts is None:
            return [
                {"drive": name, "read_mb_s": 0.0, "write_mb_s": 0.0}
                for name in sorted(current)
            ]
        dt = now - prev_ts
        if dt <= 0:
            return [
                {"drive": name, "read_mb_s": 0.0, "write_mb_s": 0.0}
                for name in sorted(current)
            ]

        mib = 1024.0 * 1024.0
        rows: list[dict[str, Any]] = []
        for name in sorted(current):
            r_now, w_now = current[name]
            if name in prev:
                r_prev, w_prev = prev[name]
                dr = max(0, r_now - r_prev)
                dw = max(0, w_now - w_prev)
                r_rate = round((dr / mib) / dt, 2)
                w_rate = round((dw / mib) / dt, 2)
            else:
                r_rate = 0.0
                w_rate = 0.0
            rows.append({"drive": name, "read_mb_s": r_rate, "write_mb_s": w_rate})
        return rows

    def poll_cycle(self) -> None:
        gib = 1024.0 ** 3
        cpu_load = round(psutil.cpu_percent(interval=None), 1)
        cpu_temp = self._read_cpu_temp()

        gpu_load = gpu_temp = vram_used = vram_total = vram_pct = None
        if self._nvml_handle is not None:
            try:
                import pynvml  # type: ignore

                util = pynvml.nvmlDeviceGetUtilizationRates(self._nvml_handle)
                gpu_load = float(util.gpu)
                gpu_temp = float(pynvml.nvmlDeviceGetTemperature(self._nvml_handle, pynvml.NVML_TEMPERATURE_GPU))
                mem = pynvml.nvmlDeviceGetMemoryInfo(self._nvml_handle)
                vram_used = round(mem.used / gib, 2)
                vram_total = round(mem.total / gib, 2)
                vram_pct = round((vram_used / vram_total) * 100.0, 1) if vram_total else None
            except Exception:
                self._nvml_handle = None

        if gpu_load is None and shutil.which("nvidia-smi"):
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                out = subprocess.check_output(
                    ["nvidia-smi", "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                    text=True,
                    timeout=1.5,
                    creationflags=creationflags,
                ).strip()
                parts = [p.strip() for p in out.splitlines()[0].split(",")]
                if len(parts) >= 5:
                    self._gpu_name = parts[0]
                    gpu_load = float(parts[1])
                    gpu_temp = float(parts[2])
                    vram_used = round(float(parts[3]) / 1024.0, 2)
                    vram_total = round(float(parts[4]) / 1024.0, 1)
                    vram_pct = round((vram_used / vram_total) * 100.0, 1) if vram_total else None
            except Exception:
                pass

        vm = psutil.virtual_memory()
        ram_used = round((vm.total - vm.available) / gib, 1)
        ram_total = round(vm.total / gib, 1)
        ram_pct = round(vm.percent, 1)

        disks: list[dict[str, Any]] = []
        seen_dev: set[str] = set()
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype:
                continue
            if sys.platform != "win32":
                if part.fstype in ("squashfs", "tmpfs", "devtmpfs", "overlay", "efivarfs", "vfat"):
                    continue
                if part.mountpoint.startswith(("/boot", "/snap", "/run", "/sys", "/proc")):
                    continue
                if part.device in seen_dev:
                    continue
                seen_dev.add(part.device)
            try:
                usage = psutil.disk_usage(part.mountpoint)
                if usage.total < gib:
                    continue
                media_type = (
                    self._disk_media_types.get(part.mountpoint.upper(), "")
                    if sys.platform == "win32"
                    else self._detect_linux_media_type(part.device)
                )
                disks.append({
                    "mount": part.mountpoint,
                    "media_type": media_type,
                    "total_gb": round(usage.total / gib, 1),
                    "free_gb": round(usage.free / gib, 1),
                    "used_pct": round(usage.percent, 1),
                })
            except Exception:
                continue

        disk_io = self._sample_disk_io()
        snap = {
            "online": True,
            "host": socket.gethostname(),
            "cpu_load": cpu_load,
            "cpu_temp": cpu_temp,
            "cpu_name": self._cpu_name,
            "gpu_name": self._gpu_name or "Integrated / No NVIDIA GPU",
            "gpu_load": gpu_load,
            "gpu_temp": gpu_temp,
            "vram_used": vram_used,
            "vram_total": vram_total,
            "vram_pct": vram_pct,
            "ram_used": ram_used,
            "ram_total": ram_total,
            "ram_pct": ram_pct,
            "ram_type": self._ram_type,
            "disks": disks,
            "disk_io": disk_io,
        }
        with self.lock:
            self.latest_snapshot = snap
            self.history.append({
                "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
                "cpu_load": cpu_load,
                "cpu_temp": cpu_temp,
                "gpu_load": gpu_load,
                "gpu_temp": gpu_temp,
                "ram_pct": ram_pct,
            })
            if len(self.history) > 30:
                del self.history[:-30]

    def run(self) -> None:
        while True:
            time.sleep(self.interval)
            try:
                self.poll_cycle()
            except Exception:
                pass

    def get_snapshot(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.latest_snapshot)

    def get_history(self) -> list[dict[str, Any]]:
        if SUITE_STATS_CSV.is_file():
            try:
                with SUITE_STATS_CSV.open("r", encoding="utf-8", errors="ignore") as fh:
                    rows = list(csv.DictReader(fh))[-30:]
                    if rows:
                        return rows
            except OSError:
                pass
        with self.lock:
            return list(self.history)


def get_top_processes(limit: int = 30) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for proc in psutil.process_iter(["name", "memory_info"]):
        try:
            name = proc.info.get("name") or "unknown"
            rss = (proc.info["memory_info"].rss if proc.info.get("memory_info") else 0) / (1024 * 1024)
            entry = groups.setdefault(name, {"name": name, "count": 0, "rss_mb": 0.0})
            entry["count"] += 1
            entry["rss_mb"] += rss
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return sorted(
        ({"name": g["name"], "count": g["count"], "rss_mb": round(g["rss_mb"], 1)} for g in groups.values()),
        key=lambda x: x["rss_mb"],
        reverse=True,
    )[:limit]


# ---------------------------------------------------------------------------
# Optional Remote Linux SSH Host Telemetry
# ---------------------------------------------------------------------------

_REMOTE_PROBE_SCRIPT = r"""
import json, os, socket, subprocess, time
import psutil

cpu_load = psutil.cpu_percent(interval=0.2)
cpu_name = "Linux CPU"
try:
    with open("/proc/cpuinfo", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.lower().startswith("model name"):
                cpu_name = line.split(":", 1)[1].strip()
                break
except Exception:
    pass

cpu_temp = None
try:
    for name in sorted(os.listdir("/sys/class/hwmon")):
        p = os.path.join("/sys/class/hwmon", name)
        hw = open(os.path.join(p, "name")).read().strip().lower()
        if any(k in hw for k in ("k10temp", "coretemp", "zenpower", "cpu")):
            tpath = os.path.join(p, "temp1_input")
            if os.path.exists(tpath):
                cpu_temp = round(int(open(tpath).read().strip()) / 1000.0, 1)
                break
except Exception:
    pass

gpu_name = gpu_load = gpu_temp = vram_used = vram_total = vram_pct = None
try:
    out = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
        text=True, timeout=2.5
    ).strip()
    if out:
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        gpu_name = parts[0]
        gpu_load = float(parts[1])
        gpu_temp = float(parts[2])
        used_mib, tot_mib = float(parts[3]), float(parts[4])
        vram_used = round(used_mib / 1024.0, 2)
        vram_total = round(tot_mib / 1024.0, 1)
        vram_pct = round((used_mib / tot_mib) * 100.0, 1) if tot_mib > 0 else 0.0
except Exception:
    pass

vm = psutil.virtual_memory()
ram_used = round(vm.used / (1024 ** 3), 1)
ram_total = round(vm.total / (1024 ** 3), 1)
ram_pct = round(vm.percent, 1)
ram_type = "System Physical Memory"
try:
    if os.path.exists("/sys/devices/virtual/dmi/id/board_name"):
        board = open("/sys/devices/virtual/dmi/id/board_name").read().strip()
        if board:
            ram_type = f"System Memory \u00b7 {board}"
except Exception:
    pass

def _media_type(device_path):
    dev = os.path.basename(device_path or "")
    if dev.startswith("nvme"):
        return "NVMe SSD"
    base = dev.rstrip("0123456789")
    rot = f"/sys/block/{base}/queue/rotational"
    if os.path.exists(rot):
        try:
            return "HDD" if open(rot).read().strip() == "1" else "SATA SSD"
        except Exception:
            pass
    return ""

disks, seen = [], set()
for part in psutil.disk_partitions(all=False):
    if part.fstype in ("squashfs", "tmpfs", "devtmpfs", "overlay", "efivarfs", "vfat"):
        continue
    if part.mountpoint.startswith(("/boot", "/snap", "/run", "/sys", "/proc")):
        continue
    if part.device in seen:
        continue
    seen.add(part.device)
    try:
        u = psutil.disk_usage(part.mountpoint)
        if u.total < 1024 ** 3:
            continue
        disks.append({
            "mount": part.mountpoint,
            "media_type": _media_type(part.device),
            "total_gb": round(u.total / (1024 ** 3), 1),
            "free_gb": round(u.free / (1024 ** 3), 1),
            "used_pct": round(u.percent, 1),
        })
    except Exception:
        pass

proc_groups = {}
for proc in psutil.process_iter(["name", "memory_info"]):
    try:
        name = proc.info.get("name") or "unknown"
        rss = (proc.info["memory_info"].rss if proc.info.get("memory_info") else 0) / (1024 * 1024)
        g = proc_groups.setdefault(name, {"name": name, "count": 0, "rss_mb": 0.0})
        g["count"] += 1
        g["rss_mb"] += rss
    except Exception:
        pass
processes = sorted(
    ({"name": g["name"], "count": g["count"], "rss_mb": round(g["rss_mb"], 1)} for g in proc_groups.values()),
    key=lambda x: x["rss_mb"], reverse=True
)[:30]

def _fmt_up(secs):
    secs = max(0, int(secs))
    d, r = divmod(secs, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    return f"{d}d {h}h" if d else (f"{h}h {m}m" if h else f"{m}m")

containers = []
now_ts = time.time()
for p in psutil.process_iter(["pid", "cmdline", "create_time"]):
    try:
        cmd = p.info.get("cmdline") or []
        if not cmd or "containerd-shim" not in cmd[0]:
            continue
        cid = cmd[cmd.index("-id") + 1][:12] if "-id" in cmd and cmd.index("-id") + 1 < len(cmd) else ""
        children = p.children(recursive=True)
        rss = sum((c.memory_info().rss / (1024 * 1024)) for c in children)
        root_proc = children[0].name() if children else "container"
        containers.append({
            "id": cid, "name": root_proc, "procs": len(children),
            "rss_mb": round(rss, 1), "uptime": _fmt_up(now_ts - float(p.info.get("create_time") or now_ts)),
        })
    except Exception:
        pass
containers.sort(key=lambda x: x["rss_mb"], reverse=True)

lan_ip = ts_ip = None
try:
    for ip in subprocess.check_output(["hostname", "-I"], text=True, timeout=2.0).split():
        if ip.startswith(("192.168.", "10.", "172.")) and not lan_ip:
            lan_ip = ip
        elif ip.startswith("100.") and not ts_ip:
            ts_ip = ip
except Exception:
    pass

uptime_str = ""
try:
    uptime_str = subprocess.check_output(["uptime", "-p"], text=True, timeout=2.0).strip()
except Exception:
    pass

print(json.dumps({
    "online": True, "host": socket.gethostname(),
    "cpu_load": round(cpu_load, 1), "cpu_temp": cpu_temp, "cpu_name": cpu_name,
    "gpu_name": gpu_name, "gpu_load": gpu_load, "gpu_temp": gpu_temp,
    "vram_used": vram_used, "vram_total": vram_total, "vram_pct": vram_pct,
    "ram_used": ram_used, "ram_total": ram_total, "ram_pct": ram_pct, "ram_type": ram_type,
    "disks": disks, "lan_ip": lan_ip, "tailscale_ip": ts_ip,
    "uptime": uptime_str, "processes": processes, "containers": containers,
}))
""".strip()

_remote_cache_lock = threading.Lock()
_remote_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_remote_history: dict[str, list[dict[str, Any]]] = {}


def _configured_remote_hosts() -> list[dict[str, Any]]:
    raw = SYNC_CONFIG.get("remote_hosts") or []
    return [h for h in raw if isinstance(h, dict) and h.get("id") and h.get("ssh_target")]


def _collect_remote_host(host_cfg: dict[str, Any], force: bool = False) -> dict[str, Any]:
    host_id = str(host_cfg["id"])
    now = time.monotonic()
    with _remote_cache_lock:
        cached = _remote_cache.get(host_id)
        if not force and cached and (now - cached[0]) < 2.5:
            return dict(cached[1])

    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                "-o", "StrictHostKeyChecking=accept-new",
                str(host_cfg["ssh_target"]), "python3 -",
            ],
            input=_REMOTE_PROBE_SCRIPT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=6.0,
            creationflags=creationflags,
        )
        if res.returncode != 0 or not res.stdout.strip():
            raise RuntimeError((res.stderr or f"ssh exit {res.returncode}").strip()[:160])
        snap = json.loads(res.stdout)
        with _remote_cache_lock:
            hist = _remote_history.setdefault(host_id, [])
            hist.append({
                "timestamp": datetime.datetime.now().strftime("%H:%M:%S"),
                "cpu_load": snap.get("cpu_load"),
                "cpu_temp": snap.get("cpu_temp"),
                "gpu_load": snap.get("gpu_load"),
                "gpu_temp": snap.get("gpu_temp"),
                "ram_pct": snap.get("ram_pct"),
            })
            if len(hist) > 30:
                del hist[:-30]
            snap["stats_log"] = list(hist)
            _remote_cache[host_id] = (time.monotonic(), snap)
        return dict(snap)
    except Exception as exc:
        return {
            "online": False,
            "host": str(host_cfg.get("name") or host_id),
            "error": str(exc)[:160],
            "disks": [],
            "processes": [],
            "containers": [],
            "stats_log": list(_remote_history.get(host_id, [])),
        }


# ---------------------------------------------------------------------------
# Background Poller Instance
# ---------------------------------------------------------------------------

_poller: Optional[HardwarePoller] = None
_local_model_controller: Optional[local_models.LocalModelController] = None


def get_poller() -> HardwarePoller:
    global _poller
    if _poller is None:
        _poller = HardwarePoller(interval=2.0)
        _poller.start()
    return _poller


def _get_remote_snapshot(host_id: Optional[str] = None) -> Any:
    """Return cached remote host snapshot(s) without blocking on SSH."""
    with _remote_cache_lock:
        if host_id is not None:
            cached = _remote_cache.get(str(host_id))
            return dict(cached[1]) if cached else None
        return {hid: dict(entry[1]) for hid, entry in _remote_cache.items()}


def get_local_model_controller() -> local_models.LocalModelController:
    global _local_model_controller
    if _local_model_controller is None:
        _local_model_controller = local_models.LocalModelController(
            config_getter=lambda: SYNC_CONFIG,
            hardware_poller_getter=lambda: _poller,
            remote_hosts_getter=_get_remote_snapshot,
        )
    return _local_model_controller


# ---------------------------------------------------------------------------
# API Routes
# ---------------------------------------------------------------------------

@app.route("/api/status", methods=["GET"])
def api_status():
    ips = get_network_ips()
    remotes = [
        {"id": str(h["id"]), "name": str(h.get("name") or h["id"])}
        for h in _configured_remote_hosts()
    ]
    return jsonify({
        "status": "online",
        "pc_name": socket.gethostname(),
        "platform": sys.platform,
        "lan_ip": ips.get("lan"),
        "tailscale_ip": ips.get("tailscale"),
        "port": SERVER_PORT,
        "auth_required": bool(WIDGET_SYNC_TOKEN),
        "remote_hosts": remotes,
        "time": datetime.datetime.now().isoformat(),
        "python_version": sys.version.split()[0],
    })


def _normalize_mount(mount: str) -> str:
    raw = str(mount or "").strip()
    stripped = raw.rstrip("/\\").lower()
    return stripped or raw.lower()


@app.route("/api/desktop-monitor", methods=["GET"])
def api_desktop_monitor():
    poller = get_poller()
    data = poller.get_snapshot()
    dm_cfg = desktop_control.desktop_monitor_config_get()
    hidden = {_normalize_mount(m) for m in (dm_cfg.get("hidden_drives") or []) if str(m).strip()}
    if hidden:
        data["disks"] = [
            d for d in (data.get("disks") or [])
            if _normalize_mount(str(d.get("mount") or "")) not in hidden
        ]
    data.setdefault("disk_io", [])
    data["log_recording"] = dm_cfg["log_recording"]
    data["disk_alert_enabled"] = dm_cfg["disk_alert_enabled"]
    data["disk_alert_gb"] = dm_cfg["disk_alert_gb"]
    data["show_disk_io"] = dm_cfg["show_disk_io"]
    ips = get_network_ips()
    data["lan_ip"] = ips.get("lan")
    data["tailscale_ip"] = ips.get("tailscale")
    data["processes"] = get_top_processes(30)
    data["stats_log"] = poller.get_history()
    return jsonify(data)


@app.route("/api/desktop-monitor/recording", methods=["POST"])
def api_desktop_monitor_recording():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    if "enabled" not in req:
        return jsonify({"success": False, "error": "Missing enabled"}), 400
    code, payload = desktop_control.desktop_monitor_set_recording(bool(req["enabled"]))
    return jsonify(payload), code


@app.route("/api/desktop-monitor/snapshot", methods=["POST"])
def api_desktop_monitor_snapshot():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    code, payload = desktop_control.desktop_monitor_snapshot_now(get_poller().get_snapshot())
    return jsonify(payload), code


@app.route("/api/remote-monitor/<host_id>", methods=["GET"])
def api_remote_monitor(host_id: str):
    cfg = next((h for h in _configured_remote_hosts() if str(h["id"]) == host_id), None)
    if cfg is None:
        return jsonify({"online": False, "error": f"Unknown remote host: {host_id}"}), 404
    force = request.args.get("refresh", "false").lower() == "true"
    return jsonify(_collect_remote_host(cfg, force=force))


@app.route("/api/desktop-monitor/kill-process", methods=["POST"])
def api_kill_process():
    if not WIDGET_SYNC_TOKEN:
        return jsonify({"ok": False, "error": "Set a companion server token before terminating processes."}), 403
    req = request.get_json(silent=True) or {}
    name = req.get("name")
    if not name:
        return jsonify({"ok": False, "error": "Missing process name"}), 400
    target = str(name).strip().lower()
    if target in PROTECTED_PROCESS_NAMES:
        return jsonify({"ok": False, "error": f"Refusing to terminate protected process: {name}"}), 403
    killed = 0
    errors: list[str] = []
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            if (proc.info.get("name") or "").lower() == target and proc.info["pid"] not in (0, 4, os.getpid()):
                proc.terminate()
                killed += 1
        except Exception as exc:
            errors.append(str(exc))
    return jsonify({"success": True, "killed_count": killed, "errors": errors})


def _collect_local_services() -> list[dict[str, Any]]:
    """Report running DesktopWidgets apps plus any user-configured local_services."""
    configured = SYNC_CONFIG.get("local_services") or []
    entries = list(configured) if configured else [
        {"id": "DesktopMonitor", "name": "Desktop Monitor", "match": "desktopmonitor"},
        {"id": "TodoWidget", "name": "To-Do Widget", "match": "todowidget"},
        {"id": "UsageMonitor", "name": "Usage Monitor", "match": "usagemonitor"},
        {"id": "NowPlaying", "name": "Now Playing", "match": "nowplaying"},
    ]
    running_cmds: list[str] = []
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            running_cmds.append(
                ((proc.info.get("name") or "") + " " + " ".join(proc.info.get("cmdline") or ())).lower()
            )
        except Exception:
            continue

    items: list[dict[str, Any]] = []
    for entry in entries:
        entry_id = str(entry.get("id") or entry.get("name"))
        token = str(entry.get("match") or entry.get("name") or "").lower()
        token_compact = token.replace("_", "")
        is_up = bool(
            token
            and any(
                (token in cmd) or (token_compact and token_compact in cmd.replace("_", ""))
                for cmd in running_cmds
            )
        )
        items.append({
            "id": entry_id,
            "name": str(entry.get("name") or entry_id),
            "healthy": is_up,
            "status_label": "RUNNING" if is_up else "STOPPED",
            "restartable": entry_id in desktop_control._effective_widget_specs(SYNC_CONFIG),
        })
    return items


@app.route("/api/services", methods=["GET"])
def api_services():
    local_items = _collect_local_services()
    remotes_payload: dict[str, Any] = {}
    for host_cfg in _configured_remote_hosts():
        units = [u for u in (host_cfg.get("services") or []) if isinstance(u, dict) and u.get("unit")]
        if not units:
            continue
        unit_names = [str(u["unit"]) for u in units]
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                [
                    "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                    "-o", "StrictHostKeyChecking=accept-new",
                    str(host_cfg["ssh_target"]),
                    "systemctl is-active " + " ".join(shlex.quote(name) for name in unit_names) + "; true",
                ],
                capture_output=True, text=True, timeout=5.0, creationflags=creationflags,
            )
            states = [ln.strip().lower() for ln in (res.stdout or "").splitlines() if ln.strip()]
            if res.returncode != 0 or len(states) < len(units):
                raise RuntimeError((res.stderr or "ssh failed").strip()[:120])
            ritems = [
                {
                    "id": f"remote:{host_cfg['id']}:{u['unit']}",
                    "name": str(u.get("name") or u["unit"]),
                    "healthy": st == "active",
                    "status_label": st.upper(),
                    "restartable": bool(u.get("restartable", False)),
                }
                for u, st in zip(units, states)
            ]
            remotes_payload[str(host_cfg["id"])] = {
                "host": str(host_cfg.get("name") or host_cfg["id"]),
                "reachable": True,
                "services": ritems,
                "healthy_count": sum(1 for i in ritems if i["healthy"]),
                "total_count": len(ritems),
            }
        except Exception as exc:
            remotes_payload[str(host_cfg["id"])] = {
                "host": str(host_cfg.get("name") or host_cfg["id"]),
                "reachable": False,
                "error": str(exc)[:120],
                "services": [],
                "healthy_count": 0,
                "total_count": len(units),
            }

    return jsonify({
        "host": socket.gethostname(),
        "services": local_items,
        "healthy_count": sum(1 for i in local_items if i["healthy"]),
        "total_count": len(local_items),
        "remotes": remotes_payload,
        "checked_at": datetime.datetime.now().isoformat(),
    })


@app.route("/api/services/restart", methods=["POST"])
def api_services_restart():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    host_id = str(req.get("host_id") or "local")
    service = str(req.get("service") or req.get("unit") or "")
    code, payload = desktop_control.restart_service(host_id, service, SYNC_CONFIG)
    return jsonify(payload), code


@app.route("/api/services/heal", methods=["POST"])
def api_services_heal():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    host_id = str(req.get("host_id") or "local")
    code, payload = desktop_control.heal_services(host_id, SYNC_CONFIG)
    return jsonify(payload), code


# ---------------------------------------------------------------------------
# Local Models, Prep Modes & Keep-Awake Routes
# ---------------------------------------------------------------------------

@app.route("/api/local-models", methods=["GET"])
def api_local_models_status():
    refresh = request.args.get("refresh", "false").lower() == "true"
    return jsonify(get_local_model_controller().get_status(refresh_vault=refresh))


@app.route("/api/local-models/toggle", methods=["POST"])
def api_local_models_toggle():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    code, payload = get_local_model_controller().toggle_model(
        host_id=str(req.get("host_id") or ""),
        backend=str(req.get("backend") or ""),
        model_id=str(req.get("model_id") or ""),
        action=str(req.get("action") or ""),
        force_swap=bool(req.get("force_swap", False)),
        confirm_paseo=bool(req.get("confirm_paseo", False)),
    )
    return jsonify(payload), code


@app.route("/api/local-models/daemon", methods=["POST"])
def api_local_models_daemon():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    code, payload = get_local_model_controller().toggle_daemon(
        host_id=str(req.get("host_id") or ""),
        backend=str(req.get("backend") or ""),
        action=str(req.get("action") or ""),
        confirm_paseo=bool(req.get("confirm_paseo", False)),
    )
    return jsonify(payload), code


@app.route("/api/local-models/unload-all", methods=["POST"])
def api_local_models_unload_all():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    host_id = str(req.get("host_id") or "local")
    include_llama = bool(req.get("include_llama", True))
    result = get_local_model_controller().unload_all_host(host_id, include_llama=include_llama)
    return jsonify(result), 200


@app.route("/api/prep/gaming", methods=["POST"])
def api_prep_gaming():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    code, payload = prep_keepawake.prep_for_mode("gaming", get_local_model_controller(), SYNC_CONFIG)
    return jsonify(payload), code


@app.route("/api/prep/obs", methods=["POST"])
def api_prep_obs():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    stop_llama = bool(req.get("stop_llama", False))
    raw_min = req.get("min_free_mb")
    min_free_mb: Optional[int] = None
    if raw_min is not None:
        if isinstance(raw_min, bool):
            return jsonify({"success": False, "error": "Invalid min_free_mb"}), 400
        try:
            min_free_mb = int(raw_min)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Invalid min_free_mb"}), 400
    code, payload = prep_keepawake.prep_for_mode(
        "obs",
        get_local_model_controller(),
        SYNC_CONFIG,
        stop_llama=stop_llama,
        min_free_mb=min_free_mb,
    )
    return jsonify(payload), code


@app.route("/api/keepawake", methods=["GET"])
def api_keepawake_get():
    return jsonify(prep_keepawake.get_keepawake_status(SYNC_CONFIG))


@app.route("/api/keepawake", methods=["POST"])
def api_keepawake_set():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    if "enabled" not in req:
        return jsonify({"success": False, "error": "Missing enabled"}), 400
    code, payload = prep_keepawake.set_keepawake(bool(req["enabled"]), SYNC_CONFIG)
    return jsonify(payload), code


# ---------------------------------------------------------------------------
# Now Playing IPC Proxy Routes
# ---------------------------------------------------------------------------

NOW_PLAYING_ALLOWED_ACTIONS: frozenset[str] = frozenset({
    "toggle_play",
    "play",
    "pause",
    "next",
    "prev",
    "seek",
    "seek_relative",
    "set_volume",
    "set_shuffle",
    "set_loop_mode",
    "set_normalize_volume",
    "set_target_lufs",
    "play_default_folder",
})


def _read_now_playing_ipc() -> Optional[tuple[str, int, str]]:
    ipc_path = SUITE_DATA_DIR / "NowPlaying" / "ipc.json"
    if not ipc_path.is_file():
        return None
    try:
        data = json.loads(ipc_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    host = str(data.get("host") or "").strip()
    if host != "127.0.0.1":
        return None
    raw_port = data.get("port")
    if isinstance(raw_port, bool):
        return None
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        return None
    if not (1 <= port <= 65535):
        return None
    token = str(data.get("token") or "").strip()
    if not token:
        return None
    return host, port, token


@app.route("/api/now-playing", methods=["GET"])
def api_now_playing_state():
    ipc = _read_now_playing_ipc()
    if ipc is None:
        return jsonify({"available": False, "status": "offline"}), 200
    host, port, token = ipc
    req = urllib.request.Request(
        f"http://{host}:{port}/state",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            state = json.loads(raw)
            if not isinstance(state, dict):
                return jsonify({"available": False, "status": "offline"}), 200
            return jsonify({"available": True, **state}), 200
    except Exception:
        return jsonify({"available": False, "status": "offline"}), 200


@app.route("/api/now-playing/art", methods=["GET"])
def api_now_playing_art():
    ipc = _read_now_playing_ipc()
    if ipc is None:
        return jsonify({"available": False, "error": "Now Playing offline"}), 404
    host, port, token = ipc
    headers = {"Authorization": f"Bearer {token}"}
    inm = request.headers.get("If-None-Match")
    if inm:
        headers["If-None-Match"] = inm
    req = urllib.request.Request(f"http://{host}:{port}/art", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            body = resp.read()
            ctype = resp.headers.get("Content-Type") or "image/jpeg"
            resp_headers: dict[str, str] = {}
            etag = resp.headers.get("ETag")
            if etag:
                resp_headers["ETag"] = etag
            return Response(body, status=200, mimetype=ctype, headers=resp_headers)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            resp_headers = {}
            etag = exc.headers.get("ETag") if exc.headers else None
            if etag:
                resp_headers["ETag"] = etag
            return Response("", status=304, headers=resp_headers)
        return jsonify({"available": False, "error": "Artwork unavailable"}), 404
    except Exception:
        return jsonify({"available": False, "error": "Artwork unavailable"}), 404


@app.route("/api/now-playing/command", methods=["POST"])
def api_now_playing_command():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    body = request.get_json(silent=True) or {}
    action = str(body.get("action") or "").strip()
    if action not in NOW_PLAYING_ALLOWED_ACTIONS:
        return jsonify({"ok": False, "error": f"Action not allowed: {action}"}), 400
    ipc = _read_now_playing_ipc()
    if ipc is None:
        return jsonify({"ok": False, "available": False, "error": "Now Playing offline"}), 503
    host, port, token = ipc
    encoded = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"http://{host}:{port}/command",
        data=encoded,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8", errors="replace").strip()
            parsed = json.loads(raw) if raw else {"ok": True}
            if not isinstance(parsed, dict):
                parsed = {"ok": True, "data": parsed}
            return jsonify(parsed), status
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        parsed: dict[str, Any] = {"ok": False, "error": str(exc)}
        if raw:
            try:
                val = json.loads(raw)
                if isinstance(val, dict):
                    parsed = val
            except json.JSONDecodeError:
                pass
        return jsonify(parsed), exc.code
    except Exception:
        return jsonify({"ok": False, "available": False, "error": "Now Playing offline"}), 503


# ---------------------------------------------------------------------------
# Desktop Widgets, Layout Lock & Wallpapers Routes
# ---------------------------------------------------------------------------

@app.route("/api/desktop-widgets", methods=["GET"])
def api_desktop_widgets_list():
    return jsonify({
        "widgets": desktop_control.list_desktop_widgets(SYNC_CONFIG),
        "layout_lock": desktop_control.get_layout_lock_status(),
    })


@app.route("/api/desktop-widgets/<widget_id>/<action>", methods=["POST"])
def api_desktop_widget_control(widget_id: str, action: str):
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    code, payload = desktop_control.control_desktop_widget(widget_id, action, SYNC_CONFIG)
    return jsonify(payload), code


@app.route("/api/layout-lock", methods=["GET"])
def api_layout_lock_get():
    return jsonify(desktop_control.get_layout_lock_status())


@app.route("/api/layout-lock", methods=["POST"])
def api_layout_lock_set():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    req = request.get_json(silent=True) or {}
    if "locked" not in req:
        return jsonify({"success": False, "error": "Missing locked"}), 400
    code, payload = desktop_control.set_layout_lock(bool(req["locked"]))
    return jsonify(payload), code


@app.route("/api/layout-lock/rearrange", methods=["POST"])
def api_layout_lock_rearrange():
    blocked = _require_configured_token()
    if blocked is not None:
        return blocked
    code, payload = desktop_control.open_rearrange()
    return jsonify(payload), code


@app.route("/api/wallpapers", methods=["GET"])
def api_wallpapers():
    return jsonify({"wallpapers": desktop_control.list_wallpapers(SYNC_CONFIG)})


# ---------------------------------------------------------------------------
# To-Do & SMART Goals Routes
# ---------------------------------------------------------------------------

def _todo_manager():
    if TodoListManager is None:
        return None
    SUITE_TODO_PATH.parent.mkdir(parents=True, exist_ok=True)
    return TodoListManager(file_path=str(SUITE_TODO_PATH), backup_path=str(SUITE_TODO_BAK))


def _goals_manager():
    if GoalsManager is None:
        return None
    SUITE_GOALS_PATH.parent.mkdir(parents=True, exist_ok=True)
    return GoalsManager(file_path=str(SUITE_GOALS_PATH), backup_path=str(SUITE_GOALS_BAK))


@app.get("/api/calendar")
def calendar_days():
    # The desktop cache also contains descriptions, locations and account IDs.
    if not WIDGET_SYNC_TOKEN:
        return jsonify(error="Set a companion server token before sharing calendar events."), 403
    try:
        path = Path(os.environ["APPDATA"]) / "GCalWeekWidget" / "cache.json"
        cache = json.loads(path.read_text(encoding="utf-8"))
        today = datetime.date.today()
        days = {}
        for offset in range(14):
            key = (today + datetime.timedelta(days=offset)).isoformat()
            if key in cache["days"]:
                days[key] = [
                    dict(title=e["title"], time="All day" if e["all_day"] else
                         (e["start"][11:16] if e["start"][:10] == key else "Ongoing"))
                    for e in cache["days"][key]
                ]
        return jsonify(days=days, updated=cache["updated"]), 200, {"Cache-Control": "no-store"}
    except (OSError, ValueError, KeyError, TypeError):
        return jsonify(error="Open the desktop calendar to refresh its saved events."), 503


@app.route("/api/todo", methods=["GET"])
def api_get_todo():
    mgr = _todo_manager()
    if mgr is None:
        return jsonify({"tasks": [], "count": 0, "open_count": 0, "warning": "todo-widget unavailable"})
    items, trailing = mgr.read_items()
    tasks = [{"id": it.index, "text": it.text, "done": it.is_done, "date": it.added_date} for it in items]
    return jsonify({
        "tasks": tasks,
        "trailing_notes": trailing,
        "count": len(tasks),
        "open_count": sum(1 for t in tasks if not t["done"]),
    })


@app.route("/api/todo/add", methods=["POST"])
def api_add_todo():
    mgr = _todo_manager()
    if mgr is None:
        return jsonify({"error": "todo-widget unavailable"}), 503
    req = request.get_json(silent=True) or {}
    text = str(req.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Task text cannot be empty"}), 400
    mgr.create_backup()
    it = mgr.add_item(text)
    return jsonify({"success": True, "added": {"id": it.index, "text": it.text, "done": it.is_done, "date": it.added_date}})


@app.route("/api/todo/toggle", methods=["POST"])
def api_toggle_todo():
    mgr = _todo_manager()
    if mgr is None:
        return jsonify({"error": "todo-widget unavailable"}), 503
    req = request.get_json(silent=True) or {}
    try:
        item_id = int(req.get("id"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid task id"}), 400
    mgr.create_backup()
    items, trailing = mgr.read_items()
    for it in items:
        if it.index == item_id:
            it.is_done = bool(req["done"]) if "done" in req else not it.is_done
            mgr.save_items(items, trailing_lines=trailing)
            return jsonify({"success": True, "item": {"id": it.index, "text": it.text, "done": it.is_done, "date": it.added_date}})
    return jsonify({"error": f"Task #{item_id} not found"}), 404


@app.route("/api/todo/edit", methods=["POST"])
def api_edit_todo():
    mgr = _todo_manager()
    if mgr is None:
        return jsonify({"error": "todo-widget unavailable"}), 503
    req = request.get_json(silent=True) or {}
    text = str(req.get("text") or "").strip()
    try:
        item_id = int(req.get("id"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid task id"}), 400
    if not text:
        return jsonify({"error": "Task text cannot be empty"}), 400
    mgr.create_backup()
    items, trailing = mgr.read_items()
    for it in items:
        if it.index == item_id:
            it.text = text
            mgr.save_items(items, trailing_lines=trailing)
            return jsonify({"success": True, "item": {"id": it.index, "text": it.text, "done": it.is_done, "date": it.added_date}})
    return jsonify({"error": f"Task #{item_id} not found"}), 404


@app.route("/api/todo/delete", methods=["POST"])
def api_delete_todo():
    mgr = _todo_manager()
    if mgr is None:
        return jsonify({"error": "todo-widget unavailable"}), 503
    req = request.get_json(silent=True) or {}
    try:
        item_id = int(req.get("id"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid task id"}), 400
    mgr.create_backup()
    if mgr.remove_item(item_id):
        return jsonify({"success": True, "removed_id": item_id})
    return jsonify({"error": f"Task #{item_id} not found"}), 404


@app.route("/api/todo/reorder", methods=["POST"])
def api_reorder_todo():
    req = request.get_json(silent=True) or {}
    item_index = req.get("item_index") if "item_index" in req else req.get("id")
    code, payload = goals_todo.reorder_todo(_todo_manager(), item_index, req.get("to_position"))
    return jsonify(payload), code


@app.route("/api/todo/clear-done", methods=["POST"])
def api_clear_done_todo():
    code, payload = goals_todo.clear_done_todo(_todo_manager())
    return jsonify(payload), code


@app.route("/api/todo/undo", methods=["POST"])
def api_undo_todo():
    code, payload = goals_todo.undo_todo(_todo_manager())
    return jsonify(payload), code


@app.route("/api/todo/convert-notes", methods=["POST"])
def api_convert_notes_todo():
    code, payload = goals_todo.convert_notes_todo(_todo_manager())
    return jsonify(payload), code


@app.route("/api/goals", methods=["GET"])
def api_get_goals():
    include_done = request.args.get("include_done", "false").lower() == "true"
    return jsonify(goals_todo.serialize_goals_payload(_goals_manager(), include_done=include_done))


@app.route("/api/goals/toggle-step", methods=["POST"])
def api_toggle_goal_step():
    req = request.get_json(silent=True) or {}
    done = req.get("done") if "done" in req else None
    learned = req.get("learned") if "learned" in req else None
    code, payload = goals_todo.toggle_step(
        _goals_manager(),
        req.get("goal_id"),
        req.get("step_number"),
        done=done,
        learned=learned,
    )
    return jsonify(payload), code


@app.route("/api/goals/add", methods=["POST"])
def api_add_goal():
    req = request.get_json(silent=True) or {}
    code, payload = goals_todo.add_goal(_goals_manager(), req)
    return jsonify(payload), code


@app.route("/api/goals/update", methods=["POST"])
def api_update_goal():
    req = request.get_json(silent=True) or {}
    goal_id = req.get("goal_id") or req.get("id") or ""
    if isinstance(req.get("fields"), dict):
        fields = req["fields"]
    else:
        fields = {k: v for k, v in req.items() if k not in ("goal_id", "id")}
    code, payload = goals_todo.update_goal_fields(_goals_manager(), goal_id, fields)
    return jsonify(payload), code


@app.route("/api/goals/add-step", methods=["POST"])
def api_add_goal_step():
    req = request.get_json(silent=True) or {}
    code, payload = goals_todo.add_step(
        _goals_manager(),
        req.get("goal_id"),
        req.get("text"),
        position=req.get("position"),
    )
    return jsonify(payload), code


@app.route("/api/goals/step-stuck", methods=["POST"])
def api_goal_step_stuck():
    req = request.get_json(silent=True) or {}
    code, payload = goals_todo.set_step_stuck(
        _goals_manager(),
        req.get("goal_id"),
        req.get("step_number"),
        stuck=bool(req.get("stuck", True)),
    )
    return jsonify(payload), code


@app.route("/api/goals/step-note", methods=["POST"])
def api_goal_step_note():
    req = request.get_json(silent=True) or {}
    code, payload = goals_todo.add_step_note(
        _goals_manager(),
        req.get("goal_id"),
        req.get("step_number"),
        req.get("text"),
    )
    return jsonify(payload), code


@app.route("/api/goals/step-log", methods=["POST"])
def api_goal_step_log():
    req = request.get_json(silent=True) or {}
    done = req.get("done") if "done" in req else None
    note_text = req.get("note_text") if "note_text" in req else req.get("text", "")
    code, payload = goals_todo.update_step_log(
        _goals_manager(),
        req.get("goal_id"),
        req.get("step_number"),
        note_text=note_text,
        done=done,
    )
    return jsonify(payload), code


@app.route("/api/goals/send-to-tasks", methods=["POST"])
def api_goal_send_to_tasks():
    req = request.get_json(silent=True) or {}
    code, payload = goals_todo.send_step_to_tasks(
        _goals_manager(),
        req.get("goal_id"),
        step_number=req.get("step_number"),
        todo_manager=_todo_manager(),
    )
    return jsonify(payload), code


@app.route("/api/goals/reorder", methods=["POST"])
def api_reorder_goals():
    req = request.get_json(silent=True) or {}
    code, payload = goals_todo.reorder_goals(_goals_manager(), req.get("goal_ids") or [])
    return jsonify(payload), code


@app.route("/api/goals/finish", methods=["POST"])
def api_finish_goal():
    req = request.get_json(silent=True) or {}
    code, payload = goals_todo.finish_goal(_goals_manager(), req.get("goal_id") or req.get("id") or "")
    return jsonify(payload), code


@app.route("/api/goals/log-target", methods=["POST"])
def api_log_goal_target():
    req = request.get_json(silent=True) or {}
    code, payload = goals_todo.log_target_entry(
        _goals_manager(),
        req.get("goal_id"),
        req.get("target_name"),
        req.get("value"),
        date=req.get("date"),
        note=req.get("note", ""),
    )
    return jsonify(payload), code


@app.route("/api/goals/undo", methods=["POST"])
def api_undo_goals():
    code, payload = goals_todo.undo_goals(_goals_manager())
    return jsonify(payload), code


# ---------------------------------------------------------------------------
# Usage Monitor & Shared Widget Background Routes
# ---------------------------------------------------------------------------

@app.route("/api/usage-monitor", methods=["GET"])
def api_get_usage():
    if _wc_collect_rows is None or _usage_cache is None:
        return jsonify({"rows": [], "credits": [], "favourites": [], "warning": "usage-monitor unavailable"})
    force = request.args.get("force", "false").lower() == "true"
    collected = _wc_collect_rows(cache=_usage_cache, force=force)
    rows = collected[0] if isinstance(collected, tuple) else collected
    cfg = load_usage_config() if load_usage_config else {}
    favs = list(cfg.get("favourites") or [])
    credits = build_credit_rows(rows)
    summaries = build_provider_summaries(rows)
    summary_by_provider = {s.provider_id: s for s in summaries}
    payload_rows = []
    for r in rows:
        summary = summary_by_provider.get(r.provider_id)
        display_row = model_display_row(r, summary) if summary is not None else r
        payload_rows.append({
            "provider": r.provider_id,
            "provider_id": r.provider_id,
            "provider_label": r.provider_label or r.provider_id,
            "model_id": r.model_id,
            "display_name": display_row.model_label or r.model_label or r.model_id,
            "star_key": r.star_key,
            "percent_used": display_row.percent_used,
            "reset_text": format_reset_countdown(display_row.resets_at) or display_row.reset_text or display_row.reason or "",
            "status": r.status,
            "compact": is_compact_row(display_row),
            "header_window": is_header_window_row(r, summary) if summary is not None else False,
            "inline_metrics": uses_inline_metrics(r),
        })
    credit_items = [
        {
            "provider": c.provider_id,
            "provider_id": c.provider_id,
            "label": c.provider_label or c.provider_id,
            "title": c.title,
            "balance_usd": c.balance_usd,
            "spent_usd": c.spent_usd,
            "cap_usd": c.cap_usd,
            "percent_used": c.percent_used,
            "reason": c.detail_text or "",
        }
        for c in credits
    ]
    return jsonify({
        "rows": payload_rows,
        "credits": credit_items,
        "favourites": favs,
        "summaries": [s.to_dict() for s in summaries],
    })


@app.route("/api/usage-monitor/star", methods=["POST"])
def api_usage_star():
    req = request.get_json(silent=True) or {}
    code, payload = desktop_control.usage_toggle_star(req.get("star_key"))
    return jsonify(payload), code


@app.route("/api/usage-monitor/favourite-reorder", methods=["POST"])
def api_usage_favourite_reorder():
    req = request.get_json(silent=True) or {}
    code, payload = desktop_control.usage_reorder_favourite(req.get("star_key"), req.get("delta"))
    return jsonify(payload), code


@app.route("/api/usage-monitor/provider-enabled", methods=["POST"])
def api_usage_provider_enabled():
    req = request.get_json(silent=True) or {}
    if "enabled" not in req:
        return jsonify({"success": False, "error": "Missing enabled"}), 400
    code, payload = desktop_control.usage_set_provider_enabled(req.get("instance_id"), bool(req["enabled"]))
    return jsonify(payload), code


def _parse_bg_float(val: Any, lo: float, hi: float, allow_percent: bool = False) -> float:
    if isinstance(val, bool) or val is None:
        raise ValueError("not a number")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError("not a number") from exc
    if not math.isfinite(num):
        raise ValueError("non-finite number")
    if allow_percent and num > hi:
        num /= 100.0
    return round(max(lo, min(hi, num)), 3)


def _normalize_bg_config(raw: dict[str, Any], default_bg: dict[str, Any]) -> dict[str, Any]:
    merged = dict(default_bg)
    if raw:
        cleaned = dict(raw)
        if "tint_opacity" not in cleaned and "dark_tint" in cleaned:
            cleaned["tint_opacity"] = cleaned["dark_tint"]
        cleaned.pop("dark_tint", None)
        merged.update(cleaned)
    merged.pop("dark_tint", None)
    specs = (
        ("blur_radius", 0.0, 60.0, False),
        ("tint_opacity", 0.0, 0.95, True),
        ("brightness", 0.1, 1.5, True),
        ("saturation", 0.0, 1.5, True),
    )
    for key, lo, hi, allow_pct in specs:
        try:
            merged[key] = _parse_bg_float(merged.get(key, default_bg[key]), lo, hi, allow_percent=allow_pct)
        except ValueError:
            merged[key] = default_bg[key]
    return merged


@app.route("/api/widget-background", methods=["GET", "POST"])
def api_widget_background():
    default_bg = {
        "image_path": "",
        "blur_radius": 6.0,
        "tint_opacity": 0.35,
        "brightness": 0.85,
        "saturation": 0.90,
        "fit_mode": "per_widget",
    }
    loaded: dict[str, Any] = {}
    if SUITE_BG_CONFIG.is_file():
        try:
            raw = json.loads(SUITE_BG_CONFIG.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                loaded = raw
        except Exception:
            pass

    if request.method == "GET":
        return jsonify(_normalize_bg_config(loaded, default_bg))

    req_raw = request.get_json(silent=True)
    req = req_raw if isinstance(req_raw, dict) else {}
    current = _normalize_bg_config(loaded, default_bg)

    if "blur_radius" in req:
        try:
            current["blur_radius"] = _parse_bg_float(req["blur_radius"], 0.0, 60.0)
        except ValueError:
            return jsonify({"error": "Invalid value for blur_radius"}), 400

    if "tint_opacity" in req or "dark_tint" in req:
        tint_key = "tint_opacity" if "tint_opacity" in req else "dark_tint"
        try:
            current["tint_opacity"] = _parse_bg_float(req[tint_key], 0.0, 0.95, allow_percent=True)
        except ValueError:
            return jsonify({"error": f"Invalid value for {tint_key}"}), 400

    for key, lo, hi in (("brightness", 0.1, 1.5), ("saturation", 0.0, 1.5)):
        if key in req:
            try:
                current[key] = _parse_bg_float(req[key], lo, hi, allow_percent=True)
            except ValueError:
                return jsonify({"error": f"Invalid value for {key}"}), 400

    if "fit_mode" in req:
        fit = str(req["fit_mode"] or "").strip()
        if fit not in desktop_control.VALID_FIT_MODES:
            return jsonify({"error": f"Invalid fit_mode; must be one of {sorted(desktop_control.VALID_FIT_MODES)}"}), 400
        current["fit_mode"] = fit

    if "image_path" in req:
        raw_img = str(req["image_path"] or "").strip()
        if not raw_img:
            current["image_path"] = ""
        else:
            img_path = Path(raw_img)
            allowed_dirs = desktop_control._configured_wallpaper_dirs(SYNC_CONFIG)
            if not allowed_dirs:
                return jsonify({"error": "No wallpaper_dirs configured"}), 400
            if not img_path.is_file() or img_path.suffix.lower() not in desktop_control.WALLPAPER_EXTENSIONS:
                return jsonify({"error": "image_path does not point to an existing supported image"}), 400
            if not desktop_control._is_path_within_dirs(img_path, allowed_dirs):
                return jsonify({"error": "image_path must reside inside configured wallpaper_dirs"}), 400
            current["image_path"] = str(img_path.resolve())

    current.pop("dark_tint", None)
    SUITE_BG_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    new_text = json.dumps(current, indent=2)
    if SUITE_BG_CONFIG.is_file():
        try:
            if SUITE_BG_CONFIG.read_text(encoding="utf-8-sig") != new_text:
                shutil.copy2(SUITE_BG_CONFIG, SUITE_BG_CONFIG.with_name(SUITE_BG_CONFIG.name + ".bak"))
        except OSError:
            pass
    tmp = SUITE_BG_CONFIG.with_suffix(".tmp")
    tmp.write_text(new_text, encoding="utf-8")
    os.replace(tmp, SUITE_BG_CONFIG)
    return jsonify({"success": True, **current})


# ---------------------------------------------------------------------------
# Static Mobile Web App / PWA Hosting
# ---------------------------------------------------------------------------

def render_terminal_qr(url: str) -> str:
    """Return a compact Unicode QR code for *url* (empty string if segno absent)."""
    try:
        import io
        import segno  # type: ignore

        buf = io.StringIO()
        segno.make(url, error="l").terminal(out=buf, compact=True)
        return buf.getvalue()
    except Exception:
        return ""


@app.route("/pair", methods=["GET"])
def serve_pair_page():
    """Render a clean QR-code pairing page for connecting phones on the same network."""
    ips = get_network_ips()
    lan_url = f"http://{ips['lan']}:{SERVER_PORT}" if ips.get("lan") else None
    tailscale_url = f"http://{ips['tailscale']}:{SERVER_PORT}" if ips.get("tailscale") else None
    primary = lan_url or tailscale_url or f"http://127.0.0.1:{SERVER_PORT}"
    svg_markup = ""
    try:
        import segno  # type: ignore

        svg_markup = segno.make(primary, error="l").svg_inline(scale=6, dark="#E0662B", light="#101218")
    except Exception:
        svg_markup = f"<p style='color:#c7b8ad'>Open <code>{primary}</code> on your phone.</p>"

    url_rows = []
    if lan_url and lan_url != tailscale_url:
        url_rows.append(f"<p><span class='lbl'>Wi-Fi LAN</span><br><code>{lan_url}</code></p>")
    if tailscale_url:
        url_rows.append(f"<p><span class='lbl'>Tailscale</span><br><code>{tailscale_url}</code></p>")
    if not url_rows:
        url_rows.append(f"<p><code>{primary}</code></p>")
    urls_html = "".join(url_rows)

    html = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Pair Phone — Desktop Widgets</title>"
        "<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;"
        "background:#101218;color:#f4ede6;font-family:system-ui,sans-serif;text-align:center;padding:24px}"
        ".card{background:#171A22;border:1px solid rgba(245,154,99,.22);border-radius:16px;padding:28px;max-width:360px}"
        "h1{font-size:18px;margin:0 0 8px;color:#E0662B}p{font-size:13px;color:#c7b8ad;margin:8px 0}"
        ".lbl{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:#F59A63}"
        "code{display:inline-block;margin-top:4px;background:rgba(224,102,43,.14);padding:3px 7px;border-radius:6px;color:#F59A63}</style></head>"
        f"<body><div class='card'><h1>Pair Your Phone</h1><p>Scan with your camera to open Desktop Widgets</p>"
        f"<div style='margin:16px 0'>{svg_markup}</div>"
        f"{urls_html}</div></body></html>"
    )
    return Response(html, mimetype="text/html")


@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_web_app(path: str):
    if path == "api" or path.startswith("api/"):
        return jsonify({"error": "Not found"}), 404
    if not WEB_DIR.is_dir():
        return "Web app directory not found.", 404
    target = WEB_DIR / path
    if path and target.is_file():
        return send_from_directory(str(WEB_DIR), path)
    return send_from_directory(str(WEB_DIR), "index.html")


def run_selftest() -> int:
    """Verify bundled web assets and core API routes without binding a socket."""
    if not (WEB_DIR / "index.html").is_file():
        print(f"SELFTEST FAIL: missing {WEB_DIR / 'index.html'}", file=sys.stderr)
        return 1
    client = app.test_client()
    auth_headers = {"Authorization": f"Bearer {WIDGET_SYNC_TOKEN}"} if WIDGET_SYNC_TOKEN else {}
    for route in ("/api/status", "/api/desktop-monitor", "/pair"):
        headers = auth_headers if route.startswith("/api/") else {}
        resp = client.get(route, headers=headers, environ_base={"REMOTE_ADDR": "127.0.0.1"})
        if resp.status_code != 200:
            print(f"SELFTEST FAIL: {route} returned {resp.status_code}", file=sys.stderr)
            return 1
    print("CompanionServer selftest OK")
    return 0


def main() -> int:
    global SERVER_PORT
    parser = argparse.ArgumentParser(description="Desktop Widgets Mobile Companion Sync Server")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=SERVER_PORT, help="Listen port (default: 8888)")
    parser.add_argument("--selftest", action="store_true", help="Run a non-blocking self-check and exit.")
    args = parser.parse_args()
    SERVER_PORT = args.port

    if args.selftest:
        return run_selftest()

    get_poller()
    ips = get_network_ips()
    primary_url = (
        f"http://{ips['lan']}:{args.port}"
        if ips.get("lan")
        else (f"http://{ips['tailscale']}:{args.port}" if ips.get("tailscale") else f"http://127.0.0.1:{args.port}")
    )
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
        except Exception:
            pass
    print("================================================================")
    print("  Desktop Widgets — Mobile Companion Sync Server")
    print(f"  Host:             {socket.gethostname()}")
    print(f"  Listening on:     http://{args.host}:{args.port}")
    if ips.get("lan"):
        print(f"  Local Wi-Fi URL:  http://{ips['lan']}:{args.port}")
    if ips.get("tailscale"):
        print(f"  Tailscale URL:    http://{ips['tailscale']}:{args.port}")
    print(f"  QR Pairing Page:  {primary_url}/pair")
    if WIDGET_SYNC_TOKEN:
        print("  Auth:             Bearer token enabled")
    print("================================================================")
    qr_art = render_terminal_qr(primary_url)
    if qr_art and sys.stdout is not None:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        try:
            qr_art.encode(enc)
        except (UnicodeEncodeError, LookupError):
            print(f"  Open {primary_url}/pair to scan the QR code (encoding {enc!r} cannot render Unicode blocks).")
        else:
            print("  Scan with your phone camera to connect:\n")
            print(qr_art)
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
