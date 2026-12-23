"""Audio playback backends (VlcBackend and FakeBackend) for Now Playing."""

from __future__ import annotations

from abc import ABC, abstractmethod
import math
import os
import sys
import threading
import time
from typing import Any, Sequence

_VLC_IMPORT_LOCK = threading.Lock()
_DEFAULT_WIN_VLC_DIR = r"C:\Program Files\VideoLAN\VLC"


class PlayerBackend(ABC):
    """Abstract interface for audio playback backends."""

    @property
    @abstractmethod
    def available(self) -> bool:
        """Return True if the backend is initialized and ready for playback."""

    @property
    @abstractmethod
    def error_message(self) -> str:
        """Return a human-readable error message when unavailable, else ''."""

    @abstractmethod
    def load(self, path: str) -> bool:
        """Load an audio file without starting playback."""

    @abstractmethod
    def play(self) -> bool:
        """Start or resume playback of the loaded track."""

    @abstractmethod
    def pause(self) -> None:
        """Pause playback."""

    @abstractmethod
    def stop(self) -> None:
        """Stop playback and reset position."""

    @abstractmethod
    def set_time(self, ms: int) -> None:
        """Seek to ``ms`` milliseconds (clamped to valid range)."""

    @abstractmethod
    def get_time(self) -> int:
        """Return current playback position in milliseconds (>= 0)."""

    @abstractmethod
    def length(self) -> int:
        """Return loaded track duration in milliseconds (>= 0)."""

    @property
    @abstractmethod
    def volume(self) -> int:
        """Return volume level (0..100)."""

    @volume.setter
    @abstractmethod
    def volume(self, value: int) -> None:
        """Set volume level clamped to 0..100."""

    @property
    def gain_db(self) -> float:
        """Return normalization gain offset in dB (0.0 by default)."""
        return 0.0

    @gain_db.setter
    def gain_db(self, value: float) -> None:
        """Set normalization gain offset in dB (no-op by default)."""
        del value

    @abstractmethod
    def is_playing(self) -> bool:
        """Return True if playback is currently active."""

    @abstractmethod
    def ended(self) -> bool:
        """Return True if playback has reached the end of the track."""

    def errored(self) -> bool:
        """Return True if the loaded track failed during playback (unplayable file)."""
        return False

    @abstractmethod
    def release(self) -> None:
        """Release underlying resources cleanly."""


def list_audio_outputs(vlc_module: Any, instance: Any) -> list[str]:
    """Return available libvlc audio output module names, or [] if unavailable."""
    if vlc_module is None or instance is None:
        return []
    import ctypes

    get_fn = getattr(instance, "audio_output_list_get", None)
    if not callable(get_fn):
        return []

    try:
        head = get_fn()
    except Exception:
        return []
    if not head:
        return []

    names: list[str] = []
    seen: set[int] = set()
    try:
        cur = head
        while cur:
            try:
                node = cur.contents if hasattr(cur, "contents") else cur
            except ValueError:
                break
            try:
                addr = ctypes.addressof(node)
            except Exception:
                addr = id(node)
            if addr in seen:
                break
            seen.add(addr)

            raw_name = getattr(node, "name", None)
            if isinstance(raw_name, bytes):
                names.append(raw_name.decode("utf-8", errors="replace"))
            elif isinstance(raw_name, str):
                names.append(raw_name)

            cur = getattr(node, "next", None)
    except Exception:
        return names
    finally:
        release_fn = getattr(vlc_module, "libvlc_audio_output_list_release", None)
        if callable(release_fn):
            try:
                release_fn(head)
            except Exception:
                pass
    return names


def _configure_windows_vlc_env() -> None:
    if not sys.platform.startswith("win"):
        return
    dll_path = os.path.join(_DEFAULT_WIN_VLC_DIR, "libvlc.dll")
    plugins_dir = os.path.join(_DEFAULT_WIN_VLC_DIR, "plugins")
    if not os.environ.get("PYTHON_VLC_LIB_PATH") and os.path.isfile(dll_path):
        os.environ["PYTHON_VLC_LIB_PATH"] = dll_path
    if not os.environ.get("VLC_PLUGIN_PATH") and os.path.isdir(plugins_dir):
        os.environ["VLC_PLUGIN_PATH"] = plugins_dir


