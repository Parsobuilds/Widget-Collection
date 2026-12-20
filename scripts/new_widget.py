"""Scaffold a new widget_core-compliant desktop widget with contract tests.

Usage (cmd):
    python scripts\\new_widget.py "My Weather Widget"
    python scripts\\new_widget.py "My Weather Widget" --output-dir .
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    if not slug or len(slug) < 3:
        raise ValueError(f"Widget name {name!r} must contain at least 3 letters or digits.")
    return slug


def _pascal(slug: str) -> str:
    return "".join(part.capitalize() for part in slug.split("_") if part)


def _render_widget(title: str, slug: str, class_name: str, exe_name: str, repo_root: Path | None = None) -> str:
    repo_root_expr = f"Path({str(repo_root)!r})" if repo_root is not None else "APP_DIR.parent"
    return f'''"""{title} desktop widget built on widget_core."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = {repo_root_expr}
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

WINDOW_TITLE = {title!r}
WIDGET_ID = {slug!r}
AUTOSTART_ENTRY = "DesktopWidgets.{class_name}"
MIN_SIZE = (260, 150)
MAX_SIZE = (700, 600)

DEFAULT_CONFIG: dict[str, Any] = {{
    "x": 160,
    "y": 160,
    "w": 320,
    "h": 180,
    "locked": False,
    "always_on_top": True,
    "opacity": 85,
    "autostart": False,
    "message": "Edit {slug}.py to plug in your own data source!",
}}


def widget_spec(config_path: str | Path | None = None) -> WidgetSpec:
    cfg = str(config_path or (app_data_dir({class_name!r}, create=False) / "config.json"))
    return WidgetSpec(
        widget_id=WIDGET_ID,
        display_name=WINDOW_TITLE,
        window_title=WINDOW_TITLE,
        process_names=["pythonw.exe", "python.exe", {exe_name!r}],
        config_path=cfg,
        pinned_restart=False,
        executable_name={exe_name!r},
        min_size=MIN_SIZE,
        max_size=MAX_SIZE,
        supports_always_on_top=True,
        supports_desktop_pin=False,
        supports_opacity=True,
        supports_autostart=True,
        supports_settings=True,
    )


