from __future__ import annotations

import csv
import datetime
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
USAGE_MONITOR_DIR = REPO_ROOT / "usage-monitor"
for _p in (REPO_ROOT, USAGE_MONITOR_DIR):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from widget_core import config as wc_config
from widget_core.layout_lock import LayoutLockClient

try:
    import provider_config as usage_provider_config  # type: ignore
except Exception:
    usage_provider_config = None  # type: ignore

LOG_FIELDS: list[str] = [
    "time",
    "cpu_load",
    "cpu_temp",
    "gpu_load",
    "gpu_temp",
    "vram_used_gb",
    "ram_used_gb",
    "ram_pct",
]

WALLPAPER_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})
VALID_FIT_MODES: frozenset[str] = frozenset({"per_widget", "desktop"})

ALLOWLISTED_WIDGETS: dict[str, dict[str, Any]] = {
    "DesktopMonitor": {
        "id": "DesktopMonitor",
        "name": "Desktop Monitor",
        "exe_names": ("desktopmonitor.exe", "desktopmonitor"),
        "script_names": ("desktop_monitor.py", "desktop_monitor.pyw"),
        "script_rel": ("desktop-monitor", "desktop_monitor.py"),
    },
    "TodoWidget": {
        "id": "TodoWidget",
        "name": "To-Do Widget",
        "exe_names": ("todowidget.exe", "todowidget"),
        "script_names": ("todo_widget.pyw", "todo_widget.py"),
        "script_rel": ("todo-widget", "app", "todo_widget.pyw"),
        "script_rel_fallback": ("todo-widget", "app", "todo_widget.py"),
    },
    "UsageMonitor": {
        "id": "UsageMonitor",
        "name": "Usage Monitor",
        "exe_names": ("usagemonitor.exe", "usagemonitor"),
        "script_names": ("usage_monitor.py", "usage_monitor.pyw"),
        "script_rel": ("usage-monitor", "usage_monitor.py"),
    },
    "NowPlaying": {
        "id": "NowPlaying",
        "name": "Now Playing",
        "exe_names": ("nowplaying.exe", "nowplaying"),
        "script_names": ("now_playing.py", "now_playing.pyw"),
        "script_rel": ("now_playing", "now_playing.py"),
    },
}

_EXCLUDED_CMD_TOKENS: tuple[str, ...] = ("sync_server.py", "unittest", "pytest")


