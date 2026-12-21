"""Tests for now_playing.library: scanning, tags, art lookup and playlist order."""

from __future__ import annotations

import random
import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path

WIDGET_DIR = Path(__file__).resolve().parents[1]
if str(WIDGET_DIR) not in sys.path:
    sys.path.insert(0, str(WIDGET_DIR))

import library  # noqa: E402

try:
    import mutagen  # noqa: F401
    from mutagen.id3 import APIC, TALB, TIT2, TPE1
    from mutagen.wave import WAVE

    HAVE_MUTAGEN = True
except Exception:  # pragma: no cover - Linux CI without mutagen
    HAVE_MUTAGEN = False

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c63f8cfc0f01f0005000201a5f6a2c50000000049454e44ae426082"
)


def make_wav(path: Path, seconds: float = 0.2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * int(8000 * seconds))
    return path


def tag_wav(path: Path, title: str = "", artist: str = "", album: str = "", picture: bytes | None = None) -> None:
    audio = WAVE(str(path))
    if audio.tags is None:
        audio.add_tags()
    if title:
        audio.tags.add(TIT2(encoding=3, text=[title]))
    if artist:
        audio.tags.add(TPE1(encoding=3, text=[artist]))
    if album:
        audio.tags.add(TALB(encoding=3, text=[album]))
    if picture:
        audio.tags.add(APIC(encoding=3, mime="image/png", type=3, desc="cover", data=picture))
    audio.save()


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="np_lib_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        library.clear_scan_cache()


class NaturalSortTests(unittest.TestCase):
    def test_numbers_sort_numerically(self) -> None:
        names = ["10 b.mp3", "2 a.mp3", "1 c.mp3", "Disc 10/01.mp3", "Disc 2/01.mp3"]
        got = sorted(names, key=library.natural_sort_key)
        self.assertEqual(got, ["1 c.mp3", "2 a.mp3", "10 b.mp3", "Disc 2/01.mp3", "Disc 10/01.mp3"])

    def test_case_insensitive(self) -> None:
        got = sorted(["b.mp3", "A.mp3", "c.mp3"], key=library.natural_sort_key)
        self.assertEqual(got, ["A.mp3", "b.mp3", "c.mp3"])


class ScanTests(TempDirCase):
    def test_recursive_scan_filters_and_sorts(self) -> None:
        make_wav(self.tmp / "10 ten.wav")
        make_wav(self.tmp / "2 two.wav")
        make_wav(self.tmp / "sub" / "1 one.wav")
        (self.tmp / "notes.txt").write_text("x")
        (self.tmp / "cover.jpg").write_bytes(b"x")
        for ext in (".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma"):
            (self.tmp / f"z{ext}").write_bytes(b"")
        got = [Path(p).relative_to(self.tmp).as_posix() for p in library.scan_folder(self.tmp, use_cache=False)]
        wavs = [g for g in got if g.endswith(".wav")]
        self.assertEqual(wavs, ["2 two.wav", "10 ten.wav", "sub/1 one.wav"])
        self.assertNotIn("notes.txt", got)
        self.assertNotIn("cover.jpg", got)
        self.assertEqual(len(got), 10)

    def test_missing_and_empty_folders_do_not_raise(self) -> None:
        self.assertEqual(library.scan_folder(self.tmp / "nope"), [])
        self.assertEqual(library.scan_folder(""), [])
        (self.tmp / "empty").mkdir()
        self.assertEqual(library.scan_folder(self.tmp / "empty"), [])

    def test_disk_cache_reused_and_invalidated(self) -> None:
        make_wav(self.tmp / "a.wav")
        cache = self.tmp / "cache.json"
        first = library.scan_folder(self.tmp, cache_path=cache)
        self.assertTrue(cache.is_file())
        library.clear_scan_cache()
        self.assertEqual(library.scan_folder(self.tmp, cache_path=cache), first)
        make_wav(self.tmp / "b.wav")
        self.assertEqual(len(library.scan_folder(self.tmp, cache_path=cache)), 2)


@unittest.skipUnless(HAVE_MUTAGEN, "mutagen not installed")
class MetadataTests(TempDirCase):
    def test_untagged_falls_back_to_stem(self) -> None:
        p = make_wav(self.tmp / "03 Still Water.wav")
        info = library.read_track_metadata(p)
        self.assertEqual(info.title, "03 Still Water")
        self.assertEqual((info.artist, info.album), ("", ""))
        self.assertEqual(library.format_subtitle(info.artist, info.album), "")
        self.assertGreater(info.duration_ms, 0)

    def test_tags_read_from_id3_in_wav(self) -> None:
        p = make_wav(self.tmp / "x.wav")
        tag_wav(p, title="Midnight City", artist="M83", album="Hurry Up")
        info = library.read_track_metadata(p)
        self.assertEqual((info.title, info.artist, info.album), ("Midnight City", "M83", "Hurry Up"))
        self.assertEqual(library.format_subtitle(info.artist, info.album), "M83 \u00b7 Hurry Up")

    def test_partial_tags_hide_separator(self) -> None:
        self.assertEqual(library.format_subtitle("M83", ""), "M83")
        self.assertEqual(library.format_subtitle("", "Album"), "Album")

    def test_unreadable_file_never_raises(self) -> None:
        bad = self.tmp / "broken.mp3"
        bad.write_bytes(b"not audio at all")
        info = library.read_track_metadata(bad)
        self.assertEqual(info.title, "broken")


