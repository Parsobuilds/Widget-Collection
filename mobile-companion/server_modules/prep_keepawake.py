from __future__ import annotations

import datetime
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import psutil

EXPLICIT_GAME_EXES: dict[str, str] = {
    "deadlock.exe": "Deadlock",
    "project8.exe": "Deadlock",
    "cs2.exe": "Counter-Strike 2",
    "valorant-win64-shipping.exe": "VALORANT",
    "eldenring.exe": "Elden Ring",
    "cyberpunk2077.exe": "Cyberpunk 2077",
    "bg3.exe": "Baldur's Gate 3",
    "bg3_dx11.exe": "Baldur's Gate 3",
    "helldivers2.exe": "Helldivers 2",
    "r5apex.exe": "Apex Legends",
    "fortniteclient-win64-shipping.exe": "Fortnite",
    "overwatch.exe": "Overwatch 2",
    "dota2.exe": "Dota 2",
    "gtav.exe": "GTA V",
    "gta5.exe": "GTA V",
    "starfield.exe": "Starfield",
    "palworld-win64-shipping.exe": "Palworld",
    "marvel-win64-shipping.exe": "Marvel Rivals",
    "arcraiders.exe": "ARC Raiders",
    "pathofexile.exe": "Path of Exile",
    "pathofexile_x64.exe": "Path of Exile",
    "pathofexile2.exe": "Path of Exile 2",
    "destiny2.exe": "Destiny 2",
    "cod.exe": "Call of Duty",
    "bf2042.exe": "Battlefield 2042",
    "witcher3.exe": "The Witcher 3",
    "rdr2.exe": "Red Dead Redemption 2",
    "rocketleague.exe": "Rocket League",
    "rustclient.exe": "Rust",
    "escapefromtarkov.exe": "Escape from Tarkov",
}

STEAMAPPS_EXCLUDE_TOKENS: tuple[str, ...] = (
    "wallpaper_engine",
    "wallpaper32",
    "wallpaper64",
    "steamworks",
    "steamwebhelper",
    "crash",
    "crashhandler",
    "crashreporter",
    "launcher",
    "updater",
    "redist",
    "vcredist",
    "directx",
    "easyanticheat",
    "battleye",
    "ue4prereq",
    "cefsubprocess",
    "webhelper",
    "overlay",
    "soundpad",
    "losslessscaling",
    "obs",
    "blender",
    "aseprite",
    "godot",
)

OBS_PROCESS_NAMES: frozenset[str] = frozenset({"obs64.exe", "obs32.exe", "obs.exe", "obs"})

PROTECTED_PREP_PROCESSES: frozenset[str] = frozenset({
    "nvidia broadcast.exe",
    "nvcontainer.exe",
    "obs64.exe",
    "obs32.exe",
    "obs.exe",
    "obs",
    "explorer.exe",
    "system",
})

_STEAMAPPS_RE = re.compile(r"[\\/]steamapps[\\/]common[\\/]([^\\/]+)[\\/]", re.IGNORECASE)
_POWERSHELL_NAMES: frozenset[str] = frozenset({"powershell.exe", "pwsh.exe", "powershell", "pwsh"})


def _iter_processes(attrs: list[str]):
    for proc in psutil.process_iter(attrs):
        try:
            yield proc
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue


def detect_active_game(extra_game_exes: Optional[dict[str, str]] = None) -> Optional[str]:
    lookup = dict(EXPLICIT_GAME_EXES)
    if extra_game_exes:
        for k, v in extra_game_exes.items():
            if k:
                lookup[str(k).strip().lower()] = str(v)

    for proc in _iter_processes(["name", "exe", "cmdline"]):
        try:
            info = proc.info or {}
            raw_name = str(info.get("name") or "").strip()
            name_low = raw_name.lower()
            if name_low in lookup:
                return lookup[name_low]

            candidates: list[str] = []
            exe = info.get("exe")
            if exe:
                candidates.append(str(exe))
            cmdline = info.get("cmdline") or []
            if isinstance(cmdline, (list, tuple)) and cmdline:
                candidates.append(str(cmdline[0]))

            for cand in candidates:
                m = _STEAMAPPS_RE.search(cand)
                if not m:
                    continue
                folder = m.group(1)
                check_text = f"{folder} {name_low} {Path(cand).name.lower()}".lower()
                if any(tok in check_text for tok in STEAMAPPS_EXCLUDE_TOKENS):
                    continue
                return folder
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue
    return None


def is_obs_running() -> bool:
    for proc in _iter_processes(["name"]):
        try:
            name = str((proc.info or {}).get("name") or "").strip().lower()
            if name in OBS_PROCESS_NAMES:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue
    return False


def _extract_keepawake_script(config: Optional[dict[str, Any]]) -> str:
    if not isinstance(config, dict):
        return ""
    direct = config.get("keepawake_script")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    prep_cfg = config.get("prep")
    if isinstance(prep_cfg, dict):
        nested = prep_cfg.get("keepawake_script")
        if isinstance(nested, str) and nested.strip():
            return nested.strip()
    return ""


def _norm_path_for_compare(value: str) -> str:
    return os.path.normcase(os.path.normpath(str(value).strip().strip('"').strip("'")))


