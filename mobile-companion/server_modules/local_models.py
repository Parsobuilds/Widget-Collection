from __future__ import annotations

import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

import psutil

from . import prep_keepawake

_SHARD_SKIP_RE = re.compile(r"-000(0[2-9]|[1-9]\d)-of-", re.IGNORECASE)
_VAULT_SUBDIRS: tuple[str, ...] = ("llms", "ocr_vision", "embeddings")
_VAULT_CACHE_TTL = 60.0
_OP_STATE_TTL = 180.0
_GIB = 1024.0 ** 3


def _http_json(
    url: str,
    method: str = "GET",
    payload: Optional[dict[str, Any]] = None,
    timeout: float = 3.0,
) -> tuple[Optional[int], Optional[dict[str, Any]], Optional[str]]:
    body = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return status, {}, None
            try:
                parsed = json.loads(raw)
                return status, parsed if isinstance(parsed, dict) else {"data": parsed}, None
            except json.JSONDecodeError:
                return status, {"raw": raw}, None
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        parsed: Optional[dict[str, Any]] = None
        if raw:
            try:
                val = json.loads(raw)
                if isinstance(val, dict):
                    parsed = val
            except json.JSONDecodeError:
                pass
        return exc.code, parsed, str(exc)
    except Exception as exc:
        return None, None, str(exc)


def _port_from_url(base_url: str, default: int = 8080) -> int:
    try:
        parsed = urllib.parse.urlparse(base_url)
        if parsed.port:
            return int(parsed.port)
    except Exception:
        pass
    return default


def _port_from_llama_cfg(llama_cfg: dict[str, Any]) -> int:
    args = llama_cfg.get("default_args") or []
    if isinstance(args, list):
        for idx, arg in enumerate(args):
            if str(arg) in ("--port", "-p") and idx + 1 < len(args):
                try:
                    return int(args[idx + 1])
                except (TypeError, ValueError):
                    pass
    base_url = str(llama_cfg.get("base_url") or "")
    return _port_from_url(base_url, default=8080)


def _cmdline_port(cmdline: list[str], default_port: int = 8080) -> int:
    for idx, arg in enumerate(cmdline):
        low = str(arg).strip().lower()
        if low in ("--port", "-p") and idx + 1 < len(cmdline):
            try:
                return int(cmdline[idx + 1])
            except (TypeError, ValueError):
                pass
        elif low.startswith("--port="):
            try:
                return int(low.split("=", 1)[1])
            except (TypeError, ValueError):
                pass
    return default_port


def _cmdline_model_path(cmdline: list[str]) -> Optional[str]:
    for idx, arg in enumerate(cmdline):
        low = str(arg).strip().lower()
        if low in ("-m", "--model") and idx + 1 < len(cmdline):
            return str(cmdline[idx + 1]).strip()
        elif low.startswith("--model="):
            return str(arg).split("=", 1)[1].strip()
    return None


def _is_llama_server_process(name: str, cmdline: list[str]) -> bool:
    low_name = (name or "").strip().lower()
    if "llama-server" in low_name or "llama_server" in low_name:
        return True
    if cmdline:
        first = Path(str(cmdline[0])).name.lower()
        if "llama-server" in first or "llama_server" in first:
            return True
    return False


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


def _scan_vault_ggufs(vault_root: str) -> list[dict[str, Any]]:
    if not vault_root or not str(vault_root).strip():
        return []
    root = Path(str(vault_root).strip())
    try:
        if not root.is_dir():
            return []
    except OSError:
        return []

    found: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for category in _VAULT_SUBDIRS:
        sub = root / category
        try:
            if not sub.is_dir():
                continue
            ggufs = sorted(sub.rglob("*.gguf"), key=lambda p: str(p).lower())
        except OSError:
            continue

        for gguf in ggufs:
            try:
                fname = gguf.name
                fname_low = fname.lower()
                if "mmproj" in fname_low:
                    continue
                if _SHARD_SKIP_RE.search(fname):
                    continue

                parent = gguf.parent
                has_mmproj = False
                try:
                    sibling_files = list(parent.iterdir())
                except OSError:
                    sibling_files = []

                has_mmproj = any(
                    f.is_file() and "mmproj" in f.name.lower() and f.suffix.lower() == ".gguf"
                    for f in sibling_files
                )

                if parent.resolve() != sub.resolve():
                    total_bytes = 0
                    for f in sibling_files:
                        try:
                            if f.is_file():
                                total_bytes += f.stat().st_size
                        except OSError:
                            continue
                else:
                    try:
                        total_bytes = gguf.stat().st_size
                    except OSError:
                        total_bytes = 0

                rel_stem = str(gguf.relative_to(root).with_suffix("")).replace("\\", "/")
                if rel_stem in seen_ids:
                    continue
                seen_ids.add(rel_stem)

                display_name = gguf.stem
                if parent.resolve() != sub.resolve():
                    display_name = f"{parent.name} / {gguf.stem}" if gguf.stem.lower() != parent.name.lower() else parent.name

                query = f"{parent.name}/{gguf.name}" if parent.resolve() != sub.resolve() else gguf.name
                found.append({
                    "id": rel_stem,
                    "stem": gguf.stem,
                    "name": display_name,
                    "query": query,
                    "category": category,
                    "path": str(gguf),
                    "size_gb": round(total_bytes / _GIB, 2),
                    "has_mmproj": has_mmproj,
                })
            except OSError:
                continue

    return found


