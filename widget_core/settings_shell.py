"""Shared dark frosted-glass settings shell and reusable sections."""

from __future__ import annotations

import os
from typing import Callable

from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import QStandardPaths

from .config import is_linux
from .layout_lock import LayoutLockClient

C_CARD = "#101218"
C_PANEL = "#171A22"
C_FIELD = "#0B0D12"
C_BORDER = "#2A3040"
C_ACCENT = "#E0662B"
C_GREEN = "#34D399"
C_AMBER = "#F59E0B"
C_RED = "#EF4444"
C_LABEL = "#8A93A6"
C_VALUE = "#E8ECF2"

IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.webp *.bmp)"

SETTINGS_STYLE = f"""
QDialog {{ background: {C_CARD}; }}
QWidget#settingsPage {{ background: transparent; }}
QTabWidget::pane {{
    border: 1px solid {C_BORDER};
    border-radius: 8px;
    background: {C_PANEL};
    top: -1px;
}}
QTabBar::tab {{
    background: {C_CARD};
    color: {C_LABEL};
    border: 1px solid {C_BORDER};
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 14px;
    margin-right: 4px;
    font-size: 13px;
}}
QTabBar::tab:selected {{
    background: {C_PANEL};
    color: {C_VALUE};
    border-color: {C_ACCENT};
}}
QGroupBox {{
    color: {C_VALUE};
    border: 1px solid {C_BORDER};
    border-radius: 8px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-size: 13px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: {C_ACCENT};
}}
QLabel {{ color: {C_VALUE}; font-size: 13px; background: transparent; }}
QLabel[role="muted"] {{ color: {C_LABEL}; font-size: 12px; }}
QLabel[role="title"] {{ font-size: 18px; font-weight: 600; }}
QLabel[role="heading"] {{ color: {C_ACCENT}; font-size: 12px; font-weight: 600; }}
QLabel[role="ok"] {{ color: {C_GREEN}; }}
QLabel[role="warn"] {{ color: {C_AMBER}; }}
QLabel[role="bad"] {{ color: {C_RED}; }}
QFrame#row {{ background: {C_PANEL}; border: 1px solid {C_BORDER}; border-radius: 10px; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background: {C_FIELD}; color: {C_VALUE}; border: 1px solid {C_BORDER};
    border-radius: 6px; padding: 6px 8px; font-size: 13px; min-height: 18px;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {C_ACCENT};
}}
QComboBox QAbstractItemView {{
    background: {C_FIELD}; color: {C_VALUE}; selection-background-color: {C_BORDER};
}}
QPushButton {{
    background: {C_PANEL}; color: {C_VALUE}; border: 1px solid {C_BORDER};
    border-radius: 6px; padding: 6px 14px; font-size: 13px;
}}
QPushButton:hover {{ border-color: {C_ACCENT}; }}
QPushButton:disabled {{ color: {C_LABEL}; border-color: {C_BORDER}; }}
QPushButton[primary="true"] {{
    background: {C_ACCENT}; color: #06222A; border: none; font-weight: 600;
}}
QPushButton[primary="true"]:disabled {{ background: {C_BORDER}; color: {C_LABEL}; }}
QCheckBox {{ color: {C_VALUE}; font-size: 13px; spacing: 8px; }}
QCheckBox::indicator {{ width: 34px; height: 18px; border-radius: 9px;
    background: {C_BORDER}; }}
QCheckBox::indicator:checked {{ background: {C_ACCENT}; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
"""


def pictures_dir() -> str:
    """Return the user's Pictures folder, falling back to home."""
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
    return folder if folder and os.path.isdir(folder) else os.path.expanduser("~")


