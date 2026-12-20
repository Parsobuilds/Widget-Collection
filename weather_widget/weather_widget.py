"""Weather Summary desktop widget built on the shared widget_core mechanics layer.

Features:
- Canonical right-click & system tray menu (locked and unlocked)
- 8-direction edge/corner resizing, dragging, multi-display/DPI clamping
- Non-blocking background weather fetch with Open-Meteo WMO decoding
- Optional local Ollama one-sentence summary with automatic plain-English fallback
- Editable Weather settings tab alongside shared Appearance and Layout & Startup tabs
- Unknown-config-key survival and honest global desktop layout lock coordination
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parent
if not getattr(sys, "frozen", False):
    for cand in (str(REPO_ROOT), str(APP_DIR)):
        if cand not in sys.path:
            sys.path.insert(0, cand)

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import QThread, QTimer, Qt
from PySide6.QtNetwork import QLocalServer, QLocalSocket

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
from widget_core.registry import register_widget, weather_summary_spec
from widget_core.settings_shell import (
    AppearanceSection,
    BehaviorLayoutSection,
    WidgetSettingsShell,
    pictures_dir,
)

import weather_summarizer

WINDOW_TITLE = "Weather Summary"
AUTOSTART_ENTRY = "DesktopWidgets.WeatherSummary"
SINGLE_INSTANCE_BASE = "DesktopWidgets.WeatherSummary"
MIN_SIZE = (260, 150)
MAX_SIZE = (700, 600)

DEFAULT_CONFIG: dict[str, Any] = {
    "x": 120,
    "y": 120,
    "w": 320,
    "h": 170,
    "locked": False,
    "always_on_top": True,
    "opacity": 85,
    "autostart": False,
    "location": weather_summarizer.DEFAULT_LOCATION,
    "latitude": weather_summarizer.DEFAULT_LATITUDE,
    "longitude": weather_summarizer.DEFAULT_LONGITUDE,
    "refresh_minutes": 15,
    "use_ollama": False,
    "ollama_model": weather_summarizer.DEFAULT_OLLAMA_MODEL,
}


def _make_tray_icon() -> QtGui.QIcon:
    pix = QtGui.QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setBrush(QtGui.QColor(56, 189, 248))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(12, 12, 26, 26)
    p.setBrush(QtGui.QColor(226, 232, 240))
    p.drawRoundedRect(18, 28, 36, 22, 11, 11)
    p.end()
    return QtGui.QIcon(pix)


def _acquire_single_instance(server_name: str) -> QLocalServer | None:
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


class _WeatherWorker(QtCore.QObject):
    """Runs weather fetches off the UI thread."""

    finished = QtCore.Signal(bool, str, str)

    def __init__(
        self,
        *,
        latitude: float,
        longitude: float,
        location: str,
        use_ollama: bool,
        ollama_model: str,
    ) -> None:
        super().__init__()
        self._latitude = latitude
        self._longitude = longitude
        self._location = location
        self._use_ollama = use_ollama
        self._ollama_model = ollama_model

    @QtCore.Slot()
    def run(self) -> None:
        try:
            summary, raw = weather_summarizer.get_weather_summary(
                latitude=self._latitude,
                longitude=self._longitude,
                location=self._location,
                use_ollama=self._use_ollama,
                ollama_model=self._ollama_model,
            )
            detail = str(raw.get("time") or "").replace("T", " ")
            self.finished.emit(True, summary, detail)
        except Exception as exc:
            self.finished.emit(False, f"Weather error: {exc}", "")


class WeatherWidget(QtWidgets.QWidget):
    """Compact frosted-glass desktop card showing current weather."""

    def __init__(
        self,
        config_path: str | Path | None = None,
        *,
        layout_lock: LayoutLockClient | None = None,
        register: bool = True,
        auto_refresh: bool = True,
    ) -> None:
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.config_path = Path(config_path) if config_path else (
            app_data_dir("WeatherSummary") / "config.json"
        )
        self.layout_lock = layout_lock or LayoutLockClient()
        self.spec = weather_summary_spec(self.config_path)
        self.config = load_json_config(self.config_path, DEFAULT_CONFIG)
        self._fetch_thread: QThread | None = None
        self._fetch_worker: _WeatherWorker | None = None
        self._closing = False

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setMinimumSize(*MIN_SIZE)
        self.setMaximumSize(*MAX_SIZE)
        self._apply_window_flags()

        w = max(MIN_SIZE[0], min(MAX_SIZE[0], int(self.config.get("w", 320))))
        h = max(MIN_SIZE[1], min(MAX_SIZE[1], int(self.config.get("h", 170))))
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
            int(self.config.get("x", 120)),
            int(self.config.get("y", 120)),
            w,
            h,
            screens,
            fallback_rect=fallback,
        )
        self.setGeometry(x, y, w, h)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self.save_config)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self.update_weather)
        self._apply_refresh_interval()

        self.layout = QtWidgets.QVBoxLayout(self)
        self.layout.setContentsMargins(18, 16, 18, 16)
        self.layout.setSpacing(6)

        header = QtWidgets.QHBoxLayout()
        self.title = QtWidgets.QLabel("Weather")
        self.title.setStyleSheet("font-size: 16px; font-weight: 700; color: #E8ECF2;")
        self.updated_label = QtWidgets.QLabel("")
        self.updated_label.setStyleSheet("font-size: 11px; color: #8B95A7;")
        header.addWidget(self.title)
        header.addStretch(1)
        header.addWidget(self.updated_label)
        self.layout.addLayout(header)

        self.summary_label = QtWidgets.QLabel("Click Refresh to load weather.")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("font-size: 13px; color: #CBD5E1;")
        self.layout.addWidget(self.summary_label, 1)

        footer = QtWidgets.QHBoxLayout()
        self.refresh_btn = QtWidgets.QPushButton("Refresh")
        self.refresh_btn.setFixedWidth(80)
        self.refresh_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.10); color: #E8ECF2; "
            "border: 1px solid rgba(255,255,255,0.16); border-radius: 6px; padding: 4px 10px; }"
            "QPushButton:hover { background: rgba(255,255,255,0.18); }"
        )
        self.refresh_btn.clicked.connect(self.update_weather)
        self.gear_btn = QtWidgets.QPushButton("⚙")
        self.gear_btn.setToolTip("Settings...")
        self.gear_btn.setFixedWidth(32)
        self.gear_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #AEB8CC; border: none; font-size: 14px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        self.gear_btn.clicked.connect(self.open_settings)
        footer.addWidget(self.refresh_btn)
        footer.addStretch(1)
        footer.addWidget(self.gear_btn)
        self.layout.addLayout(footer)

        self.interaction = CardInteractionController(
            self,
            is_locked=lambda: bool(self.config.get("locked", False)),
            min_size=MIN_SIZE,
            max_size=MAX_SIZE,
            margins=EdgeMargins(left=12, right=12, top=12, bottom=12, corner_grip=20),
            on_geometry_changed=self._on_geometry_changed,
            on_geometry_committed=self._on_geometry_committed,
            layout_lock=self.layout_lock,
            widget_key_fn=self._lock_key,
        )

        self.menu_handles = build_widget_menu(
            MenuSpec(
                is_locked=lambda: bool(self.config.get("locked", False)),
                set_locked=self.set_locked,
                on_settings=self.open_settings,
                opacity_presets=(40, 60, 75, 90, 100),
                get_opacity_percent=lambda: int(self.config.get("opacity", 85)),
                set_opacity_percent=self.set_opacity_percent,
                on_set_blur=lambda r: self._update_bg({"blur_radius": float(r)}),
                on_choose_bg=self._choose_background,
                on_reset_bg=lambda: self._update_bg({"image_path": ""}),
                get_autostart=self._get_autostart,
                set_autostart=self._set_autostart,
                layout_lock=self.layout_lock,
                on_quit=self._quit_app,
                top_actions=(
                    MenuActionDef("Refresh weather now", self.update_weather, tag="refresh"),
                ),
                placement_actions=(
                    MenuActionDef(
                        "Always On Top",
                        self.set_always_on_top,
                        checkable=True,
                        is_checked=lambda: bool(self.config.get("always_on_top", True)),
                        tag="always_on_top",
                    ),
                ),
            ),
            parent=self,
        )
        self.context_menu = self.menu_handles.menu
        self.tray: QtWidgets.QSystemTrayIcon | None = None
        if QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QtWidgets.QSystemTrayIcon(_make_tray_icon(), self)
            self.tray.setToolTip(WINDOW_TITLE)
            self.tray.setContextMenu(self.context_menu)
            self.tray.show()

        if register:
            register_widget(self.spec)

        if auto_refresh:
            QTimer.singleShot(50, self.update_weather)

    def _lock_key(self) -> str:
        proc = Path(sys.executable).name if getattr(sys, "executable", "") else ""
        if proc.lower() in {p.lower() for p in self.spec.process_names}:
            return self.spec.lock_key(proc)
        return self.spec.lock_key()

    def _autostart_command(self) -> str:
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}"'
        return f'"{sys.executable}" "{Path(__file__).resolve()}"'

    def _get_autostart(self) -> bool:
        return get_os_autostart(AUTOSTART_ENTRY)

    def _set_autostart(self, enabled: bool) -> None:
        if set_os_autostart(AUTOSTART_ENTRY, self._autostart_command(), bool(enabled)):
            self.config["autostart"] = bool(enabled)
            self.save_config()

    def _update_bg(self, updates: dict[str, Any]) -> None:
        save_background_config(updates)
        self.update()

    def _apply_window_flags(self) -> None:
        was_visible = self.isVisible()
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self.config.get("always_on_top", True):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        if was_visible:
            self.show()

    def _apply_refresh_interval(self) -> None:
        mins = max(1, min(1440, int(self.config.get("refresh_minutes", 15))))
        self.config["refresh_minutes"] = mins
        self._refresh_timer.setInterval(mins * 60 * 1000)
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _quit_app(self) -> None:
        self._closing = True
        self._refresh_timer.stop()
        if self.tray is not None:
            self.tray.hide()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.quit()

    def save_config(self) -> None:
        self.config["x"] = self.x()
        self.config["y"] = self.y()
        self.config["w"] = self.width()
        self.config["h"] = self.height()
        save_json_config(self.config_path, self.config, preserve_disk_unknown=True)

    def _on_geometry_changed(self, _x: int, _y: int, _w: int, _h: int) -> None:
        self._save_timer.start()

    def _on_geometry_committed(self, _x: int, _y: int, _w: int, _h: int) -> None:
        self._save_timer.stop()
        self.save_config()
        nx, ny, nw, nh = native_window_rect(self)
        self.layout_lock.sync_widget_geometry(self._lock_key(), nx, ny, nw, nh)

    def set_locked(self, locked: bool) -> None:
        self.config["locked"] = bool(locked)
        if locked:
            self.interaction.cancel()
        self.save_config()
        nx, ny, nw, nh = native_window_rect(self)
        self.layout_lock.sync_widget_geometry(self._lock_key(), nx, ny, nw, nh)
        self.update()

    def set_always_on_top(self, enabled: bool) -> None:
        self.config["always_on_top"] = bool(enabled)
        self._apply_window_flags()
        self.save_config()

    def set_opacity_percent(self, percent: int) -> None:
        self.config["opacity"] = max(20, min(100, int(percent)))
        self.save_config()
        self.update()

    def _choose_background(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Choose Widget Background Image",
            pictures_dir(),
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path and os.path.isfile(path):
            self._update_bg({"image_path": path})

    def build_settings_dialog(self) -> WidgetSettingsShell:
        weather_tab = QtWidgets.QWidget()
        weather_tab.setObjectName("settingsPage")
        form = QtWidgets.QFormLayout(weather_tab)
        form.setContentsMargins(12, 12, 12, 12)
        form.setSpacing(8)

        loc_edit = QtWidgets.QLineEdit(str(self.config.get("location", weather_summarizer.DEFAULT_LOCATION)))
        lat_spin = QtWidgets.QDoubleSpinBox()
        lat_spin.setRange(-90.0, 90.0)
        lat_spin.setDecimals(4)
        lat_spin.setValue(float(self.config.get("latitude", weather_summarizer.DEFAULT_LATITUDE)))

        lon_spin = QtWidgets.QDoubleSpinBox()
        lon_spin.setRange(-180.0, 180.0)
        lon_spin.setDecimals(4)
        lon_spin.setValue(float(self.config.get("longitude", weather_summarizer.DEFAULT_LONGITUDE)))

        refresh_spin = QtWidgets.QSpinBox()
        refresh_spin.setRange(1, 1440)
        refresh_spin.setSuffix(" min")
        refresh_spin.setValue(int(self.config.get("refresh_minutes", 15)))

        ollama_check = QtWidgets.QCheckBox("Summarize with local Ollama (falls back to plain text)")
        ollama_check.setChecked(bool(self.config.get("use_ollama", False)))
        model_edit = QtWidgets.QLineEdit(
            str(self.config.get("ollama_model", weather_summarizer.DEFAULT_OLLAMA_MODEL))
        )

        refresh_now = QtWidgets.QPushButton("Refresh weather now")
        refresh_now.setAutoDefault(False)
        refresh_now.clicked.connect(self.update_weather)

        form.addRow("Location label", loc_edit)
        form.addRow("Latitude", lat_spin)
        form.addRow("Longitude", lon_spin)
        form.addRow("Auto-refresh", refresh_spin)
        form.addRow("", ollama_check)
        form.addRow("Ollama model", model_edit)
        form.addRow("Action", refresh_now)

        appearance = AppearanceSection(
            read_background_config(),
            card_opacity_percent=int(self.config.get("opacity", 85)),
        )
        behavior = BehaviorLayoutSection(
            locked=bool(self.config.get("locked", False)),
            autostart=self._get_autostart(),
            always_on_top=bool(self.config.get("always_on_top", True)),
            layout_lock=self.layout_lock,
        )
        dlg = WidgetSettingsShell(
            f"{WINDOW_TITLE} Settings",
            "Configure location, optional Ollama summaries, shared appearance, and layout.",
            primary_tab_title="Weather",
            primary_widget=weather_tab,
            appearance=appearance,
            behavior=behavior,
            parent=self,
        )
        dlg._weather_fields = {  # type: ignore[attr-defined]
            "location": loc_edit,
            "latitude": lat_spin,
            "longitude": lon_spin,
            "refresh_minutes": refresh_spin,
            "use_ollama": ollama_check,
            "ollama_model": model_edit,
        }
        return dlg

    def open_settings(self) -> None:
        dlg = self.build_settings_dialog()
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            fields = getattr(dlg, "_weather_fields", {})
            if fields:
                self.config["location"] = fields["location"].text().strip() or weather_summarizer.DEFAULT_LOCATION
                self.config["latitude"] = float(fields["latitude"].value())
                self.config["longitude"] = float(fields["longitude"].value())
                self.config["refresh_minutes"] = int(fields["refresh_minutes"].value())
                self.config["use_ollama"] = bool(fields["use_ollama"].isChecked())
                self.config["ollama_model"] = (
                    fields["ollama_model"].text().strip() or weather_summarizer.DEFAULT_OLLAMA_MODEL
                )
                self._apply_refresh_interval()

            prev_top = bool(self.config.get("always_on_top", True))
            vals = dlg.behavior.values() if dlg.behavior else {}
            if "autostart" in vals:
                self._set_autostart(bool(vals["autostart"]))
                vals = {k: v for k, v in vals.items() if k != "autostart"}
            self.config.update(vals)
            if bool(self.config.get("always_on_top", True)) != prev_top:
                self._apply_window_flags()
            if self.config.get("locked"):
                self.interaction.cancel()

            bg_upd = dlg.appearance.background_updates() if dlg.appearance else {}
            if bg_upd:
                save_background_config(bg_upd)
            op = dlg.appearance.opacity_update() if dlg.appearance else None
            if op is not None:
                self.config["opacity"] = op

            self.save_config()
            nx, ny, nw, nh = native_window_rect(self)
            self.layout_lock.sync_widget_geometry(self._lock_key(), nx, ny, nw, nh)
            self.menu_handles.sync()
            self.update()
            self.update_weather()

    def update_weather(self) -> None:
        if self._fetch_thread is not None and self._fetch_thread.isRunning():
            return
        self.summary_label.setText("Updating...")
        self.refresh_btn.setEnabled(False)
        thread = QThread(self)
        worker = _WeatherWorker(
            latitude=float(self.config.get("latitude", weather_summarizer.DEFAULT_LATITUDE)),
            longitude=float(self.config.get("longitude", weather_summarizer.DEFAULT_LONGITUDE)),
            location=str(self.config.get("location", weather_summarizer.DEFAULT_LOCATION)),
            use_ollama=bool(self.config.get("use_ollama", False)),
            ollama_model=str(self.config.get("ollama_model", weather_summarizer.DEFAULT_OLLAMA_MODEL)),
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_weather_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(self._on_fetch_thread_done)
        self._fetch_thread = thread
        self._fetch_worker = worker
        thread.start()

    @QtCore.Slot(bool, str, str)
    def _on_weather_finished(self, ok: bool, summary: str, detail: str) -> None:
        self.summary_label.setText(summary or "No weather summary available.")
        self.updated_label.setText(detail if ok else "Error")
        self.refresh_btn.setEnabled(True)

    @QtCore.Slot()
    def _on_fetch_thread_done(self) -> None:
        if self._fetch_worker is not None:
            self._fetch_worker.deleteLater()
            self._fetch_worker = None
        if self._fetch_thread is not None:
            self._fetch_thread.deleteLater()
            self._fetch_thread = None

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QtGui.QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)

        opacity_pct = max(20, min(100, int(self.config.get("opacity", 85))))
        alpha = int(round(255 * (opacity_pct / 100.0)))
        painter.fillPath(path, QtGui.QColor(16, 18, 24, alpha))
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 36), 1.0))
        painter.drawPath(path)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self.interaction.handle_mouse_press(event):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self.interaction.handle_mouse_move(event):
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self.interaction.handle_mouse_release(event):
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        popup_card_menu(self.context_menu, event.globalPos())
        event.accept()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self.interaction.cancel()
        super().hideEvent(event)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._refresh_timer.stop()
        self.interaction.cancel()
        if self._fetch_thread is not None and self._fetch_thread.isRunning():
            self._fetch_thread.quit()
            self._fetch_thread.wait(1500)
        if self.tray is not None:
            self.tray.hide()
        super().closeEvent(event)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Desktop Widgets — Weather Summary")
    parser.add_argument("--selftest", action="store_true", help="Instantiate offscreen without network or registry writes")
    parser.add_argument("--settings", action="store_true", help="Open Settings on launch")
    args = parser.parse_args(argv)

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)

    if args.selftest:
        w = WeatherWidget(register=False, auto_refresh=False)
        w.close()
        return 0

    server = _acquire_single_instance(instance_key(SINGLE_INSTANCE_BASE))
    if server is None:
        return 0

    widget = WeatherWidget(register=True, auto_refresh=True)
    widget.show()
    if args.settings:
        QTimer.singleShot(200, widget.open_settings)
    app._instance_server = server  # type: ignore[attr-defined]
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