class {class_name}Widget(QtWidgets.QWidget):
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
            app_data_dir({class_name!r}) / "config.json"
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
                on_set_blur=lambda r: save_background_config({{"blur_radius": float(r)}}),
                on_choose_bg=self._choose_background,
                on_reset_bg=lambda: save_background_config({{"image_path": ""}}),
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
        if proc.lower() in {{p.lower() for p in self.spec.process_names}}:
            return self.spec.lock_key(proc)
        return self.spec.lock_key()

    def _autostart_command(self) -> str:
        if getattr(sys, "frozen", False):
            return f'"{{sys.executable}}"'
        return f'"{{sys.executable}}" "{{Path(__file__).resolve()}}"'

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
            save_background_config({{"image_path": path}})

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
            f"{{WINDOW_TITLE}} Settings",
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
            vals = dlg.behavior.values() if dlg.behavior else {{}}
            if "autostart" in vals:
                self._set_autostart(bool(vals["autostart"]))
                vals = {{k: v for k, v in vals.items() if k != "autostart"}}
            self.config.update(vals)
            if bool(self.config.get("always_on_top", True)) != prev_top:
                self._apply_window_flags()
            if self.config.get("locked"):
                self.interaction.cancel()
            bg_upd = dlg.appearance.background_updates() if dlg.appearance else {{}}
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
        w = {class_name}Widget(register=False)
        w.close()
        return 0
    w = {class_name}Widget(register=True)
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _render_test(title: str, slug: str, class_name: str, repo_root: Path) -> str:
    return f'''"""Contract tests for {title}."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

WIDGET_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path({str(repo_root)!r})
for cand in (str(REPO_ROOT), str(WIDGET_DIR)):
    if cand not in sys.path:
        sys.path.insert(0, cand)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtWidgets  # noqa: E402

import {slug}  # noqa: E402
from widget_core.contract import (  # noqa: E402
    trigger_context_menu,
    validate_menu_contract,
    validate_resize_bounds,
    validate_unknown_key_survival,
    validate_widget_registration,
)

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class {class_name}ContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="{slug}_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = mock.patch.dict(
            os.environ,
            {{
                "APPDATA": str(self.tmp),
                "XDG_CONFIG_HOME": str(self.tmp),
                "DESKTOP_LAYOUT_LOCK_DIR": "",
            }},
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_contract_compliance(self) -> None:
        cfg = self.tmp / "{class_name}" / "config.json"
        w = {slug}.{class_name}Widget(config_path=cfg, register=True)
        self.addCleanup(w.close)
        w.show()
        self.assertEqual(validate_menu_contract(w.context_menu), [])
        self.assertEqual(validate_widget_registration(w.spec), [])
        self.assertEqual(
            validate_resize_bounds(
                w,
                {slug}.MIN_SIZE,
                {slug}.MAX_SIZE,
                lambda x, y: w.interaction.hit_test(QtCore.QPoint(x, y)),
            ),
            [],
        )
        self.assertEqual(validate_unknown_key_survival(cfg, w.save_config), [])
        with mock.patch.object(w.context_menu, "popup") as pop:
            w.set_locked(True)
            trigger_context_menu(w, QtCore.QPoint(40, 40))
            w.set_locked(False)
            trigger_context_menu(w, QtCore.QPoint(40, 40))
            self.assertEqual(pop.call_count, 2)
        dlg = w.build_settings_dialog()
        self.addCleanup(dlg.close)
        self.assertEqual(dlg.tabs.count(), 3)
        self.assertIn("Unavailable", dlg.behavior.global_status_label.text())

    def test_selftest_exit_zero(self) -> None:
        self.assertEqual({slug}.main(["--selftest"]), 0)


if __name__ == "__main__":
    unittest.main()
'''


def _render_readme(title: str, slug: str) -> str:
    return f"""# {title}

Scaffolded with `scripts/new_widget.py` on top of `widget_core`.

## Run (`cmd`)
```cmd
python {slug}\\{slug}.py
```

## Run tests (`cmd`)
```cmd
set QT_QPA_PLATFORM=offscreen
python -m unittest discover -s {slug}\\tests -p "test_*.py" -v
```
"""


def scaffold_widget(
    name: str,
    *,
    output_dir: Path | None = None,
    force: bool = False,
    repo_root: Path = REPO_ROOT,
) -> Path:
    title = name.strip()
    slug = _slugify(title)
    class_name = _pascal(slug)
    exe_name = f"{class_name}.exe"
    base = Path(output_dir).resolve() if output_dir is not None else repo_root.resolve()
    target_dir = base / slug
    if target_dir.exists() and any(target_dir.iterdir()) and not force:
        raise FileExistsError(f"Target directory already exists and is not empty: {target_dir}")
    (target_dir / "tests").mkdir(parents=True, exist_ok=True)
    external_root = repo_root.resolve() if base != repo_root.resolve() else None
    (target_dir / f"{slug}.py").write_text(
        _render_widget(title, slug, class_name, exe_name, repo_root=external_root),
        encoding="utf-8",
        newline="\r\n",
    )
    (target_dir / "tests" / f"test_{slug}.py").write_text(
        _render_test(title, slug, class_name, repo_root),
        encoding="utf-8",
        newline="\r\n",
    )
    (target_dir / "README.md").write_text(
        _render_readme(title, slug),
        encoding="utf-8",
        newline="\r\n",
    )
    return target_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help='Human-readable widget name, e.g. "My Weather Widget"')
    parser.add_argument("--output-dir", type=Path, default=None, help="Parent directory (default: repo root)")
    parser.add_argument("--force", action="store_true", help="Overwrite files in an existing folder")
    args = parser.parse_args(argv)
    created = scaffold_widget(args.name, output_dir=args.output_dir, force=args.force)
    print(f"Created widget scaffold: {created}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
