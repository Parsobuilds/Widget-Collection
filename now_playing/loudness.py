"""Non-destructive EBU R128 loudness measurement, caching, and gain calculation."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Any, Callable, Sequence

MIN_TARGET_LUFS: float = -20.0
MAX_TARGET_LUFS: float = -10.0
DEFAULT_TARGET_LUFS: float = -14.0
MAX_TRUE_PEAK_DBTP: float = -1.0
MIN_GAIN_DB: float = -18.0
MAX_GAIN_DB: float = 12.0
SILENCE_LUFS_FLOOR: float = -70.0

_NUMBER_PATTERN = r"[+-]?(?:\d+(?:\.\d+)?|inf|nan)"
_INTEGRATED_RE = re.compile(
    rf"^\s*I:\s*({_NUMBER_PATTERN})\s*LUFS\b",
    re.IGNORECASE | re.MULTILINE,
)
_TRUE_PEAK_RE = re.compile(
    rf"^\s*Peak:\s*({_NUMBER_PATTERN})\s*dBFS\b",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class LoudnessMeasurement:
    """Measured EBU R128 integrated loudness (LUFS) and optional true peak (dBTP)."""

    integrated_lufs: float
    true_peak_dbtp: float | None = None


def _normalize_path_key(path: str | Path) -> str:
    """Return a canonical filesystem key for ``path``."""
    return os.path.normcase(os.path.abspath(str(path)))


def clamp_target_lufs(value: Any) -> float:
    """Convert ``value`` to a finite target loudness clamped to ``[MIN_TARGET_LUFS, MAX_TARGET_LUFS]``."""
    if isinstance(value, bool):
        return DEFAULT_TARGET_LUFS
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return DEFAULT_TARGET_LUFS
    if not math.isfinite(numeric):
        return DEFAULT_TARGET_LUFS
    clamped = max(MIN_TARGET_LUFS, min(MAX_TARGET_LUFS, numeric))
    return round(clamped, 1)


def compute_gain_db(
    measurement: LoudnessMeasurement,
    *,
    target_lufs: float = DEFAULT_TARGET_LUFS,
    max_peak_dbtp: float = MAX_TRUE_PEAK_DBTP,
) -> float:
    """Compute a pure scalar gain offset in dB to reach ``target_lufs`` without clipping.

    Returns ``0.0`` for silent or non-finite measurements. When ``true_peak_dbtp`` is
    finite, positive gain is capped so true peaks never exceed ``max_peak_dbtp``,
    preserving 100% of the track's natural dynamics.
    """
    lufs = float(measurement.integrated_lufs)
    if not math.isfinite(lufs) or lufs <= SILENCE_LUFS_FLOOR:
        return 0.0

    gain = float(target_lufs) - lufs
    peak = measurement.true_peak_dbtp
    if peak is not None:
        peak_f = float(peak)
        if math.isfinite(peak_f):
            gain = min(gain, float(max_peak_dbtp) - peak_f)

    gain = max(MIN_GAIN_DB, min(MAX_GAIN_DB, gain))
    rounded = round(gain, 2)
    return 0.0 if rounded == 0.0 else rounded


def find_ffmpeg() -> str | None:
    """Return the path to the ``ffmpeg`` executable on PATH, or None."""
    return shutil.which("ffmpeg")


def parse_ebur128_summary(stderr_text: str) -> LoudnessMeasurement | None:
    """Parse ffmpeg's ``ebur128`` filter summary block from stderr text.

    Returns ``None`` if integrated loudness is missing, non-finite, or at/below
    :data:`SILENCE_LUFS_FLOOR`.
    """
    if not stderr_text:
        return None

    marker = "Summary:"
    idx = stderr_text.rfind(marker)
    block = stderr_text[idx + len(marker) :] if idx != -1 else stderr_text

    integrated_section = block
    int_idx = block.find("Integrated loudness:")
    if int_idx != -1:
        integrated_section = block[int_idx:]

    int_match = _INTEGRATED_RE.search(integrated_section)
    if int_match is None and int_idx != -1:
        int_match = _INTEGRATED_RE.search(block)
    if int_match is None:
        return None

    try:
        integrated = float(int_match.group(1))
    except ValueError:
        return None
    if not math.isfinite(integrated) or integrated <= SILENCE_LUFS_FLOOR:
        return None

    peak_section = block
    peak_idx = block.find("True peak:")
    if peak_idx != -1:
        peak_section = block[peak_idx:]

    true_peak: float | None = None
    peak_match = _TRUE_PEAK_RE.search(peak_section)
    if peak_match is not None:
        try:
            peak_val = float(peak_match.group(1))
            if math.isfinite(peak_val):
                true_peak = peak_val
        except ValueError:
            true_peak = None

    return LoudnessMeasurement(integrated_lufs=integrated, true_peak_dbtp=true_peak)


def measure_track_loudness(
    path: str | Path,
    *,
    ffmpeg_bin: str | None = None,
    timeout_s: float = 30.0,
    proc_holder: list[subprocess.Popen[bytes]] | None = None,
) -> LoudnessMeasurement | None:
    """Measure EBU R128 loudness of ``path`` using ``ffmpeg``. Never raises."""
    try:
        exe = ffmpeg_bin or find_ffmpeg()
        if not exe:
            return None
        track_path = Path(path)
        if not track_path.is_file():
            return None

        cmd = [
            exe,
            "-hide_banner",
            "-nostats",
            "-vn",
            "-sn",
            "-dn",
            "-i",
            str(track_path),
            "-af",
            "ebur128=framelog=quiet:peak=true",
            "-f",
            "null",
            "-",
        ]
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if sys.platform == "win32"
            else 0
        )

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
        if proc_holder is not None:
            proc_holder.append(proc)
        try:
            try:
                _out, err = proc.communicate(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.communicate()
                except Exception:
                    pass
                return None
        finally:
            if proc_holder is not None:
                try:
                    proc_holder.remove(proc)
                except ValueError:
                    pass

        stderr_text = (err or b"").decode("utf-8", errors="replace")
        return parse_ebur128_summary(stderr_text)
    except Exception:
        return None


def _file_signature(path: str | Path) -> tuple[int, int] | None:
    """Return ``(size, mtime_ns)`` for ``path``, or None if inaccessible."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
    return int(st.st_size), int(mtime_ns)


