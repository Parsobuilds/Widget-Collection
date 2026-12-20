"""Shared configuration, data-path, and atomic JSON helpers.

All paths are resolved at call time so isolated test profiles (APPDATA,
XDG_CONFIG_HOME) work cleanly without module reload tricks. Unknown keys in
JSON files are always preserved on load and save.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

_HELD_LOCKS = threading.local()

SUITE_DIR_NAME = "DesktopWidgets"
LEGACY_DIR_NAME = "LegacyWidgets"
INSTANCE_SUFFIX_ENV = "DESKTOP_WIDGETS_INSTANCE_SUFFIX"

DEFAULT_BG_CONFIG: dict[str, Any] = {
    "image_path": "",
    "blur_radius": 6.0,
    "tint_opacity": 0.35,
    "brightness": 0.85,
    "saturation": 0.90,
    "fit_mode": "per_widget",
}


def is_windows() -> bool:
    """True on Windows (checked dynamically for cross-platform tests)."""
    return sys.platform.startswith("win")


def is_linux() -> bool:
    """True on Linux (checked dynamically for cross-platform tests)."""
    return sys.platform.startswith("linux")


def config_root() -> Path:
    """Root folder holding ``DesktopWidgets`` (APPDATA on Windows, XDG on Linux)."""
    if is_windows():
        appdata = os.environ.get("APPDATA", "").strip()
        return Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg and os.path.isabs(xdg):
        return Path(xdg)
    home = os.environ.get("HOME", "").strip()
    base = Path(home) if home else Path.home()
    return base / ".config"


def suite_data_dir(create: bool = True) -> Path:
    """Return ``<config_root>/DesktopWidgets``, optionally creating it."""
    folder = config_root() / SUITE_DIR_NAME
    if create:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return folder


def app_data_dir(app_name: str, create: bool = True) -> Path:
    """Return ``<suite_data_dir>/<app_name>``, optionally creating it."""
    folder = suite_data_dir(create=create) / app_name
    if create:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return folder


def shared_background_path() -> Path:
    """Path of the shared ``widget_background.json`` written by all widgets."""
    return suite_data_dir(create=False) / "widget_background.json"


def legacy_background_path() -> Path | None:
    """Read-only legacy background path on Windows (None on Linux)."""
    if not is_windows():
        return None
    return config_root() / LEGACY_DIR_NAME / "widget_background.json"


def instance_key(base_key: str) -> str:
    """Return ``base_key`` or a suffixed key during isolated launcher verification.

    Normal launches leave ``DESKTOP_WIDGETS_INSTANCE_SUFFIX`` unset so the key
    is completely unchanged.
    """
    suffix = os.environ.get(INSTANCE_SUFFIX_ENV, "").strip()
    if not suffix:
        return base_key
    safe = "".join(ch for ch in suffix if ch.isascii() and (ch.isalnum() or ch in "-_"))
    return f"{base_key}.{safe}" if safe else base_key


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def load_json_config(path: str | Path, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load a JSON object preserving every unknown key on disk.

    Reads with ``utf-8-sig`` so PowerShell 5.1 BOM files load cleanly.
    """
    merged = copy.deepcopy(defaults) if defaults else {}
    target = Path(path)
    raw = _read_json_dict(target)
    if raw is not None:
        merged.update(raw)
    return merged