def _cmdline_matches_script(cmdline: list[str], script_path: str) -> bool:
    if not cmdline or not script_path:
        return False
    target_norm = _norm_path_for_compare(script_path)
    target_name = os.path.basename(target_norm)
    for idx, arg in enumerate(cmdline):
        low = str(arg).strip().lower()
        if low in ("-file", "-f") and idx + 1 < len(cmdline):
            cand = _norm_path_for_compare(str(cmdline[idx + 1]))
            if cand == target_norm or (target_name and os.path.basename(cand) == target_name):
                return True
        elif low.startswith("-file:") or low.startswith("-file="):
            cand = _norm_path_for_compare(str(arg).split(":", 1)[-1].split("=", 1)[-1])
            if cand == target_norm or (target_name and os.path.basename(cand) == target_name):
                return True
    return False


def get_keepawake_status(config: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    script = _extract_keepawake_script(config)
    pids: list[int] = []
    started_at: Optional[str] = None

    if script:
        for proc in _iter_processes(["pid", "name", "cmdline", "create_time"]):
            try:
                info = proc.info or {}
                pname = str(info.get("name") or "").strip().lower()
                if pname not in _POWERSHELL_NAMES:
                    continue
                cmdline = info.get("cmdline") or []
                if isinstance(cmdline, (list, tuple)) and _cmdline_matches_script(list(cmdline), script):
                    pid = info.get("pid")
                    if isinstance(pid, int):
                        pids.append(pid)
                    ctime = info.get("create_time")
                    if ctime and started_at is None:
                        started_at = datetime.datetime.fromtimestamp(
                            float(ctime), tz=datetime.timezone.utc
                        ).isoformat()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                continue

    return {
        "active": bool(pids),
        "running": bool(pids),
        "pids": pids,
        "script": script,
        "configured": bool(script),
        "started_at": started_at,
    }


def set_keepawake(enabled: bool, config: Optional[dict[str, Any]] = None) -> tuple[int, dict[str, Any]]:
    script = _extract_keepawake_script(config)
    if enabled:
        if not script:
            return 400, {"success": False, "active": False, "error": "keepawake_script is not configured"}
        script_path = Path(script)
        if not script_path.is_file():
            return 400, {"success": False, "active": False, "error": f"keepawake_script not found: {script}"}

        status = get_keepawake_status(config)
        if status["active"]:
            return 200, {
                "success": True,
                "active": True,
                "already_running": True,
                "pids": status["pids"],
                "script": str(script_path),
            }

        shell_exe = "powershell.exe" if sys.platform.startswith("win") else (shutil.which("pwsh") or "pwsh")
        argv = [
            shell_exe,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ]
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if sys.platform.startswith("win"):
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(argv, **popen_kwargs)
        except OSError as exc:
            return 500, {"success": False, "active": False, "error": f"Failed to start keep-awake: {exc}"}

        return 200, {
            "success": True,
            "active": True,
            "pid": proc.pid,
            "pids": [proc.pid],
            "script": str(script_path),
        }

    status = get_keepawake_status(config)
    stopped_pids: list[int] = []
    errors: list[str] = []
    for pid in status["pids"]:
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except psutil.TimeoutExpired:
                proc.kill()
            stopped_pids.append(pid)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            stopped_pids.append(pid)
        except (psutil.AccessDenied, OSError) as exc:
            errors.append(str(exc))

    return 200, {
        "success": not errors,
        "active": False,
        "stopped_pids": stopped_pids,
        "script": script,
        "errors": errors,
    }


def _read_local_vram_mb(local_model_controller: Any = None) -> dict[str, Optional[float]]:
    if local_model_controller is not None and hasattr(local_model_controller, "get_local_vram_mb"):
        try:
            val = local_model_controller.get_local_vram_mb()
            if isinstance(val, dict):
                return val
        except Exception:
            pass

    if shutil.which("nvidia-smi"):
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                text=True,
                timeout=2.0,
                creationflags=creationflags,
            ).strip()
            if out:
                parts = [p.strip() for p in out.splitlines()[0].split(",")]
                if len(parts) >= 2:
                    used = round(float(parts[0]), 1)
                    total = round(float(parts[1]), 1)
                    free = round(max(0.0, total - used), 1)
                    pct = round((used / total) * 100.0, 1) if total > 0 else 0.0
                    return {"used_mb": used, "total_mb": total, "free_mb": free, "pct": pct}
        except Exception:
            pass

    return {"used_mb": None, "total_mb": None, "free_mb": None, "pct": None}


def _stop_processes_by_name(names: list[str]) -> list[str]:
    targets = {
        str(n).strip().lower()
        for n in names
        if str(n).strip() and str(n).strip().lower() not in PROTECTED_PREP_PROCESSES
    }
    if not targets:
        return []
    stopped: list[str] = []
    my_pid = os.getpid()
    for proc in _iter_processes(["pid", "name"]):
        try:
            info = proc.info or {}
            pid = info.get("pid")
            raw_name = str(info.get("name") or "")
            low = raw_name.strip().lower()
            if low in targets and pid not in (0, 4, my_pid):
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except psutil.TimeoutExpired:
                    proc.kill()
                stopped.append(raw_name)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue
    return stopped