class LoudnessCache:
    """Thread-safe JSON cache of track loudness measurements keyed by path + stat."""

    def __init__(self, cache_path: str | Path) -> None:
        self.cache_path = Path(cache_path)
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._version: int = 0
        self._saved_version: int = 0
        self._load()

    def _load(self) -> None:
        try:
            if not self.cache_path.is_file():
                return
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            loaded: dict[str, dict[str, Any]] = {}
            for key, val in raw.items():
                if isinstance(key, str) and isinstance(val, dict):
                    loaded[key] = dict(val)
            self._entries = loaded
        except Exception:
            self._entries = {}

    def get(self, path: str | Path) -> LoudnessMeasurement | None:
        """Return cached :class:`LoudnessMeasurement` if file size and mtime_ns match."""
        sig = _file_signature(path)
        if sig is None:
            return None
        size, mtime_ns = sig
        key = _normalize_path_key(path)

        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.get("size") != size or entry.get("mtime_ns") != mtime_ns:
                return None
            lufs_raw = entry.get("integrated_lufs")
            peak_raw = entry.get("true_peak_dbtp")

        try:
            lufs = float(lufs_raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(lufs):
            return None

        peak: float | None = None
        if peak_raw is not None:
            try:
                peak_val = float(peak_raw)
                if math.isfinite(peak_val):
                    peak = peak_val
            except (TypeError, ValueError):
                peak = None

        return LoudnessMeasurement(integrated_lufs=lufs, true_peak_dbtp=peak)

    def put(self, path: str | Path, measurement: LoudnessMeasurement) -> None:
        """Record ``measurement`` against the current size and mtime_ns of ``path``."""
        sig = _file_signature(path)
        if sig is None:
            return
        size, mtime_ns = sig
        key = _normalize_path_key(path)
        entry = {
            "size": size,
            "mtime_ns": mtime_ns,
            "integrated_lufs": float(measurement.integrated_lufs),
            "true_peak_dbtp": (
                float(measurement.true_peak_dbtp)
                if measurement.true_peak_dbtp is not None
                else None
            ),
        }
        with self._lock:
            self._entries[key] = entry
            self._version += 1

    def save(self) -> None:
        """Atomically persist dirty entries to disk. Never raises."""
        with self._lock:
            if self._version == self._saved_version:
                return
            snapshot = {k: dict(v) for k, v in self._entries.items()}
            version_to_save = self._version

        tmp_path: str | None = None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                dir=str(self.cache_path.parent),
                prefix=".loudness_cache_",
                suffix=".tmp",
            )
            payload = json.dumps(snapshot, indent=2, ensure_ascii=False)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_path, self.cache_path)
            tmp_path = None
            with self._lock:
                if version_to_save > self._saved_version:
                    self._saved_version = version_to_save
        except Exception:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass


class LoudnessScanner:
    """Single-worker background loudness scanner with priority queueing."""

    def __init__(
        self,
        cache: LoudnessCache,
        on_measured: Callable[[str, LoudnessMeasurement, float], None],
        *,
        measurer: Callable[[str], LoudnessMeasurement | None] | None = None,
        target_lufs: float = DEFAULT_TARGET_LUFS,
        max_peak_dbtp: float = MAX_TRUE_PEAK_DBTP,
        save_every: int = 5,
    ) -> None:
        self._cache = cache
        self._on_measured = on_measured
        self._custom_measurer = measurer
        self._target_lufs = clamp_target_lufs(target_lufs)
        self._max_peak_dbtp = float(max_peak_dbtp)
        self._save_every = max(1, int(save_every))

        self._cond = threading.Condition()
        self._queue: deque[tuple[str, str]] = deque()
        self._queued_keys: set[str] = set()
        self._in_flight_key: str | None = None
        self._proc_holder: list[subprocess.Popen[bytes]] = []
        self._stopped: bool = False
        self._thread: threading.Thread | None = None

    def set_target_lufs(self, target_lufs: float) -> None:
        """Update the target loudness used when computing gains for measured tracks."""
        clamped = clamp_target_lufs(target_lufs)
        with self._cond:
            self._target_lufs = clamped

    def _measure(self, path: str) -> LoudnessMeasurement | None:
        if self._custom_measurer is not None:
            try:
                return self._custom_measurer(path)
            except Exception:
                return None
        return measure_track_loudness(path, proc_holder=self._proc_holder)

    def enqueue(self, paths: Sequence[str], *, priority: bool = False) -> None:
        """Queue uncached ``paths`` for background measurement.

        Priority items are placed at the front of the queue in their given order.
        """
        candidates: list[tuple[str, str]] = []
        seen_batch: set[str] = set()
        for raw_path in paths:
            if not raw_path:
                continue
            path_str = str(raw_path)
            key = _normalize_path_key(path_str)
            if key in seen_batch:
                continue
            if self._cache.get(path_str) is not None:
                continue
            seen_batch.add(key)
            candidates.append((key, path_str))

        if not candidates:
            return

        with self._cond:
            if self._stopped:
                return

            if priority:
                for key, path_str in reversed(candidates):
                    if key == self._in_flight_key:
                        continue
                    if key in self._queued_keys:
                        self._queue = deque(
                            item for item in self._queue if item[0] != key
                        )
                    else:
                        self._queued_keys.add(key)
                    self._queue.appendleft((key, path_str))
            else:
                for key, path_str in candidates:
                    if key == self._in_flight_key or key in self._queued_keys:
                        continue
                    self._queued_keys.add(key)
                    self._queue.append((key, path_str))

            if self._queue and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(
                    target=self._run,
                    name="NowPlayingLoudness",
                    daemon=True,
                )
                self._thread.start()
            self._cond.notify()

    def clear_queue(self) -> None:
        """Drop all pending (not yet started) tracks from the scan queue."""
        with self._cond:
            self._queue.clear()
            self._queued_keys.clear()

    def stop(self, wait_timeout_s: float = 2.0) -> None:
        """Cancel pending work, terminate any active ffmpeg process, and save cache."""
        with self._cond:
            self._stopped = True
            self._queue.clear()
            self._queued_keys.clear()
            self._cond.notify_all()
            thread = self._thread

        for proc in list(self._proc_holder):
            try:
                proc.terminate()
            except Exception:
                pass

        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=max(0.0, float(wait_timeout_s)))

        if thread is not None and thread.is_alive():
            for proc in list(self._proc_holder):
                try:
                    proc.kill()
                except Exception:
                    pass

        self._cache.save()

    def _run(self) -> None:
        unsaved = 0
        try:
            while True:
                with self._cond:
                    while not self._queue and not self._stopped:
                        if unsaved > 0:
                            self._cond.release()
                            try:
                                self._cache.save()
                                unsaved = 0
                            finally:
                                self._cond.acquire()
                            if self._queue or self._stopped:
                                break
                        self._cond.wait()
                    if self._stopped:
                        break
                    key, path_str = self._queue.popleft()
                    self._queued_keys.discard(key)
                    self._in_flight_key = key

                try:
                    measurement = self._cache.get(path_str)
                    newly_measured = False
                    if measurement is None:
                        measurement = self._measure(path_str)
                        newly_measured = measurement is not None
                finally:
                    with self._cond:
                        self._in_flight_key = None
                        stopped = self._stopped
                        queue_empty = not self._queue

                if stopped:
                    break

                if measurement is not None:
                    if newly_measured:
                        self._cache.put(path_str, measurement)
                        unsaved += 1
                    with self._cond:
                        target_lufs = self._target_lufs
                    gain_db = compute_gain_db(
                        measurement,
                        target_lufs=target_lufs,
                        max_peak_dbtp=self._max_peak_dbtp,
                    )
                    try:
                        self._on_measured(path_str, measurement, gain_db)
                    except Exception:
                        pass
                    if unsaved >= self._save_every or (queue_empty and unsaved > 0):
                        self._cache.save()
                        unsaved = 0
                elif queue_empty and unsaved > 0:
                    self._cache.save()
                    unsaved = 0
        finally:
            if unsaved > 0:
                self._cache.save()
