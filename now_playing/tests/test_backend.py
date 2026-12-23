"""Tests for now_playing.backend. Real libvlc runs only with the dummy audio output at volume 0."""

from __future__ import annotations

import ast
import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

WIDGET_DIR = Path(__file__).resolve().parents[1]
if str(WIDGET_DIR) not in sys.path:
    sys.path.insert(0, str(WIDGET_DIR))

import backend  # noqa: E402
from backend import FakeBackend, VlcBackend  # noqa: E402


class FakeBackendTests(unittest.TestCase):
    def test_load_play_seek_end(self) -> None:
        fb = FakeBackend(durations_ms={"a": 5000})
        self.assertTrue(fb.load("a"))
        self.assertFalse(fb.is_playing())
        self.assertEqual(fb.play_calls, 0)
        fb.set_time(99_999)
        self.assertEqual(fb.get_time(), 5000)
        fb.set_time(-5)
        self.assertEqual(fb.get_time(), 0)
        fb.play()
        fb.advance(6000)
        self.assertTrue(fb.ended())
        self.assertFalse(fb.is_playing())

    def test_volume_clamped(self) -> None:
        fb = FakeBackend()
        fb.volume = 150
        self.assertEqual(fb.volume, 100)
        fb.volume = -3
        self.assertEqual(fb.volume, 0)

    def test_gain_db_clamped_and_recorded(self) -> None:
        fb = FakeBackend()
        self.assertEqual(fb.gain_db, 0.0)
        self.assertEqual(fb.gain_history, [])
        fb.gain_db = -6.25
        fb.gain_db = 35.0
        fb.gain_db = -42.0
        fb.gain_db = float("nan")
        self.assertEqual(fb.gain_db, 0.0)
        self.assertEqual(fb.gain_history, [-6.25, 20.0, -20.0, 0.0])

    def test_unreadable_and_unavailable(self) -> None:
        self.assertFalse(FakeBackend(unreadable={"x"}).load("x"))
        self.assertFalse(FakeBackend(available=False).load("y"))


class VlcMissingTests(unittest.TestCase):
    def test_missing_vlc_module_reports_unavailable(self) -> None:
        with mock.patch.dict(sys.modules, {"vlc": None}):
            b = VlcBackend()
        self.assertFalse(b.available)
        self.assertEqual(b.error_message, "VLC not found")
        self.assertFalse(b.load(__file__))
        self.assertFalse(b.play())
        self.assertEqual(b.get_time(), 0)
        b.release()

    def test_libvlc_load_failure_typeerror_is_caught(self) -> None:
        with mock.patch.object(backend, "_import_vlc_safely", side_effect=TypeError("no libvlc")):
            b = VlcBackend()
        self.assertFalse(b.available)


class MediaPlayableTests(unittest.TestCase):
    """Slow parses (timeout/skipped/pending) must not mark good files unreadable."""

    class _Status:
        done, failed, timeout, skipped, pending = "done", "failed", "timeout", "skipped", "pending"

    class _Media:
        def __init__(self, status, tracks=None):
            self._status, self._tracks = status, tracks

        def get_parsed_status(self):
            return self._status

        def tracks_get(self):
            return self._tracks

    def _backend(self) -> VlcBackend:
        with mock.patch.dict(sys.modules, {"vlc": None}):
            b = VlcBackend()
        b._vlc = mock.Mock(MediaParsedStatus=self._Status)
        return b

    def test_only_failed_or_empty_done_rejected(self) -> None:
        b = self._backend()
        S, M = self._Status, self._Media
        self.assertFalse(b._media_playable(M(S.failed), 0))
        self.assertFalse(b._media_playable(M(S.failed), 5000))
        self.assertFalse(b._media_playable(M(S.done, None), 0))
        self.assertTrue(b._media_playable(M(S.done, None), 5000))
        self.assertTrue(b._media_playable(M(S.done, iter([object()])), 0))
        for slow in (S.timeout, S.skipped, S.pending):
            self.assertTrue(b._media_playable(M(slow, None), 0), slow)


