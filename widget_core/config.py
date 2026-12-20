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
from pathlib import Path
from typing import Any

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


def save_json_config(
    path: str | Path,
    data: dict[str, Any],
    *,
    preserve_disk_unknown: bool = False,
) -> None:
    """Atomically write a JSON dictionary via a sibling ``.tmp`` file.

    When ``preserve_disk_unknown`` is True, any keys currently on disk that are
    missing from ``data`` are kept rather than silently discarded.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {}
    if preserve_disk_unknown:
        existing = _read_json_dict(target)
        if existing is not None:
            payload.update(existing)
    payload.update(data)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def merge_save_json(path: str | Path, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge ``updates`` into the existing JSON file atomically and return result."""
    data = load_json_config(path)
    data.update(updates)
    save_json_config(path, data)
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
    current = read_background_config(
        config_path=target,
        legacy_path=legacy_path if explicit else legacy_background_path(),
    )
    data = dict(DEFAULT_BG_CONFIG)
    data.update(current)
    data.update(updates)
    save_json_config(target, data)
    return data