class LocalModelController:
    def __init__(
        self,
        config_getter: Callable[[], dict[str, Any]] | dict[str, Any],
        hardware_poller_getter: Optional[Callable[[], Any]] = None,
        remote_hosts_getter: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._config_getter = config_getter
        self._hardware_poller_getter = hardware_poller_getter
        self._remote_hosts_getter = remote_hosts_getter
        self._meta_lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._op_state: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._vault_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def _get_config(self) -> dict[str, Any]:
        if callable(self._config_getter):
            cfg = self._config_getter()
            return cfg if isinstance(cfg, dict) else {}
        return self._config_getter if isinstance(self._config_getter, dict) else {}

    def _hosts_config(self) -> list[dict[str, Any]]:
        lm = self._get_config().get("local_models")
        if not isinstance(lm, dict):
            return []
        hosts = lm.get("hosts")
        if not isinstance(hosts, list):
            return []
        return [h for h in hosts if isinstance(h, dict) and h.get("id")]

    def _get_host_cfg(self, host_id: str) -> Optional[dict[str, Any]]:
        for h in self._hosts_config():
            if str(h.get("id")) == str(host_id):
                return h
        if str(host_id or "").strip().lower() in ("local", "this_pc"):
            for h in self._hosts_config():
                if h.get("is_local"):
                    return h
        return None

    def get_local_host_id(self) -> str:
        for h in self._hosts_config():
            if h.get("is_local"):
                return str(h.get("id"))
        return "local"

    def _host_lock(self, host_id: str) -> threading.Lock:
        with self._meta_lock:
            lock = self._host_locks.get(host_id)
            if lock is None:
                lock = threading.Lock()
                self._host_locks[host_id] = lock
            return lock

    def _set_op_state(
        self,
        host_id: str,
        backend: str,
        model_id: str,
        state: str,
        error: Optional[str] = None,
    ) -> None:
        with self._meta_lock:
            self._op_state[(host_id, backend, model_id)] = {
                "state": state,
                "error": error,
                "updated_at": time.monotonic(),
            }

    def _clear_op_state(self, host_id: str, backend: str, model_id: str) -> None:
        with self._meta_lock:
            self._op_state.pop((host_id, backend, model_id), None)

    def _get_op_state(self, host_id: str, backend: str, model_id: str) -> Optional[dict[str, Any]]:
        with self._meta_lock:
            entry = self._op_state.get((host_id, backend, model_id))
            if entry is None:
                return None
            if time.monotonic() - float(entry.get("updated_at", 0.0)) > _OP_STATE_TTL:
                self._op_state.pop((host_id, backend, model_id), None)
                return None
            return dict(entry)

    def _get_vault_models(self, vault_root: str, refresh: bool = False) -> list[dict[str, Any]]:
        key = str(vault_root or "").strip()
        if not key:
            return []
        now = time.monotonic()
        if not refresh:
            with self._meta_lock:
                cached = self._vault_cache.get(key)
                if cached and (now - cached[0]) < _VAULT_CACHE_TTL:
                    return [dict(item) for item in cached[1]]
        scanned = _scan_vault_ggufs(key)
        with self._meta_lock:
            self._vault_cache[key] = (now, scanned)
        return [dict(item) for item in scanned]

    def get_local_vram_mb(self, fallback_gb: Optional[float] = None) -> dict[str, Optional[float]]:
        if callable(self._hardware_poller_getter):
            try:
                poller = self._hardware_poller_getter()
                if poller is not None and hasattr(poller, "get_snapshot"):
                    snap = poller.get_snapshot() or {}
                    v_used = snap.get("vram_used")
                    v_total = snap.get("vram_total")
                    if v_used is not None and v_total is not None and float(v_total) > 0:
                        used_mb = round(float(v_used) * 1024.0, 1)
                        total_mb = round(float(v_total) * 1024.0, 1)
                        free_mb = round(max(0.0, total_mb - used_mb), 1)
                        pct = round((used_mb / total_mb) * 100.0, 1)
                        return {
                            "used_mb": used_mb,
                            "total_mb": total_mb,
                            "free_mb": free_mb,
                            "used_gb": round(used_mb / 1024.0, 2),
                            "total_gb": round(total_mb / 1024.0, 1),
                            "pct": pct,
                        }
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
                        used_mb = round(float(parts[0]), 1)
                        total_mb = round(float(parts[1]), 1)
                        free_mb = round(max(0.0, total_mb - used_mb), 1)
                        pct = round((used_mb / total_mb) * 100.0, 1) if total_mb > 0 else 0.0
                        return {
                            "used_mb": used_mb,
                            "total_mb": total_mb,
                            "free_mb": free_mb,
                            "used_gb": round(used_mb / 1024.0, 2),
                            "total_gb": round(total_mb / 1024.0, 1),
                            "pct": pct,
                        }
            except Exception:
                pass

        if fallback_gb is not None and float(fallback_gb) > 0:
            total_mb = round(float(fallback_gb) * 1024.0, 1)
            return {
                "used_mb": 0.0,
                "total_mb": total_mb,
                "free_mb": total_mb,
                "used_gb": 0.0,
                "total_gb": round(total_mb / 1024.0, 1),
                "pct": 0.0,
            }
        return {
            "used_mb": None,
            "total_mb": None,
            "free_mb": None,
            "used_gb": None,
            "total_gb": None,
            "pct": None,
        }

    def _get_host_vram(
        self,
        host_cfg: dict[str, Any],
        loaded_vram_gb_sum: float = 0.0,
    ) -> dict[str, Optional[float]]:
        fallback_gb = host_cfg.get("vram_gb")
        if host_cfg.get("is_local"):
            return self.get_local_vram_mb(fallback_gb=fallback_gb)

        host_id = str(host_cfg.get("id") or "")
        if callable(self._remote_hosts_getter):
            snap = None
            try:
                snap = self._remote_hosts_getter(host_id)
            except TypeError:
                try:
                    all_snaps = self._remote_hosts_getter()
                    if isinstance(all_snaps, dict):
                        snap = all_snaps.get(host_id)
                except Exception:
                    snap = None
            except Exception:
                snap = None
            if isinstance(snap, dict):
                v_used = snap.get("vram_used")
                v_total = snap.get("vram_total")
                if v_used is not None and v_total is not None and float(v_total) > 0:
                    used_mb = round(float(v_used) * 1024.0, 1)
                    total_mb = round(float(v_total) * 1024.0, 1)
                    free_mb = round(max(0.0, total_mb - used_mb), 1)
                    pct = round((used_mb / total_mb) * 100.0, 1)
                    return {
                        "used_mb": used_mb,
                        "total_mb": total_mb,
                        "free_mb": free_mb,
                        "used_gb": round(used_mb / 1024.0, 2),
                        "total_gb": round(total_mb / 1024.0, 1),
                        "pct": pct,
                    }

        if fallback_gb is not None and float(fallback_gb) > 0:
            total_mb = round(float(fallback_gb) * 1024.0, 1)
            used_mb = round(min(total_mb, loaded_vram_gb_sum * 1024.0), 1)
            free_mb = round(max(0.0, total_mb - used_mb), 1)
            pct = round((used_mb / total_mb) * 100.0, 1) if total_mb > 0 else 0.0
            return {
                "used_mb": used_mb,
                "total_mb": total_mb,
                "free_mb": free_mb,
                "used_gb": round(used_mb / 1024.0, 2),
                "total_gb": round(total_mb / 1024.0, 1),
                "pct": pct,
            }

        return {
            "used_mb": None,
            "total_mb": None,
            "free_mb": None,
            "used_gb": None,
            "total_gb": None,
            "pct": None,
        }

    def _discover_ollama(self, host_cfg: dict[str, Any]) -> dict[str, Any]:
        host_id = str(host_cfg["id"])
        ollama_cfg = host_cfg.get("ollama") or {}
        if not isinstance(ollama_cfg, dict) or not ollama_cfg.get("enabled"):
            return {"enabled": False, "online": False, "version": None, "paseo_lane": False, "models": []}

        base_url = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
        paseo_lane = bool(ollama_cfg.get("paseo_lane", False))

        v_code, v_data, _ = _http_json(f"{base_url}/api/version", timeout=2.5)
        online = v_code == 200
        version = str((v_data or {}).get("version") or "") if online else None

        tags_by_name: dict[str, dict[str, Any]] = {}
        ps_by_name: dict[str, dict[str, Any]] = {}

        if online:
            t_code, t_data, _ = _http_json(f"{base_url}/api/tags", timeout=3.0)
            if t_code == 200 and isinstance(t_data, dict):
                for item in t_data.get("models") or []:
                    if isinstance(item, dict) and item.get("name"):
                        tags_by_name[str(item["name"])] = item

            p_code, p_data, _ = _http_json(f"{base_url}/api/ps", timeout=3.0)
            if p_code == 200 and isinstance(p_data, dict):
                for item in p_data.get("models") or []:
                    if isinstance(item, dict):
                        mname = str(item.get("name") or item.get("model") or "")
                        if mname:
                            ps_by_name[mname] = item

        all_names = list(tags_by_name.keys())
        for mname in ps_by_name:
            if mname not in tags_by_name:
                all_names.append(mname)

        models: list[dict[str, Any]] = []
        for mname in all_names:
            t_info = tags_by_name.get(mname) or {}
            p_info = ps_by_name.get(mname)
            is_loaded = p_info is not None
            op = self._get_op_state(host_id, "ollama", mname)

            if op and op["state"] == "loading" and is_loaded:
                self._clear_op_state(host_id, "ollama", mname)
                op = None
            elif op and op["state"] == "stopping" and not is_loaded:
                self._clear_op_state(host_id, "ollama", mname)
                op = None

            if op and op["state"] in ("loading", "stopping"):
                state = op["state"]
            else:
                state = "loaded" if is_loaded else "unloaded"

            size_bytes = float(t_info.get("size") or (p_info or {}).get("size") or 0)
            vram_bytes = float((p_info or {}).get("size_vram") or 0) if is_loaded else 0.0
            models.append({
                "id": mname,
                "name": mname,
                "backend": "ollama",
                "host_id": host_id,
                "loaded": is_loaded,
                "state": state,
                "size_gb": round(size_bytes / _GIB, 2),
                "vram_gb": round(vram_bytes / _GIB, 2),
                "expires_at": (p_info or {}).get("expires_at"),
                "paseo_active": bool(paseo_lane and is_loaded),
                "can_toggle": True,
                "error": op.get("error") if op and op.get("state") == "error" else None,
            })

        return {
            "enabled": True,
            "online": online,
            "version": version,
            "base_url": base_url,
            "paseo_lane": paseo_lane,
            "models": models,
        }

    def _find_llama_server_processes(self, target_port: int) -> list[tuple[psutil.Process, list[str]]]:
        matches: list[tuple[psutil.Process, list[str]]] = []
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                info = proc.info or {}
                name = str(info.get("name") or "")
                cmdline = list(info.get("cmdline") or [])
                if not _is_llama_server_process(name, cmdline):
                    continue
                if _cmdline_port(cmdline, default_port=8080) == target_port:
                    matches.append((proc, cmdline))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                continue
        return matches

    def _detect_active_llama_model(self, llama_cfg: dict[str, Any], is_local: bool) -> Optional[str]:
        base_url = str(llama_cfg.get("base_url") or "http://127.0.0.1:8080").rstrip("/")
        code, data, _ = _http_json(f"{base_url}/v1/models", timeout=2.0)
        if code == 200 and isinstance(data, dict):
            entries = data.get("data") or data.get("models") or []
            if isinstance(entries, list) and entries:
                first = entries[0]
                if isinstance(first, dict):
                    mid = str(first.get("id") or first.get("name") or first.get("model") or "").strip()
                    if mid:
                        return mid

        if is_local:
            port = _port_from_llama_cfg(llama_cfg)
            procs = self._find_llama_server_processes(port)
            for _proc, cmdline in procs:
                mpath = _cmdline_model_path(cmdline)
                if mpath:
                    return mpath
        return None

    def is_llama_running(self, host_id: Optional[str] = None) -> bool:
        hid = host_id or self.get_local_host_id()
        host_cfg = self._get_host_cfg(hid)
        if not host_cfg:
            return False
        llama_cfg = host_cfg.get("llama_server") or {}
        if not isinstance(llama_cfg, dict) or not llama_cfg.get("enabled"):
            return False
        base_url = str(llama_cfg.get("base_url") or "http://127.0.0.1:8080").rstrip("/")
        h_code, _, _ = _http_json(f"{base_url}/health", timeout=1.5)
        if h_code in (200, 503):
            return True
        if host_cfg.get("is_local"):
            return bool(self._find_llama_server_processes(_port_from_llama_cfg(llama_cfg)))
        return False

    def _llama_model_matches(self, active_ident: Optional[str], entry: dict[str, Any]) -> bool:
        if not active_ident:
            return False
        act_low = active_ident.strip().lower().replace("\\", "/")
        act_base = Path(act_low).name
        act_stem = Path(act_low).stem
        candidates = {
            str(entry.get("id") or "").lower(),
            str(entry.get("stem") or "").lower(),
            Path(str(entry.get("path") or "")).name.lower(),
            str(entry.get("path") or "").lower().replace("\\", "/"),
        }
        candidates.discard("")
        return act_low in candidates or act_base in candidates or act_stem in candidates

    def _discover_llama_server(self, host_cfg: dict[str, Any], refresh_vault: bool = False) -> dict[str, Any]:
        host_id = str(host_cfg["id"])
        llama_cfg = host_cfg.get("llama_server") or {}
        if not isinstance(llama_cfg, dict) or not llama_cfg.get("enabled"):
            return {
                "enabled": False,
                "online": False,
                "status": "disabled",
                "active_model": None,
                "paseo_lane": False,
                "models": [],
            }

        base_url = str(llama_cfg.get("base_url") or "http://127.0.0.1:8080").rstrip("/")
        paseo_lane = bool(llama_cfg.get("paseo_lane", False))
        is_local = bool(host_cfg.get("is_local", False))

        h_code, _, _ = _http_json(f"{base_url}/health", timeout=2.0)
        if h_code == 200:
            srv_status = "online"
        elif h_code == 503:
            srv_status = "loading"
        else:
            srv_status = "offline"

        active_ident = (
            self._detect_active_llama_model(llama_cfg, is_local=is_local)
            if srv_status in ("online", "loading")
            else None
        )

        vault_entries = self._get_vault_models(str(llama_cfg.get("vault_root") or ""), refresh=refresh_vault)
        matched_active = False
        models: list[dict[str, Any]] = []

        for entry in vault_entries:
            mid = entry["id"]
            is_match = self._llama_model_matches(active_ident, entry)
            if is_match:
                matched_active = True
            is_loaded = bool(is_match and srv_status == "online")
            op = self._get_op_state(host_id, "llama_server", mid)

            if op and op["state"] == "loading" and is_loaded:
                self._clear_op_state(host_id, "llama_server", mid)
                op = None
            elif op and op["state"] == "stopping" and not is_match and srv_status == "offline":
                self._clear_op_state(host_id, "llama_server", mid)
                op = None

            if op and op["state"] in ("loading", "stopping"):
                state = op["state"]
            elif is_match and srv_status == "loading":
                state = "loading"
            elif is_loaded:
                state = "loaded"
            else:
                state = "unloaded"

            models.append({
                "id": mid,
                "name": entry["name"],
                "query": entry.get("query", entry["stem"]),
                "backend": "llama_server",
                "host_id": host_id,
                "loaded": is_loaded,
                "state": state,
                "size_gb": entry["size_gb"],
                "vram_gb": entry["size_gb"] if is_loaded else 0.0,
                "paseo_active": bool(paseo_lane and is_loaded),
                "can_toggle": True,
                "category": entry["category"],
                "path": entry["path"],
                "stem": entry["stem"],
                "has_mmproj": entry["has_mmproj"],
                "error": op.get("error") if op and op.get("state") == "error" else None,
            })

        if active_ident and not matched_active:
            active_id = Path(active_ident).stem or active_ident
            is_loaded = srv_status == "online"
            models.insert(0, {
                "id": active_id,
                "name": active_id,
                "backend": "llama_server",
                "host_id": host_id,
                "loaded": is_loaded,
                "state": "loaded" if is_loaded else "loading",
                "size_gb": 0.0,
                "vram_gb": 0.0,
                "paseo_active": bool(paseo_lane and is_loaded),
                "can_toggle": True,
                "category": "active",
                "path": active_ident,
                "stem": active_id,
                "has_mmproj": False,
                "error": None,
            })

        return {
            "enabled": True,
            "online": srv_status == "online",
            "status": srv_status,
            "base_url": base_url,
            "active_model": active_ident,
            "paseo_lane": paseo_lane,
            "models": models,
        }

    def get_status(self, refresh_vault: bool = False) -> dict[str, Any]:
        hosts_out: list[dict[str, Any]] = []
        for host_cfg in self._hosts_config():
            ollama_info = self._discover_ollama(host_cfg)
            llama_info = self._discover_llama_server(host_cfg, refresh_vault=refresh_vault)
            all_models = ollama_info["models"] + llama_info["models"]
            active_models = [
                {
                    "id": m["id"],
                    "name": m["name"],
                    "backend": m["backend"],
                    "vram_gb": m.get("vram_gb", 0.0),
                    "loaded": True,
                    "paseo_active": bool(m.get("paseo_active")),
                }
                for m in all_models
                if m.get("loaded")
            ]
            loaded_vram_sum = sum(float(m.get("vram_gb") or 0.0) for m in active_models)
            vram = self._get_host_vram(host_cfg, loaded_vram_gb_sum=loaded_vram_sum)
            is_local = bool(host_cfg.get("is_local", False))
            hosts_out.append({
                "id": str(host_cfg["id"]),
                "label": str(host_cfg.get("label") or host_cfg["id"]),
                "is_local": is_local,
                "online": bool(ollama_info["online"] or llama_info["online"] or is_local),
                "active_models": active_models,
                "vram": vram,
                "backends": {
                    "ollama": ollama_info,
                    "llama_server": llama_info,
                },
            })

        return {
            "hosts": hosts_out,
            "game_active": prep_keepawake.detect_active_game(),
            "obs_running": prep_keepawake.is_obs_running(),
            "updated": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }

    def _ssh_systemctl(self, ssh_target: str, action: str, service: str) -> tuple[bool, str]:
        if action not in ("start", "stop", "restart"):
            return False, f"Invalid systemctl action: {action}"
        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            str(ssh_target),
            f"sudo -n /usr/bin/systemctl {action} {shlex.quote(service)}",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=15.0,
                creationflags=creationflags,
            )
            if res.returncode == 0:
                return True, (res.stdout or "").strip()
            return False, (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        except Exception as exc:
            return False, str(exc)

    def _wait_for_ollama(self, base_url: str, timeout: float = 8.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            code, _, _ = _http_json(f"{base_url}/api/version", timeout=1.5)
            if code == 200:
                return True
            time.sleep(0.35)
        return False

    def _unload_ollama_model(self, base_url: str, model_id: str) -> tuple[bool, Optional[str]]:
        code, _, err = _http_json(
            f"{base_url}/api/generate",
            method="POST",
            payload={"model": model_id, "keep_alive": 0},
            timeout=15.0,
        )
        return (code == 200), err

    def _stop_llama_server(self, llama_cfg: dict[str, Any]) -> tuple[bool, list[int]]:
        port = _port_from_llama_cfg(llama_cfg)
        procs = self._find_llama_server_processes(port)
        stopped_pids: list[int] = []
        for proc, _cmdline in procs:
            try:
                pid = proc.pid
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except psutil.TimeoutExpired:
                    proc.kill()
                stopped_pids.append(pid)
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                stopped_pids.append(proc.pid)
            except (psutil.AccessDenied, OSError):
                continue
        return bool(stopped_pids), stopped_pids

    def _load_ollama_bg(self, host_id: str, base_url: str, model_id: str) -> None:
        try:
            code, _, err = _http_json(
                f"{base_url}/api/generate",
                method="POST",
                payload={"model": model_id, "prompt": "", "stream": False, "keep_alive": -1},
                timeout=300.0,
            )
            if code == 200:
                self._clear_op_state(host_id, "ollama", model_id)
            else:
                self._set_op_state(host_id, "ollama", model_id, "error", err or f"HTTP {code}")
        except Exception as exc:
            self._set_op_state(host_id, "ollama", model_id, "error", str(exc))

    def _load_llama_bg(
        self,
        host_id: str,
        llama_cfg: dict[str, Any],
        model_entry: dict[str, Any],
    ) -> None:
        model_id = str(model_entry["id"])
        runner = str(llama_cfg.get("runner_script") or "").strip()
        py_exe = str(llama_cfg.get("python_exe") or "").strip() or sys.executable
        default_args = [str(a) for a in (llama_cfg.get("default_args") or [])]
        if model_entry.get("category") == "embeddings" and "--embeddings" not in default_args:
            default_args.append("--embeddings")
        target_arg = str(model_entry.get("query") or model_entry.get("stem") or model_id)
        argv = [py_exe, runner, target_arg, *default_args]
        try:
            subprocess.Popen(argv, **_detached_popen_kwargs())
        except Exception as exc:
            self._set_op_state(host_id, "llama_server", model_id, "error", str(exc))

    def toggle_model(
        self,
        host_id: str,
        backend: str,
        model_id: str,
        action: str,
        force_swap: bool = False,
        confirm_paseo: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        norm_action = str(action or "").strip().lower()
        norm_backend = str(backend or "").strip().lower()
        model_id_clean = str(model_id or "").strip()

        if norm_action not in ("on", "off"):
            return 400, {"error": f"Invalid action: {action}"}
        if norm_backend not in ("ollama", "llama_server"):
            return 400, {"error": f"Invalid backend: {backend}"}
        if not model_id_clean:
            return 400, {"error": "Missing model_id"}

        host_cfg = self._get_host_cfg(host_id)
        if host_cfg is None:
            return 404, {"error": f"Unknown host: {host_id}"}

        is_local = bool(host_cfg.get("is_local", False))
        with self._host_lock(host_id):
            ollama_cfg = host_cfg.get("ollama") or {}
            llama_cfg = host_cfg.get("llama_server") or {}

            if norm_backend == "ollama":
                if not isinstance(ollama_cfg, dict) or not ollama_cfg.get("enabled"):
                    return 400, {"error": f"Ollama backend is not enabled on {host_id}"}
                base_url = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
                ollama_info = self._discover_ollama(host_cfg)

                if norm_action == "on" and not ollama_info["online"]:
                    if not is_local and ollama_cfg.get("auto_start_on_load") and host_cfg.get("ssh_target"):
                        service = str(host_cfg.get("ollama_service") or "ollama.service")
                        ok, msg = self._ssh_systemctl(str(host_cfg["ssh_target"]), "start", service)
                        if not ok:
                            return 502, {"error": f"Failed to auto-start remote Ollama: {msg}"}
                        if not self._wait_for_ollama(base_url, timeout=8.0):
                            return 502, {"error": "Remote Ollama started but API did not become reachable"}
                        ollama_info = self._discover_ollama(host_cfg)
                    else:
                        return 503, {"error": f"Ollama daemon on {host_id} is offline"}

                llama_info = self._discover_llama_server(host_cfg)
                target_entry = next((m for m in ollama_info["models"] if m["id"] == model_id_clean), None)
                if target_entry is None:
                    return 404, {"error": f"Unknown Ollama model on {host_id}: {model_id_clean}", "code": "unknown_model"}
            else:
                if not isinstance(llama_cfg, dict) or not llama_cfg.get("enabled"):
                    return 400, {"error": f"llama_server backend is not enabled on {host_id}"}
                ollama_info = self._discover_ollama(host_cfg)
                llama_info = self._discover_llama_server(host_cfg)
                target_entry = next(
                    (
                        m
                        for m in llama_info["models"]
                        if m["id"] == model_id_clean or m.get("stem") == model_id_clean
                    ),
                    None,
                )
                if target_entry is None:
                    return 404, {"error": f"Unknown llama_server model on {host_id}: {model_id_clean}", "code": "unknown_model"}
                model_id_clean = str(target_entry["id"])

            if norm_action == "off":
                if target_entry.get("paseo_active") and not confirm_paseo:
                    return 409, {
                        "code": "paseo_active",
                        "warning": "This model backs an active local AI lane. Confirm stop?",
                        "requires_confirm": True,
                        "host_id": host_id,
                        "backend": norm_backend,
                        "model_id": model_id_clean,
                    }

                self._set_op_state(host_id, norm_backend, model_id_clean, "stopping")
                if norm_backend == "ollama":
                    base_url = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
                    ok, err = self._unload_ollama_model(base_url, model_id_clean)
                    self._clear_op_state(host_id, norm_backend, model_id_clean)
                    if not ok:
                        return 502, {"error": f"Failed to unload {model_id_clean}: {err}"}
                    return 200, {
                        "status": "unloaded",
                        "host_id": host_id,
                        "backend": "ollama",
                        "model_id": model_id_clean,
                    }

                stopped, pids = self._stop_llama_server(llama_cfg)
                self._clear_op_state(host_id, norm_backend, model_id_clean)
                return 200, {
                    "status": "unloaded",
                    "host_id": host_id,
                    "backend": "llama_server",
                    "model_id": model_id_clean,
                    "stopped_pids": pids,
                    "llama_stopped": stopped,
                }

            if is_local:
                active_game = prep_keepawake.detect_active_game()
                if active_game:
                    return 409, {
                        "error": f"Game Mode active ({active_game}); refusing to start local model",
                        "code": "game_active",
                        "game": active_game,
                    }

            if target_entry.get("loaded"):
                return 200, {
                    "status": "loaded",
                    "already_loaded": True,
                    "host_id": host_id,
                    "backend": norm_backend,
                    "model_id": model_id_clean,
                }

            if norm_backend == "llama_server" and not str(llama_cfg.get("runner_script") or "").strip():
                return 400, {"error": "llama_server runner_script is not configured"}

            conflicting: list[dict[str, Any]] = []
            for m in ollama_info["models"]:
                if m.get("loaded") and not (norm_backend == "ollama" and m["id"] == model_id_clean):
                    conflicting.append({"backend": "ollama", "model_id": m["id"], "vram_gb": m.get("vram_gb", 0.0)})
            for m in llama_info["models"]:
                if m.get("loaded") and not (norm_backend == "llama_server" and m["id"] == model_id_clean):
                    conflicting.append({"backend": "llama_server", "model_id": m["id"], "vram_gb": m.get("vram_gb", 0.0)})

            if conflicting and not force_swap:
                vram = self._get_host_vram(host_cfg)
                names = ", ".join(c["model_id"] for c in conflicting)
                return 409, {
                    "code": "vram_conflict",
                    "warning": f"Another model is already loaded on {host_cfg.get('label') or host_id}: {names}",
                    "conflicting_models": conflicting,
                    "free_vram_mb": vram.get("free_mb"),
                    "can_swap": True,
                }

            if conflicting and force_swap:
                ollama_base = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
                for c in conflicting:
                    if c["backend"] == "ollama":
                        self._unload_ollama_model(ollama_base, c["model_id"])
                    elif c["backend"] == "llama_server":
                        self._stop_llama_server(llama_cfg)

            self._set_op_state(host_id, norm_backend, model_id_clean, "loading")
            if norm_backend == "ollama":
                base_url = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
                t = threading.Thread(
                    target=self._load_ollama_bg,
                    args=(host_id, base_url, model_id_clean),
                    daemon=True,
                )
                t.start()
            else:
                t = threading.Thread(
                    target=self._load_llama_bg,
                    args=(host_id, dict(llama_cfg), dict(target_entry)),
                    daemon=True,
                )
                t.start()

            return 202, {
                "status": "loading",
                "host_id": host_id,
                "backend": norm_backend,
                "model_id": model_id_clean,
                "obs_warning": prep_keepawake.is_obs_running() if is_local else False,
            }

    def toggle_daemon(
        self,
        host_id: str,
        backend: str,
        action: str,
        confirm_paseo: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        norm_action = str(action or "").strip().lower()
        norm_backend = str(backend or "").strip().lower()
        if norm_action not in ("on", "off"):
            return 400, {"error": f"Invalid action: {action}"}
        if norm_backend not in ("ollama", "llama_server"):
            return 400, {"error": f"Invalid backend: {backend}"}

        host_cfg = self._get_host_cfg(host_id)
        if host_cfg is None:
            return 404, {"error": f"Unknown host: {host_id}"}

        is_local = bool(host_cfg.get("is_local", False))
        with self._host_lock(host_id):
            if norm_backend == "llama_server":
                llama_cfg = host_cfg.get("llama_server") or {}
                if norm_action == "off":
                    llama_info = self._discover_llama_server(host_cfg)
                    if any(m.get("paseo_active") for m in llama_info["models"]) and not confirm_paseo:
                        return 409, {
                            "code": "paseo_active",
                            "warning": "llama-server backs an active local AI lane. Confirm stop?",
                            "requires_confirm": True,
                        }
                    stopped, pids = self._stop_llama_server(llama_cfg)
                    return 200, {
                        "status": "stopped",
                        "host_id": host_id,
                        "backend": "llama_server",
                        "daemon_stopped": stopped,
                        "stopped_pids": pids,
                    }
                return 400, {"error": "Select a model to start llama_server"}

            ollama_cfg = host_cfg.get("ollama") or {}
            if not isinstance(ollama_cfg, dict) or not ollama_cfg.get("enabled"):
                return 400, {"error": f"Ollama backend is not enabled on {host_id}"}

            base_url = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
            service = str(host_cfg.get("ollama_service") or "ollama.service")

            if norm_action == "on":
                if is_local:
                    active_game = prep_keepawake.detect_active_game()
                    if active_game:
                        return 409, {
                            "error": f"Game Mode active ({active_game}); refusing to start local Ollama",
                            "code": "game_active",
                            "game": active_game,
                        }
                    start_cmd = ollama_cfg.get("start_command")
                    if isinstance(start_cmd, list) and start_cmd:
                        argv = [str(a) for a in start_cmd]
                    else:
                        argv = ["ollama.exe", "serve"] if sys.platform.startswith("win") else ["ollama", "serve"]
                    try:
                        proc = subprocess.Popen(argv, **_detached_popen_kwargs())
                    except OSError as exc:
                        return 500, {"error": f"Failed to start local Ollama: {exc}"}
                    return 200, {
                        "status": "started",
                        "host_id": host_id,
                        "backend": "ollama",
                        "pid": proc.pid,
                        "daemon_running": True,
                    }

                ssh_target = str(host_cfg.get("ssh_target") or "").strip()
                if not ssh_target:
                    return 400, {"error": f"No ssh_target configured for {host_id}"}
                ok, msg = self._ssh_systemctl(ssh_target, "start", service)
                if not ok:
                    return 502, {"error": f"Failed to start {service} on {host_id}: {msg}"}
                return 200, {
                    "status": "started",
                    "host_id": host_id,
                    "backend": "ollama",
                    "service": service,
                    "daemon_running": True,
                }

            ollama_info = self._discover_ollama(host_cfg)
            loaded_models = [m for m in ollama_info["models"] if m.get("loaded")]
            if any(m.get("paseo_active") for m in loaded_models) and not confirm_paseo:
                return 409, {
                    "code": "paseo_active",
                    "warning": "Ollama backs an active local AI lane. Confirm stop?",
                    "requires_confirm": True,
                }

            unloaded: list[str] = []
            for m in loaded_models:
                ok, _ = self._unload_ollama_model(base_url, m["id"])
                if ok:
                    unloaded.append(m["id"])

            if is_local:
                pnames = ollama_cfg.get("process_names")
                if not isinstance(pnames, list) or not pnames:
                    pnames = (
                        ["ollama.exe", "ollama app.exe", "ollama_llama_server.exe"]
                        if sys.platform.startswith("win")
                        else ["ollama"]
                    )
                stopped_procs = prep_keepawake._stop_processes_by_name([str(p) for p in pnames])
                return 200, {
                    "status": "stopped",
                    "host_id": host_id,
                    "backend": "ollama",
                    "models_unloaded": True,
                    "unloaded_models": unloaded,
                    "stopped_processes": stopped_procs,
                    "daemon_stopped": True,
                }

            ssh_target = str(host_cfg.get("ssh_target") or "").strip()
            daemon_stopped = False
            note = ""
            if ssh_target:
                ok, msg = self._ssh_systemctl(ssh_target, "stop", service)
                daemon_stopped = ok
                if not ok:
                    note = f"Models unloaded; systemctl stop unavailable ({msg[:120]})"
            else:
                note = "Models unloaded; no ssh_target configured to stop service"

            return 200, {
                "status": "stopped" if daemon_stopped else "models_unloaded",
                "host_id": host_id,
                "backend": "ollama",
                "models_unloaded": True,
                "unloaded_models": unloaded,
                "daemon_stopped": daemon_stopped,
                "note": note,
            }

    def unload_all_host(self, host_id: str, include_llama: bool = True) -> dict[str, Any]:
        host_cfg = self._get_host_cfg(host_id)
        if host_cfg is None:
            return {
                "host_id": host_id,
                "unloaded_models": [],
                "llama_stopped": False,
                "stopped_pids": [],
                "errors": [f"Unknown host: {host_id}"],
            }

        unloaded_models: list[str] = []
        stopped_pids: list[int] = []
        llama_stopped = False
        errors: list[str] = []

        with self._host_lock(host_id):
            ollama_cfg = host_cfg.get("ollama") or {}
            if isinstance(ollama_cfg, dict) and ollama_cfg.get("enabled"):
                ollama_info = self._discover_ollama(host_cfg)
                base_url = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
                for m in ollama_info["models"]:
                    if m.get("loaded"):
                        ok, err = self._unload_ollama_model(base_url, m["id"])
                        if ok:
                            unloaded_models.append(m["id"])
                        else:
                            errors.append(f"ollama unload {m['id']}: {err}")

            llama_cfg = host_cfg.get("llama_server") or {}
            if include_llama and isinstance(llama_cfg, dict) and llama_cfg.get("enabled"):
                llama_stopped, stopped_pids = self._stop_llama_server(llama_cfg)

        return {
            "host_id": host_id,
            "unloaded_models": unloaded_models,
            "llama_stopped": llama_stopped,
            "stopped_pids": stopped_pids,
            "errors": errors,
        }
