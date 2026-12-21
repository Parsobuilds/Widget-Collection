"""Tests for widget_core.appearance: the shared frosted card surface."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from widget_core import appearance  # noqa: E402
from widget_core.appearance import (  # noqa: E402
    CardSurface,
    CustomBackground,
    Wallpaper,
    body_path,
    custom_background,
    frosted_background,
    paint_card,
    physical_geometry,
    scaled_wallpaper,
)

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

needs_pillow = unittest.skipIf(Image is None, "Pillow is not installed")


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="appearance_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def split_image(self, name: str = "split.png", size: tuple[int, int] = (200, 100)) -> Path:
        """Left half red, right half blue."""
        path = self.tmp / name
        image = Image.new("RGB", size, (255, 0, 0))
        image.paste((0, 0, 255), (size[0] // 2, 0, size[0], size[1]))
        image.save(path)
        return path

    def solid_image(self, colour: tuple[int, int, int], name: str = "solid.png") -> Path:
        path = self.tmp / name
        Image.new("RGB", (64, 64), colour).save(path)
        return path

    @staticmethod
    def custom(path: Path, fit_mode: str = "per_widget", **kw) -> CustomBackground:
        values = dict(blur_radius=0.0, tint_opacity=0.5, brightness=1.0, saturation=1.0)
        values.update(kw)
        return CustomBackground(str(path), 1.0, 1.0, fit_mode=fit_mode, **values)


class RecipeParityTests(unittest.TestCase):
    """The shared recipe must stay the one Desktop Monitor and Usage Monitor paint."""

    def read_source(self, relative: str) -> str:
        path = REPO_ROOT / relative
        if not path.is_file():
            self.skipTest(f"{relative} is not in this checkout")
        return path.read_text(encoding="utf-8")

    def test_values_match_desktop_and_usage_monitor(self) -> None:
        strokes = "((14, 10), (10, 18), (7, 30), (4.5, 55), (2.5, 95))"
        for relative in ("desktop-monitor/desktop_monitor.py", "usage-monitor/usage_monitor.py"):
            with self.subTest(source=relative):
                source = self.read_source(relative)
                self.assertIn(strokes, source)
                self.assertIn('QColor("#F59A63")', source)
                self.assertIn("setAlpha(235)", source)
                self.assertIn("QPen(edge, 1.3)", source)
                self.assertIn("#0B0D12", source)
                self.assertIn('"#E0662B"', source)
                self.assertIn("CORNER_RADIUS = 14", source)
        self.assertEqual(
            tuple((float(w), a) for w, a in ((14, 10), (10, 18), (7, 30), (4.5, 55), (2.5, 95))),
            appearance.GLOW_STROKES,
        )
        self.assertEqual(
            (appearance.C_RIM, appearance.RIM_ALPHA, appearance.RIM_WIDTH, appearance.C_OVERLAY,
             appearance.C_ACCENT, appearance.CORNER_RADIUS, appearance.GLOW),
            ("#F59A63", 235, 1.3, "#0B0D12", "#E0662B", 14.0, 7),
        )

    def test_wallpaper_is_read_never_set(self) -> None:
        # 0x0014 is SPI_SETDESKWALLPAPER: calling it with a buffer would change the wallpaper.
        self.assertEqual(appearance.SPI_GETDESKWALLPAPER, 0x0073)


@needs_pillow
class CustomBackgroundTests(TempDirCase):
    def write_config(self, data: dict) -> Path:
        path = self.tmp / "widget_background.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_reads_and_clamps_settings(self) -> None:
        image = self.solid_image((10, 20, 30))
        config = self.write_config({
            "image_path": str(image), "blur_radius": 100, "tint_opacity": 0.99,
            "brightness": 0.01, "saturation": 2, "fit_mode": " Desktop ",
        })
        bg = custom_background(config)
        self.assertIsNotNone(bg)
        self.assertEqual(bg.image_path, str(image))
        self.assertEqual((bg.blur_radius, bg.tint_opacity, bg.brightness, bg.saturation), (60.0, 0.95, 0.1, 1.5))
        self.assertEqual(bg.fit_mode, "desktop")
        self.assertEqual(bg.config_mtime, config.stat().st_mtime)
        self.assertEqual(bg.image_mtime, image.stat().st_mtime)

    def test_defaults_match_desktop_monitor(self) -> None:
        bg = custom_background(self.write_config({"image_path": str(self.solid_image((1, 2, 3)))}))
        self.assertEqual(
            (bg.blur_radius, bg.tint_opacity, bg.brightness, bg.saturation, bg.fit_mode),
            (6.0, 0.35, 0.85, 0.9, "per_widget"),
        )

    def test_no_usable_image_or_bad_values_give_none(self) -> None:
        self.assertIsNone(custom_background(self.write_config({"image_path": ""})))
        self.assertIsNone(custom_background(self.write_config({"image_path": str(self.tmp / "gone.png")})))
        image = self.solid_image((1, 2, 3))
        self.assertIsNone(custom_background(self.write_config({"image_path": str(image), "blur_radius": "soft"})))
        self.assertIsNone(custom_background(self.tmp / "missing.json"))


@needs_pillow
class ScaledWallpaperTests(unittest.TestCase):
    def test_fill_stretch_tile_and_other_styles(self) -> None:
        wide = Image.new("RGB", (100, 50), (9, 9, 9))
        self.assertEqual(scaled_wallpaper(wide, 50, 50).size, (50, 50))
        self.assertEqual(scaled_wallpaper(wide, 30, 70, style=appearance.STYLE_STRETCH).size, (30, 70))
        self.assertEqual(scaled_wallpaper(wide, 1080, 1920, style=6).size, (1080, 1920))  # Fit: treated as Fill
        tile = Image.new("RGB", (30, 30), (0, 0, 0))
        tile.putpixel((5, 5), (255, 255, 255))
        tiled = scaled_wallpaper(tile, 70, 50, tile=1)
        self.assertEqual(tiled.size, (70, 50))
        self.assertEqual(tiled.getpixel((35, 5)), (255, 255, 255))


@needs_pillow
class FrostedBackgroundTests(TempDirCase):
    MONITOR = (200, 100)

    def test_desktop_fit_shows_the_cards_part_of_one_image(self) -> None:
        bg = self.custom(self.split_image(), fit_mode="desktop")
        right = frosted_background(self.MONITOR, (120, 10, 60, 40), 1.0, bg, None)
        left = frosted_background(self.MONITOR, (10, 10, 60, 40), 1.0, bg, None)
        self.assertEqual(right.size, (60, 40))
        self.assertEqual({right.getpixel((x, 20)) for x in range(60)}, {(0, 0, 255)})
        self.assertEqual({left.getpixel((x, 20)) for x in range(60)}, {(255, 0, 0)})

    def test_per_widget_fit_puts_the_whole_image_in_the_card(self) -> None:
        bg = self.custom(self.split_image())
        image = frosted_background(self.MONITOR, (120, 10, 60, 40), 1.0, bg, None)
        self.assertEqual(image.getpixel((0, 20)), (255, 0, 0))
        self.assertEqual(image.getpixel((59, 20)), (0, 0, 255))

    def test_tone_settings_are_applied(self) -> None:
        path = self.solid_image((200, 100, 50))
        darker = frosted_background(self.MONITOR, (0, 0, 60, 40), 1.0, self.custom(path, brightness=0.5), None)
        self.assertEqual(darker.getpixel((30, 20)), (100, 50, 25))
        grey = frosted_background(self.MONITOR, (0, 0, 60, 40), 1.0, self.custom(path, saturation=0.0), None)
        r, g, b = grey.getpixel((30, 20))
        self.assertTrue(abs(r - g) <= 1 and abs(g - b) <= 1)

    def test_wallpaper_fallback_is_frosted_and_toned_down(self) -> None:
        white = self.solid_image((255, 255, 255), "wall.png")
        wall = Wallpaper(str(white), appearance.STYLE_FILL, 0, 1.0)
        image = frosted_background(self.MONITOR, (10, 10, 60, 40), 1.0, None, wall)
        self.assertEqual(image.size, (60, 40))
        self.assertEqual(image.getpixel((30, 20)), (appearance.TONE_CURVE[255],) * 3)

    def test_flat_dark_body_without_any_image(self) -> None:
        image = frosted_background(self.MONITOR, (10, 10, 60, 40), 1.0, None, None)
        self.assertEqual(image.size, (60, 40))
        self.assertTrue(all(channel < 30 for channel in image.getpixel((30, 20))))

    def test_unreadable_custom_image_falls_back(self) -> None:
        broken = self.tmp / "broken.png"
        broken.write_text("not an image", encoding="utf-8")
        image = frosted_background(self.MONITOR, (10, 10, 60, 40), 1.0, self.custom(broken), None)
        self.assertTrue(all(channel < 30 for channel in image.getpixel((30, 20))))

    def test_tiny_or_offscreen_window_paints_flat(self) -> None:
        bg = self.custom(self.split_image())
        self.assertIsNone(frosted_background(self.MONITOR, (0, 0, 16, 16), 1.0, bg, None))
        self.assertIsNotNone(frosted_background(self.MONITOR, (-40, 10, 60, 40), 1.0, bg, None))

    def test_fitted_image_is_reused(self) -> None:
        bg = self.custom(self.split_image(), fit_mode="desktop")
        cache: dict = {}
        with mock.patch.object(appearance.Image, "open", wraps=appearance.Image.open) as opened:
            frosted_background(self.MONITOR, (10, 10, 60, 40), 1.0, bg, None, cache=cache)
            frosted_background(self.MONITOR, (90, 30, 60, 40), 1.0, bg, None, cache=cache)
        self.assertEqual(opened.call_count, 1)


class PaintCardTests(unittest.TestCase):
    W, H = 140, 80

    def render(self, background=None, tint: float = 0.5, moving: bool = False) -> QtGui.QImage:
        image = QtGui.QImage(self.W, self.H, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(image)
        paint_card(painter, body_path(self.W, self.H), background, tint, moving=moving)
        painter.end()
        return image

    def test_card_is_tinted_body_with_rust_glow_and_clear_margin(self) -> None:
        image = self.render()
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)  # corner of the margin stays see-through
        body = image.pixelColor(70, 40)
        card, overlay, a = QtGui.QColor(appearance.C_CARD), QtGui.QColor(appearance.C_OVERLAY), 127 / 255
        for got, under, over in ((body.red(), card.red(), overlay.red()),
                                 (body.green(), card.green(), overlay.green()),
                                 (body.blue(), card.blue(), overlay.blue())):
            self.assertAlmostEqual(got, over * a + under * (1 - a), delta=2)
        rim = image.pixelColor(70, 7)  # the body edge runs along y = 7.5
        self.assertGreater(rim.alpha(), 230)
        self.assertGreater(rim.red(), 200)
        self.assertTrue(rim.red() > rim.green() > rim.blue())
        halo = image.pixelColor(70, 3)  # 4.5 px outside the edge: faint outer glow only
        self.assertTrue(10 < halo.alpha() < 60, halo.alpha())
        self.assertTrue(halo.red() > halo.green() > halo.blue())

    def test_moving_doubles_the_glow(self) -> None:
        still = self.render().pixelColor(70, 3).alpha()
        moving = self.render(moving=True).pixelColor(70, 3).alpha()
        self.assertGreater(moving, still + 10)

    def test_background_is_clipped_to_the_body(self) -> None:
        red = QtGui.QPixmap(self.W, self.H)
        red.fill(QtGui.QColor(255, 0, 0))
        image = self.render(background=red, tint=0.0)
        centre = image.pixelColor(70, 40)
        self.assertEqual((centre.red(), centre.green(), centre.blue(), centre.alpha()), (255, 0, 0, 255))
        self.assertEqual(image.pixelColor(1, 1).alpha(), 0)


@needs_pillow
class CardSurfaceTests(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.object(appearance, "desktop_wallpaper", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_background_is_rebuilt_only_when_inputs_change(self) -> None:
        surface = CardSurface(inset=6)
        surface.custom = self.custom(self.split_image(), fit_mode="desktop")
        first = surface.background((200, 100), (10, 10, 60, 40), 1.0)
        self.assertIsNotNone(first)
        self.assertIs(surface.background((200, 100), (10, 10, 60, 40), 1.0), first)
        moved = surface.background((200, 100), (120, 10, 60, 40), 1.0)
        self.assertIsNot(moved, first)
        self.assertEqual(moved.toImage().pixelColor(30, 20).blue(), 255)

    def test_refresh_reads_shared_background_when_due(self) -> None:
        config = self.tmp / "widget_background.json"
        image = self.solid_image((5, 5, 5))
        config.write_text(json.dumps({"image_path": str(image), "tint_opacity": 0.6}), encoding="utf-8")
        surface = CardSurface(config_path=config)
        self.assertEqual(surface.tint(), appearance.DEFAULT_TINT)
        self.assertTrue(surface.refresh(now=100.0))
        self.assertAlmostEqual(surface.tint(), 0.6)
        config.write_text(json.dumps({"image_path": str(image), "tint_opacity": 0.2}), encoding="utf-8")
        os.utime(config, (config.stat().st_atime, config.stat().st_mtime + 5))
        self.assertFalse(surface.refresh(now=100.5))  # not due yet
        self.assertTrue(surface.refresh(now=102.0))
        self.assertAlmostEqual(surface.tint(), 0.2)
        self.assertFalse(surface.refresh(now=104.0))  # nothing changed since
        self.assertEqual(surface.tint(0.8), 0.2)
        surface.custom = None
        self.assertEqual(surface.tint(0.8), 0.8)

    def test_paints_a_widget_on_its_monitor(self) -> None:
        widget = QtWidgets.QWidget()
        self.addCleanup(widget.deleteLater)
        widget.setGeometry(40, 50, 140, 80)
        monitor_size, window_rect, dpr = physical_geometry(widget)
        screen = widget.screen().geometry()
        self.assertEqual(window_rect, (round((40 - screen.x()) * dpr), round((50 - screen.y()) * dpr),
                                       round(140 * dpr), round(80 * dpr)))
        self.assertEqual(monitor_size, (round(screen.width() * dpr), round(screen.height() * dpr)))
        image = QtGui.QImage(140, 80, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(image)
        path = CardSurface(inset=6).paint(painter, widget)
        painter.end()
        self.assertEqual(path.boundingRect(), QtCore.QRectF(6.5, 6.5, 127, 67))
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(image.pixelColor(70, 40).alpha(), 255)


if __name__ == "__main__":
    unittest.main()
