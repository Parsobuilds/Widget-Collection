"""Minimal reference widget showing how future widgets adopt widget_core."""

from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    _REPO_ROOT = str(Path(__file__).resolve().parents[2])
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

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
from widget_core.menu import MenuActionDef, MenuSpec, build_widget_menu, popup_card_menu
from widget_core.registry import WidgetSpec, register_widget
from widget_core.settings_shell import (
    AppearanceSection,
    BehaviorLayoutSection,
    WidgetSettingsShell,
)

WINDOW_TITLE = "Sample Future Widget"
MIN_SIZE = (260, 150)
MAX_SIZE = (640, 520)

DEFAULT_CONFIG: dict = {
    "x": 120,
    "y": 120,
    "w": 300,
    "h": 180,
    "locked": False,
    "always_on_top": False,
    "opacity": 75,
    "note": "Sample widget text",
}


def sample_widget_spec(config_path: str | Path | None = None) -> WidgetSpec:
    cfg = str(config_path or (app_data_dir("SampleFutureWidget", create=False) / "config.json"))
    return WidgetSpec(
        widget_id="sample_future_widget",
        display_name=WINDOW_TITLE,
        window_title=WINDOW_TITLE,
        process_names=["pythonw.exe", "python.exe", "SampleFutureWidget.exe"],
        config_path=cfg,
        pinned_restart=False,
        executable_name="SampleFutureWidget.exe",
        min_size=MIN_SIZE,
        max_size=MAX_SIZE,
        supports_always_on_top=True,
        supports_desktop_pin=False,
        supports_opacity=True,
        supports_autostart=True,
        supports_settings=True,
    )


class SampleNoteWidget(QtWidgets.QWidget):
    """Minimal contract-compliant card used in docs and integration tests."""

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
            app_data_dir("SampleFutureWidget") / "config.json"
        )
        self.layout_lock = layout_lock or LayoutLockClient()
        self.spec = sample_widget_spec(self.config_path)
        self.config = load_json_config(self.config_path, DEFAULT_CONFIG)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | (Qt.WindowType.WindowStaysOnTopHint if self.config.get("always_on_top") else Qt.WindowType.Widget)
        )
        self.setMouseTracking(True)
        self.setMinimumSize(*MIN_SIZE)
        self.setMaximumSize(*MAX_SIZE)

        w = max(MIN_SIZE[0], min(MAX_SIZE[0], int(self.config.get("w", 300))))
        h = max(MIN_SIZE[1], min(MAX_SIZE[1], int(self.config.get("h", 180))))
        screens = [(s.availableGeometry().x(), s.availableGeometry().y(),
                    s.availableGeometry().width(), s.availableGeometry().height())
                   for s in QtGui.QGuiApplication.screens()]
        x, y = clamp_to_screens(int(self.config.get("x", 120)), int(self.config.get("y", 120)), w, h, screens)
        self.setGeometry(x, y, w, h)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        self.title_lbl = QtWidgets.QLabel(WINDOW_TITLE)
        self.note_lbl = QtWidgets.QLabel(str(self.config.get("note", "")))
        self.note_lbl.setWordWrap(True)
        lay.addWidget(self.title_lbl)
        lay.addWidget(self.note_lbl, 1)

        self.interaction = CardInteractionController(
            self,
            is_locked=lambda: bool(self.config.get("locked", False)),
            min_size=MIN_SIZE,
            max_size=MAX_SIZE,
            margins=EdgeMargins(left=12, right=12, top=12, bottom=12, corner_grip=20),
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
                get_opacity_percent=lambda: int(self.config.get("opacity", 75)),
                set_opacity_percent=self.set_opacity_percent,
                on_set_blur=lambda r: save_background_config({"blur_radius": float(r)}),
                on_reset_bg=lambda: save_background_config({"image_path": ""}),
                get_autostart=self._get_autostart,
                set_autostart=self._set_autostart,
                layout_lock=self.layout_lock,
                on_quit=QtWidgets.QApplication.instance().quit,
                top_actions=(
                    MenuActionDef("Refresh Note", self.refresh_note, tag="refresh"),
                ),
            ),
            parent=self,
        )
        self.context_menu = self.menu_handles.menu

        if register:
            register_widget(self.spec)

    def save_config(self) -> None:
        self.config["x"] = self.x()
        self.config["y"] = self.y()
        self.config["w"] = self.width()
        self.config["h"] = self.height()
        save_json_config(self.config_path, self.config, preserve_disk_unknown=True)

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
        return get_os_autostart("DesktopWidgets.SampleFutureWidget")

    def _on_geometry_committed(self, _x: int, _y: int, _w: int, _h: int) -> None:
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

    def set_opacity_percent(self, percent: int) -> None:
        self.config["opacity"] = int(percent)
        self.save_config()
        self.update()

    def _set_autostart(self, enabled: bool) -> None:
        ok = set_os_autostart("DesktopWidgets.SampleFutureWidget", self._autostart_command(), bool(enabled))
        if ok:
            self.config["autostart"] = bool(enabled)
            self.save_config()

    def refresh_note(self) -> None:
        self.note_lbl.setText(str(self.config.get("note", "")))

    def build_settings_dialog(self) -> WidgetSettingsShell:
        general = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(general)
        note_edit = QtWidgets.QLineEdit(str(self.config.get("note", "")))
        form.addRow("Note text", note_edit)
        appearance = AppearanceSection(
            read_background_config(),
            card_opacity_percent=int(self.config.get("opacity", 75)),
        )
        behavior = BehaviorLayoutSection(
            locked=bool(self.config.get("locked", False)),
            autostart=self._get_autostart(),
            always_on_top=bool(self.config.get("always_on_top", False)),
            layout_lock=self.layout_lock,
        )
        dlg = WidgetSettingsShell(
            f"{WINDOW_TITLE} Settings",
            "Configure note text, shared appearance, and layout options.",
            primary_tab_title="Note",
            primary_widget=general,
            appearance=appearance,
            behavior=behavior,
            parent=self,
        )
        dlg._note_edit = note_edit  # type: ignore[attr-defined]
        return dlg

    def open_settings(self) -> None:
        dlg = self.build_settings_dialog()
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.config["note"] = dlg._note_edit.text()  # type: ignore[attr-defined]
            vals = dlg.behavior.values() if dlg.behavior else {}
            if "autostart" in vals:
                self._set_autostart(bool(vals["autostart"]))
                vals = {k: v for k, v in vals.items() if k != "autostart"}
            self.config.update(vals)
            bg_upd = dlg.appearance.background_updates() if dlg.appearance else {}
            if bg_upd:
                save_background_config(bg_upd)
            op = dlg.appearance.opacity_update() if dlg.appearance else None
            if op is not None:
                self.config["opacity"] = op
            self.refresh_note()
            self.save_config()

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
    args = list(sys.argv[1:] if argv is None else argv)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    if "--selftest" in args:
        w = SampleNoteWidget(register=False)
        w.close()
        return 0
    w = SampleNoteWidget(register=True)
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
