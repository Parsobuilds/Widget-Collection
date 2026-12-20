# -*- mode: python ; coding: utf-8 -*-
"""Linux freeze: three GUI binaries share one Qt runtime in one folder.

Mirrors installer/DesktopWidgets.spec but has no CpuTempHelper (psutil reads the
temperatures), no win32 imports and no .ico/version resources.
"""
from pathlib import Path

# SPECPATH is installer/linux, so the project root is two levels up.
ROOT = Path(SPECPATH).parents[1]
BUILD = ROOT / "build"

# keyring finds the Secret Service (gnome-keyring) through these pure-Python modules.
KEYRING_LINUX = ["keyring.backends.SecretService", "keyring.backends.kwallet",
                 "keyring.backends.libsecret", "secretstorage", "jeepney",
                 "jeepney.io.blocking"]

WIDGET_CORE_HIDDEN = [
    "widget_core",
    "widget_core.config",
    "widget_core.geometry",
    "widget_core.layout_lock",
    "widget_core.menu",
    "widget_core.mouse_hook",
    "widget_core.registry",
    "widget_core.settings_shell",
    "widget_core.contract",
]


def widget(name, directory, script, hidden, datas, extra_pathex=()):
    source = ROOT / directory
    analysis = Analysis(
        [str(source / script)], pathex=[str(source), str(ROOT), *extra_pathex],
        binaries=[], datas=datas, hiddenimports=hidden,
        hookspath=[], runtime_hooks=[], excludes=["tkinter", "unittest"],
        noarchive=False,
    )
    executable = EXE(
        PYZ(analysis.pure), analysis.scripts, [], exclude_binaries=True,
        name=name, console=False, debug=False, strip=False, upx=False,
    )
    return analysis, executable


todo_source = ROOT / "todo-widget" / "app"
todo, todo_exe = widget(
    "TodoWidget", "todo-widget/app", "todo_widget.py",
    ["glass_theme", "paths", "todo_manager", "goals_manager", "goals_tab",
     "snap_widgets", "setup_startup", "todo_settings_dialog"] + WIDGET_CORE_HIDDEN,
    [(str(todo_source / "todo_icon.png"), "."),
     (str(todo_source / "todo" / "To Do List.txt"), "todo")],
)
usage, usage_exe = widget(
    "UsageMonitor", "usage-monitor", "usage_monitor.py",
    ["provider_config", "secrets_store", "settings_window", "cache", "models",
     "providers", "providers.base", "providers.registry", "providers._t3db",
     "providers.claude_code", "providers.codex", "providers.antigravity",
     "providers.nanogpt", "providers.nanogpt_sub", "providers.openrouter", "providers.deepseek",
     "providers.google_ai_studio_t3", "providers.custom_json",
     "providers.manual_budget"] + KEYRING_LINUX + WIDGET_CORE_HIDDEN,
    [],
)
monitor, monitor_exe = widget(
    "DesktopMonitor", "desktop-monitor", "desktop_monitor.py",
    ["settings_dialog", "disk_alert", "psutil", "pynvml", "PIL.Image",
     "PIL.ImageDraw", "PIL.ImageFilter", "PIL.ImageEnhance"] + WIDGET_CORE_HIDDEN,
    [],
)
companion_source = ROOT / "mobile-companion"
companion, companion_exe = widget(
    "CompanionServer", "mobile-companion", "sync_server.py",
    ["flask", "werkzeug", "jinja2", "markupsafe", "itsdangerous", "click",
     "blinker", "segno", "psutil", "pynvml", "todo_manager", "goals_manager",
     "provider_config", "secrets_store", "cache", "models", "usage_monitor",
     "providers", "providers.base", "providers.registry", "providers._t3db",
     "providers.claude_code", "providers.codex", "providers.antigravity",
     "providers.nanogpt", "providers.nanogpt_sub", "providers.openrouter", "providers.deepseek",
     "providers.google_ai_studio_t3", "providers.custom_json", "providers.manual_budget"]
    + KEYRING_LINUX + WIDGET_CORE_HIDDEN,
    [(str(companion_source / "www"), "mobile_www")],
    extra_pathex=(str(ROOT / "todo-widget" / "app"), str(ROOT / "usage-monitor")),
)
# Each EXE keeps its own PYZ. COLLECT deduplicates the shared binaries into one _internal.
gui = COLLECT(
    todo_exe, usage_exe, monitor_exe, companion_exe,
    todo.binaries, todo.datas, usage.binaries, usage.datas,
    monitor.binaries, monitor.datas, companion.binaries, companion.datas,
    strip=False, upx=False, name="DesktopWidgets",
)
