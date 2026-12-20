"""Registration contract for shipped and future desktop widgets."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import app_data_dir, interprocess_file_lock, save_json_config, suite_data_dir

GENERIC_INTERPRETERS = frozenset(
    {"python.exe", "pythonw.exe", "python", "python3", "pwsh.exe", "powershell.exe", "cmd.exe"}
)


@dataclass
class WidgetSpec:
    """Declarative metadata shared by widget_core and desktop_layout_lock."""

    widget_id: str
    display_name: str
    window_title: str
    process_names: list[str]
    config_path: str
    pinned_restart: bool = False
    executable_name: str | None = None
    min_size: tuple[int, int] = (260, 150)
    max_size: tuple[int, int] = (800, 1200)
    supports_always_on_top: bool = False
    supports_desktop_pin: bool = False
    supports_opacity: bool = True
    supports_autostart: bool = True
    supports_settings: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    def lock_key(self, process_name: str | None = None) -> str:
        """Canonical ``<process>|<lowercase title>`` key used by desktop_layout_lock."""
        proc = (process_name or (self.process_names[0] if self.process_names else "")).strip().lower()
        return f"{proc}|{self.window_title.strip().lower()}"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["min_size"] = list(self.min_size)
        data["max_size"] = list(self.max_size)
        data["process_names"] = [str(p).strip() for p in self.process_names if str(p).strip()]
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "WidgetSpec":
        min_s = raw.get("min_size") or [260, 150]
        max_s = raw.get("max_size") or [800, 1200]
        procs = raw.get("process_names") or []
        if isinstance(procs, str):
            procs = [procs]
        return cls(
            widget_id=str(raw.get("widget_id") or "").strip(),
            display_name=str(raw.get("display_name") or "").strip(),
            window_title=str(raw.get("window_title") or "").strip(),
            process_names=[str(p).strip() for p in procs if str(p).strip()],
            config_path=str(raw.get("config_path") or "").strip(),
            pinned_restart=bool(raw.get("pinned_restart", False)),
            executable_name=(str(raw["executable_name"]).strip() if raw.get("executable_name") else None),
            min_size=(int(min_s[0]), int(min_s[1])),
            max_size=(int(max_s[0]), int(max_s[1])),
            supports_always_on_top=bool(raw.get("supports_always_on_top", False)),
            supports_desktop_pin=bool(raw.get("supports_desktop_pin", False)),
            supports_opacity=bool(raw.get("supports_opacity", True)),
            supports_autostart=bool(raw.get("supports_autostart", True)),
            supports_settings=bool(raw.get("supports_settings", True)),
            extra=dict(raw.get("extra") or {}),
        )


def validate_widget_spec(spec: WidgetSpec) -> None:
    """Validate a WidgetSpec, raising ``ValueError`` if it violates the contract."""
    if not spec.widget_id or not spec.widget_id.strip():
        raise ValueError("widget_id must be a non-empty string.")
    if not spec.display_name or not spec.display_name.strip():
        raise ValueError("display_name must be a non-empty string.")
    title = (spec.window_title or "").strip()
    if not title:
        raise ValueError("window_title must be a non-empty string.")
    if not spec.process_names:
        raise ValueError("process_names must contain at least one executable name.")
    for proc in spec.process_names:
        norm = str(proc or "").strip().lower()
        if not norm:
            raise ValueError("process_names must not contain empty entries.")
        if norm in GENERIC_INTERPRETERS and len(title) < 3:
            raise ValueError(
                f"Generic process '{proc}' requires a concrete window_title (>= 3 chars)."
            )
    if not spec.config_path or not str(spec.config_path).strip():
        raise ValueError("config_path must be a non-empty path string.")
    if spec.min_size[0] <= 0 or spec.min_size[1] <= 0:
        raise ValueError("min_size dimensions must be positive.")
    if spec.min_size[0] > spec.max_size[0] or spec.min_size[1] > spec.max_size[1]:
        raise ValueError("min_size must not exceed max_size.")
    if spec.pinned_restart and not (spec.executable_name and spec.executable_name.strip()):
        raise ValueError("pinned_restart=True requires a non-empty executable_name.")
    if spec.pinned_restart and not spec.supports_desktop_pin:
        raise ValueError("pinned_restart=True requires supports_desktop_pin=True.")


def registry_file_path() -> Path:
    """Path to ``<suite_data_dir>/widget_registry.json``."""
    return suite_data_dir(create=False) / "widget_registry.json"


def _read_registry_raw(target: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict) and isinstance(raw.get("widgets"), list):
        return [item for item in raw["widgets"] if isinstance(item, dict)]
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    return []


def load_registry(path: str | Path | None = None) -> list[WidgetSpec]:
    """Load all valid WidgetSpec entries from ``widget_registry.json``."""
    target = Path(path) if path is not None else registry_file_path()
    specs: list[WidgetSpec] = []
    for entry in _read_registry_raw(target):
        try:
            spec = WidgetSpec.from_dict(entry)
            validate_widget_spec(spec)
            specs.append(spec)
        except (ValueError, TypeError, IndexError):
            continue
    return specs


def register_widget(spec: WidgetSpec, path: str | Path | None = None) -> Path:
    """Validate and atomically add/update ``spec`` in ``widget_registry.json``."""
    validate_widget_spec(spec)
    target = Path(path) if path is not None else registry_file_path()
    with interprocess_file_lock(target):
        existing = _read_registry_raw(target)
        kept = [item for item in existing if item.get("widget_id") != spec.widget_id]
        kept.append(spec.to_dict())
        payload: dict[str, Any] = {"version": 1, "widgets": kept}
        save_json_config(target, payload)
    return target


def unregister_widget(widget_id: str, path: str | Path | None = None) -> bool:
    """Remove ``widget_id`` from ``widget_registry.json``; return True if removed."""
    target = Path(path) if path is not None else registry_file_path()
    with interprocess_file_lock(target):
        if not target.is_file():
            return False
        existing = _read_registry_raw(target)
        kept = [item for item in existing if item.get("widget_id") != widget_id]
        if len(kept) == len(existing):
            return False
        save_json_config(target, {"version": 1, "widgets": kept})
    return True


def todo_widget_spec(config_path: str | Path | None = None) -> WidgetSpec:
    """Canonical spec for To-Do Widget (never pinned_restart=True)."""
    cfg = str(config_path or (app_data_dir("TodoWidget", create=False) / "widget_config.json"))
    return WidgetSpec(
        widget_id="todo_widget",
        display_name="To-Do Widget",
        window_title="To-Do Widget",
        process_names=["TodoWidget.exe", "pythonw.exe", "python.exe"],
        config_path=cfg,
        pinned_restart=False,
        executable_name="TodoWidget.exe",
        min_size=(320, 380),
        max_size=(750, 1100),
        supports_always_on_top=True,
        supports_desktop_pin=False,
        supports_opacity=True,
        supports_autostart=True,
        supports_settings=True,
    )


def usage_monitor_spec(config_path: str | Path | None = None) -> WidgetSpec:
    """Canonical spec for Usage Monitor (WorkerW-pinned on Windows)."""
    cfg = str(config_path or (app_data_dir("UsageMonitor", create=False) / "widget_state.json"))
    return WidgetSpec(
        widget_id="usage_monitor",
        display_name="Usage Monitor",
        window_title="Usage Monitor",
        process_names=["UsageMonitor.exe", "pythonw.exe", "python.exe"],
        config_path=cfg,
        pinned_restart=True,
        executable_name="UsageMonitor.exe",
        min_size=(280, 380),
        max_size=(640, 1100),
        supports_always_on_top=False,
        supports_desktop_pin=True,
        supports_opacity=True,
        supports_autostart=True,
        supports_settings=True,
    )


def desktop_monitor_spec(config_path: str | Path | None = None) -> WidgetSpec:
    """Canonical spec for Desktop Monitor (WorkerW-pinned on Windows)."""
    cfg = str(config_path or (app_data_dir("DesktopMonitor", create=False) / "config.json"))
    return WidgetSpec(
        widget_id="desktop_monitor",
        display_name="Desktop Monitor",
        window_title="Desktop Monitor",
        process_names=["DesktopMonitor.exe", "pythonw.exe", "python.exe"],
        config_path=cfg,
        pinned_restart=True,
        executable_name="DesktopMonitor.exe",
        min_size=(280, 320),
        max_size=(700, 1400),
        supports_always_on_top=False,
        supports_desktop_pin=True,
        supports_opacity=True,
        supports_autostart=True,
        supports_settings=True,
    )


def weather_summary_spec(config_path: str | Path | None = None) -> WidgetSpec:
    """Canonical spec for the Weather Summary widget (non-pinned)."""
    cfg = str(config_path or (app_data_dir("WeatherSummary", create=False) / "config.json"))
    return WidgetSpec(
        widget_id="weather_summary",
        display_name="Weather Summary",
        window_title="Weather Summary",
        process_names=["pythonw.exe", "python.exe", "WeatherSummary.exe"],
        config_path=cfg,
        pinned_restart=False,
        executable_name="WeatherSummary.exe",
        min_size=(260, 150),
        max_size=(700, 600),
        supports_always_on_top=True,
        supports_desktop_pin=False,
        supports_opacity=True,
        supports_autostart=True,
        supports_settings=True,
    )
