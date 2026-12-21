"""Now Playing desktop widget built on widget_core."""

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
from PySide6.QtCore import QTimer, Qt

from widget_core.config import (
    app_data_dir,
    get_os_autostart,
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

WINDOW_TITLE = 'Now Playing'
WIDGET_ID = 'now_playing'
AUTOSTART_ENTRY = "DesktopWidgets.NowPlaying"
MIN_SIZE = (260, 150)
MAX_SIZE = (700, 600)

DEFAULT_CONFIG: dict[str, Any] = {
    "x": 160,
    "y": 160,
    "w": 320,
    "h": 180,
    "locked": False,
    "always_on_top": True,
    "opacity": 85,
    "autostart": False,
    "message": "Edit now_playing.py to plug in your own data source!",
}


def widget_spec(config_path: str | Path | None = None) -> WidgetSpec:
    cfg = str(config_path or (app_data_dir('NowPlaying', create=False) / "config.json"))
    return WidgetSpec(
        widget_id=WIDGET_ID,
        display_name=WINDOW_TITLE,
        window_title=WINDOW_TITLE,
        process_names=["pythonw.exe", "python.exe", 'NowPlaying.exe'],
        config_path=cfg,
        pinned_restart=False,
        executable_name='NowPlaying.exe',
        min_size=MIN_SIZE,
        max_size=MAX_SIZE,
        supports_always_on_top=True,
        supports_desktop_pin=False,
        supports_opacity=True,
        supports_autostart=True,
        supports_settings=True,
    )


class NowPlayingWidget(QtWidgets.QWidget):
    """Contract-compliant frosted-glass starter card."""

    def __init__(
        self,
        config_path: str | Path | None = None,
        *,
        layout_lock: LayoutLockClient | None = None,
        register: bool = True,
    ) -> None:
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.config_path = Path(config_path) if config_path else (
            app_data_dir('NowPlaying') / "config.json"
        )
        self.layout_lock = layout_lock or LayoutLockClient()
        self.spec = widget_spec(self.config_path)
        self.config = load_json_config(self.config_path, DEFAULT_CONFIG)

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setMinimumSize(*MIN_SIZE)
        self.setMaximumSize(*MAX_SIZE)
        self._apply_window_flags()

        w = max(MIN_SIZE[0], min(MAX_SIZE[0], int(self.config.get("w", 320))))
        h = max(MIN_SIZE[1], min(MAX_SIZE[1], int(self.config.get("h", 180))))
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
            int(self.config.get("x", 160)),
            int(self.config.get("y", 160)),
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

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        self.title_label = QtWidgets.QLabel(WINDOW_TITLE)
        self.title_label.setStyleSheet("font-size: 16px; font-weight: 700; color: #E8ECF2;")
        self.body_label = QtWidgets.QLabel(str(self.config.get("message", "")))
        self.body_label.setWordWrap(True)
        self.body_label.setStyleSheet("font-size: 13px; color: #CBD5E1;")
        lay.addWidget(self.title_label)
        lay.addWidget(self.body_label, 1)

        self.interaction = CardInteractionController(
            self,
            is_locked=lambda: bool(self.config.get("locked", False)),
            min_size=MIN_SIZE,
            max_size=MAX_SIZE,
            margins=EdgeMargins(left=12, right=12, top=12, bottom=12, corner_grip=20),
            on_geometry_changed=lambda *_a: self._save_timer.start(),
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
                on_set_blur=lambda r: save_background_config({"blur_radius": float(r)}),
                on_choose_bg=self._choose_background,
                on_reset_bg=lambda: save_background_config({"image_path": ""}),
                get_autostart=self._get_autostart,
                set_autostart=self._set_autostart,
                layout_lock=self.layout_lock,
                on_quit=self._quit_app,
                top_actions=(
                    MenuActionDef("Refresh", self.refresh_content, tag="refresh"),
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

        if register:
            register_widget(self.spec)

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

    def _apply_window_flags(self) -> None:
        was_visible = self.isVisible()
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self.config.get("always_on_top", True):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        if was_visible:
            self.show()

    def _quit_app(self) -> None:
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.quit()

    def save_config(self) -> None:
        self.config["x"] = self.x()
        self.config["y"] = self.y()
        self.config["w"] = self.width()
        self.config["h"] = self.height()
        save_json_config(self.config_path, self.config, preserve_disk_unknown=True)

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

    def refresh_content(self) -> None:
        self.body_label.setText(str(self.config.get("message", "")))

    def _choose_background(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Choose Widget Background Image",
            pictures_dir(),
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path and os.path.isfile(path):
            save_background_config({"image_path": path})

    def build_settings_dialog(self) -> WidgetSettingsShell:
        primary = QtWidgets.QWidget()
        primary.setObjectName("settingsPage")
        form = QtWidgets.QFormLayout(primary)
        msg_edit = QtWidgets.QLineEdit(str(self.config.get("message", "")))
        form.addRow("Message", msg_edit)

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
            "Configure your widget, shared appearance, and layout options.",
            primary_tab_title=WINDOW_TITLE,
            primary_widget=primary,
            appearance=appearance,
            behavior=behavior,
            parent=self,
        )
        dlg._msg_edit = msg_edit  # type: ignore[attr-defined]
        return dlg

    def open_settings(self) -> None:
        dlg = self.build_settings_dialog()
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.config["message"] = dlg._msg_edit.text()  # type: ignore[attr-defined]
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
            self.refresh_content()
            self.save_config()
            nx, ny, nw, nh = native_window_rect(self)
            self.layout_lock.sync_widget_geometry(self._lock_key(), nx, ny, nw, nh)
            self.menu_handles.sync()
            self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QtGui.QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        alpha = int(round(255 * (max(20, min(100, int(self.config.get("opacity", 85)))) / 100.0)))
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=WINDOW_TITLE)
    parser.add_argument("--selftest", action="store_true", help="Run offscreen without registering")
    args = parser.parse_args(argv)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    if args.selftest:
        w = NowPlayingWidget(register=False)
        w.close()
        return 0
    w = NowPlayingWidget(register=True)
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
