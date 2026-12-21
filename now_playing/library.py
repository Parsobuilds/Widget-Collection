"""Audio library scanning, metadata reading, art resolution, and playlist control."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import random
import re
import struct
from typing import Any, Callable, Sequence
import wave

AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma"}
)
FOLDER_ART_NAMES: tuple[str, ...] = (
    "cover.jpg",
    "cover.png",
    "folder.jpg",
    "folder.png",
    "front.jpg",
)
LOOP_MODES: tuple[str, ...] = ("off", "folder", "track")

_NUM_SPLIT_RE = re.compile(r"(\d+)")

# In-memory scan cache: normalized_folder -> (tree_signature, tracks)
_SCAN_CACHE: dict[str, tuple[str, list[str]]] = {}


def _import_mutagen() -> Any:
    """Lazily import mutagen; return None if unavailable."""
    try:
        import mutagen  # type: ignore[import-not-found]
    except Exception:
        return None
    return mutagen


def natural_sort_key(path: str | Path) -> tuple[Any, ...]:
    """Return a path-component-aware natural sort key.

    Numeric runs are compared as integers and text runs are casefolded so
    ``"2.mp3" < "10.mp3"`` and nested directories sort naturally without
    ever comparing ``int`` and ``str``.
    """
    parts = Path(path).parts
    component_keys: list[tuple[tuple[Any, ...], ...]] = []
    for part in parts:
        tokens: list[tuple[Any, ...]] = []
        for tok in _NUM_SPLIT_RE.split(part):
            if not tok:
                continue
            if tok.isdigit():
                tokens.append((0, int(tok), len(tok)))
            else:
                tokens.append((1, tok.casefold(), 0))
        component_keys.append(tuple(tokens))
    return (tuple(component_keys), parts)


@dataclass(frozen=True)
class TrackInfo:
    """Immutable metadata describing a single audio track."""

    path: str
    title: str
    artist: str = ""
    album: str = ""
    duration_ms: int = 0


def format_subtitle(artist: str, album: str) -> str:
    """Format artist and album into a clean subtitle string.

    Returns ``"artist \u00b7 album"`` when both are non-empty, the single
    present value when only one is set, or ``""`` when neither is set.
    """
    clean_artist = (artist or "").strip()
    clean_album = (album or "").strip()
    if clean_artist and clean_album:
        return f"{clean_artist} \u00b7 {clean_album}"
    return clean_artist or clean_album


def clear_scan_cache() -> None:
    """Clear the in-memory folder scan cache."""
    _SCAN_CACHE.clear()


def _normalize_folder_key(folder: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(folder)))


def _walk_audio_tree(root: Path) -> tuple[str, list[str]]:
    """Walk ``root`` once, returning ``(signature, unsorted_audio_paths)``."""
    hasher = hashlib.sha256()
    found: list[str] = []
    stack: list[Path] = [root]

    while stack:
        current = stack.pop()
        try:
            dir_stat = current.stat()
            dir_mtime_ns = getattr(dir_stat, "st_mtime_ns", int(dir_stat.st_mtime * 1e9))
        except OSError:
            continue

        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue

        try:
            rel_dir = os.path.relpath(str(current), str(root))
        except ValueError:
            rel_dir = str(current)

        entries.sort(key=lambda e: e.name)
        hasher.update(f"D|{rel_dir}|{dir_mtime_ns}|{len(entries)}\n".encode("utf-8", "surrogateescape"))

        subdirs: list[Path] = []
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    subdirs.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    ext = os.path.splitext(entry.name)[1].lower()
                    if ext in AUDIO_EXTENSIONS:
                        st = entry.stat(follow_symlinks=False)
                        f_mtime = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
                        hasher.update(
                            f"F|{entry.name}|{f_mtime}|{st.st_size}\n".encode(
                                "utf-8", "surrogateescape"
                            )
                        )
                        found.append(os.path.abspath(entry.path))
            except OSError:
                continue

        # Push in reverse order so pop() visits directories deterministically.
        for subdir in reversed(subdirs):
            stack.append(subdir)

    return hasher.hexdigest(), found


def _load_disk_cache(cache_path: Path) -> dict[str, Any]:
    try:
        if not cache_path.is_file():
            return {}
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_disk_cache(cache_path: Path, data: dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


def scan_folder(
    folder: str | Path,
    *,
    use_cache: bool = True,
    cache_path: Path | None = None,
) -> list[str]:
    """Recursively scan ``folder`` for supported audio files.

    Skips missing, empty, or unreadable directories without raising.
    Results are sorted using :func:`natural_sort_key` and cached in memory
    (and optionally on disk) keyed by normalized folder path and tree mtime
    signature.
    """
    if not folder:
        return []
    try:
        root = Path(folder)
        if not root.is_dir():
            return []
        key = _normalize_folder_key(root)
        signature, found = _walk_audio_tree(root)
    except Exception:
        return []

    if use_cache:
        mem = _SCAN_CACHE.get(key)
        if mem is not None and mem[0] == signature:
            return list(mem[1])

        if cache_path is not None:
            disk = _load_disk_cache(cache_path)
            entry = disk.get(key)
            if (
                isinstance(entry, dict)
                and entry.get("signature") == signature
                and isinstance(entry.get("tracks"), list)
            ):
                tracks = [str(p) for p in entry["tracks"]]
                _SCAN_CACHE[key] = (signature, tracks)
                return list(tracks)

    tracks = sorted(found, key=natural_sort_key)

    if use_cache:
        _SCAN_CACHE[key] = (signature, list(tracks))
        if cache_path is not None:
            disk = _load_disk_cache(cache_path)
            disk[key] = {"signature": signature, "tracks": tracks}
            _save_disk_cache(cache_path, disk)

    return tracks


def _first_tag_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            text = _first_tag_text(item)
            if text:
                return text
        return ""
    if hasattr(value, "text"):
        return _first_tag_text(getattr(value, "text"))
    if hasattr(value, "value"):
        val = getattr(value, "value")
        if isinstance(val, bytes):
            return val.decode("utf-8", errors="replace").strip()
        return str(val).strip()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip()
    return str(value).strip()


def _extract_raw_tags(audio: Any) -> tuple[str, str, str]:
    tags = getattr(audio, "tags", None)
    if tags is None:
        tags = audio
    if tags is None or not hasattr(tags, "get"):
        return "", "", ""

    def _pick(*keys: str) -> str:
        for k in keys:
            try:
                val = tags.get(k)
            except Exception:
                val = None
            text = _first_tag_text(val)
            if text:
                return text
        return ""

    title = _pick("title", "TITLE", "TIT2", "\xa9nam", "Title")
    artist = _pick("artist", "ARTIST", "TPE1", "\xa9ART", "Author", "albumartist")
    album = _pick("album", "ALBUM", "TALB", "\xa9alb", "WM/AlbumTitle")
    return title, artist, album


def _read_wav_duration_ms(path: Path) -> int:
    try:
        with wave.open(str(path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate > 0 and frames > 0:
                return int(round((frames / float(rate)) * 1000.0))
    except Exception:
        pass
    return 0


def read_track_metadata(path: str | Path) -> TrackInfo:
    """Read audio tags and duration for ``path``. Never raises."""
    try:
        p = Path(path)
        path_str = str(p)
        fallback_title = p.stem
    except Exception:
        return TrackInfo(path=str(path), title=str(path), artist="", album="", duration_ms=0)

    title = ""
    artist = ""
    album = ""
    duration_ms = 0

    mutagen_mod = _import_mutagen()
    if mutagen_mod is not None:
        try:
            audio = mutagen_mod.File(path_str, easy=True)
            if audio is not None:
                title, artist, album = _extract_raw_tags(audio)
                info = getattr(audio, "info", None)
                length = getattr(info, "length", None)
                if isinstance(length, (int, float)) and length > 0:
                    duration_ms = int(round(length * 1000.0))
        except Exception:
            pass

        if not (title and artist and album) or duration_ms <= 0:
            try:
                raw_audio = mutagen_mod.File(path_str, easy=False)
                if raw_audio is not None:
                    r_title, r_artist, r_album = _extract_raw_tags(raw_audio)
                    title = title or r_title
                    artist = artist or r_artist
                    album = album or r_album
                    if duration_ms <= 0:
                        info = getattr(raw_audio, "info", None)
                        length = getattr(info, "length", None)
                        if isinstance(length, (int, float)) and length > 0:
                            duration_ms = int(round(length * 1000.0))
            except Exception:
                pass

    if duration_ms <= 0 and p.suffix.lower() == ".wav":
        duration_ms = _read_wav_duration_ms(p)

    return TrackInfo(
        path=path_str,
        title=title or fallback_title,
        artist=artist,
        album=album,
        duration_ms=max(0, duration_ms),
    )


def _parse_flac_picture_block(raw: bytes) -> tuple[int, bytes] | None:
    """Parse a raw FLAC METADATA_BLOCK_PICTURE payload into (pic_type, data)."""
    try:
        if len(raw) < 32:
            return None
        offset = 0
        pic_type, mime_len = struct.unpack_from(">II", raw, offset)
        offset += 8 + mime_len
        if offset + 4 > len(raw):
            return None
        (desc_len,) = struct.unpack_from(">I", raw, offset)
        offset += 4 + desc_len + 16  # skip width, height, depth, colors
        if offset + 4 > len(raw):
            return None
        (data_len,) = struct.unpack_from(">I", raw, offset)
        offset += 4
        data = raw[offset : offset + data_len]
        return (pic_type, data) if data else None
    except Exception:
        return None


def _parse_asf_wm_picture(raw: bytes) -> tuple[int, bytes] | None:
    """Parse an ASF WM/Picture binary payload into (pic_type, data)."""
    try:
        if len(raw) < 9:
            return None
        pic_type = raw[0]
        (data_len,) = struct.unpack_from("<I", raw, 1)
        offset = 5
        # Skip two UTF-16LE null-terminated strings: MIME type and description.
        for _ in range(2):
            found_null = False
            while offset + 1 < len(raw):
                if raw[offset] == 0 and raw[offset + 1] == 0:
                    offset += 2
                    found_null = True
                    break
                offset += 2
            if not found_null:
                return None
        data = raw[offset : offset + data_len] if data_len > 0 else raw[offset:]
        return (pic_type, data) if data else None
    except Exception:
        return None


def extract_embedded_art(path: str | Path) -> bytes | None:
    """Extract embedded cover art bytes from an audio file, or None. Never raises."""
    mutagen_mod = _import_mutagen()
    if mutagen_mod is None:
        return None

    try:
        audio = mutagen_mod.File(str(path), easy=False)
    except Exception:
        return None
    if audio is None:
        return None

    tags = getattr(audio, "tags", None)

    # 1. ID3 APIC:* (prefer picture type 3 = front cover)
    try:
        if tags is not None:
            apics: list[Any] = []
            if hasattr(tags, "getall"):
                apics = list(tags.getall("APIC"))
            elif hasattr(tags, "keys"):
                apics = [tags[k] for k in tags.keys() if str(k).startswith("APIC")]
            front: bytes | None = None
            fallback: bytes | None = None
            for apic in apics:
                data = getattr(apic, "data", None)
                if isinstance(data, (bytes, bytearray)) and data:
                    raw = bytes(data)
                    if getattr(apic, "type", None) == 3 and front is None:
                        front = raw
                    elif fallback is None:
                        fallback = raw
            if front:
                return front
            if fallback:
                return fallback
    except Exception:
        pass

    # 2. FLAC pictures (prefer picture type 3 = front cover)
    try:
        pics = getattr(audio, "pictures", None)
        if pics:
            front = None
            fallback = None
            for pic in pics:
                data = getattr(pic, "data", None)
                if isinstance(data, (bytes, bytearray)) and data:
                    raw = bytes(data)
                    if getattr(pic, "type", None) == 3 and front is None:
                        front = raw
                    elif fallback is None:
                        fallback = raw
            if front:
                return front
            if fallback:
                return fallback
    except Exception:
        pass

    # 3. MP4 covr
    try:
        container = tags if tags is not None else audio
        if hasattr(container, "get"):
            covr = container.get("covr")
            if covr:
                for item in covr:
                    raw = bytes(item)
                    if raw:
                        return raw
    except Exception:
        pass

    # 4. Ogg/Opus metadata_block_picture (base64 FLAC Picture)
    try:
        container = tags if tags is not None else audio
        if hasattr(container, "keys"):
            mbp_values: list[Any] = []
            for k in container.keys():
                if str(k).lower() == "metadata_block_picture":
                    val = container[k]
                    if isinstance(val, (list, tuple)):
                        mbp_values.extend(val)
                    else:
                        mbp_values.append(val)
            front = None
            fallback = None
            for encoded in mbp_values:
                try:
                    raw_block = base64.b64decode(encoded)
                except Exception:
                    continue
                parsed = _parse_flac_picture_block(raw_block)
                if parsed is not None:
                    pic_type, data = parsed
                    if pic_type == 3 and front is None:
                        front = data
                    elif fallback is None:
                        fallback = data
            if front:
                return front
            if fallback:
                return fallback
    except Exception:
        pass

    # 5. ASF/WMA WM/Picture
    try:
        container = tags if tags is not None else audio
        if hasattr(container, "get"):
            wm_pics = container.get("WM/Picture")
            if wm_pics:
                items = wm_pics if isinstance(wm_pics, (list, tuple)) else [wm_pics]
                front = None
                fallback = None
                for item in items:
                    raw_val = getattr(item, "value", item)
                    if not isinstance(raw_val, (bytes, bytearray)):
                        continue
                    parsed = _parse_asf_wm_picture(bytes(raw_val))
                    if parsed is not None:
                        pic_type, data = parsed
                        if pic_type == 3 and front is None:
                            front = data
                        elif fallback is None:
                            fallback = data
                if front:
                    return front
                if fallback:
                    return fallback
    except Exception:
        pass

    return None


def find_folder_art(track_path: str | Path) -> Path | None:
    """Find cover art in ``track_path``'s parent folder by priority. Never raises."""
    try:
        parent = Path(track_path).parent
        if not parent.is_dir():
            return None
        files_by_lower: dict[str, Path] = {}
        with os.scandir(parent) as it:
            for entry in it:
                try:
                    if entry.is_file(follow_symlinks=True):
                        lower = entry.name.lower()
                        if lower not in files_by_lower:
                            files_by_lower[lower] = Path(entry.path)
                except OSError:
                    continue
        for candidate in FOLDER_ART_NAMES:
            match = files_by_lower.get(candidate.lower())
            if match is not None:
                return match
    except Exception:
        return None
    return None


