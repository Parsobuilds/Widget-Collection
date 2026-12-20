# Desktop Widget Mechanics Contract

Every shipped and future widget in `WidgetCollection` shares a single PySide6 mechanics layer in [`widget_core/`](../widget_core/__init__.py). This ensures consistent right-click menus, resizing, dragging, settings presentation, unknown-config-key survival, and coordination with the Windows global desktop layout lock (`_shared/desktop_layout_lock.py` and `_shared/widget_move_mode.py`).

## 1. Adding a Future Widget

1. **Import `widget_core` cleanly from source and frozen builds**
   - When not running from PyInstaller (`not getattr(sys, "frozen", False)`), insert the repository root (`Path(__file__).resolve().parents[...]`) onto `sys.path`.
   - Keep zero top-level Windows-only imports (`wmi`, `pythoncom`, `winreg`, `win32api`, `win32con`, `win32gui`, `win32com`, `win32cred`).

2. **Use `widget_core.config` for persistence**
   - Store per-widget settings in `app_data_dir("<AppName>") / "config.json"`.
   - Always load with `load_json_config(path, defaults)` (`utf-8-sig`) and save atomically with `save_json_config(path, data, preserve_disk_unknown=True)` so unknown or future JSON keys survive upgrades.
   - Use `read_background_config()` / `save_background_config(updates)` for the shared `DesktopWidgets/widget_background.json` file (legacy `LegacyWidgets` path is read-only on Windows and disabled on Linux).
   - Wrap single-instance mutex/socket names with `instance_key(base_key)` so isolated launcher tests never collide with your live widgets.

3. **Register the widget via `widget_core.registry`**
   - Create a `WidgetSpec` with a unique `widget_id`, `display_name`, concrete `window_title` (at least 3 characters whenever `python.exe` or `pythonw.exe` is in `process_names`), `process_names`, `config_path`, `min_size`, and `max_size`.
   - Call `register_widget(spec)` on startup (skipped during `--selftest`).
   - **Important `PINNED` semantics:** Leave `pinned_restart=False` for normal top-level widgets (To-Do, Weather Summary, `SampleNoteWidget`). Set `pinned_restart=True` **only** for Windows `WorkerW`-pinned click-through widgets that also specify `executable_name` and `supports_desktop_pin=True` (Usage Monitor, Desktop Monitor). Never add To-Do Widget to `widget_move_mode.PINNED`.

