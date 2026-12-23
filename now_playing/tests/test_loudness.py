"""Unit and integration tests for now_playing.loudness."""

from __future__ import annotations

import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

WIDGET_DIR = Path(__file__).resolve().parents[1]
if str(WIDGET_DIR) not in sys.path:
    sys.path.insert(0, str(WIDGET_DIR))

import loudness  # noqa: E402
from loudness import (  # noqa: E402
    LoudnessCache,
    LoudnessMeasurement,
    LoudnessScanner,
    clamp_target_lufs,
    compute_gain_db,
    parse_ebur128_summary,
)


def _write_sine_wav(path: Path, *, amplitude: float, seconds: float = 1.0, freq: float = 440.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 44100
    total_frames = int(rate * seconds)
    amp = max(0.0, min(1.0, amplitude))
    samples = [
        struct.pack("<h", int(round(amp * 32767.0 * math.sin(2.0 * math.pi * freq * i / rate))))
        for i in range(total_frames)
    ]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"".join(samples))
    return path


class ClampTargetLufsTests(unittest.TestCase):
    def test_defaults_and_clamps_bounds(self) -> None:
        self.assertEqual(loudness.DEFAULT_TARGET_LUFS, -14.0)
        self.assertEqual(loudness.MIN_TARGET_LUFS, -20.0)
        self.assertEqual(loudness.MAX_TARGET_LUFS, -10.0)
        self.assertEqual(clamp_target_lufs(-14.0), -14.0)
        self.assertEqual(clamp_target_lufs(-25.0), loudness.MIN_TARGET_LUFS)
        self.assertEqual(clamp_target_lufs(-5.0), loudness.MAX_TARGET_LUFS)
        self.assertEqual(clamp_target_lufs("-16.26"), -16.3)

    def test_invalid_and_non_finite_fall_back_to_default(self) -> None:
        for bad in (None, "not-a-number", object(), float("nan"), float("inf"), float("-inf"), True, False):
            self.assertEqual(clamp_target_lufs(bad), loudness.DEFAULT_TARGET_LUFS)


class ComputeGainTests(unittest.TestCase):
    def test_loud_track_attenuated(self) -> None:
        m = LoudnessMeasurement(integrated_lufs=-10.0, true_peak_dbtp=-0.5)
        self.assertEqual(compute_gain_db(m), round(loudness.DEFAULT_TARGET_LUFS - (-10.0), 2))
        self.assertEqual(compute_gain_db(m, target_lufs=-16.0), -6.0)

    def test_quiet_track_boosted_without_clipping(self) -> None:
        m = LoudnessMeasurement(integrated_lufs=-24.0, true_peak_dbtp=-12.0)
        self.assertEqual(compute_gain_db(m), round(loudness.DEFAULT_TARGET_LUFS - (-24.0), 2))
        self.assertEqual(compute_gain_db(m, target_lufs=-16.0), 8.0)

    def test_true_peak_protection_caps_boost(self) -> None:
        # Target delta exceeds peak headroom, so true peak at -4.0 dBTP allows at most +3.0 dB before -1.0 dBTP.
        m = LoudnessMeasurement(integrated_lufs=-24.0, true_peak_dbtp=-4.0)
        self.assertEqual(compute_gain_db(m), 3.0)

    def test_silence_and_non_finite_return_zero(self) -> None:
        self.assertEqual(compute_gain_db(LoudnessMeasurement(-70.0, -80.0)), 0.0)
        self.assertEqual(compute_gain_db(LoudnessMeasurement(-85.0, -90.0)), 0.0)
        self.assertEqual(compute_gain_db(LoudnessMeasurement(float("-inf"), None)), 0.0)
        self.assertEqual(compute_gain_db(LoudnessMeasurement(float("nan"), -1.0)), 0.0)

    def test_gain_clamped_to_min_and_max(self) -> None:
        self.assertEqual(
            compute_gain_db(LoudnessMeasurement(integrated_lufs=10.0, true_peak_dbtp=0.0)),
            loudness.MIN_GAIN_DB,
        )
        self.assertEqual(
            compute_gain_db(LoudnessMeasurement(integrated_lufs=-40.0, true_peak_dbtp=-30.0)),
            loudness.MAX_GAIN_DB,
        )

    def test_rounds_to_two_decimal_places(self) -> None:
        m = LoudnessMeasurement(integrated_lufs=-14.333, true_peak_dbtp=None)
        self.assertEqual(compute_gain_db(m), round(loudness.DEFAULT_TARGET_LUFS - (-14.333), 2))
        self.assertEqual(compute_gain_db(m, target_lufs=-16.0), -1.67)