def _to_float(value: object, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _make_slider(low: int, high: int, value: int, suffix: str) -> tuple[QtWidgets.QSlider, QtWidgets.QLabel]:
    slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
    slider.setRange(low, high)
    slider.setValue(max(low, min(high, value)))
    label = QtWidgets.QLabel(f"{slider.value()}{suffix}")
    label.setMinimumWidth(48)
    slider.valueChanged.connect(lambda v, lab=label, suf=suffix: lab.setText(f"{v}{suf}"))
    return slider, label


def _slider_row(slider: QtWidgets.QSlider, label: QtWidgets.QLabel) -> QtWidgets.QWidget:
    holder = QtWidgets.QWidget()
    row = QtWidgets.QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(slider, 1)
    row.addWidget(label)
    return holder


class AppearanceSection(QtWidgets.QWidget):
    """Shared Background & Blur settings section (tracks only changed keys)."""

    background_chosen = QtCore.Signal(str)

    def __init__(
        self,
        background: dict | None = None,
        *,
        fallback_tint: float = 0.5,
        card_opacity_percent: int | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self._bg = dict(background or {})
        self._image_path = str(self._bg.get("image_path") or "")
        self._start_image = self._image_path
        self._start_blur = _to_float(self._bg.get("blur_radius"), 6.0)
        self._start_tint = _to_float(self._bg.get("tint_opacity"), fallback_tint)
        self._start_card_opacity = card_opacity_percent

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        box = QtWidgets.QGroupBox("Shared Background & Blur")
        form = QtWidgets.QFormLayout(box)
        note = QtWidgets.QLabel(
            "Shared across all Desktop Widgets. Changes only modify the keys you edit."
        )
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        form.addRow(note)

        img_row = QtWidgets.QHBoxLayout()
        self.image_label = QtWidgets.QLabel()
        self.image_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.choose_btn = QtWidgets.QPushButton("Choose...")
        self.choose_btn.setAutoDefault(False)
        self.choose_btn.clicked.connect(self._choose_image)
        self.clear_btn = QtWidgets.QPushButton("Clear")
        self.clear_btn.setAutoDefault(False)
        self.clear_btn.clicked.connect(self._clear_image)
        img_row.addWidget(self.image_label, 1)
        img_row.addWidget(self.choose_btn)
        img_row.addWidget(self.clear_btn)
        form.addRow("Image", img_row)

        self.blur_slider, self.blur_value = _make_slider(0, 60, int(round(self._start_blur)), " px")
        form.addRow("Blur", _slider_row(self.blur_slider, self.blur_value))

        self.tint_slider, self.tint_value = _make_slider(
            0, 95, int(round(self._start_tint * 100)), " %"
        )
        form.addRow("Dark tint", _slider_row(self.tint_slider, self.tint_value))
        layout.addWidget(box)

        self.opacity_slider: QtWidgets.QSlider | None = None
        self.opacity_value: QtWidgets.QLabel | None = None
        if card_opacity_percent is not None:
            op_box = QtWidgets.QGroupBox("Card Opacity (when using desktop wallpaper)")
            op_form = QtWidgets.QFormLayout(op_box)
            self.opacity_slider, self.opacity_value = _make_slider(
                20, 100, int(card_opacity_percent), " %"
            )
            op_form.addRow("Opacity", _slider_row(self.opacity_slider, self.opacity_value))
            layout.addWidget(op_box)

        layout.addStretch(1)
        self._show_image()

    def _show_image(self) -> None:
        self.image_label.setText(
            os.path.basename(self._image_path)
            if self._image_path
            else "None (uses the desktop wallpaper)"
        )
        self.image_label.setToolTip(self._image_path)

    def _choose_image(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Choose Widget Background Image", pictures_dir(), IMAGE_FILTER
        )
        if path and os.path.isfile(path):
            self._image_path = path
            self._show_image()
            self.background_chosen.emit(path)

    def _clear_image(self) -> None:
        self._image_path = ""
        self._show_image()
        self.background_chosen.emit("")

    def background_updates(self) -> dict:
        """Return only keys of ``widget_background.json`` changed by the user."""
        updates: dict = {}
        if self._image_path != self._start_image:
            updates["image_path"] = self._image_path
        if self.blur_slider.value() != int(round(self._start_blur)):
            updates["blur_radius"] = float(self.blur_slider.value())
        if self.tint_slider.value() != int(round(self._start_tint * 100)):
            updates["tint_opacity"] = round(self.tint_slider.value() / 100.0, 2)
        return updates

    def opacity_update(self) -> int | None:
        """Return updated card opacity percent if changed, else None."""
        if self.opacity_slider is None or self._start_card_opacity is None:
            return None
        val = int(self.opacity_slider.value())
        return val if val != int(self._start_card_opacity) else None


class BehaviorLayoutSection(QtWidgets.QWidget):
    """Standardized local lock, placement, startup, and global layout lock section."""

    def __init__(
        self,
        *,
        locked: bool = False,
        autostart: bool | None = None,
        always_on_top: bool | None = None,
        drag_on_desktop: bool | None = None,
        layout_lock: LayoutLockClient | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self._layout_lock = layout_lock or LayoutLockClient()

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        local_box = QtWidgets.QGroupBox("This Card")
        local_lay = QtWidgets.QVBoxLayout(local_box)
        self.lock_check = QtWidgets.QCheckBox("Lock Position (disable direct drag/resize)")
        self.lock_check.setChecked(bool(locked))
        local_lay.addWidget(self.lock_check)

        self.always_on_top_check: QtWidgets.QCheckBox | None = None
        if always_on_top is not None:
            self.always_on_top_check = QtWidgets.QCheckBox("Always On Top")
            self.always_on_top_check.setChecked(bool(always_on_top))
            local_lay.addWidget(self.always_on_top_check)

        self.drag_on_desktop_check: QtWidgets.QCheckBox | None = None
        if drag_on_desktop is not None:
            self.drag_on_desktop_check = QtWidgets.QCheckBox("Drag on Desktop (while pinned)")
            self.drag_on_desktop_check.setChecked(bool(drag_on_desktop))
            local_lay.addWidget(self.drag_on_desktop_check)

        self.autostart_check: QtWidgets.QCheckBox | None = None
        if autostart is not None:
            label = "Start when I sign in" if is_linux() else "Start with Windows"
            self.autostart_check = QtWidgets.QCheckBox(label)
            self.autostart_check.setChecked(bool(autostart))
            local_lay.addWidget(self.autostart_check)

        layout.addWidget(local_box)

        global_box = QtWidgets.QGroupBox("Global Desktop Layout Lock")
        global_lay = QtWidgets.QVBoxLayout(global_box)
        note = QtWidgets.QLabel(
            "Global layout lock tracks every registered widget and desktop icon across monitor "
            "layouts. It is separate from this card's local Lock Position setting."
        )
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        global_lay.addWidget(note)

        self.global_status_label = QtWidgets.QLabel("")
        self.global_status_label.setObjectName("globalLockStatus")
        self.global_status_label.setWordWrap(True)
        global_lay.addWidget(self.global_status_label)

        btn_row = QtWidgets.QHBoxLayout()
        self.rearrange_btn = QtWidgets.QPushButton("Rearrange Desktop...")
        self.rearrange_btn.setAutoDefault(False)
        self.rearrange_btn.clicked.connect(lambda: self._on_rearrange())
        self.save_lock_btn = QtWidgets.QPushButton("Save & Lock Layout")
        self.save_lock_btn.setAutoDefault(False)
        self.save_lock_btn.clicked.connect(lambda: self._on_set_locked(True))
        self.unlock_btn = QtWidgets.QPushButton("Unlock Layout")
        self.unlock_btn.setAutoDefault(False)
        self.unlock_btn.clicked.connect(lambda: self._on_set_locked(False))
        btn_row.addWidget(self.rearrange_btn)
        btn_row.addWidget(self.save_lock_btn)
        btn_row.addWidget(self.unlock_btn)
        btn_row.addStretch(1)
        global_lay.addLayout(btn_row)
        layout.addWidget(global_box)
        layout.addStretch(1)
        self.refresh_global_status()

    def _on_rearrange(self) -> None:
        self._layout_lock.open_rearrange()
        self.refresh_global_status()

    def _on_set_locked(self, locked: bool) -> None:
        self._layout_lock.set_global_locked(locked)
        self.refresh_global_status()

    def refresh_global_status(self) -> None:
        st = self._layout_lock.status()
        self.global_status_label.setText(st.summary_text())
        role = "ok" if (st.available and st.enforcing) else ("warn" if st.available else "muted")
        self.global_status_label.setProperty("role", role)
        self.global_status_label.style().unpolish(self.global_status_label)
        self.global_status_label.style().polish(self.global_status_label)
        self.rearrange_btn.setEnabled(st.available)
        self.save_lock_btn.setEnabled(st.available)
        self.unlock_btn.setEnabled(st.available and st.profile_exists and bool(st.saved_locked or st.locked))

    def values(self) -> dict[str, bool]:
        """Collect current checkbox values."""
        result: dict[str, bool] = {"locked": self.lock_check.isChecked()}
        if self.always_on_top_check is not None:
            result["always_on_top"] = self.always_on_top_check.isChecked()
        if self.drag_on_desktop_check is not None:
            result["drag_on_desktop"] = self.drag_on_desktop_check.isChecked()
        if self.autostart_check is not None:
            result["autostart"] = self.autostart_check.isChecked()
        return result


class WidgetSettingsShell(QtWidgets.QDialog):
    """Consistent dark frosted tabbed Settings dialog shell for all widgets."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        *,
        appearance: AppearanceSection | None = None,
        behavior: BehaviorLayoutSection | None = None,
        primary_tab_title: str = "General",
        primary_widget: QtWidgets.QWidget | None = None,
        mode: str = "ok_cancel",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(500, 440)
        self.resize(560, 560)
        self.setStyleSheet(SETTINGS_STYLE)
        self.appearance = appearance
        self.behavior = behavior

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        head = QtWidgets.QLabel(title)
        head.setProperty("role", "title")
        outer.addWidget(head)
        if subtitle:
            sub = QtWidgets.QLabel(subtitle)
            sub.setProperty("role", "muted")
            sub.setWordWrap(True)
            outer.addWidget(sub)

        self.tabs = QtWidgets.QTabWidget()
        outer.addWidget(self.tabs, 1)

        if primary_widget is not None:
            self.tabs.addTab(primary_widget, primary_tab_title)
        if appearance is not None:
            self.tabs.addTab(appearance, "Appearance")
        if behavior is not None:
            self.tabs.addTab(behavior, "Layout & Startup")

        if mode == "close":
            buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(self.close)
        else:
            buttons = QtWidgets.QDialogButtonBox(
                QtWidgets.QDialogButtonBox.StandardButton.Ok
                | QtWidgets.QDialogButtonBox.StandardButton.Cancel
            )
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)
        self.button_box = buttons
        outer.addWidget(buttons)
