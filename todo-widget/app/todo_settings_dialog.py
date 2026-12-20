"""Settings dialog for the Desktop To-Do Widget built on widget_core.settings_shell."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    REPO_ROOT = str(Path(__file__).resolve().parents[2])
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)

from PySide6 import QtCore, QtWidgets

from widget_core.layout_lock import LayoutLockClient
from widget_core.settings_shell import (
    AppearanceSection,
    BehaviorLayoutSection,
    WidgetSettingsShell,
)


def open_file_in_os(path: str) -> bool:
    """Open a data file (or its parent folder if missing yet) with the OS handler."""
    if not path:
        return False
    target = path if os.path.exists(path) else os.path.dirname(os.path.abspath(path))
    if not target or not os.path.exists(target):
        return False
    try:
        if sys.platform == "win32":
            os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
        return True
    except OSError:
        return False


class TodoSettingsDialog(WidgetSettingsShell):
    """Tabbed Settings window for To-Do Widget (To-Do, Appearance, Layout & Startup)."""

    def __init__(
        self,
        *,
        current_tab: str = "tasks",
        todo_path: str = "",
        goals_path: str = "",
        background: dict | None = None,
        current_tint: float = 0.5,
        locked: bool = False,
        autostart: bool = False,
        always_on_top: bool = True,
        layout_lock: LayoutLockClient | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        self._todo_path = str(todo_path or "")
        self._goals_path = str(goals_path or "")

        primary = QtWidgets.QWidget()
        primary.setObjectName("settingsPage")
        primary_layout = QtWidgets.QVBoxLayout(primary)
        primary_layout.setContentsMargins(12, 12, 12, 12)
        primary_layout.setSpacing(10)

        general_box = QtWidgets.QGroupBox("General")
        general_form = QtWidgets.QFormLayout(general_box)
        self.tab_combo = QtWidgets.QComboBox()
        self.tab_combo.addItem("Tasks", "tasks")
        self.tab_combo.addItem("Goals", "goals")
        selected = "goals" if str(current_tab).lower() == "goals" else "tasks"
        idx = self.tab_combo.findData(selected)
        if idx >= 0:
            self.tab_combo.setCurrentIndex(idx)
        general_form.addRow("Default tab", self.tab_combo)
        primary_layout.addWidget(general_box)

        files_box = QtWidgets.QGroupBox("Data Files")
        files_form = QtWidgets.QFormLayout(files_box)

        tasks_row = QtWidgets.QHBoxLayout()
        self.tasks_path_edit = QtWidgets.QLineEdit(self._todo_path)
        self.tasks_path_edit.setReadOnly(True)
        self.tasks_path_edit.setToolTip(self._todo_path)
        self.open_tasks_btn = QtWidgets.QPushButton("Open")
        self.open_tasks_btn.setAutoDefault(False)
        self.open_tasks_btn.clicked.connect(lambda: open_file_in_os(self._todo_path))
        tasks_row.addWidget(self.tasks_path_edit, 1)
        tasks_row.addWidget(self.open_tasks_btn)
        files_form.addRow("Tasks file", tasks_row)

        goals_row = QtWidgets.QHBoxLayout()
        self.goals_path_edit = QtWidgets.QLineEdit(self._goals_path)
        self.goals_path_edit.setReadOnly(True)
        self.goals_path_edit.setToolTip(self._goals_path)
        self.open_goals_btn = QtWidgets.QPushButton("Open")
        self.open_goals_btn.setAutoDefault(False)
        self.open_goals_btn.clicked.connect(lambda: open_file_in_os(self._goals_path))
        goals_row.addWidget(self.goals_path_edit, 1)
        goals_row.addWidget(self.open_goals_btn)
        files_form.addRow("Goals file", goals_row)

        primary_layout.addWidget(files_box)
        primary_layout.addStretch(1)

        tint_val = float(current_tint)
        fallback_tint = min(0.95, max(0.0, tint_val))
        card_opacity = max(20, min(100, int(round(tint_val * 100))))
        appearance = AppearanceSection(
            background,
            fallback_tint=fallback_tint,
            card_opacity_percent=card_opacity,
        )
        behavior = BehaviorLayoutSection(
            locked=bool(locked),
            autostart=bool(autostart),
            always_on_top=bool(always_on_top),
            layout_lock=layout_lock,
        )

        super().__init__(
            "To-Do Widget Settings",
            "Configure default tab, data files, shared frosted-glass appearance, and layout options.",
            appearance=appearance,
            behavior=behavior,
            primary_tab_title="To-Do",
            primary_widget=primary,
            mode="ok_cancel",
            parent=parent,
        )
        self.setModal(True)
        if always_on_top:
            self.setWindowFlag(QtCore.Qt.WindowType.WindowStaysOnTopHint, True)

    def selected_tab(self) -> str:
        """Return the selected default tab ('tasks' or 'goals')."""
        value = str(self.tab_combo.currentData() or "tasks")
        return value if value in ("tasks", "goals") else "tasks"

    def background_updates(self) -> dict:
        """Return only keys of widget_background.json changed by the user."""
        if self.appearance is None:
            return {}
        return self.appearance.background_updates()

    def opacity_update(self) -> int | None:
        """Return updated card opacity percent if changed, else None."""
        if self.appearance is None:
            return None
        return self.appearance.opacity_update()

    def behavior_updates(self) -> dict[str, bool]:
        """Return local lock, placement, and autostart checkbox values."""
        if self.behavior is None:
            return {}
        return self.behavior.values()