class VlcGainTests(unittest.TestCase):
    """Mocked VlcBackend gain_db tests covering flat preamp equalizer and cleanup."""

    def test_gain_applies_preamp_reapplies_on_play_and_releases(self) -> None:
        fake_eq = mock.Mock()
        fake_player = mock.Mock()
        fake_player.play.return_value = 0
        fake_player.get_state.return_value = "Stopped"
        fake_instance = mock.Mock()
        fake_instance.media_player_new.return_value = fake_player
        fake_vlc = mock.Mock()
        fake_vlc.Instance.return_value = fake_instance
        fake_vlc.AudioEqualizer.return_value = fake_eq
        fake_vlc.State = mock.Mock(
            Playing="Playing",
            Paused="Paused",
            Opening="Opening",
            Buffering="Buffering",
            Ended="Ended",
            Stopped="Stopped",
            Error="Error",
            NothingSpecial="NothingSpecial",
        )

        with mock.patch.object(backend, "_import_vlc_safely", return_value=fake_vlc):
            b = VlcBackend(initial_volume=50)
        self.assertTrue(b.available)

        b.gain_db = -4.5
        self.assertEqual(b.gain_db, -4.5)
        fake_vlc.AudioEqualizer.assert_called_once_with()
        fake_eq.set_preamp.assert_called_with(-4.5)
        fake_player.set_equalizer.assert_called_with(fake_eq)

        # Near-zero gain detaches the equalizer cleanly.
        b.gain_db = 0.02
        self.assertEqual(b.gain_db, 0.02)
        fake_player.set_equalizer.assert_called_with(None)

        # Clamping bounds [-20, 20] and re-application inside play().
        b.gain_db = 28.0
        self.assertEqual(b.gain_db, 20.0)
        fake_eq.set_preamp.assert_called_with(20.0)
        b._loaded = True
        fake_player.set_equalizer.reset_mock()
        self.assertTrue(b.play())
        fake_player.set_equalizer.assert_called_with(fake_eq)

        # release() detaches and releases the equalizer.
        b.release()
        fake_player.set_equalizer.assert_called_with(None)
        fake_eq.release.assert_called_once_with()


class LinuxSafetyTests(unittest.TestCase):
    FORBIDDEN = {"vlc", "winreg", "wmi", "pythoncom"}

    def test_no_top_level_platform_imports(self) -> None:
        for name in ("now_playing.py", "backend.py", "library.py", "art.py", "loudness.py"):
            tree = ast.parse((WIDGET_DIR / name).read_text(encoding="utf-8"))
            for node in tree.body:
                mods: list[str] = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mods = [node.module]
                for mod in mods:
                    root = mod.split(".")[0]
                    self.assertNotIn(root, self.FORBIDDEN, f"{name} imports {mod} at top level")
                    self.assertFalse(root.startswith("win32"), f"{name} imports {mod} at top level")

    def test_never_sets_python_vlc_module_path(self) -> None:
        for name in ("now_playing.py", "backend.py"):
            src = (WIDGET_DIR / name).read_text(encoding="utf-8")
            self.assertNotIn('"PYTHON_VLC_MODULE_PATH"', src)
            self.assertNotIn("'PYTHON_VLC_MODULE_PATH'", src)


def _real_vlc():
    if sys.platform != "win32":
        return None
    try:
        return backend._import_vlc_safely()
    except Exception:
        return None


@unittest.skipUnless(_real_vlc() is not None, "libvlc not available (Windows-only check)")
class RealVlcSilentTests(unittest.TestCase):
    """Never calls play(): loads a silent wav through the dummy audio output at volume 0."""

    def test_dummy_output_listed_and_silent_wav_has_length(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="np_vlc_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        wav_path = tmp / "silent_1s.wav"
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            wf.writeframes(b"\x00\x00" * 44100)

        b = VlcBackend(extra_args=("--aout=adummy",), initial_volume=0)
        self.addCleanup(b.release)
        self.assertTrue(b.available)
        outputs = backend.list_audio_outputs(b.vlc_module, b.instance)
        self.assertTrue({"dummy", "adummy"} & set(outputs), outputs)
        self.assertEqual(b.volume, 0)
        with mock.patch.object(b._player, "play", side_effect=AssertionError("play must not be called")):
            self.assertTrue(b.load(str(wav_path)))
            self.assertGreater(b.length(), 0)
            b.gain_db = -3.5
            self.assertEqual(b.gain_db, -3.5)
            self.assertIsNotNone(b._equalizer)
            b.gain_db = 0.0
            self.assertEqual(b.gain_db, 0.0)
            b.set_time(400)
            self.assertEqual(b.get_time(), 400)  # pending seek reported while not started
        self.assertFalse(b.is_playing())


if __name__ == "__main__":
    unittest.main()
