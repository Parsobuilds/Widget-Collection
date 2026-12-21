"""Unit tests for now_playing.art (Chunk B)."""

from __future__ import annotations

import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtGui

_NOW_PLAYING_DIR = Path(__file__).resolve().parent.parent
if str(_NOW_PLAYING_DIR) not in sys.path:
    sys.path.insert(0, str(_NOW_PLAYING_DIR))

import art  # noqa: E402


def _ensure_gui_app() -> QtGui.QGuiApplication:
    app = QtGui.QGuiApplication.instance()
    if app is None:
        app = QtGui.QGuiApplication([])
    return app


def _pixmap_bytes(pm: QtGui.QPixmap) -> bytes:
    img = pm.toImage().convertToFormat(QtGui.QImage.Format.Format_RGBA8888)
    ptr = img.constBits()
    return bytes(ptr[: img.sizeInBytes()])


def _make_png_bytes(width: int = 24, height: int = 16, color: str = "#3388CC") -> bytes:
    img = QtGui.QImage(width, height, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QtGui.QColor(color))
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


class TestArtModule(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_gui_app()

    def test_generate_cover_pixmap_deterministic(self) -> None:
        pm1 = art.generate_cover_pixmap("Hurry Up, We're Dreaming", size=52)
        pm2 = art.generate_cover_pixmap("Hurry Up, We're Dreaming", size=52)
        self.assertFalse(pm1.isNull())
        self.assertEqual(pm1.size(), QtCore.QSize(52, 52))
        self.assertEqual(_pixmap_bytes(pm1), _pixmap_bytes(pm2))

    def test_distinct_seeds_produce_distinct_covers(self) -> None:
        seeds = [
            "Midnight City",
            "Alpha Waves",
            "Rust & Copper",
            "Burnt Amber Sessions",
            "Midnight Echoes",
        ]
        rendered = {_pixmap_bytes(art.generate_cover_pixmap(s, size=52)) for s in seeds}
        self.assertEqual(len(rendered), len(seeds))

    def test_empty_cover_deterministic(self) -> None:
        pm1 = art.generate_cover_pixmap("ignored", size=52, empty=True)
        pm2 = art.generate_cover_pixmap("different", size=52, empty=True)
        self.assertFalse(pm1.isNull())
        self.assertEqual(pm1.size(), QtCore.QSize(52, 52))
        self.assertEqual(_pixmap_bytes(pm1), _pixmap_bytes(pm2))

    def test_unicode_whitespace_punctuation_seeds_never_crash(self) -> None:
        for seed in ("", "   \t\n ", "!!!---***", "🎵🔥", "日本語アルバム", "  _alpha "):
            pm = art.generate_cover_pixmap(seed, size=52, empty=False)
            self.assertFalse(pm.isNull(), f"Failed for seed {seed!r}")
            self.assertEqual(pm.size(), QtCore.QSize(52, 52))

    def test_render_rounded_art_transparent_corners_opaque_center(self) -> None:
        src = QtGui.QPixmap(80, 60)
        src.fill(QtGui.QColor("#E0662B"))
        rounded = art.render_rounded_art(src, size=52, radius=6.0)
        self.assertFalse(rounded.isNull())
        self.assertEqual(rounded.size(), QtCore.QSize(52, 52))

        img = rounded.toImage().convertToFormat(QtGui.QImage.Format.Format_ARGB32)
        self.assertEqual(img.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(img.pixelColor(51, 0).alpha(), 0)
        self.assertEqual(img.pixelColor(0, 51).alpha(), 0)
        self.assertEqual(img.pixelColor(51, 51).alpha(), 0)
        self.assertEqual(img.pixelColor(26, 26).alpha(), 255)

    def test_load_art_pixmap_variants_and_fallbacks(self) -> None:
        # Empty
        empty_pm = art.load_art_pixmap("empty", "", size=52)
        self.assertFalse(empty_pm.isNull())
        self.assertEqual(empty_pm.size(), QtCore.QSize(52, 52))

        # Embedded valid PNG bytes
        png_bytes = _make_png_bytes(40, 20, "#2DD488")
        emb_valid = art.load_art_pixmap("embedded", png_bytes, size=52)
        self.assertFalse(emb_valid.isNull())
        emb_img = emb_valid.toImage()
        center_color = emb_img.pixelColor(26, 26)
        self.assertGreater(center_color.green(), center_color.red())

        # Embedded corrupt bytes -> fallback to generated cover("Track")
        emb_corrupt = art.load_art_pixmap("embedded", b"not-a-valid-png", size=52)
        expected_track = art.load_art_pixmap("generated", "Track", size=52)
        self.assertEqual(_pixmap_bytes(emb_corrupt), _pixmap_bytes(expected_track))

        # File valid PNG & missing/corrupt fallback
        with tempfile.TemporaryDirectory() as tmpdir:
            album_dir = Path(tmpdir) / "SunsetTape"
            album_dir.mkdir()
            valid_file = album_dir / "cover.png"
            valid_file.write_bytes(_make_png_bytes(30, 30, "#4466EE"))
            file_valid = art.load_art_pixmap("file", valid_file, size=52)
            self.assertGreater(file_valid.toImage().pixelColor(26, 26).blue(), 180)

            missing_file = album_dir / "missing.png"
            file_missing = art.load_art_pixmap("file", missing_file, size=52)
            expected_parent = art.load_art_pixmap("generated", "SunsetTape", size=52)
            self.assertEqual(_pixmap_bytes(file_missing), _pixmap_bytes(expected_parent))

            corrupt_file = album_dir / "corrupt.png"
            corrupt_file.write_bytes(b"corrupt")
            file_corrupt = art.load_art_pixmap("file", corrupt_file, size=52)
            self.assertEqual(_pixmap_bytes(file_corrupt), _pixmap_bytes(expected_parent))

        # Generated
        gen_pm = art.load_art_pixmap("generated", "Rust Album", size=52)
        self.assertFalse(gen_pm.isNull())

    def test_all_icons_render_non_empty_and_distinct(self) -> None:
        names = [
            "prev",
            "next",
            "play",
            "pause",
            "seek_back_10",
            "seek_fwd_10",
            "folder",
        ]
        rendered: dict[str, bytes] = {}
        for name in names:
            pm = art.render_icon_pixmap(name, 24, "#E8ECF2")
            self.assertFalse(pm.isNull(), f"Icon {name} returned null")
            self.assertEqual(pm.size(), QtCore.QSize(24, 24))
            raw = _pixmap_bytes(pm)
            # Must have non-zero alpha pixels
            self.assertTrue(any(raw[i] > 0 for i in range(3, len(raw), 4)), f"Icon {name} is blank")
            rendered[name] = raw

        self.assertEqual(len(set(rendered.values())), len(names))

    def test_unknown_icon_raises_value_error(self) -> None:
        pm = QtGui.QPixmap(16, 16)
        pm.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pm)
        try:
            with self.assertRaises(ValueError):
                art.paint_icon("shuffle", painter, QtCore.QRectF(0, 0, 16, 16), "#FFFFFF")
        finally:
            painter.end()

    def test_make_tray_icon_states(self) -> None:
        for state in ("playing", "paused", "idle"):
            icon = art.make_tray_icon(state)
            self.assertFalse(icon.isNull(), f"Tray icon null for state={state!r}")
            pm = icon.pixmap(32, 32)
            self.assertFalse(pm.isNull())
            self.assertEqual(pm.size(), QtCore.QSize(32, 32))

    def test_ast_no_forbidden_imports_and_no_draw_text_in_icons(self) -> None:
        art_path = _NOW_PLAYING_DIR / "art.py"
        tree = ast.parse(art_path.read_text(encoding="utf-8"), filename=str(art_path))

        forbidden_prefixes = ("vlc", "winreg", "win32")
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(
                        alias.name.startswith(forbidden_prefixes),
                        f"Forbidden import: {alias.name}",
                    )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                self.assertFalse(
                    mod.startswith(forbidden_prefixes),
                    f"Forbidden from-import: {mod}",
                )

        icon_funcs = {
            "_setup_viewbox",
            "_build_vector_10_path",
            "paint_prev_icon",
            "paint_next_icon",
            "paint_play_icon",
            "paint_pause_icon",
            "paint_seek_back_10_icon",
            "paint_seek_fwd_10_icon",
            "paint_folder_icon",
            "paint_icon",
            "render_icon_pixmap",
            "make_tray_icon",
        }
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in icon_funcs:
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Attribute) and sub.attr == "drawText":
                        self.fail(f"drawText found inside icon function {node.name}")


if __name__ == "__main__":
    unittest.main()