4. **Adopt canonical right-click & tray menus (`widget_core.menu`)**
   - Build menus with `build_widget_menu(MenuSpec(...), parent=self)`.
   - Canonical relative order verified by `widget_core.contract.validate_menu_contract`:
     1. Optional widget-specific primary actions (`top_actions`)
     2. `Settings...`
     3. `Lock Position` / `Move Widget` (checkable, local card lock)
     4. Optional `placement_actions` (`Always On Top`, `Snap to Screen Corner (Ctrl+F12)`, `Drag on Desktop`)
     5. `Rearrange Desktop Layout (Ctrl+Alt+L)`
     6. `Global Layout Lock` submenu (`Save & Lock Desktop Layout`, `Unlock Desktop Layout`, read-only honest status)
     7. `Opacity` submenu (preserves each widget's own opacity scale and format)
     8. `Background & Blur` submenu
     9. Optional `extra_actions`
     10. `Start with Windows` (Windows) / `Start when I sign in` (Linux)
     11. `Quit`
   - Open the menu via `popup_card_menu(menu, event.globalPos())` on right-click **anywhere on the card content**, both locked and unlocked (preserving text-input context menus such as `QLineEdit` and specialized row menus such as Desktop Monitor's disk menu).

5. **Use `widget_core.geometry` for resizing, dragging, and multi-display placement**
   - Use `EdgeMargins` (with `exclude_right_band` if a scrollbar sits near an edge), `hit_test_edges`, `cursor_for_edges`, `resize_rect_logical`, `resize_rect_physical`, and `clamp_to_screens`.
   - For normal top-level cards (To-Do, Weather, Linux cards), use `CardInteractionController`, which handles 8-direction resize, hover cursors, mouse grab/release, Wayland `startSystemMove()`, edit leases, and geometry sync.
   - For Windows `WorkerW`-pinned click-through cards, use `widget_core.mouse_hook.DesktopCardHook` (hover-armed `WH_MOUSE_LL`). It supports right-click context menus while locked, passes `custom_right_click` through first (Desktop Monitor disk rows), never intercepts clicks outside the card or over foreign windows, and steps aside whenever a Qt popup menu is open.

6. **Use `widget_core.settings_shell`**
   - Build Settings dialogs with `WidgetSettingsShell`, `AppearanceSection` (tracks only changed keys in `widget_background.json`), and `BehaviorLayoutSection` (local lock, placement, autostart, and honest global layout lock status/controls).

7. **Coordinate with the Global Desktop Layout Lock (`widget_core.layout_lock`)**
   - **Local `locked`** controls click-through and direct drag/resize on that single card.
   - **Global Layout Lock** (`desktop_layout_lock.py`) manages desktop icons, displays, and all registered widget positions across monitor topologies (desk, desk + headset, etc.).
   - During unlocked or pinned drag/resize, acquire a temporary edit lease (`begin_local_edit(key)`) so the background lock daemon skips that widget without interrupting other widgets or icons. On completion, synchronize native physical screen geometry (`sync_widget_geometry(key, *native_window_rect(widget))`) **first**, then release the lease (`end_local_edit(key)`).
   - When the controller or `profiles.json` is absent (for example in an isolated profile or on Linux), `LayoutLockClient.status()` honestly reports `available=False, locked=False, enforcing=False` and disables global lock actions. When a profile exists with `locked=True` but the daemon is stopped, `enforcing` is `False` and the UI explicitly reports `"Not enforcing — daemon stopped (saved preference: Locked)"` while keeping `Unlock` available.

8. **Wire packaging and tests**
   - Add any new widget entry points or helper modules to `installer/DesktopWidgets.spec` and `installer/linux/DesktopWidgets-linux.spec` (including `str(ROOT)` in `pathex` and `WIDGET_CORE_HIDDEN` in `hiddenimports`).
   - Run `widget_core.contract` checks in unit tests, including negative tests for missing/misordered menu items, invalid `WidgetSpec` registrations, unsafe `pythonw.exe` empty titles, invalid `pinned_restart`, and dropped unknown config keys.

## 2. Quick Start: Scaffold a New Widget

Generate a complete, runnable, `widget_core`-compliant widget folder (with frosted card, canonical menu, 8-direction resize/drag, settings dialog, OS autostart, `--selftest`, and contract tests) in one command:

```cmd
python scripts\new_widget.py "My Weather Widget"
```

## 3. Reference Example & Weather Widget

- Minimal reference example: [`widget_core/examples/sample_widget.py`](../widget_core/examples/sample_widget.py) (`SampleNoteWidget`, window title `"Sample Future Widget"`).
- Adopted Weather Summary widget: [`weather_widget/weather_widget.py`](../weather_widget/weather_widget.py) and stdlib fetcher [`weather_widget/weather_summarizer.py`](../weather_widget/weather_summarizer.py) (editable location/coordinates, auto-refresh interval, optional local Ollama summary with automatic plain-English fallback, tray icon, and `--selftest`). The superseded patch note lives in [`docs/patches/README.md`](patches/README.md).

## 4. Platform Caveats

- **Linux Wayland:** Compositors prohibit apps from self-positioning windows or moving other apps' windows. `CardInteractionController` delegates drags to `QWindow.startSystemMove()`, corner snapping is unavailable, and the Windows `desktop_layout_lock.py` controller honestly reports unavailable on Linux.
- **No `WorkerW` pinning on Linux:** Usage Monitor and Desktop Monitor run as normal frameless translucent cards on Linux with full drag and 8-direction resize, plus card right-click and gear access for desktops without a system tray.