def _import_vlc_safely() -> Any:
    """Import python-vlc under a lock while preserving the current working directory."""
    with _VLC_IMPORT_LOCK:
        _configure_windows_vlc_env()
        try:
            saved_cwd: str | None = os.getcwd()
        except OSError:
            saved_cwd = None
        try:
            import vlc  # type: ignore[import-not-found]
        finally:
            if saved_cwd is not None:
                try:
                    if os.getcwd() != saved_cwd:
                        os.chdir(saved_cwd)
                except OSError:
                    pass
        if vlc is None or not hasattr(vlc, "Instance"):
            raise ImportError("vlc module unavailable")
        return vlc


class VlcBackend(PlayerBackend):
    """libvlc-backed audio player using polling only (no Qt callbacks from VLC)."""

    def __init__(
        self,
        extra_args: Sequence[str] = (),
        *,
        initial_volume: int = 80,
    ) -> None:
        self._available: bool = False
        self._error_message: str = ""
        self._vlc: Any = None
        self._instance: Any = None
        self._player: Any = None
        self._media: Any = None
        self._volume: int = max(0, min(100, int(initial_volume)))
        self._gain_db: float = 0.0
        self._equalizer: Any = None
        self._duration_ms: int = 0
        self._pending_seek_ms: int | None = None
        # Position shown while libvlc is still opening after a start-time play.
        self._display_ms: int | None = None
        self._start_option_set: bool = False
        self._loaded: bool = False
        self._ended: bool = False

        try:
            vlc_mod = _import_vlc_safely()
            instance = vlc_mod.Instance("--no-video", "--quiet", *extra_args)
            if instance is None:
                raise RuntimeError("vlc.Instance returned None")
            player = instance.media_player_new()
            if player is None:
                try:
                    instance.release()
                except Exception:
                    pass
                raise RuntimeError("media_player_new returned None")
            self._vlc = vlc_mod
            self._instance = instance
            self._player = player
            self._available = True
            self._error_message = ""
        except Exception:
            self._vlc = None
            self._instance = None
            self._player = None
            self._available = False
            self._error_message = "VLC not found"

    @property
    def available(self) -> bool:
        return self._available

    @property
    def error_message(self) -> str:
        return self._error_message

    @property
    def instance(self) -> Any:
        return self._instance

    @property
    def vlc_module(self) -> Any:
        return self._vlc

    def _parse_media_duration(self, media: Any) -> int:
        parse_with_options = getattr(media, "parse_with_options", None)
        if callable(parse_with_options):
            flag_enum = getattr(self._vlc, "MediaParseFlag", None)
            local_flag = getattr(flag_enum, "local", 0)
            try:
                parse_with_options(local_flag, 500)
            except Exception:
                pass

            status_enum = getattr(self._vlc, "MediaParsedStatus", None)
            terminal_statuses = {
                getattr(status_enum, name, None)
                for name in ("done", "failed", "skipped", "timeout")
                if status_enum is not None
            }
            terminal_statuses.discard(None)

            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline:
                try:
                    dur = media.get_duration()
                    if isinstance(dur, (int, float)) and dur > 0:
                        return int(dur)
                except Exception:
                    pass
                get_status = getattr(media, "get_parsed_status", None)
                if callable(get_status) and terminal_statuses:
                    try:
                        if get_status() in terminal_statuses:
                            break
                    except Exception:
                        break
                time.sleep(0.02)
        else:
            parse_fn = getattr(media, "parse", None)
            if callable(parse_fn):
                try:
                    parse_fn()
                except Exception:
                    pass

        try:
            dur = media.get_duration()
            if isinstance(dur, (int, float)) and dur > 0:
                return int(dur)
        except Exception:
            pass
        return 0

    def load(self, path: str) -> bool:
        if not self._available or self._instance is None or self._player is None:
            return False
        if not path or not os.path.isfile(path):
            return False

        try:
            media = self._instance.media_new_path(str(path))
            if media is None:
                return False
            duration = self._parse_media_duration(media)
            if not self._media_playable(media, duration):
                try:
                    media.release()
                except Exception:
                    pass
                return False
            self._player.set_media(media)
            old_media = self._media
            self._media = media
            if old_media is not None and old_media is not media:
                try:
                    old_media.release()
                except Exception:
                    pass
            self._duration_ms = duration
            self._pending_seek_ms = None
            self._display_ms = None
            self._start_option_set = False
            self._ended = False
            self._loaded = True
            return True
        except Exception:
            return False

    def _media_playable(self, media: Any, duration_ms: int) -> bool:
        """Reject only files libvlc says are broken: parse failed, or parse done with no streams.

        A parse that timed out, was skipped or is still pending (slow disk, network share)
        counts as playable; if the file really is bad, errored() catches it during playback.
        """
        status_enum = getattr(self._vlc, "MediaParsedStatus", None)
        failed = getattr(status_enum, "failed", None)
        done = getattr(status_enum, "done", None)
        get_status = getattr(media, "get_parsed_status", None)
        status = None
        if callable(get_status):
            try:
                status = get_status()
            except Exception:
                status = None
        if failed is not None and status == failed:
            return False
        if duration_ms > 0 or done is None or status != done:
            return True
        tracks_get = getattr(media, "tracks_get", None)
        if not callable(tracks_get):
            return True
        try:
            return any(True for _ in (tracks_get() or ()))
        except Exception:
            return True

    def _state_name(self) -> str:
        if self._player is None or self._vlc is None:
            return ""
        try:
            state = self._player.get_state()
        except Exception:
            return ""
        for name in ("Playing", "Paused", "Opening", "Buffering", "Ended", "Stopped", "Error", "NothingSpecial"):
            if state == getattr(self._vlc.State, name, object()):
                return name
        return ""

    def _input_active(self) -> bool:
        """True when libvlc has an open input that accepts set_time (playing or paused)."""
        return self._state_name() in ("Playing", "Paused")

    def _no_input(self) -> bool:
        """True when play() will open a fresh input (so a start-time option applies)."""
        return self._state_name() in ("", "NothingSpecial", "Stopped", "Ended", "Error")

    def _apply_pending_seek(self) -> None:
        """Apply a seek requested while libvlc was opening/buffering, once the input is live."""
        if self._pending_seek_ms is None or self._player is None or not self._input_active():
            return
        target = self._pending_seek_ms
        try:
            self._player.set_time(target)
        except Exception:
            return
        self._pending_seek_ms = None
        self._display_ms = target

    def play(self) -> bool:
        if not self._available or not self._loaded or self._player is None:
            return False
        try:
            if self._ended or self._state_name() == "Ended":
                # An ended input cannot resume; rewind by stopping first.
                self._player.stop()
            self._ended = False
            if self._pending_seek_ms is not None and self._media is not None and self._no_input():
                # libvlc ignores set_time before the input opens (and python-vlc's
                # set_time returns None, not a status), so start at the target instead.
                start_s = self._pending_seek_ms / 1000.0
                self._media.add_option(f"start-time={start_s:.3f}")
                self._start_option_set = True
                self._display_ms = self._pending_seek_ms
                self._pending_seek_ms = None
            elif self._start_option_set and self._media is not None and self._no_input():
                # Media options persist; restart from 0 instead of an old start-time.
                self._media.add_option("start-time=0")
                self._start_option_set = False
            self._player.audio_set_volume(self._volume)
            self._apply_gain_db()
            rc = self._player.play()
            if rc == -1:
                return False
            return True
        except Exception:
            return False

    def pause(self) -> None:
        if not self._available or self._player is None:
            return
        try:
            set_pause = getattr(self._player, "set_pause", None)
            if callable(set_pause):
                set_pause(1)
            else:
                self._player.pause()
        except Exception:
            pass

    def stop(self) -> None:
        self._pending_seek_ms = None
        self._display_ms = None
        self._ended = False
        if not self._available or self._player is None:
            return
        try:
            self._player.stop()
        except Exception:
            pass

    def set_time(self, ms: int) -> None:
        target = max(0, int(ms))
        dur = self.length()
        if dur > 0:
            target = min(target, dur)
        if not self._available or self._player is None:
            self._pending_seek_ms = target
            return
        if self._input_active():
            try:
                self._player.set_time(target)
                self._pending_seek_ms = None
                self._display_ms = target
                return
            except Exception:
                pass
        self._pending_seek_ms = target
        self._display_ms = None

    def get_time(self) -> int:
        self._apply_pending_seek()
        if self._pending_seek_ms is not None:
            return self._pending_seek_ms
        if not self._available or self._player is None:
            return 0
        try:
            pos = self._player.get_time()
            if isinstance(pos, (int, float)) and pos > 0:
                if self._display_ms is not None and abs(int(pos) - self._display_ms) < 1500:
                    self._display_ms = None
                if self._display_ms is None:
                    return int(pos)
        except Exception:
            pass
        return self._display_ms or 0

    def length(self) -> int:
        if self._available and self._player is not None:
            try:
                val = self._player.get_length()
                if isinstance(val, (int, float)) and val > 0:
                    self._duration_ms = int(val)
            except Exception:
                pass
            if self._duration_ms <= 0 and self._media is not None:
                try:
                    val = self._media.get_duration()
                    if isinstance(val, (int, float)) and val > 0:
                        self._duration_ms = int(val)
                except Exception:
                    pass
        return max(0, self._duration_ms)

    @property
    def volume(self) -> int:
        return self._volume

    @volume.setter
    def volume(self, value: int) -> None:
        clamped = max(0, min(100, int(value)))
        self._volume = clamped
        if self._available and self._player is not None:
            try:
                self._player.audio_set_volume(clamped)
            except Exception:
                pass

    @property
    def gain_db(self) -> float:
        return self._gain_db

    @gain_db.setter
    def gain_db(self, value: float) -> None:
        try:
            num = float(value)
        except (TypeError, ValueError):
            num = 0.0
        if not math.isfinite(num):
            num = 0.0
        self._gain_db = max(-20.0, min(20.0, num))
        self._apply_gain_db()

    def _apply_gain_db(self) -> None:
        if not self._available or self._player is None or self._vlc is None:
            return
        try:
            if abs(self._gain_db) < 0.05:
                self._player.set_equalizer(None)
                return
            if self._equalizer is None:
                self._equalizer = self._vlc.AudioEqualizer()
            self._equalizer.set_preamp(float(self._gain_db))
            self._player.set_equalizer(self._equalizer)
        except Exception:
            pass

    def is_playing(self) -> bool:
        if not self._available or self._player is None or self._vlc is None:
            return False
        playing = self._state_name() == "Playing"
        if playing:
            self._apply_pending_seek()
        return playing

    def errored(self) -> bool:
        if not self._available or self._player is None or self._vlc is None:
            return False
        return self._state_name() == "Error"

    def ended(self) -> bool:
        if self._ended:
            return True
        if not self._available or self._player is None or self._vlc is None:
            return False
        try:
            state = self._player.get_state()
            if state == self._vlc.State.Ended:
                self._ended = True
                return True
        except Exception:
            pass
        return False

    def release(self) -> None:
        player = self._player
        media = self._media
        instance = self._instance
        equalizer = self._equalizer
        self._player = None
        self._media = None
        self._instance = None
        self._equalizer = None
        self._available = False
        self._loaded = False

        if player is not None:
            try:
                player.set_equalizer(None)
            except Exception:
                pass
            try:
                player.stop()
            except Exception:
                pass
            try:
                player.release()
            except Exception:
                pass
        if equalizer is not None:
            release_eq = getattr(equalizer, "release", None)
            if callable(release_eq):
                try:
                    release_eq()
                except Exception:
                    pass
        if media is not None:
            try:
                media.release()
            except Exception:
                pass
        if instance is not None:
            try:
                instance.release()
            except Exception:
                pass