class ParseEbur128Tests(unittest.TestCase):
    SAMPLE_STDERR = (
        "[Parsed_ebur128_0 @ 000001d559bc8800] Summary:\n"
        "\n"
        "  Integrated loudness:\n"
        "    I:          -9.7 LUFS\n"
        "    Threshold: -19.7 LUFS\n"
        "\n"
        "  Loudness range:\n"
        "    LRA:         0.0 LU\n"
        "    Threshold:   0.0 LUFS\n"
        "    LRA low:     0.0 LUFS\n"
        "    LRA high:    0.0 LUFS\n"
        "\n"
        "  True peak:\n"
        "    Peak:       -6.0 dBFS\n"
    )

    def test_parses_real_ffmpeg_summary(self) -> None:
        parsed = parse_ebur128_summary(self.SAMPLE_STDERR)
        self.assertEqual(parsed, LoudnessMeasurement(integrated_lufs=-9.7, true_peak_dbtp=-6.0))

    def test_handles_missing_peak(self) -> None:
        text = "Summary:\n  Integrated loudness:\n    I: -18.4 LUFS\n"
        parsed = parse_ebur128_summary(text)
        self.assertEqual(parsed, LoudnessMeasurement(integrated_lufs=-18.4, true_peak_dbtp=None))

    def test_handles_silence_inf_and_malformed(self) -> None:
        self.assertIsNone(parse_ebur128_summary(""))
        self.assertIsNone(parse_ebur128_summary("random error text"))
        self.assertIsNone(parse_ebur128_summary("Summary:\n  Integrated loudness:\n    I: -inf LUFS\n"))
        self.assertIsNone(parse_ebur128_summary("Summary:\n  Integrated loudness:\n    I: -70.0 LUFS\n"))
        self.assertIsNone(parse_ebur128_summary("Summary:\n  Integrated loudness:\n    I: nan LUFS\n"))
        parsed = parse_ebur128_summary(
            "Summary:\n  Integrated loudness:\n    I: -15.2 LUFS\n  True peak:\n    Peak: -inf dBFS\n"
        )
        self.assertEqual(parsed, LoudnessMeasurement(integrated_lufs=-15.2, true_peak_dbtp=None))


class LoudnessCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="np_loudness_cache_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cache_path = self.tmp / "loudness_cache.json"
        self.track = self.tmp / "song.wav"
        self.track.write_bytes(b"RIFF12345678")

    def test_persists_atomically_and_reloads(self) -> None:
        original_bytes = self.track.read_bytes()
        cache = LoudnessCache(self.cache_path)
        self.assertIsNone(cache.get(self.track))
        m = LoudnessMeasurement(-14.2, -1.3)
        cache.put(self.track, m)
        cache.save()

        self.assertTrue(self.cache_path.is_file())
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])
        self.assertEqual(self.track.read_bytes(), original_bytes)

        reloaded = LoudnessCache(self.cache_path)
        self.assertEqual(reloaded.get(self.track), m)

    def test_invalidates_on_size_or_mtime_change(self) -> None:
        cache = LoudnessCache(self.cache_path)
        m = LoudnessMeasurement(-18.0, -2.0)
        cache.put(self.track, m)
        self.assertEqual(cache.get(self.track), m)

        # Touch mtime_ns without changing size -> cache miss.
        st = os.stat(self.track)
        os.utime(self.track, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertIsNone(cache.get(self.track))

        # Re-put and change file size -> cache miss.
        cache.put(self.track, m)
        self.assertEqual(cache.get(self.track), m)
        self.track.write_bytes(b"RIFF1234567890extra")
        self.assertIsNone(cache.get(self.track))


class LoudnessScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="np_loudness_scan_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cache = LoudnessCache(self.tmp / "loudness_cache.json")
        self.files = []
        for idx in range(4):
            p = self.tmp / f"track_{idx}.wav"
            p.write_bytes(f"data-{idx}".encode("ascii"))
            self.files.append(str(p))

    def test_priority_ordering_and_cache_skip(self) -> None:
        # Pre-cache track 3 so it must be skipped.
        self.cache.put(self.files[3], LoudnessMeasurement(-16.0, -2.0))

        gate = threading.Event()
        started_first = threading.Event()
        measured_order: list[str] = []
        results: list[tuple[str, float]] = []
        done = threading.Event()

        def _measure(path: str) -> LoudnessMeasurement:
            measured_order.append(path)
            if path == self.files[0]:
                started_first.set()
                gate.wait(timeout=3.0)
            return LoudnessMeasurement(-12.0, -1.0)

        def _on_measured(path: str, _m: LoudnessMeasurement, gain: float) -> None:
            results.append((path, gain))
            if len(results) == 3:
                done.set()

        scanner = LoudnessScanner(self.cache, _on_measured, measurer=_measure, save_every=2)
        self.addCleanup(scanner.stop)

        scanner.enqueue([self.files[0], self.files[1], self.files[2], self.files[3]], priority=False)
        self.assertTrue(started_first.wait(timeout=2.0))
        # Promote track 2 ahead of track 1 while track 0 is in flight.
        scanner.enqueue([self.files[2]], priority=True)
        gate.set()

        self.assertTrue(done.wait(timeout=3.0))
        self.assertEqual(measured_order, [self.files[0], self.files[2], self.files[1]])
        expected_gain = compute_gain_db(LoudnessMeasurement(-12.0, -1.0))
        self.assertEqual([g for _, g in results], [expected_gain, expected_gain, expected_gain])
        self.assertIsNotNone(self.cache.get(self.files[2]))

    def test_set_target_lufs_updates_in_flight_and_clamps(self) -> None:
        started = threading.Event()
        gate = threading.Event()
        done = threading.Event()
        gains: list[float] = []

        def _measure(path: str) -> LoudnessMeasurement:
            del path
            started.set()
            gate.wait(timeout=3.0)
            return LoudnessMeasurement(-16.0, -8.0)

        def _on_measured(_path: str, _m: LoudnessMeasurement, gain: float) -> None:
            gains.append(gain)
            done.set()

        scanner = LoudnessScanner(
            self.cache,
            _on_measured,
            measurer=_measure,
            target_lufs=-18.0,
        )
        self.addCleanup(scanner.stop)

        scanner.enqueue([self.files[0]], priority=True)
        self.assertTrue(started.wait(timeout=2.0))
        # Update target above max while scan is in flight -> clamps to -10.0 (+6.0 dB for -16.0 LUFS).
        scanner.set_target_lufs(-2.0)
        gate.set()

        self.assertTrue(done.wait(timeout=3.0))
        self.assertEqual(gains, [6.0])

    def test_stop_terminates_inflight_process_and_saves_cache(self) -> None:
        started = threading.Event()
        terminated = threading.Event()
        fake_proc = mock.Mock()

        def _communicate(timeout: float | None = None):
            del timeout
            started.set()
            terminated.wait(timeout=3.0)
            return b"", b""

        def _terminate() -> None:
            terminated.set()

        fake_proc.communicate.side_effect = _communicate
        fake_proc.terminate.side_effect = _terminate

        self.cache.put(self.files[1], LoudnessMeasurement(-15.0, -2.0))
        scanner = LoudnessScanner(self.cache, lambda *_a: None)

        with mock.patch.object(loudness, "find_ffmpeg", return_value="ffmpeg"), \
                mock.patch.object(loudness.subprocess, "Popen", return_value=fake_proc):
            scanner.enqueue([self.files[0]], priority=True)
            self.assertTrue(started.wait(timeout=2.0))
            t0 = time.monotonic()
            scanner.stop(wait_timeout_s=2.0)
            elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 2.0)
        fake_proc.terminate.assert_called_once()
        self.assertTrue((self.tmp / "loudness_cache.json").is_file())


@unittest.skipUnless(loudness.find_ffmpeg() is not None, "ffmpeg not available on PATH")
class RealFfmpegLoudnessTests(unittest.TestCase):
    def test_measures_loud_and_quiet_sine_waves_accurately(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="np_ffmpeg_real_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        loud_wav = _write_sine_wav(tmp / "loud.wav", amplitude=0.5, seconds=1.0)
        quiet_wav = _write_sine_wav(tmp / "quiet.wav", amplitude=0.125, seconds=1.0)  # -12.04 dB

        loud_m = loudness.measure_track_loudness(loud_wav)
        quiet_m = loudness.measure_track_loudness(quiet_wav)

        self.assertIsNotNone(loud_m)
        self.assertIsNotNone(quiet_m)
        assert loud_m is not None and quiet_m is not None

        diff = loud_m.integrated_lufs - quiet_m.integrated_lufs
        self.assertAlmostEqual(diff, 12.04, delta=0.6)

        loud_gain = compute_gain_db(loud_m)
        quiet_gain = compute_gain_db(quiet_m)
        self.assertLess(loud_gain, 0.0)
        self.assertGreater(quiet_gain, 0.0)

        # After applying computed gains, effective loudness matches target without clipping.
        self.assertAlmostEqual(
            loud_m.integrated_lufs + loud_gain,
            quiet_m.integrated_lufs + quiet_gain,
            delta=0.2,
        )
        assert loud_m.true_peak_dbtp is not None and quiet_m.true_peak_dbtp is not None
        self.assertLessEqual(loud_m.true_peak_dbtp + loud_gain, loudness.MAX_TRUE_PEAK_DBTP + 0.05)
        self.assertLessEqual(quiet_m.true_peak_dbtp + quiet_gain, loudness.MAX_TRUE_PEAK_DBTP + 0.05)


if __name__ == "__main__":
    unittest.main()
