"""Client for coordinating widgets with the Windows desktop layout lock controller.

Distinct from each widget's local ``locked`` (click-through / position lock) flag:
this client talks to ``desktop_layout_lock.py`` (via ``controller.json``,
``DESKTOP_LAYOUT_LOCK_DIR``, or source-tree sibling fallback) and never falsely
claims the desktop is globally locked when the controller is absent.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import interprocess_file_lock, is_windows

LOCK_DIR_ENV = "DESKTOP_LAYOUT_LOCK_DIR"
MUTEX_NAME = "Local\\TomDesktopLayoutLock"
SYNCHRONIZE = 0x00100000
STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


@dataclass(frozen=True)
class GlobalLockStatus:
    """Honest status snapshot of the external desktop layout lock controller."""

    available: bool
    running: bool
    locked: bool
    profile_exists: bool
    controller_dir: str
    reason: str
    saved_locked: bool | None = None

    def __post_init__(self) -> None:
        if self.saved_locked is None:
            object.__setattr__(self, "saved_locked", bool(self.locked))

    @property
    def enforcing(self) -> bool:
        """True only when the controller is available, running, and saved locked."""
        return bool(self.available and self.running and self.saved_locked)

    def summary_text(self) -> str:
        if not self.available:
            return f"Global layout lock: Unavailable ({self.reason})"
        if not self.profile_exists:
            return "Global layout lock: Not configured (no saved layout profile yet)"
        if self.running:
            if self.saved_locked:
                return "Global layout lock: Active (Locked)"
            return "Global layout lock: Unlocked (daemon running)"
        pref = "Locked" if self.saved_locked else "Unlocked"
        return f"Global layout lock: Not enforcing — daemon stopped (saved preference: {pref})"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _probe_daemon_mutex() -> bool:
    if not is_windows():
        return False
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenMutexW.restype = wintypes.HANDLE
        kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenMutexW(SYNCHRONIZE, False, MUTEX_NAME)
        if handle:
            kernel32.CloseHandle(handle)
            return True
        return False
    except (OSError, AttributeError):
        return False


def _is_pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if is_windows():
        try:
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except (OSError, AttributeError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _current_topology_key() -> str | None:
    """Compute the monitor topology key via the controller script if available."""
    return None


class LayoutLockClient:
    """Discovers and coordinates with ``desktop_layout_lock.py``."""

    def __init__(
        self,
        controller_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
    ) -> None:
        self._explicit_controller_dir = Path(controller_dir) if controller_dir is not None else None
        self._explicit_data_dir = Path(data_dir) if data_dir is not None else None

    def _data_dir(self) -> Path | None:
        if self._explicit_data_dir is not None:
            return self._explicit_data_dir
        if LOCK_DIR_ENV in os.environ:
            raw = os.environ[LOCK_DIR_ENV].strip()
            return Path(raw) if raw else None
        if not is_windows():
            return None
        appdata = os.environ.get("APPDATA", "").strip()
        if not appdata:
            return None
        return Path(appdata) / "DesktopLayoutLock"

    def _controller_info(self) -> dict[str, Any] | None:
        data_dir = self._data_dir()
        if data_dir is None:
            return None
        return _read_json(data_dir / "controller.json")

    def _resolve_controller_script(self) -> tuple[Path | None, str | None, str]:
        """Return ``(script_path, pythonw_path, reason_if_missing)``."""
        if not is_windows() and self._explicit_controller_dir is None:
            return None, None, "Windows desktop lock only"

        if self._explicit_controller_dir is not None:
            script = self._explicit_controller_dir / "desktop_layout_lock.py"
            if script.is_file():
                return script, self._pick_pythonw(None), ""
            return None, None, "controller script not found"

        # Empty DESKTOP_LAYOUT_LOCK_DIR explicitly signals controller absence.
        if LOCK_DIR_ENV in os.environ and not os.environ[LOCK_DIR_ENV].strip():
            return None, None, "disabled by environment"

        info = self._controller_info()
        if info:
            script_str = str(info.get("script") or "").strip()
            ctrl_dir_str = str(info.get("controller_dir") or "").strip()
            script = Path(script_str) if script_str else (Path(ctrl_dir_str) / "desktop_layout_lock.py" if ctrl_dir_str else None)
            if script and script.is_file():
                return script, self._pick_pythonw(info), ""

        data_dir = self._data_dir()
        if data_dir is None:
            return None, None, "controller not configured"

        # Source-tree sibling discovery only when a profile or running daemon exists.
        profile_exists = (data_dir / "profiles.json").is_file()
        daemon_up = _probe_daemon_mutex()
        if profile_exists or daemon_up:
            candidate = Path(__file__).resolve().parents[2] / "_shared" / "desktop_layout_lock.py"
            if candidate.is_file():
                return candidate, self._pick_pythonw(None), ""

        if not profile_exists:
            return None, None, "no controller profile found"
        return None, None, "controller script not found"

    @staticmethod
    def _pick_pythonw(info: dict[str, Any] | None) -> str:
        if info:
            for key in ("pythonw", "python"):
                raw = str(info.get(key) or "").strip()
                if raw and Path(raw).is_file():
                    return raw
        exe = Path(sys.executable)
        if not getattr(sys, "frozen", False):
            cand = exe.with_name("pythonw.exe")
            if cand.is_file():
                return str(cand)
            return str(exe)
        import shutil

        for name in ("pythonw.exe", "python.exe", "pythonw", "python"):
            found = shutil.which(name)
            if found:
                return found
        return ""

    def _profiles_path(self) -> Path | None:
        data_dir = self._data_dir()
        return (data_dir / "profiles.json") if data_dir is not None else None

    def _active_edits_path(self) -> Path | None:
        data_dir = self._data_dir()
        return (data_dir / "active_edits.json") if data_dir is not None else None

    def status(self) -> GlobalLockStatus:
        """Return honest status without assuming lock is enabled when absent."""
        script, _py, reason = self._resolve_controller_script()
        profile_path = self._profiles_path()
        profile_exists = bool(profile_path and profile_path.is_file())
        running = _probe_daemon_mutex()

        if script is None:
            return GlobalLockStatus(
                available=False,
                running=False,
                locked=False,
                profile_exists=profile_exists,
                controller_dir="",
                reason=reason or "controller not found",
            )

        locked = False
        if profile_exists and profile_path is not None:
            store = _read_json(profile_path)
            if store is not None:
                locked = bool(store.get("locked", False))
        elif not profile_exists:
            return GlobalLockStatus(
                available=True,
                running=running,
                locked=False,
                profile_exists=False,
                controller_dir=str(script.parent),
                reason="no saved layout profile yet",
            )

        return GlobalLockStatus(
            available=True,
            running=running,
            locked=bool(running and locked),
            profile_exists=profile_exists,
            controller_dir=str(script.parent),
            reason="" if profile_exists else "no saved layout profile yet",
            saved_locked=locked,
        )

    def begin_local_edit(self, widget_key: str, ttl_seconds: float = 60.0) -> bool:
        """Register a temporary edit lease so background lock skips this widget."""
        edits_path = self._active_edits_path()
        if edits_path is None:
            return False
        data_dir = self._data_dir()
        if data_dir is None or (not data_dir.exists() and not (self._resolve_controller_script()[0])):
            return False
        try:
            with interprocess_file_lock(edits_path):
                leases = _read_json(edits_path) or {}
                now = time.time()
                # Prune stale/dead leases while writing ours.
                cleaned: dict[str, Any] = {}
                for k, entry in leases.items():
                    if not isinstance(entry, dict):
                        continue
                    try:
                        exp = float(entry.get("expires", 0))
                    except (TypeError, ValueError):
                        continue
                    pid = entry.get("pid")
                    if exp > now and isinstance(pid, int) and _is_pid_alive(pid):
                        cleaned[k] = entry
                cleaned[widget_key.strip().lower()] = {
                    "pid": os.getpid(),
                    "expires": now + max(1.0, float(ttl_seconds)),
                }
                _atomic_write_json(edits_path, cleaned)
            return True
        except OSError:
            return False

    def end_local_edit(self, widget_key: str) -> bool:
        """Release an edit lease if held."""
        edits_path = self._active_edits_path()
        if edits_path is None or not edits_path.is_file():
            return False
        norm = widget_key.strip().lower()
        try:
            with interprocess_file_lock(edits_path):
                leases = _read_json(edits_path)
                if not leases:
                    return False
                remaining = {k: v for k, v in leases.items() if k.strip().lower() != norm}
                if len(remaining) == len(leases):
                    return False
                _atomic_write_json(edits_path, remaining)
            return True
        except OSError:
            return False

    def sync_widget_geometry(
        self,
        widget_key: str,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> bool:
        """Update this widget's saved spot in the controller's profile if present."""
        script, py, _reason = self._resolve_controller_script()
        profile_path = self._profiles_path()
        if script is None or profile_path is None or not profile_path.is_file():
            return False
        if not py:
            return False
        # Run headless CLI helper (python.exe preferred if pythonw is selected, no window).
        runner = Path(py)
        py_cli = runner.with_name("python.exe")
        exe = str(py_cli if py_cli.is_file() else runner)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if is_windows() else 0
        try:
            proc = subprocess.run(
                [exe, str(script), "update-widget", widget_key, str(int(x)), str(int(y)), str(int(width)), str(int(height))],
                cwd=str(script.parent),
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=flags,
                check=False,
            )
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def open_rearrange(self) -> bool:
        """Launch ``desktop_layout_lock.py toggle`` (move mode) if available."""
        script, py, _reason = self._resolve_controller_script()
        if script is None or not py:
            return False
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if is_windows() else 0
        try:
            subprocess.Popen(
                [py, str(script), "toggle"],
                cwd=str(script.parent),
                env=dict(os.environ),
                creationflags=flags,
            )
            return True
        except OSError:
            return False

    def set_global_locked(self, locked: bool) -> bool:
        """Save & lock via controller CLI, or unlock profiles.json atomically."""
        script, py, _reason = self._resolve_controller_script()
        profile_path = self._profiles_path()
        if script is None or profile_path is None:
            return False
        if locked:
            if not py:
                return False
            runner = Path(py)
            py_cli = runner.with_name("python.exe")
            exe = str(py_cli if py_cli.is_file() else runner)
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if is_windows() else 0
            try:
                proc = subprocess.run(
                    [exe, str(script), "save"],
                    cwd=str(script.parent),
                    env=dict(os.environ),
                    capture_output=True,
                    text=True,
                    timeout=15,
                    creationflags=flags,
                    check=False,
                )
                return proc.returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False
        if not profile_path.is_file():
            return False
        try:
            with interprocess_file_lock(profile_path):
                store = _read_json(profile_path)
                if store is None:
                    return False
                store["locked"] = False
                _atomic_write_json(profile_path, store)
            return True
        except OSError:
            return False