@unittest.skipUnless(HAVE_MUTAGEN, "mutagen not installed")
class ArtPrecedenceTests(TempDirCase):
    def test_embedded_beats_folder_beats_generated(self) -> None:
        p = make_wav(self.tmp / "album" / "a.wav")
        info = library.read_track_metadata(p)
        kind, payload = library.resolve_track_art(info)
        self.assertEqual(kind, "generated")
        self.assertEqual(payload, "album")  # folder name seeds the cover when album is blank

        (self.tmp / "album" / "Folder.PNG").write_bytes(PNG_1PX)
        (self.tmp / "album" / "cover.jpg").write_bytes(PNG_1PX)
        kind, payload = library.resolve_track_art(info)
        self.assertEqual(kind, "file")
        self.assertEqual(Path(payload).name, "cover.jpg")  # cover.* outranks folder.*

        tag_wav(p, album="Seeded", picture=PNG_1PX)
        info = library.read_track_metadata(p)
        kind, payload = library.resolve_track_art(info)
        self.assertEqual(kind, "embedded")
        self.assertEqual(payload, PNG_1PX)

    def test_generated_seed_prefers_album(self) -> None:
        p = make_wav(self.tmp / "folder" / "a.wav")
        tag_wav(p, album="My Album")
        kind, payload = library.resolve_track_art(library.read_track_metadata(p))
        self.assertEqual((kind, payload), ("generated", "My Album"))


class PlaylistTests(unittest.TestCase):
    TRACKS = ["a", "b", "c", "d"]

    def make(self, **kw) -> library.PlaylistController:
        pc = library.PlaylistController(rng=random.Random(7), **kw)
        pc.set_tracks(self.TRACKS)
        return pc

    def test_loop_off_stops_at_end(self) -> None:
        pc = self.make()
        self.assertEqual([pc.next_track() for _ in range(4)], ["b", "c", "d", None])
        self.assertEqual(pc.current_track(), "d")

    def test_loop_folder_wraps(self) -> None:
        pc = self.make(loop_mode="folder")
        self.assertEqual([pc.next_track() for _ in range(4)], ["b", "c", "d", "a"])

    def test_loop_track_repeats_on_end_but_next_moves(self) -> None:
        pc = self.make(loop_mode="track")
        self.assertEqual(pc.next_track(from_ended=True), "a")
        self.assertEqual(pc.next_track(), "b")

    def test_prev_wraps_to_last(self) -> None:
        pc = self.make()
        self.assertEqual(pc.prev_track(), "d")

    def test_shuffle_visits_every_track_once_per_pass(self) -> None:
        pc = self.make(shuffle=True, loop_mode="off")
        seen = [pc.current_track()]
        while (nxt := pc.next_track()) is not None:
            seen.append(nxt)
        self.assertEqual(sorted(seen), self.TRACKS)

    def test_shuffle_loop_folder_reshuffles_without_immediate_repeat(self) -> None:
        pc = self.make(shuffle=True, loop_mode="folder")
        last = None
        for _ in range(3):
            order = [pc.current_track()] + [pc.next_track() for _ in range(3)]
            self.assertEqual(sorted(order), self.TRACKS)
            last = order[-1]
            self.assertNotEqual(pc.next_track(), last)

    def test_shuffle_toggle_keeps_current_track(self) -> None:
        pc = self.make()
        pc.next_track()
        pc.set_shuffle(True)
        self.assertEqual(pc.current_track(), "b")
        pc.set_shuffle(False)
        self.assertEqual(pc.current_track(), "b")
        self.assertEqual(pc.next_track(), "c")

    def test_invalid_loop_mode_rejected(self) -> None:
        with self.assertRaises(ValueError):
            library.PlaylistController(loop_mode="bogus")

    def test_skip_unreadable_terminates_after_one_pass(self) -> None:
        for mode in library.LOOP_MODES:
            for shuffle in (False, True):
                pc = self.make(loop_mode=mode, shuffle=shuffle)
                calls: list[str] = []

                def never(path: str) -> bool:
                    calls.append(path)
                    return False

                self.assertIsNone(pc.advance_skipping_unreadable(never, start_current=True))
                self.assertLessEqual(len(calls), len(self.TRACKS))
                calls.clear()
                pc.advance_skipping_unreadable(never, from_ended=True)
                self.assertLessEqual(len(calls), len(self.TRACKS))

    def test_skip_unreadable_finds_next_good_track(self) -> None:
        pc = self.make(loop_mode="folder")
        got = pc.advance_skipping_unreadable(lambda p: p == "d")
        self.assertEqual(got, "d")
        self.assertEqual(pc.current_track(), "d")


if __name__ == "__main__":
    unittest.main()
