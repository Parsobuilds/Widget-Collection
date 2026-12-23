"""Widget and contract tests for Now Playing. Every widget here uses FakeBackend: no audio."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

WIDGET_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = WIDGET_DIR.parent
for cand in (str(REPO_ROOT), str(WIDGET_DIR)):
    if cand not in sys.path:
        sys.path.insert(0, cand)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

import library  # noqa: E402
import loudness  # noqa: E402
import now_playing  # noqa: E402
from backend import FakeBackend  # noqa: E402
from widget_core import appearance  # noqa: E402
from widget_core.contract import (  # noqa: E402
    extract_menu_labels,
    trigger_context_menu,
    validate_menu_contract,
    validate_unknown_key_survival,
    validate_widget_registration,
)
from widget_core.menu import canonical_order_labels  # noqa: E402

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def make_wav(path: Path, seconds: float = 0.2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * int(8000 * seconds))
    return path


class WidgetCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="now_playing_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = mock.patch.dict(
            os.environ,
            {"APPDATA": str(self.tmp), "XDG_CONFIG_HOME": str(self.tmp), "DESKTOP_LAYOUT_LOCK_DIR": ""},
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        # Never read the real desktop wallpaper: without a shared background the body is flat.
        wallpaper = mock.patch("widget_core.appearance.desktop_wallpaper", return_value=None)
        wallpaper.start()
        self.addCleanup(wallpaper.stop)
        library.clear_scan_cache()
        self.cfg = self.tmp / "NowPlaying" / "config.json"
        self.music = self.tmp / "music"
        self.tracks = [str(make_wav(self.music / f"{i:02d} song.wav")) for i in range(1, 5)]
        self.fakes: list[FakeBackend] = []

    def factory(self, **kw):
        def _make(volume: int) -> FakeBackend:
            fb = FakeBackend(initial_volume=volume, durations_ms=kw.get("durations", {}),
                             unreadable=kw.get("unreadable"), available=kw.get("available", True),
                             fail_on_play=kw.get("fail_on_play"), end_on_play=kw.get("end_on_play"),
                             stall_on_play=kw.get("stall_on_play"))
            self.fakes.append(fb)
            return fb
        return _make

    def make_widget(self, **kw) -> now_playing.NowPlayingWidget:
        register = kw.pop("register", False)
        loudness_measurer = kw.pop("loudness_measurer", None)
        async_loudness = kw.pop("async_loudness", None)
        async_scan = kw.pop("async_scan", False)
        w = now_playing.NowPlayingWidget(
            config_path=self.cfg,
            register=register,
            backend_factory=self.factory(**kw),
            async_scan=async_scan,
            loudness_measurer=loudness_measurer,
            async_loudness=async_loudness,
        )
        self.addCleanup(w.close)
        return w

    def loaded_widget(self, **kw) -> tuple[now_playing.NowPlayingWidget, FakeBackend]:
        w = self.make_widget(**kw)
        w.load_folder(str(self.music))
        return w, self.fakes[-1]

    def write_config(self, data: dict) -> None:
        self.cfg.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.write_text(json.dumps(data), encoding="utf-8")


class ContractTests(WidgetCase):
    def test_contract_compliance(self) -> None:
        w = self.make_widget(register=True)
        w.show()
        self.assertEqual(validate_menu_contract(w.context_menu), [])
        self.assertEqual(validate_widget_registration(w.spec), [])
        self.assertEqual(validate_unknown_key_survival(self.cfg, w.save_config), [])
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

    def test_fixed_size_card_has_no_resize_edges(self) -> None:
        # Replaces the scaffold's validate_resize_bounds check: this card is fixed-size.
        w = self.make_widget()
        w.show()
        self.assertEqual(now_playing.MIN_SIZE, now_playing.MAX_SIZE)
        self.assertEqual((w.width(), w.height()), now_playing.MIN_SIZE)
        self.assertEqual((w.minimumWidth(), w.maximumWidth()), (now_playing.WIN_W, now_playing.WIN_W))
        width, height = w.width(), w.height()
        for px, py in [(2, height // 2), (width - 2, height // 2), (width // 2, 2), (width // 2, height - 2),
                       (2, 2), (width - 2, 2), (2, height - 2), (width - 2, height - 2)]:
            self.assertEqual(w.interaction.hit_test(QtCore.QPoint(px, py)), "", (px, py))
        w.resize(900, 300)
        self.assertEqual((w.width(), w.height()), now_playing.MIN_SIZE)

    def test_window_is_card_plus_inset_and_registered(self) -> None:
        l, t, r, b = now_playing.CARD_INSET
        self.assertEqual(now_playing.WIN_W, 468 + l + r)
        self.assertEqual(now_playing.WIN_H, 72 + t + b)
        w = self.make_widget(register=True)
        self.assertEqual(w.windowTitle(), "Now Playing Widget")
        self.assertEqual(w.spec.window_title, w.windowTitle())
        self.assertEqual(w.spec.extra["card_inset"], [l, t, r, b])
        reg = json.loads((self.tmp / "DesktopWidgets" / "widget_registry.json").read_text(encoding="utf-8"))
        entry = next(e for e in reg["widgets"] if e["widget_id"] == "now_playing")
        self.assertEqual(entry["extra"]["card_inset"], [l, t, r, b])
        flags = w.windowFlags()
        self.assertTrue(flags & QtCore.Qt.WindowType.FramelessWindowHint)
        self.assertTrue(flags & QtCore.Qt.WindowType.Tool)
        self.assertTrue(flags & QtCore.Qt.WindowType.WindowStaysOnBottomHint)

    def test_menu_label_order(self) -> None:
        w = self.make_widget()
        labels = extract_menu_labels(w.context_menu)
        top = ["Shuffle", "Loop: Off", "Loop: Folder", "Loop: Track", "Choose folder...",
               "Play default folder", "Set current folder as default", "Choose default folder..."]
        self.assertEqual(labels[:8], top)
        self.assertEqual(labels[8], "Settings...")
        self.assertEqual(labels[-1], "Quit")
        canon = [lbl for lbl in labels if lbl in canonical_order_labels()]
        self.assertEqual(canon, list(canonical_order_labels()))

    def test_selftest_exit_zero(self) -> None:
        with mock.patch.object(now_playing, "_dummy_audio_backend", self.factory()):
            self.assertEqual(now_playing.main(["--selftest"]), 0)


class MenuBehaviourTests(WidgetCase):
    def _checked(self, w) -> list[str]:
        return [m for m in library.LOOP_MODES if w.menu_handles.custom[f"loop_{m}"].isChecked()]

    def test_loop_items_are_mutually_exclusive(self) -> None:
        w = self.make_widget()
        self.assertEqual(self._checked(w), ["off"])
        w.menu_handles.custom["loop_folder"].trigger()
        self.assertEqual(self._checked(w), ["folder"])
        w.menu_handles.custom["loop_track"].trigger()
        self.assertEqual(self._checked(w), ["track"])
        # Clicking the checked item again must not leave zero items checked.
        w.menu_handles.custom["loop_track"].trigger()
        self.assertEqual(self._checked(w), ["track"])
        self.assertEqual(w.playlist.loop_mode, "track")
        self.assertEqual(json.loads(self.cfg.read_text(encoding="utf-8"))["loop_mode"], "track")

    def test_shuffle_toggle_persists(self) -> None:
        w = self.make_widget()
        w.menu_handles.custom["shuffle"].trigger()
        self.assertTrue(w.playlist.shuffle)
        self.assertTrue(json.loads(self.cfg.read_text(encoding="utf-8"))["shuffle"])

    def test_play_default_folder_disabled_without_default_and_stays_paused(self) -> None:
        w = self.make_widget()
        act = w.menu_handles.custom["play_default"]
        w.menu_handles.sync()
        self.assertFalse(act.isEnabled())
        w.config["default_folder"] = str(self.music)
        w.menu_handles.sync()
        self.assertTrue(act.isEnabled())
        act.trigger()
        fb = self.fakes[-1]
        self.assertEqual(fb.current_path, self.tracks[0])
        self.assertEqual(fb.play_calls, 0)
        self.assertFalse(w.playing)

    def test_menu_volume_slider_sets_volume_and_keeps_contract(self) -> None:
        w, fb = self.loaded_widget()
        actions = w.context_menu.actions()
        idx = actions.index(w.volume_action)
        self.assertIs(actions[idx + 1], w.menu_handles.settings)  # sits just above Settings...
        self.assertEqual(validate_menu_contract(w.context_menu), [])
        self.assertNotIn("", extract_menu_labels(w.context_menu))
        w.volume_slider.setValue(65)
        self.assertEqual((fb.volume, w.config["volume"]), (65, 65))
        w.change_volume(1)
        w.context_menu.aboutToShow.emit()
        self.assertEqual(w.volume_slider.value(), 70)

    def test_settings_volume_slider_applies_on_accept(self) -> None:
        w, fb = self.loaded_widget()
        dlg = w.build_settings_dialog()
        self.addCleanup(dlg.close)
        dlg._volume_slider.setValue(30)
        with mock.patch.object(now_playing.NowPlayingWidget, "build_settings_dialog", return_value=dlg), \
                mock.patch.object(dlg, "exec", return_value=QtWidgets.QDialog.DialogCode.Accepted):
            w.open_settings()
        self.assertEqual((fb.volume, w.config["volume"]), (30, 30))

    def test_set_current_folder_as_default(self) -> None:
        w, _ = self.loaded_widget()
        w.menu_handles.sync()  # the real menu re-syncs on aboutToShow
        w.menu_handles.custom["set_default"].trigger()
        self.assertEqual(w.config["default_folder"], str(self.music))


class PlaybackTests(WidgetCase):
    def test_startup_restores_paused_without_play(self) -> None:
        self.write_config({"folder": str(self.music), "track": self.tracks[2], "position_s": 42.5,
                           "volume": 35, "shuffle": False, "loop_mode": "folder", "_future": 1})
        w = self.make_widget()
        fb = self.fakes[-1]
        self.assertEqual(fb.current_path, self.tracks[2])
        self.assertEqual(fb.get_time(), 42_500)
        self.assertEqual(fb.volume, 35)
        self.assertEqual(fb.play_calls, 0)
        self.assertFalse(w.playing)
        self.assertEqual(w.status(), "paused")
        w._poll()
        self.assertEqual(fb.play_calls, 0)

    def test_missing_folder_in_config_does_not_raise(self) -> None:
        self.write_config({"folder": str(self.tmp / "gone"), "track": "x"})
        w = self.make_widget()
        self.assertFalse(w.has_track())
        self.assertEqual(w.status(), "idle")
        w.grab()

    def test_empty_state_and_vlc_missing_render(self) -> None:
        w = self.make_widget()
        self.assertEqual(w._empty_texts(), ("No folder chosen", "Pick a local music folder to play"))
        self.assertEqual(w._interactive_regions(), ["cta"])
        self.assertFalse(w.grab().isNull())
        w2 = self.make_widget(available=False)
        self.assertEqual(w2._empty_texts()[0], "VLC not found")
        w2.load_folder(str(self.music))
        self.assertFalse(w2.has_track())

    def test_toggle_play_and_pause(self) -> None:
        w, fb = self.loaded_widget()
        w.toggle_play()
        self.assertTrue(w.playing)
        self.assertEqual(w.status(), "playing")
        self.assertEqual(w.tooltip_for("play"), "Pause")
        w.toggle_play()
        self.assertFalse(w.playing)
        self.assertEqual(fb.pause_calls, 1)
        self.assertEqual(w.tooltip_for("play"), "Play")

    def test_prev_restarts_after_three_seconds(self) -> None:
        w, fb = self.loaded_widget()
        w.next_track()
        fb.set_time(3001)
        w.prev_track()
        self.assertEqual(fb.current_path, self.tracks[1])
        self.assertEqual(fb.get_time(), 0)

    def test_prev_goes_back_at_or_under_three_seconds_and_wraps(self) -> None:
        w, fb = self.loaded_widget()
        w.next_track()
        fb.set_time(3000)
        w.prev_track()
        self.assertEqual(fb.current_path, self.tracks[0])
        w.prev_track()
        self.assertEqual(fb.current_path, self.tracks[-1])

    def test_seek_10s_clamps(self) -> None:
        w, fb = self.loaded_widget(durations={t: 25_000 for t in self.tracks})
        w.seek_relative(-10_000)
        self.assertEqual(fb.get_time(), 0)
        w.seek_relative(10_000)
        w.seek_relative(10_000)
        self.assertEqual(fb.get_time(), 20_000)
        w.seek_relative(10_000)
        self.assertEqual(fb.get_time(), 25_000)

    def test_seek_mapping(self) -> None:
        f = now_playing.seek_ms_for_x
        self.assertEqual(f(100, 100, 200, 60_000), 0)
        self.assertEqual(f(200, 100, 200, 60_000), 30_000)
        self.assertEqual(f(300, 100, 200, 60_000), 60_000)
        self.assertEqual(f(-50, 100, 200, 60_000), 0)
        self.assertEqual(f(999, 100, 200, 60_000), 60_000)
        self.assertEqual(f(150, 100, 0, 60_000), 0)
        self.assertEqual(f(150, 100, 200, 0), 0)

    def test_progress_click_seeks(self) -> None:
        w, fb = self.loaded_widget(durations={t: 100_000 for t in self.tracks})
        bar = w._progress_bar_rect()
        w._seek_from_x(bar.x() + bar.width() / 2)
        self.assertAlmostEqual(fb.get_time(), 50_000, delta=1000)

    def test_volume_steps_and_clamps(self) -> None:
        w, fb = self.loaded_widget()
        w.config["volume"] = 97
        w.change_volume(1)
        self.assertEqual(fb.volume, 100)
        w.change_volume(1)
        self.assertEqual(w.config["volume"], 100)
        for _ in range(30):
            w.change_volume(-1)
        self.assertEqual(fb.volume, 0)
        self.assertEqual(now_playing.clamp_volume(250), 100)
        self.assertEqual(now_playing.clamp_volume(-1), 0)

    def test_next_loop_off_stops_at_end_and_track_end_stops(self) -> None:
        w, fb = self.loaded_widget()
        for _ in range(5):
            w.next_track()
        self.assertEqual(fb.current_path, self.tracks[-1])
        w.toggle_play()
        fb.advance(10**9)
        w._poll()
        self.assertFalse(w.playing)
        self.assertEqual(fb.current_path, self.tracks[-1])

    def test_loop_folder_wraps_on_end_and_keeps_playing(self) -> None:
        w, fb = self.loaded_widget()
        w.set_loop_mode("folder")
        for _ in range(3):
            w.next_track()
        w.toggle_play()
        fb.advance(10**9)
        w._poll()
        self.assertEqual(fb.current_path, self.tracks[0])
        self.assertTrue(w.playing)

    def test_loop_track_repeats_on_end_but_next_moves(self) -> None:
        w, fb = self.loaded_widget()
        w.set_loop_mode("track")
        w.toggle_play()
        fb.advance(10**9)
        w._poll()
        self.assertEqual(fb.current_path, self.tracks[0])
        self.assertTrue(w.playing)
        w.next_track()
        self.assertEqual(fb.current_path, self.tracks[1])

    def test_next_and_prev_under_shuffle(self) -> None:
        w, fb = self.loaded_widget()
        w.set_shuffle(True)
        w.set_loop_mode("folder")
        visited = [fb.current_path]
        for _ in range(3):
            w.next_track()
            visited.append(fb.current_path)
        self.assertEqual(sorted(visited), sorted(self.tracks))
        w.prev_track()
        self.assertEqual(fb.current_path, visited[-2])
        w.set_loop_mode("off")
        w.next_track()
        w.next_track()
        self.assertIn(fb.current_path, self.tracks)

    def test_unreadable_files_are_skipped_and_all_bad_terminates(self) -> None:
        w, fb = self.loaded_widget(unreadable={self.tracks[0], self.tracks[1]})
        self.assertEqual(fb.current_path, self.tracks[2])
        w2, fb2 = self.loaded_widget(unreadable=set(self.tracks))
        self.assertFalse(w2.has_track())
        self.assertTrue(w2.load_failed)
        self.assertEqual(fb2.loaded_paths, [])

    def test_playback_error_skips_to_next_playable_track(self) -> None:
        w, fb = self.loaded_widget(fail_on_play={self.tracks[0], self.tracks[1]})
        w.set_loop_mode("track")  # an erroring track must not be re-looped
        w.toggle_play()
        for _ in range(10):
            w._poll()
        self.assertEqual(fb.current_path, self.tracks[2])
        self.assertTrue(w.playing)
        self.assertTrue(fb.is_playing())

    def test_all_tracks_error_stops_after_one_pass(self) -> None:
        w, fb = self.loaded_widget(fail_on_play=set(self.tracks))
        w.set_loop_mode("folder")
        w.toggle_play()
        for _ in range(50):
            w._poll()
        self.assertFalse(w.playing)
        self.assertTrue(w.load_failed)
        self.assertFalse(w.has_track())
        self.assertLessEqual(fb.play_calls, len(self.tracks))
        self.assertEqual(w._empty_texts()[0], "Can't play these files")

    def test_instant_zero_length_end_is_skipped_not_relooped(self) -> None:
        w, fb = self.loaded_widget(end_on_play={self.tracks[0]})
        w.set_loop_mode("track")
        w.toggle_play()
        for _ in range(10):
            w._poll()
        self.assertEqual(fb.current_path, self.tracks[1])
        self.assertTrue(w.playing)

    def test_all_zero_length_tracks_stop_under_loop_folder(self) -> None:
        w, fb = self.loaded_widget(end_on_play=set(self.tracks))
        w.set_loop_mode("folder")
        w.toggle_play()
        for _ in range(50):
            w._poll()
        self.assertFalse(w.playing)
        self.assertLessEqual(fb.play_calls, len(self.tracks))

    def test_stalled_start_is_skipped_after_timeout(self) -> None:
        w, fb = self.loaded_widget(stall_on_play={self.tracks[0]})
        clock = [1000.0]
        with mock.patch.object(now_playing.time, "monotonic", side_effect=lambda: clock[0]):
            w.toggle_play()
            w._poll()
            self.assertEqual(fb.current_path, self.tracks[0])  # still waiting
            clock[0] += now_playing.STALL_S + 1
            w._poll()
        self.assertEqual(fb.current_path, self.tracks[1])
        self.assertTrue(fb.is_playing())

    def test_paused_resume_does_not_trip_stall_watchdog(self) -> None:
        w, fb = self.loaded_widget()
        clock = [1000.0]
        with mock.patch.object(now_playing.time, "monotonic", side_effect=lambda: clock[0]):
            w.toggle_play()
            w._poll()
            w.toggle_play()
            clock[0] += 60
            w.toggle_play()
            clock[0] += now_playing.STALL_S + 1
            w._poll()
        self.assertEqual(fb.current_path, self.tracks[0])
        self.assertTrue(w.playing)

    def test_buttons_dispatch_from_regions(self) -> None:
        w, fb = self.loaded_widget()
        w.activate("next")
        self.assertEqual(fb.current_path, self.tracks[1])
        for name in ("prev", "back10", "play", "fwd10", "next", "folder"):
            self.assertEqual(w.hit_control(w._regions[name].center()), name)
            self.assertTrue(w.tooltip_for(name))
        self.assertEqual(w.tooltip_for("prev"), "Restart (press again: previous)")
        self.assertEqual(w.tooltip_for("back10"), "Back 10 s")
        self.assertEqual(w.tooltip_for("fwd10"), "Forward 10 s")
        self.assertEqual(w.tooltip_for("next"), "Next track")
        self.assertEqual(w.tooltip_for("folder"), "Choose music folder")

    def test_config_round_trip_keeps_unknown_keys(self) -> None:
        self.write_config({"_future_key": {"v": 2}, "volume": 55})
        w = self.make_widget()
        w.load_folder(str(self.music))
        w.next_track()
        self.fakes[-1].set_time(7_000)
        w.set_shuffle(True)
        w.shutdown()
        saved = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(saved["_future_key"], {"v": 2})
        self.assertEqual(saved["folder"], str(self.music))
        self.assertEqual(saved["track"], self.tracks[1])
        self.assertEqual(saved["position_s"], 7.0)
        self.assertEqual(saved["volume"], 55)
        self.assertTrue(saved["shuffle"])
        self.assertEqual(saved["loop_mode"], "off")
        for key in ("x", "y", "opacity", "locked"):
            self.assertIn(key, saved)

    def test_autostart_command_uses_windowless_python(self) -> None:
        w = self.make_widget()
        cmd = w._autostart_command()
        self.assertIn("now_playing.py", cmd)
        if sys.platform == "win32" and Path(sys.executable).with_name("pythonw.exe").is_file():
            self.assertIn("pythonw.exe", cmd.lower())

    def test_async_scan_delivers_on_ui_thread(self) -> None:
        w = now_playing.NowPlayingWidget(config_path=self.cfg, register=False,
                                         backend_factory=self.factory(), async_scan=True)
        self.addCleanup(w.close)
        w.load_folder(str(self.music))
        self.assertTrue(w.scanning)
        deadline = QtCore.QDeadlineTimer(5000)
        while w.scanning and not deadline.hasExpired():
            APP.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
        self.assertFalse(w.scanning)
        self.assertEqual(self.fakes[-1].current_path, self.tracks[0])
        self.assertEqual(self.fakes[-1].play_calls, 0)


class LoudnessNormalizationTests(WidgetCase):
    def test_default_normalize_volume_config_is_true_and_persists(self) -> None:
        w = self.make_widget()
        self.assertTrue(w.config["normalize_volume"])
        self.assertEqual(w.config["target_lufs"], -14.0)
        w.save_config()
        saved = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertTrue(saved["normalize_volume"])
        self.assertEqual(saved["target_lufs"], -14.0)

        w.set_normalize_volume(False)
        saved = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertFalse(saved["normalize_volume"])

    def test_target_lufs_clamped_on_load_and_persists(self) -> None:
        self.write_config({"target_lufs": -42.0})
        w = self.make_widget()
        self.assertEqual(w.config["target_lufs"], loudness.MIN_TARGET_LUFS)

        w.set_target_lufs(-11.0)
        self.assertEqual(w.config["target_lufs"], -11.0)
        saved = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(saved["target_lufs"], -11.0)

        w.set_target_lufs(-3.0)
        self.assertEqual(w.config["target_lufs"], loudness.MAX_TARGET_LUFS)
        saved = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(saved["target_lufs"], loudness.MAX_TARGET_LUFS)

    def test_cached_loudness_applies_gain_on_load_without_playing(self) -> None:
        cache = loudness.LoudnessCache(self.cfg.parent / "loudness_cache.json")
        cache.put(self.tracks[0], loudness.LoudnessMeasurement(-10.0, -1.0))
        cache.put(self.tracks[1], loudness.LoudnessMeasurement(-22.0, -10.0))
        cache.save()

        w, fb = self.loaded_widget()
        self.assertEqual(fb.current_path, self.tracks[0])
        self.assertEqual(fb.play_calls, 0)
        self.assertFalse(w.playing)
        self.assertEqual(fb.gain_db, -4.0)

        w.next_track()
        self.assertEqual(fb.current_path, self.tracks[1])
        self.assertEqual(fb.play_calls, 0)
        self.assertEqual(fb.gain_db, 8.0)

    def test_async_measurement_updates_current_track_and_ignores_stale(self) -> None:
        measurements = {
            self.tracks[0]: loudness.LoudnessMeasurement(-11.0, -1.0),
            self.tracks[1]: loudness.LoudnessMeasurement(-20.0, -8.0),
        }
        w = self.make_widget(
            loudness_measurer=lambda p: measurements.get(p),
            async_loudness=True,
        )
        fb = self.fakes[-1]
        w.load_folder(str(self.music))

        deadline = QtCore.QDeadlineTimer(3000)
        while fb.gain_db != -3.0 and not deadline.hasExpired():
            APP.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 20)
        self.assertEqual(fb.gain_db, -3.0)
        self.assertEqual(fb.play_calls, 0)

        # A stale signal for a non-current track must not overwrite the current gain.
        w._on_loudness_measured(self.tracks[1], 4.0)
        self.assertEqual(fb.gain_db, -3.0)

        # Changing target_lufs before a stale callback arrives must use the new target from cache.
        w.config["target_lufs"] = -18.0
        w._on_loudness_measured(self.tracks[0], -3.0)
        self.assertEqual(fb.gain_db, -7.0)

    def test_settings_checkbox_toggles_normalization_off_and_on(self) -> None:
        cache = loudness.LoudnessCache(self.cfg.parent / "loudness_cache.json")
        cache.put(self.tracks[0], loudness.LoudnessMeasurement(-10.0, -1.0))
        cache.save()

        w, fb = self.loaded_widget()
        self.assertEqual(fb.gain_db, -4.0)

        dlg = w.build_settings_dialog()
        self.addCleanup(dlg.close)
        self.assertTrue(dlg._normalize_check.isChecked())
        self.assertTrue(dlg._target_lufs_slider.isEnabled())
        dlg._normalize_check.setChecked(False)
        self.assertFalse(dlg._target_lufs_slider.isEnabled())
        with mock.patch.object(now_playing.NowPlayingWidget, "build_settings_dialog", return_value=dlg), \
                mock.patch.object(dlg, "exec", return_value=QtWidgets.QDialog.DialogCode.Accepted):
            w.open_settings()
        self.assertFalse(w.config["normalize_volume"])
        self.assertEqual(fb.gain_db, 0.0)

        dlg2 = w.build_settings_dialog()
        self.addCleanup(dlg2.close)
        self.assertFalse(dlg2._normalize_check.isChecked())
        self.assertFalse(dlg2._target_lufs_slider.isEnabled())
        dlg2._normalize_check.setChecked(True)
        self.assertTrue(dlg2._target_lufs_slider.isEnabled())
        with mock.patch.object(now_playing.NowPlayingWidget, "build_settings_dialog", return_value=dlg2), \
                mock.patch.object(dlg2, "exec", return_value=QtWidgets.QDialog.DialogCode.Accepted):
            w.open_settings()
        self.assertTrue(w.config["normalize_volume"])
        self.assertEqual(fb.gain_db, -4.0)

    def test_settings_target_lufs_slider_updates_gain_live_from_cache_without_rescan(self) -> None:
        cache = loudness.LoudnessCache(self.cfg.parent / "loudness_cache.json")
        cache.put(self.tracks[0], loudness.LoudnessMeasurement(-18.0, -8.0))
        cache.save()

        measure_calls: list[str] = []

        def _measurer(path: str) -> loudness.LoudnessMeasurement | None:
            measure_calls.append(path)
            return loudness.LoudnessMeasurement(-18.0, -8.0)

        w, fb = self.loaded_widget(loudness_measurer=_measurer, async_loudness=False)
        self.assertEqual(fb.gain_db, 4.0)
        self.assertEqual(measure_calls, [])

        dlg = w.build_settings_dialog()
        self.addCleanup(dlg.close)
        self.assertEqual(dlg._target_lufs_slider.value(), -14)
        self.assertTrue(dlg._target_lufs_slider.isEnabled())
        dlg._target_lufs_slider.setValue(-12)
        with mock.patch.object(now_playing.NowPlayingWidget, "build_settings_dialog", return_value=dlg), \
                mock.patch.object(dlg, "exec", return_value=QtWidgets.QDialog.DialogCode.Accepted):
            w.open_settings()

        self.assertEqual(w.config["target_lufs"], -12.0)
        self.assertEqual(fb.gain_db, 6.0)
        self.assertEqual(measure_calls, [])


class CardSurfaceTests(WidgetCase):
    """The card wears the shared DesktopWidgets surface: frost, tint, rust glow, rim."""

    def body_pixel(self, image: QtGui.QImage, w: now_playing.NowPlayingWidget) -> QtGui.QColor:
        # Below the album art and clear of every glow stroke: plain card body.
        art = w._regions["art"]
        x, y = int(art.center().x()), int(art.bottom()) + 2
        self.assertLess(y, now_playing.CARD_INSET[1] + now_playing.CARD_H - 7)
        return image.pixelColor(x, y)

    def test_card_uses_the_shared_surface_geometry(self) -> None:
        w = self.make_widget()
        self.assertEqual(w.surface.inset, now_playing.CARD_INSET[0])
        self.assertEqual(w.surface.radius, appearance.CORNER_RADIUS)
        self.assertEqual((w.width(), w.height()), (now_playing.WIN_W, now_playing.WIN_H))

    def test_glow_rim_and_see_through_margin(self) -> None:
        w = self.make_widget()
        image = w.grab().toImage()
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
        rim = image.pixelColor(now_playing.WIN_W // 2, now_playing.CARD_INSET[1])
        self.assertGreater(rim.alpha(), 230)
        self.assertGreater(rim.red(), 200)
        self.assertTrue(rim.red() > rim.green() > rim.blue())
        body = self.body_pixel(image, w)
        self.assertEqual(body.alpha(), 255)
        self.assertTrue(all(c < 30 for c in (body.red(), body.green(), body.blue())))

    def test_shared_background_shows_through_the_tint(self) -> None:
        from PIL import Image

        picture = self.tmp / "red.png"
        Image.new("RGB", (64, 64), (200, 40, 40)).save(picture)
        bg_file = self.tmp / "DesktopWidgets" / "widget_background.json"
        bg_file.parent.mkdir(parents=True, exist_ok=True)
        bg_file.write_text(json.dumps({
            "image_path": str(picture), "blur_radius": 0, "tint_opacity": 0.5,
            "brightness": 1.0, "saturation": 1.0, "fit_mode": "per_widget",
        }), encoding="utf-8")
        w = self.make_widget()
        self.assertEqual(w.surface.tint(), 0.5)
        body = self.body_pixel(w.grab().toImage(), w)
        # 50 % of #0B0D12 over (200, 40, 40).
        self.assertAlmostEqual(body.red(), 106, delta=3)
        self.assertAlmostEqual(body.green(), 26, delta=3)
        self.assertAlmostEqual(body.blue(), 29, delta=3)

    def test_moving_the_card_repaints_and_background_change_is_picked_up(self) -> None:
        w = self.make_widget()
        with mock.patch.object(w, "update") as update:
            # A hidden widget gets its move event only when shown, so deliver one directly.
            old = w.pos()
            APP.sendEvent(w, QtGui.QMoveEvent(old + QtCore.QPoint(5, 0), old))
            update.assert_called_once()
        with mock.patch.object(w.surface, "refresh", return_value=True), mock.patch.object(w, "update") as update:
            w._check_surface()
            update.assert_called_once()
        w.shutdown()
        self.assertFalse(w._surface_timer.isActive())


if __name__ == "__main__":
    unittest.main()
