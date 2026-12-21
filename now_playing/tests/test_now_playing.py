"""Contract tests for Now Playing."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

WIDGET_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path('C:\\b\\wc_nowplaying')
for cand in (str(REPO_ROOT), str(WIDGET_DIR)):
    if cand not in sys.path:
        sys.path.insert(0, cand)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtWidgets  # noqa: E402

import now_playing  # noqa: E402
from widget_core.contract import (  # noqa: E402
    trigger_context_menu,
    validate_menu_contract,
    validate_resize_bounds,
    validate_unknown_key_survival,
    validate_widget_registration,
)

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class NowPlayingContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="now_playing_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = mock.patch.dict(
            os.environ,
            {
                "APPDATA": str(self.tmp),
                "XDG_CONFIG_HOME": str(self.tmp),
                "DESKTOP_LAYOUT_LOCK_DIR": "",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_contract_compliance(self) -> None:
        cfg = self.tmp / "NowPlaying" / "config.json"
        w = now_playing.NowPlayingWidget(config_path=cfg, register=True)
        self.addCleanup(w.close)
        w.show()
        self.assertEqual(validate_menu_contract(w.context_menu), [])
        self.assertEqual(validate_widget_registration(w.spec), [])
        self.assertEqual(
            validate_resize_bounds(
                w,
                now_playing.MIN_SIZE,
                now_playing.MAX_SIZE,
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
        self.assertEqual(now_playing.main(["--selftest"]), 0)


if __name__ == "__main__":
    unittest.main()