def _detached_popen_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _pick_pythonw() -> str:
    exe = Path(sys.executable)
    if sys.platform.startswith("win") and not getattr(sys, "frozen", False):
        cand = exe.with_name("pythonw.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def _match_widget_processes(widget_spec: dict[str, Any]) -> list[int]:
    exe_names = {n.lower() for n in widget_spec["exe_names"]}
    script_names = {n.lower() for n in widget_spec["script_names"]}
    my_pid = os.getpid()
    pids: list[int] = []

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            info = proc.info or {}
            pid = info.get("pid")
            if not isinstance(pid, int) or pid in (0, 4, my_pid):
                continue
            pname = str(info.get("name") or "").strip().lower()
            cmdline = [str(a) for a in (info.get("cmdline") or [])]
            joined = " ".join(cmdline).lower()
            if any(tok in joined for tok in _EXCLUDED_CMD_TOKENS):
                continue

            if pname in exe_names:
                pids.append(pid)
                continue

            if cmdline:
                first_base = Path(cmdline[0]).name.lower()
                if first_base in exe_names:
                    pids.append(pid)
                    continue
                for arg in cmdline[1:]:
                    arg_base = Path(arg.strip().strip('"').strip("'")).name.lower()
                    if arg_base in script_names:
                        pids.append(pid)
                        break
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue
    return pids


def _effective_widget_specs(config: Optional[dict[str, Any]] = None) -> dict[str, dict[str, Any]]:
    specs: dict[str, dict[str, Any]] = {wid: dict(spec) for wid, spec in ALLOWLISTED_WIDGETS.items()}
    if not isinstance(config, dict):
        return specs
    overrides = config.get("desktop_widgets")
    if not isinstance(overrides, dict):
        return specs
    for raw_id, entry in overrides.items():
        wid = str(raw_id or "").strip()
        if not wid or wid in specs or not isinstance(entry, dict):
            continue
        cmd = entry.get("command")
        exe_path = entry.get("exe")
        has_cmd = isinstance(cmd, list) and len(cmd) > 0
        has_exe = isinstance(exe_path, str) and bool(exe_path.strip())
        if not (has_cmd or has_exe):
            continue
        raw_exes = entry.get("exe_names")
        if isinstance(raw_exes, list) and raw_exes:
            exe_names = tuple(str(n).strip().lower() for n in raw_exes if str(n).strip())
        elif has_exe:
            base = Path(str(exe_path).strip()).name.lower()
            exe_names = (base, Path(base).stem)
        else:
            exe_names = ()
        raw_scripts = entry.get("script_names")
        if isinstance(raw_scripts, list) and raw_scripts:
            script_names = tuple(str(n).strip().lower() for n in raw_scripts if str(n).strip())
        elif has_cmd:
            script_names = tuple(
                Path(str(a)).name.lower()
                for a in cmd
                if Path(str(a)).suffix.lower() in (".py", ".pyw")
            )
        else:
            script_names = ()
        specs[wid] = {
            "id": wid,
            "name": str(entry.get("name") or wid),
            "exe_names": exe_names,
            "script_names": script_names,
        }
    return specs


def _resolve_widget_launch_command(
    widget_id: str,
    config: Optional[dict[str, Any]] = None,
) -> tuple[Optional[list[str]], Optional[str]]:
    if isinstance(config, dict):
        overrides = config.get("desktop_widgets")
        if isinstance(overrides, dict):
            entry = overrides.get(widget_id)
            if isinstance(entry, dict):
                cmd = entry.get("command")
                if isinstance(cmd, list) and cmd:
                    cwd = str(entry.get("cwd") or "") or None
                    return [str(a) for a in cmd], cwd
                exe_path = entry.get("exe")
                if isinstance(exe_path, str) and exe_path.strip():
                    p = Path(exe_path.strip())
                    if p.is_file():
                        return [str(p)], str(p.parent)

    spec = ALLOWLISTED_WIDGETS.get(widget_id)
    if spec is None or "script_rel" not in spec:
        return None, None
    script = REPO_ROOT.joinpath(*spec["script_rel"])
    if not script.is_file() and "script_rel_fallback" in spec:
        script = REPO_ROOT.joinpath(*spec["script_rel_fallback"])
    if script.is_file():
        return [_pick_pythonw(), str(script)], str(script.parent)
    return None, None


def list_desktop_widgets(config: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for widget_id, spec in _effective_widget_specs(config).items():
        pids = _match_widget_processes(spec)
        cmd, _cwd = _resolve_widget_launch_command(widget_id, config)
        items.append({
            "id": widget_id,
            "name": spec["name"],
            "running": bool(pids),
            "pids": pids,
            "can_control": bool(cmd is not None or pids),
        })
    return items


def _terminate_pids(pids: list[int]) -> list[int]:
    stopped: list[int] = []
    for pid in pids:
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except psutil.TimeoutExpired:
                proc.kill()
            stopped.append(pid)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            stopped.append(pid)
        except (psutil.AccessDenied, OSError):
            continue
    return stopped


def control_desktop_widget(
    widget_id: str,
    action: str,
    config: Optional[dict[str, Any]] = None,
) -> tuple[int, dict[str, Any]]:
    wid = str(widget_id or "").strip()
    act = str(action or "").strip().lower()
    specs = _effective_widget_specs(config)
    if wid not in specs:
        return 404, {"success": False, "error": f"Unknown or non-allowlisted widget: {wid}"}
    if act not in ("start", "stop", "restart"):
        return 400, {"success": False, "error": f"Invalid action: {action}"}

    spec = specs[wid]
    running_pids = _match_widget_processes(spec)

    if act == "stop":
        stopped = _terminate_pids(running_pids)
        return 200, {
            "success": True,
            "widget_id": wid,
            "action": "stop",
            "stopped_pids": stopped,
            "running": False,
        }

    if act == "start" and running_pids:
        return 200, {
            "success": True,
            "widget_id": wid,
            "action": "start",
            "already_running": True,
            "pids": running_pids,
            "running": True,
        }

    stopped_pids: list[int] = []
    if act == "restart" and running_pids:
        stopped_pids = _terminate_pids(running_pids)
        time.sleep(0.15)

    cmd, cwd = _resolve_widget_launch_command(wid, config)
    if not cmd:
        return 503, {"success": False, "error": f"Launcher not found for widget: {wid}"}

    kwargs = _detached_popen_kwargs()
    if cwd:
        kwargs["cwd"] = cwd
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except OSError as exc:
        return 500, {"success": False, "error": f"Failed to launch {wid}: {exc}"}

    return 200, {
        "success": True,
        "widget_id": wid,
        "action": act,
        "pid": proc.pid,
        "stopped_pids": stopped_pids,
        "running": True,
    }


def _layout_status_dict(st: Any) -> dict[str, Any]:
    return {
        "available": bool(getattr(st, "available", False)),
        "running": bool(getattr(st, "running", False)),
        "locked": bool(getattr(st, "locked", False)),
        "saved_locked": bool(getattr(st, "saved_locked", False)),
        "enforcing": bool(getattr(st, "enforcing", False)),
        "profile_exists": bool(getattr(st, "profile_exists", False)),
        "controller_dir": str(getattr(st, "controller_dir", "") or ""),
        "reason": str(getattr(st, "reason", "") or ""),
        "summary": st.summary_text() if hasattr(st, "summary_text") else "",
    }


def get_layout_lock_status(client: Optional[LayoutLockClient] = None) -> dict[str, Any]:
    lock_client = client or LayoutLockClient()
    return _layout_status_dict(lock_client.status())


def set_layout_lock(
    locked: bool,
    client: Optional[LayoutLockClient] = None,
) -> tuple[int, dict[str, Any]]:
    lock_client = client or LayoutLockClient()
    ok = bool(lock_client.set_global_locked(bool(locked)))
    status = _layout_status_dict(lock_client.status())
    if not ok:
        return 503, {
            "success": False,
            "error": status.get("reason") or "Layout lock controller unavailable",
            "status": status,
        }
    return 200, {"success": True, "locked": bool(locked), "status": status}


def open_rearrange(client: Optional[LayoutLockClient] = None) -> tuple[int, dict[str, Any]]:
    lock_client = client or LayoutLockClient()
    ok = bool(lock_client.open_rearrange())
    if not ok:
        return 503, {"success": False, "error": "Layout lock rearrange unavailable"}
    return 200, {"success": True}


def _find_remote_host(host_id: str, sync_config: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not isinstance(sync_config, dict):
        return None
    for h in sync_config.get("remote_hosts") or []:
        if isinstance(h, dict) and str(h.get("id") or "") == str(host_id):
            return h
    return None


def _run_ssh_command(ssh_target: str, remote_cmd: str, timeout: float = 15.0) -> tuple[int, str, str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
    res = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "StrictHostKeyChecking=accept-new",
            str(ssh_target),
            remote_cmd,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=creationflags,
    )
    return res.returncode, res.stdout or "", res.stderr or ""


def restart_service(
    host_id: str,
    service_name: str,
    sync_config: Optional[dict[str, Any]],
) -> tuple[int, dict[str, Any]]:
    hid = str(host_id or "local").strip()
    svc = str(service_name or "").strip()
    if not svc:
        return 400, {"success": False, "error": "Missing service_name"}

    if hid.lower() in ("local", "this_pc", ""):
        if svc in _effective_widget_specs(sync_config):
            return control_desktop_widget(svc, "restart", sync_config)
        return 403, {"success": False, "error": f"Service not allowlisted for local restart: {svc}"}

    host_cfg = _find_remote_host(hid, sync_config)
    if host_cfg is None:
        return 404, {"success": False, "error": f"Unknown remote host: {hid}"}
    ssh_target = str(host_cfg.get("ssh_target") or "").strip()
    if not ssh_target:
        return 400, {"success": False, "error": f"No ssh_target configured for host: {hid}"}

    units = [u for u in (host_cfg.get("services") or []) if isinstance(u, dict)]
    matched = next((u for u in units if str(u.get("unit") or "") == svc), None)
    if matched is None:
        return 403, {"success": False, "error": f"Service not allowlisted on {hid}: {svc}"}
    if not matched.get("restartable", False):
        return 403, {"success": False, "error": f"Service is not marked restartable: {svc}"}

    unit = str(matched["unit"])
    try:
        rc, _out, err = _run_ssh_command(ssh_target, f"sudo -n /usr/bin/systemctl restart {shlex.quote(unit)}")
    except Exception as exc:
        return 502, {"success": False, "error": f"SSH restart failed: {exc}"}

    if rc != 0:
        return 502, {"success": False, "error": (err or f"systemctl restart failed (exit {rc})").strip()[:160]}
    return 200, {"success": True, "host_id": hid, "service": unit}


def heal_services(
    host_id: str,
    sync_config: Optional[dict[str, Any]],
) -> tuple[int, dict[str, Any]]:
    hid = str(host_id or "local").strip()
    healed: list[str] = []
    failed: list[dict[str, str]] = []
    already_healthy: list[str] = []

    if hid.lower() in ("local", "this_pc", ""):
        widgets = list_desktop_widgets(sync_config)
        for w in widgets:
            if w["running"]:
                already_healthy.append(w["id"])
                continue
            if not w["can_control"]:
                continue
            code, payload = control_desktop_widget(w["id"], "start", sync_config)
            if code == 200 and payload.get("success"):
                healed.append(w["id"])
            else:
                failed.append({"service": w["id"], "error": str(payload.get("error") or "start failed")})
        return 200, {
            "success": not failed,
            "host_id": "local",
            "healed": healed,
            "failed": failed,
            "already_healthy": already_healthy,
        }

    host_cfg = _find_remote_host(hid, sync_config)
    if host_cfg is None:
        return 404, {"success": False, "error": f"Unknown remote host: {hid}"}
    ssh_target = str(host_cfg.get("ssh_target") or "").strip()
    if not ssh_target:
        return 400, {"success": False, "error": f"No ssh_target configured for host: {hid}"}

    restartable_units = [
        str(u["unit"])
        for u in (host_cfg.get("services") or [])
        if isinstance(u, dict) and u.get("unit") and u.get("restartable", False)
    ]
    if not restartable_units:
        return 200, {
            "success": True,
            "host_id": hid,
            "healed": [],
            "failed": [],
            "already_healthy": [],
        }

    query_cmd = "systemctl is-active " + " ".join(shlex.quote(u) for u in restartable_units) + "; true"
    try:
        rc, out, err = _run_ssh_command(ssh_target, query_cmd, timeout=8.0)
    except Exception as exc:
        return 502, {"success": False, "error": f"SSH status check failed: {exc}"}
    states = [ln.strip().lower() for ln in out.splitlines() if ln.strip()]
    if rc != 0 or len(states) < len(restartable_units):
        return 502, {"success": False, "error": (err or "SSH status check failed").strip()[:160]}

    for unit, state in zip(restartable_units, states):
        if state == "active":
            already_healthy.append(unit)
            continue
        code, payload = restart_service(hid, unit, sync_config)
        if code == 200 and payload.get("success"):
            healed.append(unit)
        else:
            failed.append({"service": unit, "error": str(payload.get("error") or "restart failed")})

    return 200, {
        "success": not failed,
        "host_id": hid,
        "healed": healed,
        "failed": failed,
        "already_healthy": already_healthy,
    }


def _configured_wallpaper_dirs(sync_config: Optional[dict[str, Any]]) -> list[Path]:
    if not isinstance(sync_config, dict):
        return []
    raw = sync_config.get("wallpaper_dirs") or []
    dirs: list[Path] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str) and entry.strip():
                p = Path(entry.strip())
                try:
                    if p.is_dir():
                        dirs.append(p.resolve())
                except OSError:
                    continue
    return dirs


def list_wallpapers(sync_config: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in _configured_wallpaper_dirs(sync_config):
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for item in entries:
            try:
                if not item.is_file() or item.suffix.lower() not in WALLPAPER_EXTENSIONS:
                    continue
                resolved = str(item.resolve())
                norm = os.path.normcase(resolved)
                if norm in seen:
                    continue
                seen.add(norm)
                found.append({
                    "name": item.name,
                    "path": resolved,
                    "size_kb": round(item.stat().st_size / 1024.0, 1),
                    "dir": str(d),
                })
            except OSError:
                continue
    return found


def _is_path_within_dirs(target: Path, allowed_dirs: list[Path]) -> bool:
    try:
        resolved = target.resolve()
    except OSError:
        return False
    for d in allowed_dirs:
        try:
            resolved.relative_to(d)
            return True
        except ValueError:
            continue
    return False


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


def update_background(
    payload: dict[str, Any],
    sync_config: Optional[dict[str, Any]] = None,
    bg_config_path: Optional[str | Path] = None,
) -> tuple[int, dict[str, Any]]:
    if not isinstance(payload, dict):
        return 400, {"error": "Invalid background payload"}

    target_path = Path(bg_config_path) if bg_config_path is not None else wc_config.shared_background_path()
    current = dict(wc_config.DEFAULT_BG_CONFIG)
    loaded = wc_config.read_background_config(config_path=target_path)
    if loaded:
        cleaned = dict(loaded)
        if "tint_opacity" not in cleaned and "dark_tint" in cleaned:
            cleaned["tint_opacity"] = cleaned["dark_tint"]
        cleaned.pop("dark_tint", None)
        current.update(cleaned)
    current.pop("dark_tint", None)

    if "blur_radius" in payload:
        try:
            current["blur_radius"] = _parse_bg_float(payload["blur_radius"], 0.0, 60.0)
        except ValueError:
            return 400, {"error": "Invalid value for blur_radius"}

    if "tint_opacity" in payload or "dark_tint" in payload:
        tint_key = "tint_opacity" if "tint_opacity" in payload else "dark_tint"
        try:
            current["tint_opacity"] = _parse_bg_float(payload[tint_key], 0.0, 0.95, allow_percent=True)
        except ValueError:
            return 400, {"error": f"Invalid value for {tint_key}"}

    for key, lo, hi in (("brightness", 0.1, 1.5), ("saturation", 0.0, 1.5)):
        if key in payload:
            try:
                current[key] = _parse_bg_float(payload[key], lo, hi, allow_percent=True)
            except ValueError:
                return 400, {"error": f"Invalid value for {key}"}

    if "fit_mode" in payload:
        fit = str(payload["fit_mode"] or "").strip()
        if fit not in VALID_FIT_MODES:
            return 400, {"error": f"Invalid fit_mode; must be one of {sorted(VALID_FIT_MODES)}"}
        current["fit_mode"] = fit

    if "image_path" in payload:
        raw_img = str(payload["image_path"] or "").strip()
        if not raw_img:
            current["image_path"] = ""
        else:
            img_path = Path(raw_img)
            allowed_dirs = _configured_wallpaper_dirs(sync_config)
            if not allowed_dirs:
                return 400, {"error": "No wallpaper_dirs configured"}
            if not img_path.is_file() or img_path.suffix.lower() not in WALLPAPER_EXTENSIONS:
                return 400, {"error": "image_path does not point to an existing supported image"}
            if not _is_path_within_dirs(img_path, allowed_dirs):
                return 400, {"error": "image_path must reside inside configured wallpaper_dirs"}
            current["image_path"] = str(img_path.resolve())

    current.pop("dark_tint", None)
    new_text = json.dumps(current, indent=2)
    if target_path.is_file():
        try:
            if target_path.read_text(encoding="utf-8-sig") != new_text:
                shutil.copy2(target_path, target_path.with_name(target_path.name + ".bak"))
        except OSError:
            pass
    wc_config.save_json_config(target_path, current)
    return 200, {"success": True, **current}


def _usage_state_path(state_path: Optional[str | Path] = None) -> Path:
    if state_path is not None:
        return Path(state_path)
    return wc_config.app_data_dir("UsageMonitor", create=True) / "widget_state.json"


def usage_toggle_star(
    star_key: str,
    state_path: Optional[str | Path] = None,
) -> tuple[int, dict[str, Any]]:
    key = str(star_key or "").strip()
    if not key:
        return 400, {"success": False, "error": "Missing star_key"}

    target = _usage_state_path(state_path)
    with wc_config.interprocess_file_lock(target):
        state = wc_config.load_json_config(target, defaults={"favourites": []})
        favs = [str(k) for k in (state.get("favourites") or []) if isinstance(k, str)]
        if key in favs:
            favs.remove(key)
            starred = False
        else:
            favs.append(key)
            starred = True
        state["favourites"] = favs
        wc_config.save_json_config(target, state, preserve_disk_unknown=True)

    return 200, {"success": True, "starred": starred, "star_key": key, "favourites": favs}


def usage_reorder_favourite(
    star_key: str,
    delta: Any,
    state_path: Optional[str | Path] = None,
) -> tuple[int, dict[str, Any]]:
    key = str(star_key or "").strip()
    if not key:
        return 400, {"success": False, "error": "Missing star_key"}
    try:
        step = int(delta)
    except (TypeError, ValueError):
        return 400, {"success": False, "error": "Invalid delta"}
    if step == 0:
        return 400, {"success": False, "error": "delta must be non-zero"}

    target = _usage_state_path(state_path)
    with wc_config.interprocess_file_lock(target):
        state = wc_config.load_json_config(target, defaults={"favourites": []})
        favs = [str(k) for k in (state.get("favourites") or []) if isinstance(k, str)]
        if key not in favs:
            return 404, {"success": False, "error": f"Favourite not found: {key}"}
        idx = favs.index(key)
        new_idx = max(0, min(len(favs) - 1, idx + step))
        if new_idx != idx:
            favs.pop(idx)
            favs.insert(new_idx, key)
            state["favourites"] = favs
            wc_config.save_json_config(target, state, preserve_disk_unknown=True)

    return 200, {"success": True, "star_key": key, "favourites": favs}


def usage_set_provider_enabled(
    instance_id: str,
    enabled: bool,
    config_path: Optional[str | Path] = None,
) -> tuple[int, dict[str, Any]]:
    iid = str(instance_id or "").strip()
    if not iid:
        return 400, {"success": False, "error": "Missing instance_id"}
    if usage_provider_config is None:
        return 503, {"success": False, "error": "usage-monitor provider_config unavailable"}

    target = Path(config_path) if config_path is not None else usage_provider_config.config_path()
    cfg = usage_provider_config.load_config(target)
    try:
        usage_provider_config.set_enabled(cfg, iid, bool(enabled))
    except KeyError:
        return 404, {"success": False, "error": f"No provider with id {iid}"}
    try:
        usage_provider_config.save_config(cfg, target)
    except ValueError as exc:
        return 409, {"success": False, "error": str(exc)}

    return 200, {"success": True, "instance_id": iid, "enabled": bool(enabled)}


def _desktop_monitor_config_path(config_path: Optional[str | Path] = None) -> Path:
    if config_path is not None:
        return Path(config_path)
    return wc_config.app_data_dir("DesktopMonitor", create=True) / "config.json"


def _desktop_monitor_stats_csv_path(stats_csv_path: Optional[str | Path] = None) -> Path:
    if stats_csv_path is not None:
        return Path(stats_csv_path)
    return wc_config.app_data_dir("DesktopMonitor", create=True) / "stats_log.csv"


def desktop_monitor_config_get(config_path: Optional[str | Path] = None) -> dict[str, Any]:
    target = _desktop_monitor_config_path(config_path)
    raw = wc_config.load_json_config(target)
    hidden = raw.get("hidden_drives")
    try:
        alert_gb = max(0.5, float(raw.get("disk_alert_gb") or 10.0))
    except (TypeError, ValueError):
        alert_gb = 10.0
    return {
        "hidden_drives": [str(m) for m in hidden] if isinstance(hidden, list) else [],
        "log_recording": bool(raw.get("log_recording", False)),
        "disk_alert_enabled": bool(raw.get("disk_alert_enabled", False)),
        "disk_alert_gb": alert_gb,
        "show_disk_io": bool(raw.get("show_disk_io", False)),
    }


def desktop_monitor_set_recording(
    enabled: bool,
    config_path: Optional[str | Path] = None,
) -> tuple[int, dict[str, Any]]:
    target = _desktop_monitor_config_path(config_path)
    wc_config.save_json_config(target, {"log_recording": bool(enabled)}, preserve_disk_unknown=True)
    return 200, {"success": True, "log_recording": bool(enabled)}


def desktop_monitor_snapshot_now(
    snapshot: dict[str, Any],
    stats_csv_path: Optional[str | Path] = None,
) -> tuple[int, dict[str, Any]]:
    if not isinstance(snapshot, dict):
        return 400, {"success": False, "error": "Invalid snapshot"}

    row: dict[str, Any] = {
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "cpu_load": snapshot.get("cpu_load"),
        "cpu_temp": snapshot.get("cpu_temp"),
        "gpu_load": snapshot.get("gpu_load"),
        "gpu_temp": snapshot.get("gpu_temp"),
        "vram_used_gb": snapshot.get("vram_used") if "vram_used" in snapshot else snapshot.get("vram_used_gb"),
        "ram_used_gb": snapshot.get("ram_used") if "ram_used" in snapshot else snapshot.get("ram_used_gb"),
        "ram_pct": snapshot.get("ram_pct"),
    }
    for key in LOG_FIELDS[1:]:
        if row[key] is not None:
            try:
                row[key] = round(float(row[key]), 1)
            except (TypeError, ValueError):
                row[key] = None

    csv_path = _desktop_monitor_stats_csv_path(stats_csv_path)
    try:
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        write_header = (not csv_path.exists()) or csv_path.stat().st_size == 0
        with csv_path.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
            if write_header:
                writer.writeheader()
            writer.writerow({k: ("" if row[k] is None else row[k]) for k in LOG_FIELDS})
    except OSError as exc:
        return 500, {"success": False, "error": f"Failed to append stats log: {exc}"}

    return 200, {"success": True, "row": row}