def resolve_track_art(track: TrackInfo) -> tuple[str, bytes | Path | str]:
    """Resolve artwork for ``track``: embedded > folder file > generated seed."""
    embedded = extract_embedded_art(track.path)
    if embedded:
        return ("embedded", embedded)
    folder_art = find_folder_art(track.path)
    if folder_art is not None:
        return ("file", folder_art)
    seed = track.album.strip() or Path(track.path).parent.name or track.title
    return ("generated", seed)


class PlaylistController:
    """Manages active playlist order, shuffle, loop modes, and track navigation."""

    def __init__(
        self,
        *,
        shuffle: bool = False,
        loop_mode: str = "off",
        rng: random.Random | None = None,
    ) -> None:
        if loop_mode not in LOOP_MODES:
            raise ValueError(f"Invalid loop_mode {loop_mode!r}; expected one of {LOOP_MODES}")
        self._shuffle: bool = bool(shuffle)
        self._loop_mode: str = loop_mode
        self._rng: random.Random = rng if rng is not None else random.Random()
        self._source_tracks: list[str] = []
        self._order: list[str] = []
        self._index: int = -1

    @property
    def tracks(self) -> list[str]:
        return list(self._order)

    @property
    def index(self) -> int:
        return self._index

    @property
    def shuffle(self) -> bool:
        return self._shuffle

    @property
    def loop_mode(self) -> str:
        return self._loop_mode

    def _build_shuffled(self, tracks: list[str], anchor: str | None = None) -> list[str]:
        if not tracks:
            return []
        if anchor is not None and anchor in tracks:
            rest = list(tracks)
            rest.remove(anchor)
            self._rng.shuffle(rest)
            return [anchor, *rest]
        shuffled = list(tracks)
        self._rng.shuffle(shuffled)
        return shuffled

    def set_tracks(
        self,
        tracks: Sequence[str],
        current_path: str | None = None,
    ) -> str | None:
        """Replace the playlist tracks and rebuild the active order."""
        self._source_tracks = [str(t) for t in tracks]
        if not self._source_tracks:
            self._order = []
            self._index = -1
            return None

        if self._shuffle:
            anchor = current_path if (current_path in self._source_tracks) else None
            self._order = self._build_shuffled(self._source_tracks, anchor=anchor)
            self._index = 0
        else:
            self._order = list(self._source_tracks)
            if current_path is not None and current_path in self._order:
                self._index = self._order.index(current_path)
            else:
                self._index = 0
        return self.current_track()

    def set_shuffle(self, enabled: bool) -> None:
        """Toggle shuffle while keeping the current track anchored as active."""
        flag = bool(enabled)
        if flag == self._shuffle:
            return
        current = self.current_track()
        self._shuffle = flag
        if not self._source_tracks:
            self._order = []
            self._index = -1
            return
        if self._shuffle:
            self._order = self._build_shuffled(self._source_tracks, anchor=current)
            self._index = 0
        else:
            self._order = list(self._source_tracks)
            if current is not None and current in self._order:
                self._index = self._order.index(current)
            else:
                self._index = 0

    def set_loop_mode(self, mode: str) -> None:
        """Set loop mode; raises ValueError if not in LOOP_MODES."""
        if mode not in LOOP_MODES:
            raise ValueError(f"Invalid loop_mode {mode!r}; expected one of {LOOP_MODES}")
        self._loop_mode = mode

    def current_track(self) -> str | None:
        if 0 <= self._index < len(self._order):
            return self._order[self._index]
        return None

    def _reshuffle_for_wrap(self, avoid_first: str | None) -> None:
        self._order = list(self._source_tracks)
        self._rng.shuffle(self._order)
        if avoid_first is not None and len(self._order) > 1 and self._order[0] == avoid_first:
            swap_idx = self._rng.randrange(1, len(self._order))
            self._order[0], self._order[swap_idx] = self._order[swap_idx], self._order[0]

    def next_track(self, *, from_ended: bool = False) -> str | None:
        """Advance to the next track according to shuffle and loop_mode."""
        if not self._order:
            return None
        if from_ended and self._loop_mode == "track":
            return self.current_track()
        if self._index + 1 < len(self._order):
            self._index += 1
            return self._order[self._index]
        if self._loop_mode == "off":
            return None
        # loop_mode == "folder" or (not from_ended and loop_mode == "track")
        prev_last = self.current_track()
        if self._shuffle and len(self._source_tracks) > 1:
            self._reshuffle_for_wrap(prev_last)
        self._index = 0
        return self._order[0]

    def prev_track(self) -> str | None:
        """Move to the previous track, wrapping from 0 to the last track."""
        if not self._order:
            return None
        self._index = (self._index - 1) % len(self._order)
        return self._order[self._index]

    def prev_action(
        self,
        position_ms: int,
        threshold_ms: int = 3000,
    ) -> tuple[str, str | None]:
        """Decide whether Previous restarts the current track or moves back."""
        if not self._order:
            return ("none", None)
        if position_ms > threshold_ms:
            return ("restart", self.current_track())
        return ("prev", self.prev_track())

    def advance_skipping_unreadable(
        self,
        load_fn: Callable[[str], bool],
        *,
        start_current: bool = False,
        from_ended: bool = False,
        direction: int = 1,
    ) -> str | None:
        """Try loading tracks in ``direction`` up to one full pass max.

        Returns the first track path where ``load_fn(path)`` returns True,
        or None if no track loads. Never attempts the same track twice.
        """
        total = len(self._order)
        if total == 0:
            return None

        step = -1 if direction < 0 else 1
        attempted: set[str] = set()

        if start_current:
            cur = self.current_track()
            if cur is not None:
                attempted.add(cur)
                if load_fn(cur):
                    return cur
            while len(attempted) < total:
                if step > 0:
                    self._index = (self._index + 1) % len(self._order)
                    candidate = self._order[self._index]
                else:
                    candidate = self.prev_track()
                if candidate is None or candidate in attempted:
                    break
                attempted.add(candidate)
                if load_fn(candidate):
                    return candidate
            return None

        # start_current is False: move one step in direction first.
        first_step = True
        guard_steps = 0
        max_guard_steps = total * 2 + 1
        while len(attempted) < total and guard_steps < max_guard_steps:
            guard_steps += 1
            if step > 0:
                candidate = self.next_track(from_ended=from_ended if first_step else False)
            else:
                candidate = self.prev_track()
            first_step = False
            if candidate is None:
                return None
            if candidate in attempted:
                if from_ended and self._loop_mode == "track" and step > 0:
                    return None
                continue
            attempted.add(candidate)
            if load_fn(candidate):
                return candidate
            if from_ended and self._loop_mode == "track" and step > 0:
                return None
        return None
