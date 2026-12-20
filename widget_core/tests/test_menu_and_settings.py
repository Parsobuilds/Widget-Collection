"""Tests for widget_core.menu and widget_core.settings_shell."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtWidgets  # noqa: E402

from widget_core.contract import extract_menu_labels, validate_menu_contract  # noqa: E402
from widget_core.layout_lock import GlobalLockStatus  # noqa: E402
from widget_core.menu import (  # noqa: E402
    MenuActionDef,
    MenuSpec,
    build_widget_menu,
    popup_card_menu,
)
from widget_core.settings_shell import (  # noqa: E402
    AppearanceSection,
    BehaviorLayoutSection,
    WidgetSettingsShell,
)

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class MenuAndSettingsTests(unittest.TestCase):
    def _fake_lock(self, *, available: bool, locked: bool, profile_exists: bool):
        lock = mock.Mock()
        lock.status.return_value = GlobalLockStatus(
            available=available,
            running=available,
            locked=locked,
            profile_exists=profile_exists,
            controller_dir="C:/ctrl" if available else "",
            reason="" if available else "no controller profile found",
        )
        return lock

    def test_canonical_menu_order_and_callbacks(self) -> None:
        state = {"locked": True, "opacity": 75, "autostart": False, "blur": None, "extra": 0}
        lock = self._fake_lock(available=True, locked=True, profile_exists=True)
        handles = build_widget_menu(
            MenuSpec(
                is_locked=lambda: state["locked"],
                set_locked=lambda v: state.__setitem__("locked", v),
                on_settings=lambda: None,
                opacity_presets=(60, 75, 90),
                get_opacity_percent=lambda: state["opacity"],
                set_opacity_percent=lambda p: state.__setitem__("opacity", p),
                on_set_blur=lambda r: state.__setitem__("blur", r),
                on_choose_bg=lambda: None,
                on_reset_bg=lambda: None,
                get_autostart=lambda: state["autostart"],
                set_autostart=lambda v: state.__setitem__("autostart", v),
                layout_lock=lock,
                on_quit=lambda: None,
                top_actions=(MenuActionDef("Refresh Now", lambda: None),),
                extra_actions=(MenuActionDef("Extra Action", lambda: state.__setitem__("extra", 1)),),
            )
        )
        self.assertEqual(validate_menu_contract(handles.menu), [])
        labels = extract_menu_labels(handles.menu)
        self.assertEqual(labels[0], "Refresh Now")
        self.assertIn("Extra Action", labels)
        self.assertTrue(handles.lock.isChecked())
        self.assertFalse(handles.move.isChecked())
        self.assertTrue(handles.rearrange.isEnabled())
        self.assertTrue(handles.global_unlock.isEnabled())

        # Flipping Move Widget sets locked=False.
        handles.move.trigger()
        self.assertFalse(state["locked"])
        self.assertTrue(handles.move.isChecked())
        self.assertFalse(handles.lock.isChecked())

        # Extra action works.
        handles.custom["Extra Action"].trigger()
        self.assertEqual(state["extra"], 1)

    def test_absent_controller_disables_global_actions_honestly(self) -> None:
        lock = self._fake_lock(available=False, locked=False, profile_exists=False)
        handles = build_widget_menu(
            MenuSpec(
                is_locked=lambda: False,
                set_locked=lambda _v: None,
                on_settings=lambda: None,
                set_autostart=lambda _v: None,
                layout_lock=lock,
                on_quit=lambda: None,
            )
        )
        handles.sync()
        self.assertFalse(handles.rearrange.isEnabled())
        self.assertFalse(handles.global_save_lock.isEnabled())
        self.assertFalse(handles.global_unlock.isEnabled())
        self.assertIn("Unavailable", handles.global_status.text())

    def test_settings_shell_tracks_only_changed_background_keys(self) -> None:
        lock = self._fake_lock(available=False, locked=False, profile_exists=False)
        appearance = AppearanceSection(
            {"image_path": "a.png", "blur_radius": 6.0, "tint_opacity": 0.4},
            card_opacity_percent=75,
        )
        behavior = BehaviorLayoutSection(
            locked=True,
            autostart=False,
            always_on_top=True,
            layout_lock=lock,
        )
        dlg = WidgetSettingsShell(
            "Test Settings",
            "Subtitle",
            primary_tab_title="General",
            primary_widget=QtWidgets.QWidget(),
            appearance=appearance,
            behavior=behavior,
        )
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(appearance.background_updates(), {})
        self.assertIsNone(appearance.opacity_update())
        appearance.blur_slider.setValue(18)
        appearance.opacity_slider.setValue(90)
        self.assertEqual(appearance.background_updates(), {"blur_radius": 18.0})
        self.assertEqual(appearance.opacity_update(), 90)
        self.assertEqual(behavior.values()["locked"], True)
        self.assertEqual(behavior.values()["always_on_top"], True)
        self.assertFalse(behavior.rearrange_btn.isEnabled())
        self.assertIn("Unavailable", behavior.global_status_label.text())

    def test_menu_ampersands_escaped_and_normalized_for_contract(self) -> None:
        lock = self._fake_lock(available=True, locked=False, profile_exists=True)
        handles = build_widget_menu(
            MenuSpec(
                is_locked=lambda: True,
                set_locked=lambda _v: None,
                on_settings=lambda: None,
                opacity_presets=(60, 80, 100),
                get_opacity_percent=lambda: 80,
                set_opacity_percent=lambda _p: None,
                on_set_blur=lambda _r: None,
                get_autostart=lambda: False,
                set_autostart=lambda _v: None,
                layout_lock=lock,
                on_quit=lambda: None,
            )
        )
        assert handles.bg_menu is not None
        self.assertEqual(handles.bg_menu.title(), "Background && Blur")
        self.assertEqual(handles.global_save_lock.text(), "Save && Lock Desktop Layout")
        self.assertIn("Background & Blur", extract_menu_labels(handles.menu))
        self.assertEqual(validate_menu_contract(handles.menu), [])

    def test_popup_card_menu_activates_foreground(self) -> None:
        menu = QtWidgets.QMenu()
        target = QtCore.QPoint(10, 10)
        with mock.patch.object(menu, "popup") as mock_popup, \
                mock.patch("widget_core.menu._activate_popup_foreground") as mock_activate:
            popup_card_menu(menu, target)
        mock_popup.assert_called_once_with(target)
        mock_activate.assert_called_once_with(menu)


if __name__ == "__main__":
    unittest.main()
