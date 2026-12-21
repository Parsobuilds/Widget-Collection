"""Frosted-glass card surface shared by the desktop widget cards.

Desktop Monitor and Usage Monitor paint their cards with one recipe, and the
Gemma, Mic Switch and calendar cards copy it:

1. a rounded body with 14 px corners, inset from the window edge;
2. inside it, the shared widget background image (``widget_background.json``),
   blurred and toned as that file says, or the frosted desktop wallpaper when
   no image is set;
3. a dark tint over that background, as strong as the shared ``tint_opacity``;
4. a rust glow of five widening strokes along the edge, then a crisp rim.

This module is that recipe, ported from Desktop Monitor, for cards drawn in a
translucent window whose margin around the body stays see-through.
:class:`CardSurface` keeps the frosted image and rebuilds it only when the card
moves, changes size or monitor, or the shared background changes.
"""

from __future__ import annotations

import ctypes
import math
import os
import time
from pathlib import Path
from typing import Any, NamedTuple

from PySide6 import QtCore, QtGui

from .config import (
    is_windows,
    legacy_background_path,
    read_background_config,
    shared_background_path,
)

try:  # Pillow is optional: without it the card body is a flat dark fill.
    from PIL import Image, ImageEnhance, ImageFilter
except ImportError:  # pragma: no cover - only without Pillow
    Image = None
    ImageEnhance = None
    ImageFilter = None

# --- The recipe: values from desktop-monitor/desktop_monitor.py paintEvent ---
GLOW = 7                  # see-through margin round the body that the glow spreads into
CORNER_RADIUS = 14.0
C_CARD = "#101218"        # body colour when no background image can be used
C_OVERLAY = "#0B0D12"     # dark tint laid over the frosted background
C_ACCENT = "#E0662B"      # rust glow
C_RIM = "#F59A63"         # crisp bright edge
RIM_ALPHA = 235
RIM_WIDTH = 1.3
# (pen width, alpha) for each glow stroke along the edge, widest and faintest first.
GLOW_STROKES: tuple[tuple[float, int], ...] = (
    (14.0, 10),
    (10.0, 18),
    (7.0, 30),
    (4.5, 55),
    (2.5, 95),
)
DEFAULT_TINT = 0.5        # Desktop Monitor's tint when no background image is set

# Frosted-wallpaper fallback: blur, then a soft-knee curve (0..255 becomes about
# 0..117) so a bright wallpaper cannot wash out the text, then 30 % towards grey.
TONE_CURVE = [int(130 * (1 - math.exp(-level / 110.0))) for level in range(256)]
DESATURATION = 0.3
FLAT_BASE = (16, 18, 24)  # what gets frosted when there is no wallpaper

# Reading the Windows wallpaper. 0x0014 is SPI_SETDESKWALLPAPER, which would change it.
SPI_GETDESKWALLPAPER = 0x0073
STYLE_FILL = 10
STYLE_STRETCH = 2

BACKGROUND_CHECK_S = 1.5  # re-read widget_background.json at most this often
WALLPAPER_CHECK_S = 30.0  # re-read the wallpaper setting at most this often
_FIT_CACHE_SIZE = 2       # fitted full-size images kept between rebuilds


class CustomBackground(NamedTuple):
    """The shared background image settings from ``widget_background.json``."""

    image_path: str
    image_mtime: float
    config_mtime: float
    blur_radius: float
    tint_opacity: float
    brightness: float
    saturation: float
    fit_mode: str  # "desktop": one image spans the monitor; otherwise fitted per card


class Wallpaper(NamedTuple):
    """The desktop wallpaper file and how Windows fits it."""

    path: str
    style: int
    tile: int
    mtime: float


