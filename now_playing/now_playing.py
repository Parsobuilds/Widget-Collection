"""Now Playing: a 468x72 VLC-powered local-music desktop card built on widget_core.

Audio safety: the widget never starts playback by itself. Launch, folder loads and
"Play default folder" all leave the player paused until the Play button is pressed.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import math
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parent
if not getattr(sys, "frozen", False):
    for cand in (str(REPO_ROOT), str(APP_DIR)):
        if cand not in sys.path:
            sys.path.insert(0, cand)

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import QTimer, Qt

from widget_core.appearance import CardSurface
from widget_core.config import (
    app_data_dir,
    get_os_autostart,
    instance_key,
    load_json_config,
    read_background_config,
    save_background_config,
    save_json_config,
    set_os_autostart,
)
from widget_core.geometry import (
    CardInteractionController,
    EdgeMargins,
    clamp_to_screens,
    native_window_rect,
)
from widget_core.layout_lock import LayoutLockClient
from widget_core.menu import (
    MenuActionDef,
    MenuSpec,
    build_widget_menu,
    popup_card_menu,
)
from widget_core.registry import WidgetSpec, register_widget
from widget_core.settings_shell import (
    AppearanceSection,
    BehaviorLayoutSection,
    WidgetSettingsShell,
    pictures_dir,
)

import art
import ipc
import library
import loudness
from backend import PlayerBackend, VlcBackend

WINDOW_TITLE = "Now Playing Widget"
DISPLAY_NAME = "Now Playing"
WIDGET_ID = "now_playing"
APP_NAME = "NowPlaying"
AUTOSTART_ENTRY = "DesktopWidgets.NowPlaying"
SINGLE_INSTANCE_BASE = "DesktopWidgets.NowPlaying.SingleInstance"

# Visible card and the transparent margin that holds its glow. The card surface
# (frosted shared background, tint, rust glow, rim) is widget_core.appearance's,
# the same as Desktop Monitor and Usage Monitor. The margin stays 6 px, not their
# 7 px: it keeps the snapped layout, and only the faintest 0.5 px of glow is cut.
CARD_W, CARD_H = 468, 72
CARD_INSET = (6, 6, 6, 6)  # left, top, right, bottom
WIN_W = CARD_W + CARD_INSET[0] + CARD_INSET[2]
WIN_H = CARD_H + CARD_INSET[1] + CARD_INSET[3]
MIN_SIZE = (WIN_W, WIN_H)
MAX_SIZE = (WIN_W, WIN_H)

POLL_MS = 250
SURFACE_CHECK_MS = 1500  # how often to look for a new shared background or wallpaper
POSITION_SAVE_MS = 5000
PREV_RESTART_MS = 3000
STALL_S = 8.0  # Play pressed but libvlc never reached Playing: treat the file as unplayable
SEEK_STEP_MS = 10_000
VOLUME_STEP = 5
VOLUME_FLASH_S = 1.5
IPC_COMMAND_TIMEOUT_S = 2.5

LOOP_LABELS: tuple[tuple[str, str], ...] = (
    ("off", "Loop: Off"),
    ("folder", "Loop: Folder"),
    ("track", "Loop: Track"),
)

TOOLTIPS: dict[str, str] = {
    "prev": "Restart (press again: previous)",
    "back10": "Back 10 s",
    "play": "Play",
    "pause": "Pause",
    "fwd10": "Forward 10 s",
    "next": "Next track",
    "folder": "Choose music folder",
    "cta": "Choose music folder",
    "progress": "Click or drag to seek",
}

# Palette (from the approved mockup).
C_RUST = "#E0662B"
C_RUST_HOVER = "#EA7238"
C_TEXT = "#E8ECF2"
C_MUTED = "#8A93A6"
C_SEP = "#5C6578"
C_ELAPSED = "#AEB8CC"
C_TRACK = "#1E2331"
C_FILL_PAUSED = "#A9542C"
C_THUMB = "#F08048"
C_THUMB_PAUSED = "#C06E44"
C_DIVIDER = "#242938"
C_DOT = {"playing": "#2DD488", "paused": "#E09F3E", "idle": "#586174"}

DEFAULT_CONFIG: dict[str, Any] = {
    "x": -480,
    "y": 712,
    "w": WIN_W,
    "h": WIN_H,
    "locked": False,
    "opacity": 100,
    "autostart": False,
    "folder": "",
    "default_folder": "",
    "track": "",
    "position_s": 0.0,
    "volume": 80,
    "normalize_volume": True,
    "target_lufs": loudness.DEFAULT_TARGET_LUFS,
    "shuffle": False,
    "loop_mode": "off",
}


def widget_spec(config_path: str | Path | None = None) -> WidgetSpec:
    cfg = str(config_path or (app_data_dir(APP_NAME, create=False) / "config.json"))
    return WidgetSpec(
        widget_id=WIDGET_ID,
        display_name=DISPLAY_NAME,
        window_title=WINDOW_TITLE,
        process_names=["pythonw.exe", "python.exe", "NowPlaying.exe"],
        config_path=cfg,
        pinned_restart=False,
        executable_name="NowPlaying.exe",
        min_size=MIN_SIZE,
        max_size=MAX_SIZE,
        supports_always_on_top=False,
        supports_desktop_pin=False,
        supports_opacity=True,
        supports_autostart=True,
        supports_settings=True,
        extra={"card_inset": list(CARD_INSET)},
    )


def format_time(ms: int) -> str:
    total = max(0, int(ms) // 1000)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def seek_ms_for_x(x: float, bar_left: float, bar_width: float, length_ms: int) -> int:
    """Map a click x-coordinate on the progress bar to a clamped position in ms."""
    if bar_width <= 0 or length_ms <= 0:
        return 0
    ratio = (x - bar_left) / bar_width
    ratio = max(0.0, min(1.0, ratio))
    return int(round(ratio * length_ms))


def clamp_volume(value: int) -> int:
    return max(0, min(100, int(value)))


def default_backend_factory(volume: int) -> PlayerBackend:
    return VlcBackend(initial_volume=volume)


def _acquire_single_instance(server_name: str) -> Any:
    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    probe = QLocalSocket()
    probe.connectToServer(server_name)
    if probe.waitForConnected(150):
        probe.disconnectFromServer()
        return None
    QLocalServer.removeServer(server_name)
    server = QLocalServer()
    if not server.listen(server_name):
        return None
    return server


class _ScanSignals(QtCore.QObject):
    finished = QtCore.Signal(int, str, list)


class _LoudnessSignals(QtCore.QObject):
    measured = QtCore.Signal(str, float)


class _CommandSignals(QtCore.QObject):
    command_received = QtCore.Signal(object, object)


def _qimage_to_png_bytes(image: QtGui.QImage) -> bytes | None:
    if image.isNull():
        return None
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    ok = image.save(buf, "PNG")
    buf.close()
    if not ok:
        return None
    data = bytes(buf.data())
    return data if data else None


def _require_int_param(payload: dict[str, Any], key: str) -> int:
    if key not in payload:
        raise ipc.IpcCommandError(f"Missing required field: {key}")
    val = payload[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ipc.IpcCommandError(f"Field {key} must be a number")
    if isinstance(val, float) and not math.isfinite(val):
        raise ipc.IpcCommandError(f"Field {key} must be finite")
    return int(round(val))


def _require_float_param(payload: dict[str, Any], key: str) -> float:
    if key not in payload:
        raise ipc.IpcCommandError(f"Missing required field: {key}")
    val = payload[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ipc.IpcCommandError(f"Field {key} must be a number")
    num = float(val)
    if not math.isfinite(num):
        raise ipc.IpcCommandError(f"Field {key} must be finite")
    return num


def _require_bool_param(payload: dict[str, Any], key: str) -> bool:
    if key not in payload:
        raise ipc.IpcCommandError(f"Missing required field: {key}")
    val = payload[key]
    if not isinstance(val, bool):
        raise ipc.IpcCommandError(f"Field {key} must be a boolean")
    return val


# Win32 constants for keeping the card on the desktop layer (same as Gemma/Mic Switch).
_HWND_BOTTOM = 1
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_WM_WINDOWPOSCHANGING = 0x0046


class NowPlayingWidget(QtWidgets.QWidget):
    """Frameless 468x72 now-playing card with VLC playback controls."""

    def __init__(
        self,
        config_path: str | Path | None = None,
        *,
        layout_lock: LayoutLockClient | None = None,
        register: bool = True,
        backend_factory: Callable[[int], PlayerBackend] | None = None,
        async_scan: bool = True,
        restore: bool = True,
        loudness_measurer: Callable[[str], loudness.LoudnessMeasurement | None] | None = None,
        async_loudness: bool | None = None,
        enable_ipc: bool = True,
    ) -> None:
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.config_path = Path(config_path) if config_path else (app_data_dir(APP_NAME) / "config.json")
        self.layout_lock = layout_lock or LayoutLockClient()
        self.spec = widget_spec(self.config_path)
        self.config = load_json_config(self.config_path, DEFAULT_CONFIG)
        if self.config.get("loop_mode") not in library.LOOP_MODES:
            self.config["loop_mode"] = "off"
        self.config["volume"] = clamp_volume(self.config.get("volume", 80))
        self.config["normalize_volume"] = bool(self.config.get("normalize_volume", True))
        self.config["target_lufs"] = loudness.clamp_target_lufs(
            self.config.get("target_lufs", loudness.DEFAULT_TARGET_LUFS)
        )
        self._async_scan = async_scan
        self._async_loudness = (
            (async_scan or loudness_measurer is not None)
            if async_loudness is None
            else bool(async_loudness)
        )
        self._scan_cache_path = self.config_path.parent / "scan_cache.json"
        self._loudness_cache_path = self.config_path.parent / "loudness_cache.json"
        self._ipc_path = self.config_path.parent / "ipc.json"
        self._ipc_art: ipc.ArtPayload | None = None
        self._ipc_server: ipc.NowPlayingIpcServer | None = None
        self._loudness_cache = loudness.LoudnessCache(self._loudness_cache_path)
        self._ffmpeg_available = loudness_measurer is not None or (loudness.find_ffmpeg() is not None)

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setFixedSize(WIN_W, WIN_H)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnBottomHint
        )
        self._apply_opacity()
        self._place_from_config()

        # Player state
        factory = backend_factory or default_backend_factory
        self.backend: PlayerBackend = factory(int(self.config["volume"]))
        self.backend.volume = int(self.config["volume"])
        self.playlist = library.PlaylistController(
            shuffle=bool(self.config.get("shuffle", False)),
            loop_mode=str(self.config.get("loop_mode", "off")),
        )
        self.track_info: library.TrackInfo | None = None
        self.playing = False
        self.scanning = False
        self.load_failed = False
        self._error_paths: set[str] = set()
        self._saw_playing = False
        self._play_started_at = 0.0
        self._scan_token = 0
        self._scan_signals = _ScanSignals()
        self._scan_signals.finished.connect(self._on_scan_finished)
        self._loudness_signals = _LoudnessSignals()
        self._loudness_signals.measured.connect(self._on_loudness_measured)
        self._command_signals = _CommandSignals(self)
        self._command_signals.command_received.connect(
            self._handle_ipc_command,
            Qt.ConnectionType.QueuedConnection,
        )
        self._loudness_scanner = loudness.LoudnessScanner(
            self._loudness_cache,
            self._emit_loudness_measured,
            measurer=loudness_measurer,
            target_lufs=float(self.config["target_lufs"]),
        )
        self._pending_restore: tuple[str, float] | None = None
        self._art_pixmap = art.load_art_pixmap("empty", "", size=52, radius=6.0)
        self._volume_flash_until = 0.0
        self._hover: str = ""
        self._pressed: str = ""
        self._seeking = False
        self._last_pos_ms = -1
        self._regions: dict[str, QtCore.QRectF] = {}

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self.save_config)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(POLL_MS)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start()

        self._position_timer = QTimer(self)
        self._position_timer.setInterval(POSITION_SAVE_MS)
        self._position_timer.timeout.connect(self._save_position)
        self._position_timer.start()

        # The shared card surface; a change to the shared background repaints the card.
        self.surface = CardSurface(inset=CARD_INSET[0])
        self.surface.refresh()
        self._surface_timer = QTimer(self)
        self._surface_timer.setInterval(SURFACE_CHECK_MS)
        self._surface_timer.timeout.connect(self._check_surface)
        self._surface_timer.start()

        self.interaction = CardInteractionController(
            self,
            is_locked=lambda: bool(self.config.get("locked", False)),
            min_size=MIN_SIZE,
            max_size=MAX_SIZE,
            margins=EdgeMargins(left=0, right=0, top=0, bottom=0, corner_grip=0),
            on_geometry_changed=lambda *_a: self._save_timer.start(),
            on_geometry_committed=self._on_geometry_committed,
            layout_lock=self.layout_lock,
            widget_key_fn=self._lock_key,
        )

        top_actions: list[MenuActionDef] = [
            MenuActionDef(
                "Shuffle",
                self.set_shuffle,
                checkable=True,
                is_checked=lambda: bool(self.config.get("shuffle", False)),
                tag="shuffle",
            ),
        ]
        for mode, label in LOOP_LABELS:
            top_actions.append(
                MenuActionDef(
                    label,
                    (lambda _checked=False, m=mode: self.set_loop_mode(m)),
                    checkable=True,
                    is_checked=(lambda m=mode: self.config.get("loop_mode") == m),
                    tag=f"loop_{mode}",
                )
            )
        top_actions.extend(
            [
                MenuActionDef("Choose folder...", self.choose_folder, tag="choose_folder"),
                MenuActionDef(
                    "Play default folder",
                    self.play_default_folder,
                    is_enabled=lambda: bool(self.config.get("default_folder")),
                    tag="play_default",
                ),
                MenuActionDef(
                    "Set current folder as default",
                    self.set_current_as_default,
                    is_enabled=lambda: bool(self.config.get("folder")),
                    tag="set_default",
                ),
                MenuActionDef("Choose default folder...", self.choose_default_folder, tag="choose_default"),
            ]
        )

        self.menu_handles = build_widget_menu(
            MenuSpec(
                is_locked=lambda: bool(self.config.get("locked", False)),
                set_locked=self.set_locked,
                on_settings=self.open_settings,
                opacity_presets=(40, 60, 75, 90, 100),
                get_opacity_percent=lambda: int(self.config.get("opacity", 100)),
                set_opacity_percent=self.set_opacity_percent,
                on_set_blur=lambda r: save_background_config({"blur_radius": float(r)}),
                on_choose_bg=self._choose_background,
                on_reset_bg=lambda: save_background_config({"image_path": ""}),
                get_autostart=self._get_autostart,
                set_autostart=self._set_autostart,
                layout_lock=self.layout_lock,
                on_quit=self._quit_app,
                top_actions=tuple(top_actions),
            ),
            parent=self,
        )
        self.context_menu = self.menu_handles.menu
        self._install_volume_slider()
        self.menu_handles.sync()

        self._compute_regions()
        if register:
            register_widget(self.spec)
        if restore:
            self._restore_session()
        if enable_ipc:
            try:
                self._ipc_server = ipc.NowPlayingIpcServer(
                    self._ipc_path,
                    self._dispatch_ipc_command,
                    initial_state=self.state_snapshot(),
                    initial_art=self._ipc_art,
                )
                self._ipc_server.start()
            except Exception:
                self._ipc_server = None

    # ------------------------------------------------------------------ setup
    def _place_from_config(self) -> None:
        screens = [
            (
                s.availableGeometry().x(),
                s.availableGeometry().y(),
                s.availableGeometry().width(),
                s.availableGeometry().height(),
            )
            for s in QtGui.QGuiApplication.screens()
        ]
        fallback = screens[0] if screens else (0, 0, 1920, 1080)
        x, y = clamp_to_screens(
            int(self.config.get("x", DEFAULT_CONFIG["x"])),
            int(self.config.get("y", DEFAULT_CONFIG["y"])),
            WIN_W,
            WIN_H,
            screens,
            fallback_rect=fallback,
        )
        self.setGeometry(x, y, WIN_W, WIN_H)

    def _apply_opacity(self) -> None:
        pct = max(20, min(100, int(self.config.get("opacity", 100))))
        self.setWindowOpacity(pct / 100.0)

    def _lock_key(self) -> str:
        proc = Path(sys.executable).name if getattr(sys, "executable", "") else ""
        if proc.lower() in {p.lower() for p in self.spec.process_names}:
            return self.spec.lock_key(proc)
        return self.spec.lock_key()

    def _autostart_command(self) -> str:
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}"'
        exe = Path(sys.executable)
        if exe.name.lower() == "python.exe":
            windowless = exe.with_name("pythonw.exe")
            if windowless.is_file():
                exe = windowless
        return f'"{exe}" "{Path(__file__).resolve()}"'

    def _get_autostart(self) -> bool:
        return get_os_autostart(AUTOSTART_ENTRY)

    def _set_autostart(self, enabled: bool) -> None:
        if set_os_autostart(AUTOSTART_ENTRY, self._autostart_command(), bool(enabled)):
            self.config["autostart"] = bool(enabled)
            self.save_config()

    # ------------------------------------------------------------ persistence
    def save_config(self) -> None:
        self.config["x"] = self.x()
        self.config["y"] = self.y()
        self.config["w"] = WIN_W
        self.config["h"] = WIN_H
        save_json_config(self.config_path, self.config, preserve_disk_unknown=True)

    def _save_position(self) -> None:
        if self.track_info is None:
            return
        pos_s = round(self.backend.get_time() / 1000.0, 1)
        if pos_s != self.config.get("position_s") or self.config.get("track") != self.track_info.path:
            self.config["track"] = self.track_info.path
            self.config["position_s"] = pos_s
            self.save_config()

    def _on_geometry_committed(self, _x: int, _y: int, _w: int, _h: int) -> None:
        self._save_timer.stop()
        self.save_config()
        nx, ny, nw, nh = native_window_rect(self)
        self.layout_lock.sync_widget_geometry(self._lock_key(), nx, ny, nw, nh)

    # --------------------------------------------------------------- settings
    def set_locked(self, locked: bool) -> None:
        self.config["locked"] = bool(locked)
        if locked:
            self.interaction.cancel()
        self.save_config()
        nx, ny, nw, nh = native_window_rect(self)
        self.layout_lock.sync_widget_geometry(self._lock_key(), nx, ny, nw, nh)
        self.update()

    def set_opacity_percent(self, percent: int) -> None:
        self.config["opacity"] = max(20, min(100, int(percent)))
        self._apply_opacity()
        self.save_config()

    def _install_volume_slider(self) -> None:
        """Add a 'Volume' slider row to the menu, just above Settings...

        The QWidgetAction has no text, so widget_core's canonical label order is unchanged.
        """
        row = QtWidgets.QWidget()
        row.setObjectName("volumeRow")
        lay = QtWidgets.QHBoxLayout(row)
        lay.setContentsMargins(12, 4, 12, 4)
        lay.setSpacing(8)
        name = QtWidgets.QLabel("Volume")
        slider = QtWidgets.QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setSingleStep(VOLUME_STEP)
        slider.setPageStep(10)
        slider.setFixedWidth(120)
        slider.setToolTip("Playback volume")
        value = QtWidgets.QLabel()
        value.setFixedWidth(34)
        value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.setStyleSheet(
            "QWidget#volumeRow { background: transparent; }"
            "QLabel { color: #F4F7FB; background: transparent; }"
            "QSlider::groove:horizontal { height: 4px; background: #1E2331; border-radius: 2px; }"
            "QSlider::sub-page:horizontal { background: #E0662B; border-radius: 2px; }"
            "QSlider::handle:horizontal { background: #F08048; border: 1px solid #101218;"
            " width: 12px; margin: -5px 0; border-radius: 6px; }"
        )
        lay.addWidget(name)
        lay.addWidget(slider, 1)
        lay.addWidget(value)

        def _sync() -> None:
            vol = int(self.config.get("volume", 80))
            slider.blockSignals(True)
            slider.setValue(vol)
            slider.blockSignals(False)
            value.setText(f"{vol}%")

        def _changed(v: int) -> None:
            self.set_volume(v)
            value.setText(f"{int(self.config.get('volume', 80))}%")

        slider.valueChanged.connect(_changed)
        self.context_menu.aboutToShow.connect(_sync)
        _sync()
        action = QtWidgets.QWidgetAction(self.context_menu)
        action.setDefaultWidget(row)
        anchor = self.menu_handles.settings
        if anchor is not None:
            self.context_menu.insertAction(anchor, action)
            self.context_menu.insertSeparator(action)
        else:
            self.context_menu.addAction(action)
        self.volume_action = action
        self.volume_slider = slider

    def set_shuffle(self, enabled: bool) -> None:
        self.config["shuffle"] = bool(enabled)
        self.playlist.set_shuffle(bool(enabled))
        self.save_config()
        self.menu_handles.sync()
        self._publish_ipc_state()

    def set_loop_mode(self, mode: str) -> None:
        """Select exactly one loop mode; re-sync so the three items act as radio buttons."""
        if mode not in library.LOOP_MODES:
            return
        self.config["loop_mode"] = mode
        self.playlist.set_loop_mode(mode)
        self.save_config()
        self.menu_handles.sync()
        self._publish_ipc_state()

    def _choose_background(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            None,
            "Choose Widget Background Image",
            pictures_dir(),
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path and os.path.isfile(path):
            save_background_config({"image_path": path})

    def _pick_directory(self, title: str, start: str) -> str:
        # No parent: the card lives on the desktop layer, so a child dialog could open behind windows.
        start_dir = start if start and os.path.isdir(start) else str(Path.home() / "Music")
        return QtWidgets.QFileDialog.getExistingDirectory(None, title, start_dir) or ""

    def build_settings_dialog(self) -> WidgetSettingsShell:
        primary = QtWidgets.QWidget()
        primary.setObjectName("settingsPage")
        form = QtWidgets.QFormLayout(primary)

        def _folder_row(value: str, title: str) -> tuple[QtWidgets.QWidget, QtWidgets.QLineEdit]:
            row = QtWidgets.QWidget()
            lay = QtWidgets.QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            edit = QtWidgets.QLineEdit(value)
            btn = QtWidgets.QPushButton("Browse...")

            def _browse() -> None:
                picked = self._pick_directory(title, edit.text())
                if picked:
                    edit.setText(picked)

            btn.clicked.connect(_browse)
            lay.addWidget(edit, 1)
            lay.addWidget(btn)
            return row, edit

        folder_row, folder_edit = _folder_row(str(self.config.get("folder", "")), "Choose music folder")
        default_row, default_edit = _folder_row(
            str(self.config.get("default_folder", "")), "Choose default music folder"
        )
        form.addRow("Music folder", folder_row)
        form.addRow("Default folder", default_row)
        vol_row = QtWidgets.QWidget()
        vol_lay = QtWidgets.QHBoxLayout(vol_row)
        vol_lay.setContentsMargins(0, 0, 0, 0)
        vol_slider = QtWidgets.QSlider(Qt.Orientation.Horizontal)
        vol_slider.setRange(0, 100)
        vol_slider.setSingleStep(VOLUME_STEP)
        vol_slider.setValue(int(self.config.get("volume", 80)))
        vol_label = QtWidgets.QLabel(f"{vol_slider.value()}%")
        vol_label.setFixedWidth(40)
        vol_slider.valueChanged.connect(lambda v: vol_label.setText(f"{v}%"))
        vol_lay.addWidget(vol_slider, 1)
        vol_lay.addWidget(vol_label)
        form.addRow("Volume", vol_row)
        norm_check = QtWidgets.QCheckBox("Normalize track volume")
        norm_check.setToolTip("Keep tracks at a consistent loudness without compression")
        norm_check.setChecked(bool(self.config.get("normalize_volume", True)))
        form.addRow("Loudness", norm_check)
        target_row = QtWidgets.QWidget()
        target_lay = QtWidgets.QHBoxLayout(target_row)
        target_lay.setContentsMargins(0, 0, 0, 0)
        target_slider = QtWidgets.QSlider(Qt.Orientation.Horizontal)
        target_slider.setRange(int(loudness.MIN_TARGET_LUFS), int(loudness.MAX_TARGET_LUFS))
        target_slider.setSingleStep(1)
        target_slider.setValue(
            int(round(loudness.clamp_target_lufs(self.config.get("target_lufs", loudness.DEFAULT_TARGET_LUFS))))
        )
        target_tip = "Target playback loudness in LUFS (higher = louder; peaks stay capped at -1 dBTP)"
        target_slider.setToolTip(target_tip)
        target_label = QtWidgets.QLabel(f"{target_slider.value()} LUFS")
        target_label.setFixedWidth(60)
        target_label.setToolTip(target_tip)
        target_slider.valueChanged.connect(lambda v: target_label.setText(f"{v} LUFS"))
        target_lay.addWidget(target_slider, 1)
        target_lay.addWidget(target_label)

        def _sync_target_enabled(enabled: bool) -> None:
            target_slider.setEnabled(enabled)
            target_label.setEnabled(enabled)

        _sync_target_enabled(norm_check.isChecked())
        norm_check.toggled.connect(_sync_target_enabled)
        form.addRow("Target loudness", target_row)
        if self.backend.available:
            status_text = "VLC ready"
            if not self._ffmpeg_available:
                status_text += " (ffmpeg not found \u2014 normalizer inactive)"
        else:
            status_text = self.backend.error_message or "VLC not found"
        status = QtWidgets.QLabel(status_text)
        form.addRow("Player", status)

        appearance = AppearanceSection(
            read_background_config(),
            card_opacity_percent=int(self.config.get("opacity", 100)),
        )
        behavior = BehaviorLayoutSection(
            locked=bool(self.config.get("locked", False)),
            autostart=self._get_autostart(),
            layout_lock=self.layout_lock,
        )
        dlg = WidgetSettingsShell(
            f"{DISPLAY_NAME} Settings",
            "Choose your music folders, shared appearance, and layout options.",
            primary_tab_title=DISPLAY_NAME,
            primary_widget=primary,
            appearance=appearance,
            behavior=behavior,
            parent=self,
        )
        dlg._folder_edit = folder_edit  # type: ignore[attr-defined]
        dlg._default_edit = default_edit  # type: ignore[attr-defined]
        dlg._volume_slider = vol_slider  # type: ignore[attr-defined]
        dlg._normalize_check = norm_check  # type: ignore[attr-defined]
        dlg._target_lufs_slider = target_slider  # type: ignore[attr-defined]
        return dlg

    def open_settings(self) -> None:
        dlg = self.build_settings_dialog()
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        new_folder = dlg._folder_edit.text().strip()  # type: ignore[attr-defined]
        self.config["default_folder"] = dlg._default_edit.text().strip()  # type: ignore[attr-defined]
        self.set_volume(dlg._volume_slider.value())  # type: ignore[attr-defined]
        self.set_target_lufs(float(dlg._target_lufs_slider.value()))  # type: ignore[attr-defined]
        self.set_normalize_volume(dlg._normalize_check.isChecked())  # type: ignore[attr-defined]
        vals = dlg.behavior.values() if dlg.behavior else {}
        if "autostart" in vals:
            self._set_autostart(bool(vals["autostart"]))
            vals = {k: v for k, v in vals.items() if k != "autostart"}
        self.config.update(vals)
        if self.config.get("locked"):
            self.interaction.cancel()
        bg_upd = dlg.appearance.background_updates() if dlg.appearance else {}
        if bg_upd:
            save_background_config(bg_upd)
        op = dlg.appearance.opacity_update() if dlg.appearance else None
        if op is not None:
            self.config["opacity"] = op
            self._apply_opacity()
        self.save_config()
        if new_folder and new_folder != self.config.get("folder"):
            self.load_folder(new_folder)
        nx, ny, nw, nh = native_window_rect(self)
        self.layout_lock.sync_widget_geometry(self._lock_key(), nx, ny, nw, nh)
        self.menu_handles.sync()
        self._publish_ipc_state()
        self.update()

    # ---------------------------------------------------------------- folders
    def choose_folder(self) -> None:
        picked = self._pick_directory("Choose music folder", str(self.config.get("folder", "")))
        if picked:
            self.load_folder(picked)

    def choose_default_folder(self) -> None:
        picked = self._pick_directory("Choose default music folder", str(self.config.get("default_folder", "")))
        if picked:
            self.config["default_folder"] = picked
            self.save_config()
            self.menu_handles.sync()
            self._publish_ipc_state()

    def set_current_as_default(self) -> None:
        folder = str(self.config.get("folder", ""))
        if folder:
            self.config["default_folder"] = folder
            self.save_config()
            self.menu_handles.sync()
            self._publish_ipc_state()

    def play_default_folder(self) -> None:
        """Load the default folder, paused. The user presses Play explicitly."""
        folder = str(self.config.get("default_folder", ""))
        if folder:
            self.load_folder(folder)

    def _restore_session(self) -> None:
        folder = str(self.config.get("folder", ""))
        if not folder:
            return
        track = str(self.config.get("track", ""))
        try:
            pos_s = float(self.config.get("position_s", 0.0) or 0.0)
        except (TypeError, ValueError):
            pos_s = 0.0
        self.load_folder(folder, restore_track=track or None, restore_pos_s=pos_s)

    def load_folder(
        self,
        folder: str,
        *,
        restore_track: str | None = None,
        restore_pos_s: float = 0.0,
    ) -> None:
        """Scan ``folder`` (off the UI thread when async) and load its first track paused."""
        self._stop_playback()
        self._loudness_scanner.clear_queue()
        self.config["folder"] = str(folder)
        if restore_track is None:
            self.config["track"] = ""
            self.config["position_s"] = 0.0
        self.save_config()
        self._pending_restore = (restore_track, restore_pos_s) if restore_track else None
        self._scan_token += 1
        token = self._scan_token
        self.scanning = True
        self.load_failed = False
        self._error_paths.clear()
        self.track_info = None
        self._set_empty_art()
        self._publish_ipc_state()
        self.update()

        cache_path = self._scan_cache_path

        def _work() -> list[str]:
            try:
                return library.scan_folder(folder, cache_path=cache_path)
            except Exception:
                return []

        if self._async_scan:
            signals = self._scan_signals

            def _thread() -> None:
                tracks = _work()
                signals.finished.emit(token, str(folder), tracks)

            threading.Thread(target=_thread, name="NowPlayingScan", daemon=True).start()
        else:
            self._on_scan_finished(token, str(folder), _work())

    @QtCore.Slot(int, str, list)
    def _on_scan_finished(self, token: int, folder: str, tracks: list) -> None:
        if token != self._scan_token:
            return
        self.scanning = False
        restore = self._pending_restore
        self._pending_restore = None
        current = restore[0] if restore else None
        first = self.playlist.set_tracks([str(t) for t in tracks], current_path=current)
        if first is None:
            self.track_info = None
            self._set_empty_art()
            self._publish_ipc_state()
            self.update()
            return
        loaded = self.playlist.advance_skipping_unreadable(self._load_track, start_current=True)
        if loaded is None:
            self.load_failed = True
            self.track_info = None
            self._set_empty_art()
        elif restore and loaded == restore[0] and restore[1] > 0:
            self.backend.set_time(int(restore[1] * 1000))
            self.config["position_s"] = float(restore[1])
            self.save_config()
        if (
            loaded is not None
            and self._async_loudness
            and self.config.get("normalize_volume", True)
            and tracks
        ):
            self._enqueue_playlist_loudness(loaded)
        self._publish_ipc_state()
        self.update()

    # --------------------------------------------------------------- loudness
    def _emit_loudness_measured(
        self,
        path: str,
        _measurement: loudness.LoudnessMeasurement,
        gain_db: float,
    ) -> None:
        self._loudness_signals.measured.emit(path, gain_db)

    def _peek_next_track(self) -> str | None:
        tracks = self.playlist.tracks
        idx = self.playlist.index
        if not tracks or idx < 0:
            return None
        if idx + 1 < len(tracks):
            return tracks[idx + 1]
        if self.playlist.loop_mode == "folder" and len(tracks) > 1:
            return tracks[0]
        return None

    def _enqueue_playlist_loudness(self, current: str | None) -> None:
        if not self._async_loudness or not self.config.get("normalize_volume", True):
            return
        priority_paths: list[str] = []
        if current:
            priority_paths.append(current)
        nxt = self._peek_next_track()
        if nxt and nxt != current:
            priority_paths.append(nxt)
        if priority_paths:
            self._loudness_scanner.enqueue(priority_paths, priority=True)
        remaining = [p for p in self.playlist.tracks if p not in priority_paths]
        if remaining:
            self._loudness_scanner.enqueue(remaining, priority=False)

    def set_normalize_volume(self, enabled: bool) -> None:
        """Enable or disable non-destructive EBU R128 volume normalization."""
        flag = bool(enabled)
        self.config["normalize_volume"] = flag
        self.save_config()
        current = self.playlist.current_track()
        self._apply_track_gain(current)
        if flag and self._async_loudness:
            self._enqueue_playlist_loudness(current)
        self._publish_ipc_state()

    def set_target_lufs(self, value: float) -> None:
        """Update target playback loudness (LUFS) and recompute current track gain from cache."""
        clamped = loudness.clamp_target_lufs(value)
        self.config["target_lufs"] = clamped
        self._loudness_scanner.set_target_lufs(clamped)
        self.save_config()
        self._apply_track_gain(self.playlist.current_track())
        self._publish_ipc_state()

    def _apply_track_gain(self, path: str | None) -> None:
        if not path or not self.config.get("normalize_volume", True):
            self.backend.gain_db = 0.0
            return
        measurement = self._loudness_cache.get(path)
        if measurement is not None:
            target_lufs = float(self.config.get("target_lufs", loudness.DEFAULT_TARGET_LUFS))
            self.backend.gain_db = loudness.compute_gain_db(measurement, target_lufs=target_lufs)
            if self._async_loudness:
                nxt = self._peek_next_track()
                if nxt and nxt != path:
                    self._loudness_scanner.enqueue([nxt], priority=True)
            return
        self.backend.gain_db = 0.0
        if self._async_loudness:
            priority_paths = [path]
            nxt = self._peek_next_track()
            if nxt and nxt != path:
                priority_paths.append(nxt)
            self._loudness_scanner.enqueue(priority_paths, priority=True)

    @QtCore.Slot(str, float)
    def _on_loudness_measured(self, path: str, gain_db: float) -> None:
        if not self.config.get("normalize_volume", True):
            return
        if self.playlist.current_track() == path:
            measurement = self._loudness_cache.get(path)
            if measurement is not None:
                target_lufs = float(self.config.get("target_lufs", loudness.DEFAULT_TARGET_LUFS))
                self.backend.gain_db = loudness.compute_gain_db(measurement, target_lufs=target_lufs)
            else:
                self.backend.gain_db = gain_db

    # --------------------------------------------------------------- playback
    def _set_ipc_art(self, payload: ipc.ArtPayload | None) -> None:
        self._ipc_art = payload
        if self._ipc_server is not None:
            self._ipc_server.update_art(payload)

    def _build_ipc_art(
        self,
        kind: str,
        payload: Any,
        *,
        fallback_seed: str = "Track",
    ) -> ipc.ArtPayload | None:
        if kind == "empty":
            return None
        raw_bytes: bytes | None = None
        if kind == "embedded" and isinstance(payload, (bytes, bytearray, memoryview)) and len(payload) > 0:
            raw_bytes = bytes(payload)
        elif kind == "file" and payload:
            try:
                raw_bytes = Path(payload).read_bytes()
            except OSError:
                raw_bytes = None
        if raw_bytes:
            img = QtGui.QImage.fromData(raw_bytes)
            if not img.isNull():
                mime = ipc.detect_image_mime(raw_bytes)
                if mime is not None:
                    return ipc.make_art_payload(raw_bytes, mime)
                png = _qimage_to_png_bytes(img)
                if png:
                    return ipc.make_art_payload(png, "image/png")
        seed = str(payload) if kind == "generated" and payload is not None else fallback_seed
        cover_img = art.generate_cover_pixmap(seed, size=256, empty=False).toImage()
        png = _qimage_to_png_bytes(cover_img)
        if png:
            return ipc.make_art_payload(png, "image/png")
        return None

    def state_snapshot(self) -> dict[str, Any]:
        has_track = self.has_track()
        info = self.track_info if has_track else None
        position_ms = 0
        duration_ms = 0
        if has_track:
            position_ms = max(0, int(self.backend.get_time()))
            duration_ms = max(0, int(self.backend.length() or (info.duration_ms if info else 0)))
        art_payload = self._ipc_art if has_track else None
        return {
            "status": self.status(),
            "title": info.title if info else "",
            "artist": info.artist if info else "",
            "album": info.album if info else "",
            "track": info.path if info else "",
            "folder": str(self.config.get("folder", "")),
            "default_folder": str(self.config.get("default_folder", "")),
            "position_ms": position_ms,
            "duration_ms": duration_ms,
            "volume": int(self.config.get("volume", 80)),
            "shuffle": bool(self.config.get("shuffle", False)),
            "loop_mode": str(self.config.get("loop_mode", "off")),
            "normalize_volume": bool(self.config.get("normalize_volume", True)),
            "target_lufs": float(self.config.get("target_lufs", loudness.DEFAULT_TARGET_LUFS)),
            "track_index": int(self.playlist.index) if has_track else -1,
            "track_count": len(self.playlist.tracks),
            "has_art": art_payload is not None,
            "art_etag": art_payload.etag if art_payload is not None else "",
        }

    def _publish_ipc_state(self) -> dict[str, Any]:
        snap = self.state_snapshot()
        if self._ipc_server is not None:
            self._ipc_server.update_state(snap)
        return snap

    def _dispatch_ipc_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        if getattr(self, "_shut_down", False):
            raise ipc.IpcCommandError("Widget is shutting down", status_code=503)
        fut: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()
        self._command_signals.command_received.emit(payload, fut)
        return fut.result(timeout=IPC_COMMAND_TIMEOUT_S)

    @QtCore.Slot(object, object)
    def _handle_ipc_command(self, payload: Any, future: Any) -> None:
        if future.done():
            return
        try:
            if getattr(self, "_shut_down", False):
                future.set_exception(ipc.IpcCommandError("Widget is shutting down", status_code=503))
                return
            state = self._execute_ipc_command(payload)
            future.set_result(state)
        except Exception as exc:
            future.set_exception(exc)

    def _execute_ipc_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = payload.get("action")
        if not isinstance(action, str) or not action.strip():
            raise ipc.IpcCommandError("Missing or invalid action")
        action = action.strip()
        if action == "toggle_play":
            self.toggle_play()
        elif action == "play":
            self.play()
        elif action == "pause":
            self.pause()
        elif action == "next":
            self.next_track()
        elif action == "prev":
            self.prev_track()
        elif action == "seek":
            self.seek_to(_require_int_param(payload, "position_ms"))
        elif action == "seek_relative":
            self.seek_relative(_require_int_param(payload, "delta_ms"))
        elif action == "set_volume":
            self.set_volume(_require_int_param(payload, "volume"))
        elif action == "set_shuffle":
            self.set_shuffle(_require_bool_param(payload, "enabled"))
        elif action == "set_loop_mode":
            mode = payload.get("mode")
            if not isinstance(mode, str) or mode not in library.LOOP_MODES:
                raise ipc.IpcCommandError(f"Invalid loop mode: {mode!r}")
            self.set_loop_mode(mode)
        elif action == "set_normalize_volume":
            self.set_normalize_volume(_require_bool_param(payload, "enabled"))
        elif action == "set_target_lufs":
            self.set_target_lufs(_require_float_param(payload, "lufs"))
        elif action == "play_default_folder":
            self.play_default_folder()
        else:
            raise ipc.IpcCommandError(f"Unknown action: {action!r}")
        return self._publish_ipc_state()

    def _set_empty_art(self) -> None:
        self._art_pixmap = art.load_art_pixmap("empty", "", size=52, radius=6.0)
        self._set_ipc_art(None)

    def _load_track(self, path: str) -> bool:
        """Load ``path`` paused; refresh metadata and art. Returns False if unreadable."""
        if not self.backend.available:
            return False
        if not self.backend.load(path):
            return False
        self._apply_track_gain(path)
        self._saw_playing = False
        self.track_info = library.read_track_metadata(path)
        try:
            kind, payload = library.resolve_track_art(self.track_info)
            self._art_pixmap = art.load_art_pixmap(kind, payload, size=52, radius=6.0)
            self._set_ipc_art(self._build_ipc_art(kind, payload, fallback_seed=self.track_info.title))
        except Exception:
            self._art_pixmap = art.load_art_pixmap("generated", self.track_info.title, size=52, radius=6.0)
            self._set_ipc_art(self._build_ipc_art("generated", self.track_info.title, fallback_seed=self.track_info.title))
        self.config["track"] = path
        self.config["position_s"] = 0.0
        self._save_timer.start()
        self._last_pos_ms = -1
        self._publish_ipc_state()
        return True

    def _stop_playback(self) -> None:
        if self.playing or self.backend.is_playing():
            self.backend.stop()
        self.playing = False

    def has_track(self) -> bool:
        return self.track_info is not None and self.backend.available

    def play(self) -> None:
        if not self.has_track() or self.playing:
            return
        self.playing = self._start_playback()
        self._publish_ipc_state()
        self.update()

    def pause(self) -> None:
        if not self.has_track() or not self.playing:
            return
        self.backend.pause()
        self.playing = False
        self._save_position()
        self._publish_ipc_state()
        self.update()

    def toggle_play(self) -> None:
        if not self.has_track():
            return
        if self.playing:
            self.pause()
        else:
            self.play()

    def seek_relative(self, delta_ms: int) -> None:
        if not self.has_track():
            return
        length = self.backend.length()
        target = self.backend.get_time() + int(delta_ms)
        target = max(0, target)
        if length > 0:
            target = min(target, length)
        self.backend.set_time(target)
        self._publish_ipc_state()
        self.update()

    def seek_to(self, ms: int) -> None:
        if not self.has_track():
            return
        length = self.backend.length()
        target = max(0, int(ms))
        if length > 0:
            target = min(target, length)
        self.backend.set_time(target)
        self._publish_ipc_state()
        self.update()

    def _step(self, direction: int) -> None:
        was_playing = self.playing
        moved = self.playlist.advance_skipping_unreadable(self._load_track, direction=direction)
        if moved is None:
            return
        self.playing = False
        if was_playing:
            self.playing = self._start_playback()
        self._publish_ipc_state()
        self.update()

    def next_track(self) -> None:
        if not self.has_track():
            return
        self._step(+1)

    def prev_track(self) -> None:
        """Restart when past 3 s, otherwise go to the previous track (wrapping)."""
        if not self.has_track():
            return
        if self.backend.get_time() > PREV_RESTART_MS:
            self.seek_to(0)
            return
        self._step(-1)

    def change_volume(self, steps: int) -> None:
        self.set_volume(int(self.config.get("volume", 80)) + steps * VOLUME_STEP)

    def set_volume(self, value: int) -> None:
        vol = clamp_volume(value)
        self.config["volume"] = vol
        self.backend.volume = vol
        self._volume_flash_until = time.monotonic() + VOLUME_FLASH_S
        self._save_timer.start()
        self._publish_ipc_state()
        QTimer.singleShot(int(VOLUME_FLASH_S * 1000) + 50, self.update)
        self.update()

    def _on_track_ended(self) -> None:
        was_playing = self.playing
        moved = self.playlist.advance_skipping_unreadable(self._load_track, from_ended=True)
        if moved is None:
            self.backend.stop()
            self.playing = False
        elif was_playing:
            self.playing = self._start_playback()
        self._publish_ipc_state()
        self.update()

    def _on_track_error(self) -> None:
        """The playing file failed inside libvlc: skip it, at most one pass over the folder."""
        current = self.playlist.current_track()
        if current:
            self._error_paths.add(current)
        bad = self._error_paths
        moved = self.playlist.advance_skipping_unreadable(lambda p: p not in bad and self._load_track(p))
        if moved is None:
            self.backend.stop()
            self.playing = False
            if len(bad) >= len(self.playlist.tracks):
                self.load_failed = True
                self.track_info = None
                self._set_empty_art()
        else:
            self.playing = self._start_playback()
        self._publish_ipc_state()
        self.update()

    def _start_playback(self) -> bool:
        ok = bool(self.backend.play())
        if ok:
            self._play_started_at = time.monotonic()
        return ok

    def _poll(self) -> None:
        if not self.has_track():
            self._publish_ipc_state()
            return
        if self.playing and self.backend.is_playing():
            self._saw_playing = True
            if self._error_paths:
                self._error_paths.clear()  # a track is really playing: start a fresh pass
        if self.playing and self.backend.errored():
            self._on_track_error()
            return
        if (
            self.playing
            and not self._saw_playing
            and time.monotonic() - self._play_started_at > STALL_S
        ):
            self._on_track_error()  # libvlc never started this file
            return
        if self.playing and self.backend.ended():
            if not self._saw_playing and self.backend.length() <= 0:
                self._on_track_error()  # ended at once with no length: not really audio
            else:
                self._on_track_ended()
            return
        pos = self.backend.get_time()
        self._publish_ipc_state()
        if pos // 1000 != self._last_pos_ms // 1000 or self._seeking:
            self._last_pos_ms = pos
            self.update()

    def status(self) -> str:
        if not self.has_track():
            return "idle"
        return "playing" if self.playing else "paused"

    # ----------------------------------------------------------------- layout
    def card_rect(self) -> QtCore.QRectF:
        return QtCore.QRectF(CARD_INSET[0], CARD_INSET[1], CARD_W, CARD_H)

    def _compute_regions(self) -> None:
        cx, cy = float(CARD_INSET[0]), float(CARD_INSET[1])
        r: dict[str, QtCore.QRectF] = {}
        r["art"] = QtCore.QRectF(cx + 13, cy + 10, 52, 52)
        ctrl_x = cx + CARD_W - 13 - 160
        r["divider"] = QtCore.QRectF(ctrl_x - 11, cy + 14, 1, 44)
        text_x = cx + 13 + 52 + 12
        text_w = (ctrl_x - 11 - 10) - text_x
        r["title"] = QtCore.QRectF(text_x, cy + 10, text_w, 16)
        r["sub"] = QtCore.QRectF(text_x, cy + 28, text_w, 14)
        r["progress_row"] = QtCore.QRectF(text_x, cy + 48, text_w, 14)
        r["ctrl"] = QtCore.QRectF(ctrl_x, cy + 10, 160, 52)
        r["header"] = QtCore.QRectF(ctrl_x, cy + 10, 160, 18)
        r["folder"] = QtCore.QRectF(ctrl_x + 160 - 58, cy + 10, 58, 18)
        ty = cy + 10 + 52 - 28
        r["prev"] = QtCore.QRectF(ctrl_x + 0, ty + 1, 26, 26)
        r["back10"] = QtCore.QRectF(ctrl_x + 29, ty + 1, 30, 26)
        r["play"] = QtCore.QRectF(ctrl_x + 62, ty, 36, 28)
        r["fwd10"] = QtCore.QRectF(ctrl_x + 101, ty + 1, 30, 26)
        r["next"] = QtCore.QRectF(ctrl_x + 134, ty + 1, 26, 26)
        r["cta"] = QtCore.QRectF(ctrl_x, ty, 160, 28)
        self._regions = r

    def _time_label_width(self) -> float:
        fm = QtGui.QFontMetricsF(self._font(10, QtGui.QFont.Weight.Medium))
        return fm.horizontalAdvance("00:00")

    def _progress_bar_rect(self) -> QtCore.QRectF:
        row = self._regions["progress_row"]
        length = self.backend.length() if self.has_track() else 0
        fm = QtGui.QFontMetricsF(self._font(10, QtGui.QFont.Weight.Medium))
        left_w = fm.horizontalAdvance(format_time(self.backend.get_time() if self.has_track() else 0))
        right_w = fm.horizontalAdvance(format_time(length))
        left_w = max(left_w, self._time_label_width())
        right_w = max(right_w, self._time_label_width())
        x0 = row.x() + left_w + 6
        x1 = row.right() - right_w - 6
        return QtCore.QRectF(x0, row.center().y() - 2, max(1.0, x1 - x0), 4)

    def _interactive_regions(self) -> list[str]:
        if self.has_track():
            return ["prev", "back10", "play", "fwd10", "next", "folder", "progress"]
        return ["cta"]

    def hit_control(self, pos: QtCore.QPointF) -> str:
        for name in self._interactive_regions():
            if name == "progress":
                bar = self._progress_bar_rect()
                if bar.adjusted(-4, -6, 4, 6).contains(pos):
                    return "progress"
                continue
            if self._regions[name].contains(pos):
                return name
        return ""

    def activate(self, name: str) -> None:
        actions: dict[str, Callable[[], None]] = {
            "prev": self.prev_track,
            "back10": lambda: self.seek_relative(-SEEK_STEP_MS),
            "play": self.toggle_play,
            "fwd10": lambda: self.seek_relative(SEEK_STEP_MS),
            "next": self.next_track,
            "folder": self.choose_folder,
            "cta": self.choose_folder,
        }
        fn = actions.get(name)
        if fn is not None:
            fn()

    def tooltip_for(self, name: str) -> str:
        if name == "play":
            return TOOLTIPS["pause"] if self.playing else TOOLTIPS["play"]
        return TOOLTIPS.get(name, "")

    # ------------------------------------------------------------------ paint
    @staticmethod
    def _font(px: float, weight: QtGui.QFont.Weight = QtGui.QFont.Weight.Normal, spacing: float = 0.0) -> QtGui.QFont:
        f = QtGui.QFont("Segoe UI")
        f.setStyleHint(QtGui.QFont.StyleHint.SansSerif)
        f.setPixelSize(max(1, int(round(px))))
        f.setWeight(weight)
        if spacing:
            f.setLetterSpacing(QtGui.QFont.SpacingType.AbsoluteSpacing, spacing)
        return f

    def _empty_texts(self) -> tuple[str, str]:
        if not self.backend.available:
            return "VLC not found", "Install VLC (64-bit) to play music"
        if self.scanning:
            return "Scanning folder...", Path(str(self.config.get("folder", ""))).name or "Music"
        folder = str(self.config.get("folder", ""))
        if folder and self.load_failed:
            return "Can't play these files", "Every track in the folder failed to load"
        if folder:
            return "No music found", f"No audio files in {Path(folder).name or folder}"
        return "No folder chosen", "Pick a local music folder to play"

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing)
        self._paint_card(p)
        self._paint_art(p)
        if self.has_track():
            self._paint_track(p)
        else:
            self._paint_empty(p)
        self._paint_divider(p)
        self._paint_header(p)
        if self.has_track():
            self._paint_transport(p)
        else:
            self._paint_cta(p)
        p.end()

    def _paint_card(self, p: QtGui.QPainter) -> None:
        # Same surface as Desktop Monitor and Usage Monitor: frosted shared
        # background, dark tint, rust glow and crisp rim, 14 px corners.
        self.surface.paint(p, self)

    def _paint_art(self, p: QtGui.QPainter) -> None:
        p.drawPixmap(self._regions["art"].topLeft(), self._art_pixmap)

    def _paint_track(self, p: QtGui.QPainter) -> None:
        info = self.track_info
        assert info is not None
        title_r = self._regions["title"]
        f_title = self._font(13, QtGui.QFont.Weight.DemiBold)
        p.setFont(f_title)
        p.setPen(QtGui.QColor(C_TEXT))
        fm = QtGui.QFontMetrics(f_title)
        p.drawText(
            title_r,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            fm.elidedText(info.title, Qt.TextElideMode.ElideRight, int(title_r.width())),
        )

        sub_r = self._regions["sub"]
        f_sub = self._font(11)
        p.setFont(f_sub)
        fm_sub = QtGui.QFontMetricsF(f_sub)
        if time.monotonic() < self._volume_flash_until:
            p.setPen(QtGui.QColor(C_ELAPSED))
            p.drawText(sub_r, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       f"Volume {int(self.config.get('volume', 80))}%")
        else:
            artist, album = info.artist.strip(), info.album.strip()
            x = sub_r.x()
            avail = sub_r.width()
            if artist and album:
                a_w = min(fm_sub.horizontalAdvance(artist), avail * 0.55)
                a_txt = fm_sub.elidedText(artist, Qt.TextElideMode.ElideRight, a_w + 0.5)
                a_w = fm_sub.horizontalAdvance(a_txt)
                p.setPen(QtGui.QColor(C_MUTED))
                p.drawText(QtCore.QRectF(x, sub_r.y(), a_w + 1, sub_r.height()),
                           int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), a_txt)
                x += a_w + 3
                sep = "\u00b7"
                p.setPen(QtGui.QColor(C_SEP))
                s_w = fm_sub.horizontalAdvance(sep)
                p.drawText(QtCore.QRectF(x, sub_r.y(), s_w + 1, sub_r.height()),
                           int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), sep)
                x += s_w + 3
                p.setPen(QtGui.QColor(C_MUTED))
                rest = sub_r.right() - x
                p.drawText(QtCore.QRectF(x, sub_r.y(), rest, sub_r.height()),
                           int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                           fm_sub.elidedText(album, Qt.TextElideMode.ElideRight, rest))
            elif artist or album:
                p.setPen(QtGui.QColor(C_MUTED))
                p.drawText(sub_r, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                           fm_sub.elidedText(artist or album, Qt.TextElideMode.ElideRight, avail))

        # Progress row
        row = self._regions["progress_row"]
        pos = self.backend.get_time()
        length = self.backend.length()
        f_time = self._font(10, QtGui.QFont.Weight.Medium)
        p.setFont(f_time)
        p.setPen(QtGui.QColor(C_ELAPSED))
        p.drawText(row, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), format_time(pos))
        p.setPen(QtGui.QColor(C_MUTED))
        p.drawText(row, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), format_time(length))

        bar = self._progress_bar_rect()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(C_TRACK))
        p.drawRoundedRect(bar, 2, 2)
        frac = (pos / length) if length > 0 else 0.0
        frac = max(0.0, min(1.0, frac))
        fill_w = bar.width() * frac
        playing = self.playing
        if fill_w > 0:
            p.setBrush(QtGui.QColor(C_RUST if playing else C_FILL_PAUSED))
            p.drawRoundedRect(QtCore.QRectF(bar.x(), bar.y(), fill_w, bar.height()), 2, 2)
        thumb_c = QtCore.QPointF(bar.x() + fill_w, bar.center().y())
        p.setPen(QtGui.QPen(QtGui.QColor("#101218"), 1.5))
        p.setBrush(QtGui.QColor(C_THUMB if playing else C_THUMB_PAUSED))
        p.drawEllipse(thumb_c, 4, 4)

    def _paint_empty(self, p: QtGui.QPainter) -> None:
        title, sub = self._empty_texts()
        x = self._regions["title"].x()
        w = self._regions["title"].width()
        top = CARD_INSET[1] + 10 + (52 - 33) / 2.0
        f_title = self._font(13, QtGui.QFont.Weight.DemiBold)
        p.setFont(f_title)
        p.setPen(QtGui.QColor(C_TEXT))
        fm = QtGui.QFontMetrics(f_title)
        p.drawText(QtCore.QRectF(x, top, w, 16), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   fm.elidedText(title, Qt.TextElideMode.ElideRight, int(w)))
        f_sub = self._font(11)
        p.setFont(f_sub)
        p.setPen(QtGui.QColor(C_MUTED))
        fm2 = QtGui.QFontMetrics(f_sub)
        p.drawText(QtCore.QRectF(x, top + 18, w, 15), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   fm2.elidedText(sub, Qt.TextElideMode.ElideRight, int(w)))

    def _paint_divider(self, p: QtGui.QPainter) -> None:
        p.fillRect(self._regions["divider"], QtGui.QColor(C_DIVIDER))

    def _paint_header(self, p: QtGui.QPainter) -> None:
        hdr = self._regions["header"]
        state = self.status()
        dot_c = QtGui.QColor(C_DOT[state])
        center = QtCore.QPointF(hdr.x() + 3, hdr.center().y())
        if state != "idle":
            halo = QtGui.QRadialGradient(center, 6)
            hc = QtGui.QColor(dot_c)
            hc.setAlpha(110)
            halo.setColorAt(0.0, hc)
            hc.setAlpha(0)
            halo.setColorAt(1.0, hc)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(center, 6, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot_c)
        p.drawEllipse(center, 3, 3)

        f = self._font(9, QtGui.QFont.Weight.Bold, spacing=0.63)
        p.setFont(f)
        p.setPen(QtGui.QColor("#D2DAE8" if state != "idle" else C_MUTED))
        p.drawText(QtCore.QRectF(hdr.x() + 11, hdr.y(), 100, hdr.height()),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), "NOW PLAYING")

        if self.has_track():
            pill = self._regions["folder"].adjusted(0.5, 0.5, -0.5, -0.5)
            hover = self._hover == "folder"
            p.setPen(QtGui.QPen(QtGui.QColor("#353D54" if hover else "#343C52"), 1.0))
            p.setBrush(QtGui.QColor("#1D2231" if hover else "#1B2030"))
            p.drawRoundedRect(pill, 4, 4)
            text_c = QtGui.QColor(C_TEXT if hover else "#C4CDE0")
            art.paint_folder_icon(p, QtCore.QRectF(pill.x() + 6, pill.center().y() - 5, 10, 10), text_c)
            pf = self._font(9, QtGui.QFont.Weight.DemiBold, spacing=0.36)
            p.setFont(pf)
            p.setPen(text_c)
            p.drawText(QtCore.QRectF(pill.x() + 20, pill.y(), pill.width() - 24, pill.height()),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), "FOLDER")
        else:
            f2 = self._font(9, QtGui.QFont.Weight.DemiBold, spacing=0.54)
            p.setFont(f2)
            p.setPen(QtGui.QColor("#5E677A"))
            p.drawText(hdr, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), "IDLE")

    def _paint_button_bg(self, p: QtGui.QPainter, name: str) -> None:
        r = self._regions[name].adjusted(0.5, 0.5, -0.5, -0.5)
        hover = self._hover == name
        if name in ("prev", "next"):
            p.setPen(QtGui.QPen(QtGui.QColor("#343C52" if hover else "#242938"), 1.0))
            p.setBrush(QtGui.QColor("#1E2434" if hover else "#171B26"))
            p.drawRoundedRect(r, 6, 6)
        elif name in ("back10", "fwd10"):
            if hover:
                p.setPen(QtGui.QPen(QtGui.QColor("#242938"), 1.0))
                p.setBrush(QtGui.QColor("#171B26"))
                p.drawRoundedRect(r, 6, 6)
        elif name in ("play", "cta"):
            glow = QtGui.QColor(C_RUST)
            for i in range(1, 4):
                glow.setAlpha(int(255 * 0.10 / i))
                p.setPen(QtGui.QPen(glow, 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r.adjusted(-i, -i, i, i), 7 + i, 7 + i)
            p.setPen(QtGui.QPen(QtGui.QColor(255, 175, 132, 64), 1.0))
            p.setBrush(QtGui.QColor(C_RUST_HOVER if hover else C_RUST))
            p.drawRoundedRect(r, 7, 7)

    def _paint_transport(self, p: QtGui.QPainter) -> None:
        for name in ("prev", "back10", "play", "fwd10", "next"):
            self._paint_button_bg(p, name)
        track_c = QtGui.QColor(C_TEXT if self._hover in ("prev",) else "#C4CDE0")
        r = self._regions["prev"]
        art.paint_prev_icon(p, QtCore.QRectF(r.center().x() - 6.5, r.center().y() - 6.5, 13, 13), track_c)
        r = self._regions["next"]
        nc = QtGui.QColor(C_TEXT if self._hover == "next" else "#C4CDE0")
        art.paint_next_icon(p, QtCore.QRectF(r.center().x() - 6.5, r.center().y() - 6.5, 13, 13), nc)
        for name, painter_fn in (("back10", art.paint_seek_back_10_icon), ("fwd10", art.paint_seek_fwd_10_icon)):
            r = self._regions[name]
            c = QtGui.QColor("#D2DAE8" if self._hover == name else C_ELAPSED)
            painter_fn(p, QtCore.QRectF(r.center().x() - 11.5, r.center().y() - 11.5, 23, 23), c)
        r = self._regions["play"]
        icon_r = QtCore.QRectF(r.center().x() - 7, r.center().y() - 7, 14, 14)
        if self.playing:
            art.paint_pause_icon(p, icon_r, "#FFFFFF")
        else:
            art.paint_play_icon(p, icon_r, "#FFFFFF")

    def _paint_cta(self, p: QtGui.QPainter) -> None:
        self._paint_button_bg(p, "cta")
        r = self._regions["cta"]
        f = self._font(11.5, QtGui.QFont.Weight.DemiBold)
        fm = QtGui.QFontMetricsF(f)
        label = "Choose folder"
        total = 13 + 6 + fm.horizontalAdvance(label)
        x = r.center().x() - total / 2.0
        art.paint_folder_icon(p, QtCore.QRectF(x, r.center().y() - 6.5, 13, 13), "#FFFFFF")
        p.setFont(f)
        p.setPen(QtGui.QColor("#FFFFFF"))
        p.drawText(QtCore.QRectF(x + 19, r.y(), total, r.height()),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), label)

    # ------------------------------------------------------------------ input
    def event(self, ev: QtCore.QEvent) -> bool:
        if ev.type() == QtCore.QEvent.Type.ToolTip:
            help_ev = ev  # QHelpEvent
            name = self.hit_control(QtCore.QPointF(help_ev.pos()))  # type: ignore[attr-defined]
            tip = self.tooltip_for(name) if name else ""
            if tip:
                QtWidgets.QToolTip.showText(help_ev.globalPos(), tip, self)  # type: ignore[attr-defined]
            else:
                QtWidgets.QToolTip.hideText()
                ev.ignore()
            return True
        return super().event(ev)

    def _seek_from_x(self, x: float) -> None:
        bar = self._progress_bar_rect()
        self.seek_to(seek_ms_for_x(x, bar.x(), bar.width(), self.backend.length()))

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            name = self.hit_control(event.position())
            if name == "progress":
                self._seeking = True
                self._seek_from_x(event.position().x())
                event.accept()
                return
            if name:
                self._pressed = name
                event.accept()
                return
        if self.interaction.handle_mouse_press(event):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._seeking:
            self._seek_from_x(event.position().x())
            event.accept()
            return
        if self.interaction.handle_mouse_move(event):
            return
        hover = self.hit_control(event.position())
        if hover != self._hover:
            self._hover = hover
            if hover:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.unsetCursor()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._seeking:
                self._seeking = False
                self._save_position()
                event.accept()
                return
            if self._pressed:
                name, self._pressed = self._pressed, ""
                if self.hit_control(event.position()) == name:
                    self.activate(name)
                event.accept()
                return
        if self.interaction.handle_mouse_release(event):
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        if self._hover:
            self._hover = ""
            self.unsetCursor()
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        dy = event.angleDelta().y()
        if dy:
            self.change_volume(1 if dy > 0 else -1)
        event.accept()

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        popup_card_menu(self.context_menu, event.globalPos())
        event.accept()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self.interaction.cancel()
        super().hideEvent(event)

    # -------------------------------------------------------- desktop layer
    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if sys.platform == "win32" and QtGui.QGuiApplication.platformName() == "windows":
            try:
                ctypes.windll.user32.SetWindowPos(  # type: ignore[attr-defined]
                    int(self.winId()), _HWND_BOTTOM, 0, 0, 0, 0,
                    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
                )
            except Exception:
                pass

    def moveEvent(self, event: QtGui.QMoveEvent) -> None:
        super().moveEvent(event)
        self.update()  # the frosted background is cut from wherever the card sits

    def _check_surface(self) -> None:
        if self.surface.refresh():
            self.update()

    def nativeEvent(self, event_type: Any, message: Any) -> Any:
        if sys.platform == "win32" and event_type == b"windows_generic_MSG":
            try:
                import ctypes.wintypes as wt

                class _WINDOWPOS(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", wt.HWND), ("hwndInsertAfter", wt.HWND),
                        ("x", ctypes.c_int), ("y", ctypes.c_int),
                        ("cx", ctypes.c_int), ("cy", ctypes.c_int), ("flags", ctypes.c_uint),
                    ]

                msg = wt.MSG.from_address(int(message))
                if msg.message == _WM_WINDOWPOSCHANGING and msg.lParam:
                    _WINDOWPOS.from_address(msg.lParam).hwndInsertAfter = _HWND_BOTTOM
            except Exception:
                pass
        return super().nativeEvent(event_type, message)

    # ------------------------------------------------------------- shutdown
    def shutdown(self) -> None:
        """Save position and release the player. Safe to call twice."""
        if getattr(self, "_shut_down", False):
            return
        self._shut_down = True
        self._poll_timer.stop()
        self._position_timer.stop()
        self._surface_timer.stop()
        if self._ipc_server is not None:
            try:
                self._ipc_server.stop()
            except Exception:
                pass
            self._ipc_server = None
        try:
            self._save_position()
            self.save_config()
        finally:
            try:
                self._loudness_scanner.stop()
            except Exception:
                pass
            try:
                self.backend.release()
            except Exception:
                pass

    def _quit_app(self) -> None:
        self.shutdown()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)
        # main() disables quit-on-last-window (so closing a folder dialog cannot quit),
        # so closing the card itself must end the process and free the single-instance lock.
        if getattr(self, "quit_on_close", False):
            app = QtWidgets.QApplication.instance()
            if app is not None:
                app.quit()


def _dummy_audio_backend(volume: int) -> PlayerBackend:
    """Silent libvlc backend for --selftest: dummy audio output, volume 0, never played."""
    del volume
    return VlcBackend(extra_args=("--aout=adummy",), initial_volume=0)


def run_selftest() -> int:
    """Build the card offscreen-safe in a temp profile, render it, and check the menu."""
    from widget_core.contract import extract_menu_labels, validate_menu_contract

    with tempfile.TemporaryDirectory(prefix="now_playing_selftest_") as td:
        cfg = Path(td) / "config.json"
        w = NowPlayingWidget(
            config_path=cfg,
            register=False,
            backend_factory=_dummy_audio_backend,
            async_scan=False,
            restore=False,
            enable_ipc=False,
        )
        try:
            img = w.grab()
            problems = validate_menu_contract(w.context_menu)
            labels = extract_menu_labels(w.context_menu)
            ok = (
                not img.isNull()
                and img.width() >= WIN_W
                and not problems
                and labels[:8]
                == [
                    "Shuffle",
                    "Loop: Off",
                    "Loop: Folder",
                    "Loop: Track",
                    "Choose folder...",
                    "Play default folder",
                    "Set current folder as default",
                    "Choose default folder...",
                ]
                and not w.playing
            )
            vlc_state = "available" if w.backend.available else (w.backend.error_message or "unavailable")
            print(f"NowPlaying selftest {'OK' if ok else 'FAILED'} (vlc: {vlc_state}; menu items: {len(labels)})")
            if problems:
                print("menu problems:", problems)
        finally:
            w.shutdown()
            w.deleteLater()
        return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=DISPLAY_NAME)
    parser.add_argument("--selftest", action="store_true", help="Build the card silently in a temp profile and exit")
    args = parser.parse_args(argv)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    if args.selftest:
        return run_selftest()
    server = _acquire_single_instance(instance_key(SINGLE_INSTANCE_BASE))
    if server is None:
        return 0
    app.setQuitOnLastWindowClosed(False)
    w = NowPlayingWidget(register=True)
    w.quit_on_close = True
    w.show()
    app._instance_server = server  # type: ignore[attr-defined]
    app.aboutToQuit.connect(w.shutdown)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
