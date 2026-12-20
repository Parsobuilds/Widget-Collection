"""Shared PySide6 desktop widget mechanics for Desktop Widgets.

Provides consistent configuration handling (preserving unknown keys),
8-direction edge/corner resizing and dragging, widget registration,
global desktop layout lock coordination, canonical right-click/tray menus,
hover-armed Windows click-through mouse hook, shared dark settings shell,
and contract validation helpers.
"""

from __future__ import annotations

__version__ = "1.0.0"

from .config import (
    DEFAULT_BG_CONFIG,
    app_data_dir,
    instance_key,
    legacy_background_path,
    load_json_config,
    merge_save_json,
    read_background_config,
    save_background_config,
    save_json_config,
    shared_background_path,
    suite_data_dir,
)
from .geometry import (
    CardInteractionController,
    EdgeMargins,
    clamp_to_screens,
    cursor_for_edges,
    hit_test_edges,
    resize_rect_logical,
    resize_rect_physical,
)
from .layout_lock import GlobalLockStatus, LayoutLockClient
from .menu import (
    BLUR_PRESETS,
    CANONICAL_COMMON_ORDER,
    MENU_STYLE,
    MenuHandles,
    MenuSpec,
    build_widget_menu,
    popup_card_menu,
)
from .mouse_hook import DesktopCardHook
from .registry import (
    WidgetSpec,
    desktop_monitor_spec,
    load_registry,
    register_widget,
    registry_file_path,
    todo_widget_spec,
    unregister_widget,
    usage_monitor_spec,
    validate_widget_spec,
    weather_summary_spec,
)
from .settings_shell import (
    SETTINGS_STYLE,
    AppearanceSection,
    BehaviorLayoutSection,
    WidgetSettingsShell,
)

__all__ = [
    "__version__",
    "AppearanceSection",
    "BLUR_PRESETS",
    "BehaviorLayoutSection",
    "CANONICAL_COMMON_ORDER",
    "CardInteractionController",
    "DEFAULT_BG_CONFIG",
    "DesktopCardHook",
    "EdgeMargins",
    "GlobalLockStatus",
    "LayoutLockClient",
    "MENU_STYLE",
    "MenuHandles",
    "MenuSpec",
    "SETTINGS_STYLE",
    "WidgetSettingsShell",
    "WidgetSpec",
    "app_data_dir",
    "build_widget_menu",
    "clamp_to_screens",
    "cursor_for_edges",
    "desktop_monitor_spec",
    "hit_test_edges",
    "instance_key",
    "legacy_background_path",
    "load_json_config",
    "load_registry",
    "merge_save_json",
    "popup_card_menu",
    "read_background_config",
    "register_widget",
    "registry_file_path",
    "resize_rect_logical",
    "resize_rect_physical",
    "save_background_config",
    "save_json_config",
    "shared_background_path",
    "suite_data_dir",
    "todo_widget_spec",
    "unregister_widget",
    "usage_monitor_spec",
    "validate_widget_spec",
    "weather_summary_spec",
]