class FakeBackend(PlayerBackend):
    """Deterministic in-memory audio backend for unit tests."""

    def __init__(
        self,
        *,
        available: bool = True,
        error_message: str = "",
        durations_ms: dict[str, int] | None = None,
        default_duration_ms: int = 180000,
        unreadable: set[str] | None = None,
        fail_on_play: set[str] | None = None,
        end_on_play: set[str] | None = None,
        stall_on_play: set[str] | None = None,
        initial_volume: int = 80,
    ) -> None:
        self._available: bool = bool(available)
        self.fail_on_play: set[str] = set(fail_on_play) if fail_on_play else set()
        self.end_on_play: set[str] = set(end_on_play) if end_on_play else set()
        self.stall_on_play: set[str] = set(stall_on_play) if stall_on_play else set()
        self.is_errored: bool = False
        self._error_message: str = str(error_message)
        self.durations_ms: dict[str, int] = dict(durations_ms) if durations_ms else {}
        self.default_duration_ms: int = max(0, int(default_duration_ms))
        self.unreadable: set[str] = set(unreadable) if unreadable else set()
        self._volume: int = max(0, min(100, int(initial_volume)))
        self._gain_db: float = 0.0
        self.gain_history: list[float] = []

        self.play_calls: int = 0
        self.pause_calls: int = 0
        self.stop_calls: int = 0
        self.loaded_paths: list[str] = []
        self.time_ms: int = 0
        self.current_path: str | None = None
        self.playing: bool = False
        self.is_ended: bool = False
        self._duration_ms: int = 0

    @property
    def available(self) -> bool:
        return self._available

    @property
    def error_message(self) -> str:
        return self._error_message

    def load(self, path: str) -> bool:
        if not self._available:
            return False
        if path in self.unreadable:
            return False
        self.current_path = path
        self.loaded_paths.append(path)
        self._duration_ms = max(
            0, int(self.durations_ms.get(path, self.default_duration_ms))
        )
        self.time_ms = 0
        self.playing = False
        self.is_ended = False
        self.is_errored = False
        return True

    def play(self) -> bool:
        if not self._available or self.current_path is None:
            return False
        self.play_calls += 1
        if self.current_path in self.fail_on_play:
            self.playing = False
            self.is_errored = True
            return True  # like libvlc: play() is accepted, the error shows up when polled
        if self.current_path in self.end_on_play:
            self._duration_ms = 0
            self.playing = False
            self.is_ended = True
            return True
        if self.current_path in self.stall_on_play:
            self.playing = False
            return True
        self.playing = True
        self.is_ended = False
        return True

    def errored(self) -> bool:
        return self.is_errored

    def pause(self) -> None:
        self.pause_calls += 1
        self.playing = False

    def stop(self) -> None:
        self.stop_calls += 1
        self.playing = False
        self.time_ms = 0
        self.is_ended = False

    def set_time(self, ms: int) -> None:
        target = max(0, int(ms))
        if self._duration_ms > 0:
            target = min(target, self._duration_ms)
        self.time_ms = target
        if self._duration_ms <= 0 or target < self._duration_ms:
            self.is_ended = False

    def get_time(self) -> int:
        return self.time_ms

    def length(self) -> int:
        return self._duration_ms

    @property
    def volume(self) -> int:
        return self._volume

    @volume.setter
    def volume(self, value: int) -> None:
        self._volume = max(0, min(100, int(value)))

    @property
    def gain_db(self) -> float:
        return self._gain_db

    @gain_db.setter
    def gain_db(self, value: float) -> None:
        try:
            num = float(value)
        except (TypeError, ValueError):
            num = 0.0
        if not math.isfinite(num):
            num = 0.0
        clamped = max(-20.0, min(20.0, num))
        self._gain_db = clamped
        self.gain_history.append(clamped)

    def is_playing(self) -> bool:
        return self.playing

    def ended(self) -> bool:
        return self.is_ended

    def release(self) -> None:
        self.playing = False

    def advance(self, ms: int) -> None:
        """Advance playback clock while playing and mark ended at duration."""
        if not self.playing:
            return
        self.time_ms = max(0, self.time_ms + int(ms))
        if self._duration_ms > 0 and self.time_ms >= self._duration_ms:
            self.time_ms = self._duration_ms
            self.playing = False
            self.is_ended = True
