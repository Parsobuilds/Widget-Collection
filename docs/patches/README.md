# Weather Summary Unified Patch

## Why a Patch?

`weather_widget/` in `C:\AI_Work\WidgetCollection\` is an untracked prototype folder. To keep that pre-existing untracked folder completely untouched while still delivering a tested, contract-compliant `widget_core` integration, the upgrade is delivered as a standard unified diff (`weather_widget_unified.patch`) rather than modifying or tracking `weather_widget/` directly.

## Applying & Reverting

Run from the repository root (`C:\AI_Work\WidgetCollection`) once ownership/Git state for `weather_widget/` is ready:

### Check the patch first
```cmd
git apply --check docs\patches\weather_widget_unified.patch
```

### Apply
```cmd
git apply docs\patches\weather_widget_unified.patch
```
(Or with GNU `patch`: `patch -p1 < docs/patches/weather_widget_unified.patch`)

### Revert
```cmd
git apply -R docs\patches\weather_widget_unified.patch
```
(Or with GNU `patch`: `patch -R -p1 < docs/patches/weather_widget_unified.patch`)

## Contract Checklist (Verified by `widget_core/tests/test_weather_patch.py`)

- **Original untouched**: SHA-256 hashes of `C:\AI_Work\WidgetCollection\weather_widget\*` are verified unchanged before and after testing.
- **Window & Refresh**: Keeps `"Weather Summary"` title, `APP_DIR`, `WEATHER_SCRIPT`, `Refresh` button, and safe `update_weather()` subprocess execution with non-crashing error fallback.
- **Config persistence**: Uses `widget_core.config` (`app_data_dir("WeatherSummary") / "config.json"`, `load_json_config`, `save_json_config(..., preserve_disk_unknown=True)`, `read_background_config`, `save_background_config`) so unknown keys, opacity, `locked`, `always_on_top`, geometry, and `autostart` survive restarts.
- **Multi-monitor geometry**: Replaces hardcoded `setFixedSize(320, 150)` and `move(-5234, 1996)` with `MIN_SIZE = (260, 150)`, `MAX_SIZE = (700, 600)`, and `widget_core.geometry.clamp_to_screens` (preserving valid negative monitor coordinates and falling back to the primary screen when offscreen).
- **8-direction resize & drag**: Uses `CardInteractionController` with `EdgeMargins(left=12, right=12, top=12, bottom=12, corner_grip=20)`, hover cursors, mouse grab/release, debounced geometry save, and `LayoutLockClient` edit lease + geometry sync on commit and re-lock.
- **Canonical menu & right-click**: Uses `build_widget_menu` (`Refresh weather now`, `Settings...`, `Lock Position`, `Move Widget`, `Always On Top`, `Rearrange Desktop Layout (Ctrl+Alt+L)`, `Global Layout Lock`, `Opacity` `(40, 60, 75, 90, 100)`, `Background & Blur`, autostart toggle, `Quit`) and opens anywhere on the card via `popup_card_menu` when both locked and unlocked.
- **Settings shell**: `build_settings_dialog()` and `open_settings()` use `WidgetSettingsShell` (`Weather`, `Appearance`, and `Layout & Startup` tabs) and report honest unavailable lock status when no controller is running.
- **Registry & Layout Lock**: Registers `weather_summary_spec(self.config_path)` (`pinned_restart=False`) unless `register=False`, matching `desktop_layout_lock.widget_key("pythonw.exe", "Weather Summary")`.