@contextmanager
def interprocess_file_lock(path: str | Path, timeout: float = 5.0) -> Iterator[None]:
    """Cross-platform advisory lock (reentrant per thread) using ``<path>.lock``."""
    raw_abs = os.path.abspath(str(path))
    if raw_abs.startswith("\\\\?\\"):
        raw_abs = raw_abs[4:]
    target = Path(raw_abs)
    lock_path = target.with_name(f"{target.name}.lock")
    lock_key = os.path.normcase(str(lock_path))
    held: dict[str, int] = getattr(_HELD_LOCKS, "counts", {})
    if not hasattr(_HELD_LOCKS, "counts"):
        _HELD_LOCKS.counts = held
    if held.get(lock_key, 0) > 0:
        held[lock_key] += 1
        try:
            yield
        finally:
            held[lock_key] -= 1
            if held[lock_key] <= 0:
                held.pop(lock_key, None)
        return

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    acquired = False
    deadline = time.monotonic() + max(0.1, float(timeout))
    try:
        if is_windows():
            import msvcrt

            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for lock {lock_path}")
                    time.sleep(0.01)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for lock {lock_path}")
                    time.sleep(0.01)
        held[lock_key] = 1
        yield
    finally:
        held.pop(lock_key, None)
        if acquired:
            try:
                if is_windows():
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def save_json_config(
    path: str | Path,
    data: dict[str, Any],
    *,
    preserve_disk_unknown: bool = False,
) -> None:
    """Atomically write a JSON dictionary via a unique sibling ``.tmp`` file.

    When ``preserve_disk_unknown`` is True, any keys currently on disk that are
    missing from ``data`` are kept rather than silently discarded.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with interprocess_file_lock(target):
        payload: dict[str, Any] = {}
        if preserve_disk_unknown:
            existing = _read_json_dict(target)
            if existing is not None:
                payload.update(existing)
        payload.update(data)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass


def merge_save_json(path: str | Path, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge ``updates`` into the existing JSON file atomically and return result."""
    target = Path(path)
    with interprocess_file_lock(target):
        data = load_json_config(target)
        data.update(updates)
        save_json_config(target, data)
    return data


def read_background_config(
    config_path: str | Path | None = None,
    legacy_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read the shared background JSON ({} when missing or unreadable)."""
    explicit = config_path is not None
    primary = Path(config_path) if explicit else shared_background_path()
    legacy = (
        Path(legacy_path)
        if legacy_path is not None
        else (None if explicit else legacy_background_path())
    )
    for candidate in (primary, legacy):
        if candidate is None or not candidate.is_file():
            continue
        raw = _read_json_dict(candidate)
        return raw if raw is not None else {}
    return {}


def save_background_config(
    updates: dict[str, Any],
    config_path: str | Path | None = None,
    legacy_path: str | Path | None = None,
) -> dict[str, Any]:
    """Merge ``updates`` into the shared background file (never edits legacy)."""
    explicit = config_path is not None
    target = Path(config_path) if explicit else shared_background_path()
    with interprocess_file_lock(target):
        current = read_background_config(
            config_path=target,
            legacy_path=legacy_path if explicit else legacy_background_path(),
        )
        data = dict(DEFAULT_BG_CONFIG)
        data.update(current)
        data.update(updates)
        save_json_config(target, data)
    return data


def _linux_autostart_file(entry_name: str) -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg and os.path.isabs(xdg) else (Path(os.environ.get("HOME", "").strip() or Path.home()) / ".config")
    safe = "".join(ch for ch in entry_name if ch.isascii() and (ch.isalnum() or ch in "-_."))
    return base / "autostart" / f"{safe or 'desktop-widget'}.desktop"


def get_os_autostart(entry_name: str) -> bool:
    """Return True when the widget has an OS login autostart entry."""
    if is_windows():
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_READ,
            ) as key:
                val, _kind = winreg.QueryValueEx(key, entry_name)
                return bool(val)
        except OSError:
            return False
    return _linux_autostart_file(entry_name).is_file()


def set_os_autostart(entry_name: str, command: str, enabled: bool) -> bool:
    """Add or remove the OS login autostart entry; return True on success."""
    if is_windows():
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                if enabled:
                    winreg.SetValueEx(key, entry_name, 0, winreg.REG_SZ, command)
                else:
                    try:
                        winreg.DeleteValue(key, entry_name)
                    except FileNotFoundError:
                        pass
            return True
        except OSError:
            return False
    desktop_file = _linux_autostart_file(entry_name)
    try:
        if enabled:
            desktop_file.parent.mkdir(parents=True, exist_ok=True)
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                f"Name={entry_name}\n"
                f"Exec={command}\n"
                "Terminal=false\n"
                "X-GNOME-Autostart-enabled=true\n"
            )
            desktop_file.write_text(content, encoding="utf-8")
        elif desktop_file.is_file():
            desktop_file.unlink()
        return True
    except OSError:
        return False