def _clamped(value: Any, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def custom_background(config_path: str | Path | None = None) -> CustomBackground | None:
    """Read the shared background settings; None when no usable image is set."""
    raw = read_background_config(config_path) if config_path is not None else read_background_config()
    image_path = str(raw.get("image_path") or "").strip()
    if not image_path or not os.path.isfile(image_path):
        return None
    if config_path is not None:
        source: Path | None = Path(config_path)
    else:
        primary = shared_background_path()
        source = primary if primary.is_file() else legacy_background_path()
    try:
        return CustomBackground(
            image_path=image_path,
            image_mtime=os.path.getmtime(image_path),
            config_mtime=source.stat().st_mtime if source is not None else 0.0,
            blur_radius=_clamped(raw.get("blur_radius", 6.0), 0.0, 60.0),
            tint_opacity=_clamped(raw.get("tint_opacity", 0.35), 0.0, 0.95),
            brightness=_clamped(raw.get("brightness", 0.85), 0.1, 1.5),
            saturation=_clamped(raw.get("saturation", 0.90), 0.0, 1.5),
            fit_mode=str(raw.get("fit_mode") or "per_widget").strip().lower(),
        )
    except (OSError, TypeError, ValueError):
        return None


def desktop_wallpaper() -> Wallpaper | None:
    """The current Windows wallpaper and its fit style; None elsewhere or when unset."""
    if not is_windows():
        return None
    buffer = ctypes.create_unicode_buffer(260)
    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(SPI_GETDESKWALLPAPER, len(buffer), buffer, 0)
    except (AttributeError, OSError):
        return None
    if not ok or not buffer.value:
        return None
    try:
        mtime = os.path.getmtime(buffer.value)
    except OSError:
        mtime = 0.0
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as key:
            style = int(winreg.QueryValueEx(key, "WallpaperStyle")[0])
            tile = int(winreg.QueryValueEx(key, "TileWallpaper")[0])
    except (ImportError, OSError, ValueError):
        style, tile = STYLE_FILL, 0  # Windows fills the screen when these are unset
    return Wallpaper(buffer.value, style, tile, mtime)


def scaled_wallpaper(image: Any, width: int, height: int, style: int = STYLE_FILL, tile: int = 0) -> Any:
    """Fit a PIL image to ``width`` x ``height`` the way Windows shows a wallpaper.

    Tiled and stretched wallpapers are copied as such; every other style is
    treated as Fill (cover the area, crop the overflow), as Desktop Monitor does.
    """
    width, height = max(1, int(width)), max(1, int(height))
    if tile:
        canvas = Image.new("RGB", (width, height))
        for x in range(0, width, image.width):
            for y in range(0, height, image.height):
                canvas.paste(image, (x, y))
        return canvas
    if style == STYLE_STRETCH:
        return image.resize((width, height), Image.LANCZOS)
    scale = max(width / image.width, height / image.height)
    scaled = image.resize(
        (max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS
    )
    left = (scaled.width - width) // 2
    top = (scaled.height - height) // 2
    return scaled.crop((left, top, left + width, top + height))


def _fitted(cache: dict | None, path: str, mtime: float, width: int, height: int, style: int, tile: int) -> Any:
    """Open ``path`` and fit it to width x height, reusing a cached copy when possible."""
    key = (path, mtime, width, height, style, tile)
    if cache is not None and key in cache:
        return cache[key]
    with Image.open(path) as source:
        image = scaled_wallpaper(source.convert("RGB"), width, height, style, tile)
    if cache is not None:
        if len(cache) >= _FIT_CACHE_SIZE:
            cache.clear()
        cache[key] = image
    return image


def frosted_background(
    monitor_size: tuple[int, int],
    window_rect: tuple[int, int, int, int],
    dpr: float,
    custom: CustomBackground | None,
    wallpaper: Wallpaper | None,
    inset: float = GLOW,
    cache: dict | None = None,
) -> Any:
    """The frosted fill behind a card window, built as Desktop Monitor builds it.

    ``monitor_size`` is the card's monitor and ``window_rect`` the whole card
    window (glow margin included) relative to that monitor, both in physical
    pixels. Returns a PIL RGB image the size of the window, or None (Pillow
    missing, or the window mostly off its monitor) so the caller paints a flat
    body instead.
    """
    if Image is None:
        return None
    screen_w, screen_h = max(1, int(monitor_size[0])), max(1, int(monitor_size[1]))
    win_x, win_y = int(window_rect[0]), int(window_rect[1])
    win_w, win_h = max(1, int(window_rect[2])), max(1, int(window_rect[3]))
    crop_x = max(0, min(screen_w - 1, win_x))
    crop_y = max(0, min(screen_h - 1, win_y))
    crop_w = max(1, min(screen_w - crop_x, win_w))
    crop_h = max(1, min(screen_h - crop_y, win_h))
    on_screen = crop_w >= win_w // 2 and crop_h >= win_h // 2
    size = (crop_w, crop_h) if on_screen else (win_w, win_h)
    edge = int(inset * dpr)
    if size[0] < 2 * edge + 4 or size[1] < 2 * edge + 4:
        return None

    if custom is not None:
        try:
            if custom.fit_mode == "desktop":
                fitted = _fitted(cache, custom.image_path, custom.image_mtime, screen_w, screen_h, STYLE_FILL, 0)
                image = fitted.crop((crop_x, crop_y, crop_x + size[0], crop_y + size[1]))
            else:
                image = _fitted(cache, custom.image_path, custom.image_mtime, size[0], size[1], STYLE_FILL, 0)
            if custom.blur_radius > 0.1:
                radius = max(0.5, min(80.0, custom.blur_radius * dpr))
                image = image.filter(ImageFilter.GaussianBlur(radius=radius))
            if abs(custom.brightness - 1.0) > 0.01:
                image = ImageEnhance.Brightness(image).enhance(custom.brightness)
            if abs(custom.saturation - 1.0) > 0.01:
                image = ImageEnhance.Color(image).enhance(custom.saturation)
            return image
        except Exception:  # unreadable image: fall back to the frosted wallpaper
            pass

    base = None
    if wallpaper is not None and on_screen:
        try:
            fitted = _fitted(cache, wallpaper.path, wallpaper.mtime, screen_w, screen_h, wallpaper.style, wallpaper.tile)
            base = fitted.crop((crop_x, crop_y, crop_x + crop_w, crop_y + crop_h))
        except Exception:
            base = None
    if base is None:
        base = Image.new("RGB", size, FLAT_BASE)
    frosted = base.filter(ImageFilter.GaussianBlur(radius=max(18, min(40, int(18 * dpr)))))
    frosted = frosted.point(TONE_CURVE * 3)
    return Image.blend(frosted, frosted.convert("L").convert("RGB"), DESATURATION)


def to_pixmap(image: Any, dpr: float = 1.0) -> QtGui.QPixmap:
    """Convert a PIL image to a QPixmap at the given device pixel ratio."""
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimage = QtGui.QImage(data, rgb.width, rgb.height, 3 * rgb.width, QtGui.QImage.Format.Format_RGB888).copy()
    pixmap = QtGui.QPixmap.fromImage(qimage)
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


def body_rect(width: float, height: float, inset: float = GLOW) -> QtCore.QRectF:
    """The visible card inside a window of the given size; the margin holds the glow."""
    return QtCore.QRectF(inset + 0.5, inset + 0.5, width - 2 * inset - 1, height - 2 * inset - 1)


def body_path(width: float, height: float, inset: float = GLOW, radius: float = CORNER_RADIUS) -> QtGui.QPainterPath:
    """The rounded outline of the card body, for filling and for the glow."""
    path = QtGui.QPainterPath()
    path.addRoundedRect(body_rect(width, height, inset), radius, radius)
    return path


def physical_geometry(widget: Any) -> tuple[tuple[int, int], tuple[int, int, int, int], float]:
    """Where a top-level widget sits: (monitor size, window rect on that monitor, dpr).

    Sizes and the position are physical pixels, the position relative to the
    monitor's top-left corner, measured the way Desktop Monitor measures them.
    """
    dpr = float(widget.devicePixelRatioF()) or 1.0
    screen = (
        QtGui.QGuiApplication.screenAt(widget.geometry().center())
        or widget.screen()
        or QtGui.QGuiApplication.primaryScreen()
    )
    monitor = screen.geometry() if screen is not None else QtCore.QRect(0, 0, widget.width(), widget.height())
    monitor_size = (round(monitor.width() * dpr), round(monitor.height() * dpr))
    window_rect = (
        round((widget.x() - monitor.x()) * dpr),
        round((widget.y() - monitor.y()) * dpr),
        round(widget.width() * dpr),
        round(widget.height() * dpr),
    )
    return monitor_size, window_rect, dpr


def paint_card(
    painter: QtGui.QPainter,
    path: QtGui.QPainterPath,
    background: QtGui.QPixmap | None,
    tint: float,
    accent: str = C_ACCENT,
    moving: bool = False,
) -> None:
    """Paint the card body and edge: background, dark tint, rust glow, crisp rim.

    ``background`` covers the whole window and is clipped to the body; None
    paints the flat ``C_CARD`` body. ``moving`` doubles the glow, Desktop
    Monitor's cue that a card is unlocked for dragging.
    """
    painter.save()
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

    painter.save()
    painter.setClipPath(path)
    if background is not None:
        painter.drawPixmap(0, 0, background)
    else:
        painter.fillPath(path, QtGui.QColor(C_CARD))
    painter.restore()

    overlay = QtGui.QColor(C_OVERLAY)
    overlay.setAlpha(int(255 * max(0.0, min(1.0, float(tint)))))
    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.setBrush(overlay)
    painter.drawPath(path)

    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    for width, alpha in GLOW_STROKES:
        glow = QtGui.QColor(accent)
        glow.setAlpha(min(255, alpha * 2) if moving else alpha)
        painter.setPen(
            QtGui.QPen(
                glow,
                width,
                QtCore.Qt.PenStyle.SolidLine,
                QtCore.Qt.PenCapStyle.RoundCap,
                QtCore.Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawPath(path)
    rim = QtGui.QColor(C_RIM)
    rim.setAlpha(RIM_ALPHA)
    painter.setPen(QtGui.QPen(rim, RIM_WIDTH))
    painter.drawPath(path)
    painter.restore()


class CardSurface:
    """One card's frosted background, kept between paints, and the shared paint routine."""

    def __init__(
        self,
        inset: float = GLOW,
        radius: float = CORNER_RADIUS,
        config_path: str | Path | None = None,
    ) -> None:
        self.inset = float(inset)
        self.radius = float(radius)
        self._config_path = config_path
        self.custom: CustomBackground | None = None
        self.wallpaper: Wallpaper | None = None
        self._custom_checked = -math.inf
        self._wallpaper_checked = -math.inf
        self._key: tuple | None = None
        self._pixmap: QtGui.QPixmap | None = None
        self._fit_cache: dict[tuple, Any] = {}

    def refresh(self, now: float | None = None) -> bool:
        """Re-read the shared background and the wallpaper when due; True if either changed."""
        now = time.monotonic() if now is None else now
        changed = False
        if now - self._custom_checked >= BACKGROUND_CHECK_S:
            self._custom_checked = now
            custom = custom_background(self._config_path)
            if custom != self.custom:
                self.custom, changed = custom, True
        if now - self._wallpaper_checked >= WALLPAPER_CHECK_S:
            self._wallpaper_checked = now
            wallpaper = desktop_wallpaper()
            if wallpaper != self.wallpaper:
                self.wallpaper, changed = wallpaper, True
        return changed

    def tint(self, fallback: float = DEFAULT_TINT) -> float:
        """How dark the card is: the shared tint when a background image is set."""
        return self.custom.tint_opacity if self.custom is not None else fallback

    def background(
        self, monitor_size: tuple[int, int], window_rect: tuple[int, int, int, int], dpr: float
    ) -> QtGui.QPixmap | None:
        """The frosted fill for a window at ``window_rect``, rebuilt only when something changed."""
        key = (tuple(monitor_size), tuple(window_rect), round(float(dpr), 4), self.custom, self.wallpaper)
        if key != self._key:
            image = frosted_background(
                monitor_size, window_rect, dpr, self.custom, self.wallpaper, inset=self.inset, cache=self._fit_cache
            )
            self._pixmap = to_pixmap(image, dpr) if image is not None else None
            self._key = key
        return self._pixmap

    def path(self, width: float, height: float) -> QtGui.QPainterPath:
        """The body outline for a window of the given size."""
        return body_path(width, height, self.inset, self.radius)

    def paint(
        self,
        painter: QtGui.QPainter,
        widget: Any,
        *,
        accent: str = C_ACCENT,
        moving: bool = False,
        tint: float | None = None,
    ) -> QtGui.QPainterPath:
        """Paint the whole surface for a top-level ``widget``; returns the body path."""
        self.refresh()
        monitor_size, window_rect, dpr = physical_geometry(widget)
        path = self.path(widget.width(), widget.height())
        paint_card(
            painter,
            path,
            self.background(monitor_size, window_rect, dpr),
            self.tint() if tint is None else tint,
            accent=accent,
            moving=moving,
        )
        return path