def _is_llama_running(local_model_controller: Any, local_host_id: str) -> bool:
    if local_model_controller is not None and hasattr(local_model_controller, "is_llama_running"):
        try:
            return bool(local_model_controller.is_llama_running(local_host_id))
        except Exception:
            pass
    for proc in _iter_processes(["name"]):
        try:
            name = str((proc.info or {}).get("name") or "").lower()
            if "llama-server" in name:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue
    return False


def _resolve_local_host_id(local_model_controller: Any, config: Optional[dict[str, Any]]) -> str:
    if local_model_controller is not None and hasattr(local_model_controller, "get_local_host_id"):
        try:
            hid = local_model_controller.get_local_host_id()
            if hid:
                return str(hid)
        except Exception:
            pass
    if isinstance(config, dict):
        lm = config.get("local_models")
        if isinstance(lm, dict):
            for host in lm.get("hosts") or []:
                if isinstance(host, dict) and host.get("is_local"):
                    return str(host.get("id") or "local")
    return "local"


def _local_ollama_process_names(config: Optional[dict[str, Any]]) -> list[str]:
    if isinstance(config, dict):
        lm = config.get("local_models")
        if isinstance(lm, dict):
            for host in lm.get("hosts") or []:
                if isinstance(host, dict) and host.get("is_local"):
                    ollama = host.get("ollama") or {}
                    pnames = ollama.get("process_names")
                    if isinstance(pnames, list) and pnames:
                        return [str(p) for p in pnames]
    if sys.platform.startswith("win"):
        return ["ollama.exe", "ollama app.exe", "ollama_llama_server.exe"]
    return ["ollama"]


def prep_for_mode(
    mode: str,
    local_model_controller: Any = None,
    config: Optional[dict[str, Any]] = None,
    *,
    stop_llama: bool = False,
    min_free_mb: Optional[int] = None,
) -> tuple[int, dict[str, Any]]:
    norm_mode = str(mode or "").strip().lower()
    if norm_mode not in ("gaming", "obs"):
        return 400, {"success": False, "error": f"Unsupported prep mode: {mode}"}

    vram_before = _read_local_vram_mb(local_model_controller)
    local_host_id = _resolve_local_host_id(local_model_controller, config)
    unloaded_models: list[str] = []
    stopped_processes: list[str] = []

    if norm_mode == "gaming":
        if local_model_controller is not None:
            res = local_model_controller.unload_all_host(local_host_id, include_llama=True)
            unloaded_models.extend(res.get("unloaded_models") or [])
            if res.get("llama_stopped"):
                stopped_processes.append("llama-server")
        stopped_processes.extend(_stop_processes_by_name(_local_ollama_process_names(config)))
        vram_after = _read_local_vram_mb(local_model_controller)
        used_before = vram_before.get("used_mb")
        used_after = vram_after.get("used_mb")
        freed = (
            round(max(0.0, float(used_before) - float(used_after)), 1)
            if used_before is not None and used_after is not None
            else 0.0
        )
        return 200, {
            "success": True,
            "mode": "gaming",
            "vram_before": vram_before,
            "vram_after": vram_after,
            "vram_freed_mb": freed,
            "unloaded_models": unloaded_models,
            "stopped_processes": stopped_processes,
            "obs_running": is_obs_running(),
            "game_active": detect_active_game(),
        }

    cfg_min = 4096
    if isinstance(config, dict):
        prep_cfg = config.get("prep")
        if isinstance(prep_cfg, dict) and prep_cfg.get("obs_min_free_vram_mb") is not None:
            try:
                cfg_min = int(prep_cfg["obs_min_free_vram_mb"])
            except (TypeError, ValueError):
                pass
    effective_min = int(min_free_mb) if min_free_mb is not None else cfg_min

    if local_model_controller is not None:
        res = local_model_controller.unload_all_host(local_host_id, include_llama=bool(stop_llama))
        unloaded_models.extend(res.get("unloaded_models") or [])
        if stop_llama and res.get("llama_stopped"):
            stopped_processes.append("llama-server")

    stopped_processes.extend(_stop_processes_by_name(["ollama app.exe"]))

    vram_after = _read_local_vram_mb(local_model_controller)
    used_before = vram_before.get("used_mb")
    used_after = vram_after.get("used_mb")
    freed = (
        round(max(0.0, float(used_before) - float(used_after)), 1)
        if used_before is not None and used_after is not None
        else 0.0
    )
    free_after = vram_after.get("free_mb")
    passed = bool(free_after is not None and float(free_after) >= effective_min)
    llama_still_running = _is_llama_running(local_model_controller, local_host_id)

    return 200, {
        "success": True,
        "mode": "obs",
        "vram_before": vram_before,
        "vram_after": vram_after,
        "vram_freed_mb": freed,
        "unloaded_models": unloaded_models,
        "stopped_processes": stopped_processes,
        "llama_still_running": llama_still_running,
        "obs_running": is_obs_running(),
        "min_free_mb": effective_min,
        "pass": passed,
    }
