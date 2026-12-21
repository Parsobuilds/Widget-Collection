"""Album art generator, rounded thumbnail renderer, and crisp vector icon painters.

Pure PySide6 (QtCore, QtGui) + stdlib only. All icons are rendered using
QPainterPath vector geometry with zero font glyphs so rendering is identical
across platforms.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6 import QtCore, QtGui

# Curated warm dark palettes:
# (grad_start, grad_mid, grad_end, glow_color, ring_color, fg_color)
_COVER_PALETTES: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("#3A1C10", "#22140F", "#151822", "#E0662B", "#F0A070", "#F3B48C"),  # Deep Rust
    ("#3D2410", "#251910", "#161822", "#E08A2B", "#F2BD78", "#F5CAA0"),  # Burnt Amber
    ("#382018", "#241715", "#151822", "#D4744A", "#EAA888", "#F0BBA0"),  # Copper
    ("#3B1E1A", "#241515", "#161722", "#D65A47", "#EB9688", "#F2B0A5"),  # Terracotta
    ("#332614", "#211B12", "#161821", "#C8923E", "#E3BF80", "#EBD09E"),  # Warm Bronze
    ("#3A161D", "#231217", "#151722", "#D1495B", "#EA8C98", "#F2AAB4"),  # Crimson Ember
    ("#2E1A2E", "#1E1422", "#151722", "#C97B63", "#E3A794", "#ECC0B2"),  # Plum Gold
    ("#2E2818", "#1E1D16", "#151922", "#C79C48", "#E0C180", "#EAD39F"),  # Ochre Slate
)

_TRAY_RING_COLORS: dict[str, str] = {
    "playing": "#2DD488",
    "paused": "#E09F3E",
    "idle": "#E0662B",
}


def _to_color(color: QtGui.QColor | str, alpha: int | None = None) -> QtGui.QColor:
    c = QtGui.QColor(color) if isinstance(color, str) else QtGui.QColor(color)
    if alpha is not None:
        c.setAlpha(alpha)
    return c


def _draw_beamed_note(
    painter: QtGui.QPainter,
    size: float,
    color: QtGui.QColor,
    *,
    double_beam: bool = False,
) -> None:
    """Draw the mockup 52x52 beamed musical note scaled to `size` using QPainterPath."""
    scale = size / 52.0
    painter.save()
    painter.scale(scale, scale)

    stem_path = QtGui.QPainterPath()
    stem_path.moveTo(22.5, 32.5)
    stem_path.lineTo(22.5, 19.2)
    stem_path.lineTo(33.5, 17.2)
    stem_path.lineTo(33.5, 30.2)

    pen = QtGui.QPen(color, 1.8)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    painter.drawPath(stem_path)

    if double_beam:
        beam_color = QtGui.QColor(color)
        beam_color.setAlpha(int(round(color.alpha() * 0.85)))
        beam_pen = QtGui.QPen(beam_color, 1.4)
        beam_pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        painter.setPen(beam_pen)
        beam_path = QtGui.QPainterPath()
        beam_path.moveTo(22.5, 22.8)
        beam_path.lineTo(33.5, 20.8)
        painter.drawPath(beam_path)

    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.setBrush(color)
    for cx, cy in ((19.8, 33.2), (30.8, 30.9)):
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(-14.0)
        note_head = QtGui.QPainterPath()
        note_head.addEllipse(QtCore.QPointF(0.0, 0.0), 3.1, 2.3)
        painter.drawPath(note_head)
        painter.restore()

    painter.restore()


def generate_cover_pixmap(
    seed: str,
    size: int = 52,
    *,
    empty: bool = False,
) -> QtGui.QPixmap:
    """Generate a deterministic square album cover pixmap of `size x size`."""
    px_size = max(1, int(size))
    image = QtGui.QImage(px_size, px_size, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QtGui.QColor("#151822"))

    painter = QtGui.QPainter(image)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)

    if empty:
        grad_start, grad_mid, grad_end, glow_hex, ring_hex, fg_hex = _COVER_PALETTES[0]
        glow_cx = 0.25 * px_size
        glow_cy = 0.20 * px_size
    else:
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        palette = _COVER_PALETTES[digest[0] % len(_COVER_PALETTES)]
        grad_start, grad_mid, grad_end, glow_hex, ring_hex, fg_hex = palette
        glow_cx = (0.18 + (digest[1] / 255.0) * 0.20) * px_size
        glow_cy = (0.15 + (digest[2] / 255.0) * 0.20) * px_size

    # Diagonal background gradient
    bg_grad = QtGui.QLinearGradient(0.0, 0.0, float(px_size), float(px_size))
    bg_grad.setColorAt(0.0, QtGui.QColor(grad_start))
    bg_grad.setColorAt(0.60, QtGui.QColor(grad_mid))
    bg_grad.setColorAt(1.0, QtGui.QColor(grad_end))
    painter.fillRect(QtCore.QRectF(0.0, 0.0, float(px_size), float(px_size)), bg_grad)

    # Top-left warm radial glow
    glow_grad = QtGui.QRadialGradient(
        QtCore.QPointF(glow_cx, glow_cy),
        0.75 * px_size,
    )
    glow_grad.setColorAt(0.0, _to_color(glow_hex, alpha=77))
    glow_grad.setColorAt(1.0, _to_color(glow_hex, alpha=0))
    painter.fillRect(QtCore.QRectF(0.0, 0.0, float(px_size), float(px_size)), glow_grad)

    # Subtle concentric ring
    ring_pen = QtGui.QPen(_to_color(ring_hex, alpha=36), max(1.0, px_size / 52.0))
    painter.setPen(ring_pen)
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    ring_radius = (19.0 / 52.0) * px_size
    painter.drawEllipse(QtCore.QPointF(0.5 * px_size, 0.5 * px_size), ring_radius, ring_radius)

    if empty:
        _draw_beamed_note(painter, float(px_size), _to_color(fg_hex, alpha=191), double_beam=False)
    else:
        first_alnum = next((ch.upper() for ch in seed.strip() if ch.isalnum()), None)
        if first_alnum is not None:
            font = QtGui.QFont("Segoe UI")
            font.setStyleHint(QtGui.QFont.StyleHint.SansSerif)
            font.setBold(True)
            font.setPixelSize(max(10, int(round(px_size * 0.44))))
            painter.setFont(font)
            painter.setPen(_to_color(fg_hex, alpha=218))
            painter.drawText(
                QtCore.QRectF(0.0, 0.0, float(px_size), float(px_size)),
                QtCore.Qt.AlignmentFlag.AlignCenter,
                first_alnum,
            )
        else:
            _draw_beamed_note(painter, float(px_size), _to_color(fg_hex, alpha=191), double_beam=True)

    painter.end()
    return QtGui.QPixmap.fromImage(image)


def render_rounded_art(
    pixmap: QtGui.QPixmap,
    size: int = 52,
    radius: float = 6.0,
) -> QtGui.QPixmap:
    """Center-crop `pixmap` to `size x size`, clip to rounded rect, and add border + inner highlight."""
    px_size = max(1, int(size))
    source = pixmap
    if source.isNull():
        source = generate_cover_pixmap("", size=px_size, empty=True)

    scaled = source.scaled(
        px_size,
        px_size,
        QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        QtCore.Qt.TransformationMode.SmoothTransformation,
    )
    sx = max(0.0, (scaled.width() - px_size) / 2.0)
    sy = max(0.0, (scaled.height() - px_size) / 2.0)
    src_rect = QtCore.QRectF(sx, sy, float(px_size), float(px_size))

    out_image = QtGui.QImage(px_size, px_size, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    out_image.fill(QtCore.Qt.GlobalColor.transparent)

    painter = QtGui.QPainter(out_image)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)

    outer_rect = QtCore.QRectF(0.5, 0.5, px_size - 1.0, px_size - 1.0)
    outer_radius = max(0.0, radius - 0.5)
    clip_path = QtGui.QPainterPath()
    clip_path.addRoundedRect(outer_rect, outer_radius, outer_radius)

    painter.save()
    painter.setClipPath(clip_path)
    painter.drawPixmap(QtCore.QRectF(0.0, 0.0, float(px_size), float(px_size)), scaled, src_rect)
    painter.restore()

    # Subtle inner highlight rgba(255, 255, 255, 15)
    if px_size >= 4:
        inner_rect = QtCore.QRectF(1.5, 1.5, px_size - 3.0, px_size - 3.0)
        inner_radius = max(0.0, radius - 1.5)
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 15), 1.0))
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(inner_rect, inner_radius, inner_radius)

    # Crisp 1px outer border #242938
    painter.setPen(QtGui.QPen(QtGui.QColor("#242938"), 1.0))
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(outer_rect, outer_radius, outer_radius)

    painter.end()
    return QtGui.QPixmap.fromImage(out_image)


def load_art_pixmap(
    kind: str,
    payload: bytes | Path | str,
    size: int = 52,
    radius: float = 6.0,
) -> QtGui.QPixmap:
    """Load or generate rounded album art based on `kind`."""
    if kind == "empty":
        cover = generate_cover_pixmap("", size=size, empty=True)
        return render_rounded_art(cover, size=size, radius=radius)

    if kind == "embedded":
        pm = QtGui.QPixmap()
        if isinstance(payload, (bytes, bytearray, memoryview)) and len(payload) > 0:
            if pm.loadFromData(bytes(payload)) and not pm.isNull():
                return render_rounded_art(pm, size=size, radius=radius)
        cover = generate_cover_pixmap("Track", size=size, empty=False)
        return render_rounded_art(cover, size=size, radius=radius)

    if kind == "file":
        path_str = str(payload) if payload is not None else ""
        if path_str:
            pm = QtGui.QPixmap(path_str)
            if not pm.isNull():
                return render_rounded_art(pm, size=size, radius=radius)
        p = Path(path_str) if path_str else Path("Track")
        fallback_seed = p.parent.name or p.name or "Track"
        cover = generate_cover_pixmap(fallback_seed, size=size, empty=False)
        return render_rounded_art(cover, size=size, radius=radius)

    seed = "" if payload is None else str(payload)
    cover = generate_cover_pixmap(seed, size=size, empty=False)
    return render_rounded_art(cover, size=size, radius=radius)


def _setup_viewbox(
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    viewbox: float,
) -> bool:
    """Save painter state, enable antialiasing, and map [0..viewbox]^2 into `rect`."""
    side = min(rect.width(), rect.height())
    if side <= 0.0:
        return False
    painter.save()
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
    scale = side / viewbox
    ox = rect.x() + (rect.width() - side) / 2.0
    oy = rect.y() + (rect.height() - side) / 2.0
    painter.translate(ox, oy)
    painter.scale(scale, scale)
    return True


def paint_prev_icon(
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    color: QtGui.QColor | str,
) -> None:
    """Paint the 16x16 previous-track vector icon into `rect`."""
    if not _setup_viewbox(painter, rect, 16.0):
        return
    path = QtGui.QPainterPath()
    path.addRoundedRect(QtCore.QRectF(2.5, 3.25, 1.75, 9.5), 0.85, 0.85)
    path.moveTo(12.6, 3.55)
    path.quadTo(13.65, 3.0, 13.65, 4.15)
    path.lineTo(13.65, 11.85)
    path.quadTo(13.65, 13.0, 12.6, 12.45)
    path.lineTo(6.05, 8.6)
    path.quadTo(5.35, 8.0, 6.05, 7.4)
    path.closeSubpath()

    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.setBrush(_to_color(color))
    painter.drawPath(path)
    painter.restore()


def paint_next_icon(
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    color: QtGui.QColor | str,
) -> None:
    """Paint the 16x16 next-track vector icon into `rect`."""
    if not _setup_viewbox(painter, rect, 16.0):
        return
    path = QtGui.QPainterPath()
    path.moveTo(3.4, 3.55)
    path.quadTo(2.35, 3.0, 2.35, 4.15)
    path.lineTo(2.35, 11.85)
    path.quadTo(2.35, 13.0, 3.4, 12.45)
    path.lineTo(9.95, 8.6)
    path.quadTo(10.65, 8.0, 9.95, 7.4)
    path.closeSubpath()
    path.addRoundedRect(QtCore.QRectF(11.75, 3.25, 1.75, 9.5), 0.85, 0.85)

    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.setBrush(_to_color(color))
    painter.drawPath(path)
    painter.restore()


def paint_play_icon(
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    color: QtGui.QColor | str,
) -> None:
    """Paint the 16x16 play triangle vector icon into `rect`."""
    if not _setup_viewbox(painter, rect, 16.0):
        return
    path = QtGui.QPainterPath()
    path.moveTo(4.6, 3.6)
    path.quadTo(4.6, 2.55, 5.88, 3.1)
    path.lineTo(13.23, 7.27)
    path.quadTo(14.0, 8.0, 13.23, 8.73)
    path.lineTo(5.88, 12.9)
    path.quadTo(4.6, 13.45, 4.6, 12.4)
    path.closeSubpath()

    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.setBrush(_to_color(color))
    painter.drawPath(path)
    painter.restore()


def paint_pause_icon(
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    color: QtGui.QColor | str,
) -> None:
    """Paint the 16x16 pause bars vector icon into `rect`."""
    if not _setup_viewbox(painter, rect, 16.0):
        return
    path = QtGui.QPainterPath()
    path.addRoundedRect(QtCore.QRectF(3.75, 3.0, 3.0, 10.0), 1.0, 1.0)
    path.addRoundedRect(QtCore.QRectF(9.25, 3.0, 3.0, 10.0), 1.0, 1.0)

    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.setBrush(_to_color(color))
    painter.drawPath(path)
    painter.restore()


def _build_vector_10_path() -> QtGui.QPainterPath:
    """Build crisp vector strokes for '10' centered in the 20x20 seek icon."""
    num_path = QtGui.QPainterPath()
    # "1": angled serif + vertical stem
    num_path.moveTo(6.7, 9.2)
    num_path.lineTo(7.9, 8.1)
    num_path.lineTo(7.9, 13.0)
    # "0": rounded oval
    num_path.addRoundedRect(QtCore.QRectF(9.9, 8.1, 3.1, 4.9), 1.55, 1.55)
    return num_path


def paint_seek_back_10_icon(
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    color: QtGui.QColor | str,
) -> None:
    """Paint the 20x20 seek-back-10s vector icon into `rect`."""
    if not _setup_viewbox(painter, rect, 20.0):
        return
    c = _to_color(color)
    arc_pen = QtGui.QPen(c, 1.35)
    arc_pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    arc_pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(arc_pen)
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

    arc_path = QtGui.QPainterPath()
    arc_rect = QtCore.QRectF(3.5, 3.5, 13.0, 13.0)
    arc_path.arcMoveTo(arc_rect, 126.3)
    arc_path.arcTo(arc_rect, 126.3, -293.8)
    painter.drawPath(arc_path)

    arrow_path = QtGui.QPainterPath()
    arrow_path.moveTo(6.3, 2.6)
    arrow_path.lineTo(5.5, 5.6)
    arrow_path.lineTo(8.5, 5.4)
    painter.drawPath(arrow_path)

    num_pen = QtGui.QPen(c, 1.2)
    num_pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    num_pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(num_pen)
    painter.drawPath(_build_vector_10_path())
    painter.restore()


def paint_seek_fwd_10_icon(
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    color: QtGui.QColor | str,
) -> None:
    """Paint the 20x20 seek-forward-10s vector icon into `rect`."""
    if not _setup_viewbox(painter, rect, 20.0):
        return
    c = _to_color(color)
    arc_pen = QtGui.QPen(c, 1.35)
    arc_pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    arc_pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(arc_pen)
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

    arc_path = QtGui.QPainterPath()
    arc_rect = QtCore.QRectF(3.5, 3.5, 13.0, 13.0)
    arc_path.arcMoveTo(arc_rect, 53.7)
    arc_path.arcTo(arc_rect, 53.7, 293.8)
    painter.drawPath(arc_path)

    arrow_path = QtGui.QPainterPath()
    arrow_path.moveTo(13.7, 2.6)
    arrow_path.lineTo(14.5, 5.6)
    arrow_path.lineTo(11.5, 5.4)
    painter.drawPath(arrow_path)

    num_pen = QtGui.QPen(c, 1.2)
    num_pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    num_pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(num_pen)
    painter.drawPath(_build_vector_10_path())
    painter.restore()


def paint_folder_icon(
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    color: QtGui.QColor | str,
) -> None:
    """Paint the 14x14 folder outline vector icon into `rect`."""
    if not _setup_viewbox(painter, rect, 14.0):
        return
    pen = QtGui.QPen(_to_color(color), 1.35)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

    path = QtGui.QPainterPath()
    path.moveTo(1.75, 3.75)
    path.quadTo(1.75, 2.75, 2.75, 2.75)
    path.lineTo(5.15, 2.75)
    path.lineTo(6.35, 4.10)
    path.lineTo(11.25, 4.10)
    path.quadTo(12.25, 4.10, 12.25, 5.10)
    path.lineTo(12.25, 10.25)
    path.quadTo(12.25, 11.25, 11.25, 11.25)
    path.lineTo(2.75, 11.25)
    path.quadTo(1.75, 11.25, 1.75, 10.25)
    path.closeSubpath()

    painter.drawPath(path)
    painter.restore()


_ICON_PAINTERS = {
    "prev": paint_prev_icon,
    "next": paint_next_icon,
    "play": paint_play_icon,
    "pause": paint_pause_icon,
    "seek_back_10": paint_seek_back_10_icon,
    "seek_fwd_10": paint_seek_fwd_10_icon,
    "folder": paint_folder_icon,
}


def paint_icon(
    name: str,
    painter: QtGui.QPainter,
    rect: QtCore.QRectF,
    color: QtGui.QColor | str,
) -> None:
    """Dispatch vector icon painting by `name`."""
    fn = _ICON_PAINTERS.get(name)
    if fn is None:
        raise ValueError(f"Unknown icon name: {name!r}")
    fn(painter, rect, color)


def render_icon_pixmap(
    name: str,
    size: int,
    color: str | QtGui.QColor,
) -> QtGui.QPixmap:
    """Render a named vector icon onto a transparent `size x size` QPixmap."""
    px_size = max(1, int(size))
    pm = QtGui.QPixmap(px_size, px_size)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(pm)
    paint_icon(name, painter, QtCore.QRectF(0.0, 0.0, float(px_size), float(px_size)), color)
    painter.end()
    return pm


def make_tray_icon(state: str = "idle") -> QtGui.QIcon:
    """Create a 32x32 dark circular tray icon with state-colored ring and vector glyph."""
    size = 32
    ring_hex = _TRAY_RING_COLORS.get(state, _TRAY_RING_COLORS["idle"])

    pm = QtGui.QPixmap(size, size)
    pm.fill(QtCore.Qt.GlobalColor.transparent)

    painter = QtGui.QPainter(pm)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

    # Dark circle #101218 with 2.2px state-colored ring
    painter.setBrush(QtGui.QColor("#101218"))
    painter.setPen(QtGui.QPen(QtGui.QColor(ring_hex), 2.2))
    painter.drawEllipse(QtCore.QRectF(2.0, 2.0, 28.0, 28.0))

    inner_rect = QtCore.QRectF(8.0, 8.0, 16.0, 16.0)
    if state == "playing":
        paint_play_icon(painter, inner_rect, "#E8ECF2")
    elif state == "paused":
        paint_pause_icon(painter, inner_rect, "#E8ECF2")
    else:
        painter.save()
        painter.translate(5.0, 5.0)
        _draw_beamed_note(painter, 22.0, QtGui.QColor("#F3B48C"), double_beam=False)
        painter.restore()

    painter.end()
    return QtGui.QIcon(pm)
