"""Non-destructive renderer for annotated/cropped screenshots and images."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)


_OVERLAY_CACHE: dict[str, QImage] = {}
_OVERLAY_CACHE_MAX = 48


def _load_overlay_image(path_str: str) -> QImage:
    if not path_str:
        return QImage()
    cached = _OVERLAY_CACHE.get(path_str)
    if cached is not None and not cached.isNull():
        return cached
    p = Path(path_str)
    if not p.is_file():
        return QImage()
    img = QImage(str(p))
    if not img.isNull():
        if len(_OVERLAY_CACHE) >= _OVERLAY_CACHE_MAX:
            _OVERLAY_CACHE.pop(next(iter(_OVERLAY_CACHE)))
        _OVERLAY_CACHE[path_str] = img
    return img


def _qt_pen_style(line_style: str | None) -> Qt.PenStyle:
    ls = (line_style or "solid").lower()
    if ls == "dashed":
        return Qt.PenStyle.DashLine
    if ls == "dotted":
        return Qt.PenStyle.DotLine
    return Qt.PenStyle.SolidLine


def _color_with_opacity(hex_color: str, opacity_pct: int | float = 100) -> QColor:
    col = QColor(hex_color or "#FF3B30")
    if not col.isValid():
        col = QColor("#FF3B30")
    alpha = max(0, min(255, int(round(255.0 * max(0.0, min(100.0, float(opacity_pct))) / 100.0))))
    col.setAlpha(alpha)
    return col


def apply_pixelate_blur(img: QImage, rect: QRectF, block_size: int = 12) -> None:
    """Apply a clean mosaic blur onto `img` inside `rect` (mutates the copy only)."""
    bounds = rect.toAlignedRect().intersected(img.rect())
    if bounds.width() < 2 or bounds.height() < 2:
        return
    sub = img.copy(bounds)
    small_w = max(1, bounds.width() // max(4, block_size))
    small_h = max(1, bounds.height() // max(4, block_size))
    tiny = sub.scaled(small_w, small_h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
    mosaic = tiny.scaled(bounds.width(), bounds.height(), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
    painter = QPainter(img)
    painter.drawImage(bounds.topLeft(), mosaic)
    painter.end()


def draw_arrow_head(painter: QPainter, p1: QPointF, p2: QPointF, stroke: float, color: QColor) -> None:
    dx = p2.x() - p1.x()
    dy = p2.y() - p1.y()
    length = math.hypot(dx, dy)
    if length < 1e-3:
        return
    angle = math.atan2(dy, dx)
    size = max(10.0, stroke * 3.8)
    spread = 0.46
    left = QPointF(p2.x() - size * math.cos(angle - spread), p2.y() - size * math.sin(angle - spread))
    right = QPointF(p2.x() - size * math.cos(angle + spread), p2.y() - size * math.sin(angle + spread))
    painter.setBrush(color)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawPolygon(QPolygonF([p2, left, right]))


def draw_single_mark(painter: QPainter, mark: dict[str, Any], *, selected: bool = False) -> None:
    """Draw one mark dict onto `painter` in image-pixel coordinates."""
    style = mark.get("style") or {}
    if style.get("hidden"):
        return

    kind = mark.get("kind", "rect")
    geom = mark.get("geometry") or {}
    opacity = int(style.get("opacity", 100))
    color = _color_with_opacity(style.get("color") or "#FF3B30", opacity)
    width = float(style.get("width") or 3.0)
    pen_style = _qt_pen_style(style.get("line_style"))
    fill_hex = str(style.get("fill_color") or "").strip()
    fill_brush = (
        _color_with_opacity(fill_hex, min(opacity, int(style.get("fill_opacity", opacity))))
        if fill_hex
        else Qt.BrushStyle.NoBrush
    )

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    if kind == "rect":
        r = QRectF(float(geom.get("x", 0)), float(geom.get("y", 0)), float(geom.get("w", 0)), float(geom.get("h", 0))).normalized()
        painter.setPen(QPen(color, width, pen_style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(fill_brush)
        painter.drawRect(r)

    elif kind == "ellipse":
        r = QRectF(float(geom.get("x", 0)), float(geom.get("y", 0)), float(geom.get("w", 0)), float(geom.get("h", 0))).normalized()
        painter.setPen(QPen(color, width, pen_style))
        painter.setBrush(fill_brush)
        painter.drawEllipse(r)

    elif kind == "polygon":
        pts = [QPointF(float(px), float(py)) for px, py in (geom.get("points") or [])]
        if len(pts) >= 2:
            painter.setPen(QPen(color, width, pen_style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if fill_hex:
                painter.setBrush(fill_brush)
            else:
                painter.setBrush(_color_with_opacity(style.get("color") or "#FF3B30", 16))
            painter.drawPolygon(QPolygonF(pts))

    elif kind == "freehand":
        pts = [QPointF(float(px), float(py)) for px, py in (geom.get("points") or [])]
        if len(pts) >= 2:
            path = QPainterPath(pts[0])
            for pt in pts[1:]:
                path.lineTo(pt)
            painter.setPen(QPen(color, width, pen_style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

    elif kind == "highlighter":
        pts = [QPointF(float(px), float(py)) for px, py in (geom.get("points") or [])]
        hi_alpha = int(style.get("opacity", 38)) if "opacity" in style else 38
        hi_color = _color_with_opacity(style.get("color") or "#FFEB3B", hi_alpha)
        if len(pts) >= 2:
            path = QPainterPath(pts[0])
            for pt in pts[1:]:
                path.lineTo(pt)
            painter.setPen(QPen(hi_color, max(12.0, width * 4.5), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        elif "w" in geom and "h" in geom:
            r = QRectF(float(geom["x"]), float(geom["y"]), float(geom["w"]), float(geom["h"])).normalized()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hi_color)
            painter.drawRect(r)

    elif kind == "line":
        p1 = QPointF(float(geom.get("x1", 0)), float(geom.get("y1", 0)))
        p2 = QPointF(float(geom.get("x2", 0)), float(geom.get("y2", 0)))
        painter.setPen(QPen(color, width, pen_style, Qt.PenCapStyle.RoundCap))
        painter.drawLine(p1, p2)
        astyle = str(style.get("arrow_style") or "none").lower()
        if astyle in ("end", "both"):
            draw_arrow_head(painter, p1, p2, width, color)
        if astyle == "both":
            draw_arrow_head(painter, p2, p1, width, color)

    elif kind == "arrow":
        p1 = QPointF(float(geom.get("x1", 0)), float(geom.get("y1", 0)))
        p2 = QPointF(float(geom.get("x2", 0)), float(geom.get("y2", 0)))
        painter.setPen(QPen(color, width, pen_style, Qt.PenCapStyle.RoundCap))
        painter.drawLine(p1, p2)
        astyle = str(style.get("arrow_style") or "end").lower()
        if astyle in ("end", "both"):
            draw_arrow_head(painter, p1, p2, width, color)
        if astyle == "both":
            draw_arrow_head(painter, p2, p1, width, color)

    elif kind == "measure":
        p1 = QPointF(float(geom.get("x1", 0)), float(geom.get("y1", 0)))
        p2 = QPointF(float(geom.get("x2", 0)), float(geom.get("y2", 0)))
        dx = p2.x() - p1.x()
        dy = p2.y() - p1.y()
        dist = math.hypot(dx, dy)
        painter.setPen(QPen(color, max(1.5, width * 0.8), pen_style, Qt.PenCapStyle.RoundCap))
        painter.drawLine(p1, p2)
        # End perpendicular ticks
        if dist > 2:
            nx, ny = -dy / dist * 7.0, dx / dist * 7.0
            painter.setPen(QPen(color, max(1.5, width * 0.8)))
            painter.drawLine(QPointF(p1.x() - nx, p1.y() - ny), QPointF(p1.x() + nx, p1.y() + ny))
            painter.drawLine(QPointF(p2.x() - nx, p2.y() - ny), QPointF(p2.x() + nx, p2.y() + ny))
        mid = QPointF((p1.x() + p2.x()) / 2.0, (p1.y() + p2.y()) / 2.0)
        lbl = f"{int(round(dist))} px"
        f = QFont("Segoe UI", 9)
        f.setBold(True)
        painter.setFont(f)
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(lbl) + 10
        th = fm.height() + 4
        pill = QRectF(mid.x() - tw / 2, mid.y() - th / 2, tw, th)
        painter.setBrush(QColor(20, 20, 24, 220))
        painter.setPen(QPen(color, 1.2))
        painter.drawRoundedRect(pill, 4, 4)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, lbl)

    elif kind == "pointer":
        cx = float(geom.get("x", 0))
        cy = float(geom.get("y", 0))
        num = mark.get("number_index")
        rad = max(14.0, 10.0 + width * 1.4)
        painter.setBrush(color)
        painter.setPen(QPen(QColor("#FFFFFF"), 2.2))
        painter.drawEllipse(QPointF(cx, cy), rad, rad)
        font = QFont("Segoe UI", max(9, int(rad * 0.72)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(QRectF(cx - rad, cy - rad, rad * 2, rad * 2), Qt.AlignmentFlag.AlignCenter, str(num or ""))

    elif kind == "callout":
        px = float(geom.get("px", geom.get("x", 0)))
        py = float(geom.get("py", geom.get("y", 0)))
        tx = float(geom.get("tx", px + 56))
        ty = float(geom.get("ty", py - 32))
        text = (mark.get("text_content") or "Callout").strip()
        num = mark.get("number_index")
        fsize = int(style.get("font_size") or 12)
        bold = bool(style.get("bold", True))
        font = QFont("Segoe UI", max(8, fsize))
        font.setBold(bold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        tw = max(72.0, fm.horizontalAdvance(text) + 16)
        th = fm.height() + 10
        box = QRectF(tx, ty, tw, th)
        # Leader line from pointer center to nearest side of text box
        target_pt = QPointF(box.left() if px < box.center().x() else box.right(), box.center().y())
        painter.setPen(QPen(color, max(1.8, width * 0.8), pen_style, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(px, py), target_pt)
        # Text box
        bg_hex = str(style.get("text_bg") if "text_bg" in style else "#181818").strip()
        painter.setBrush(_color_with_opacity(bg_hex, 90) if bg_hex else Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(color, 1.6))
        painter.drawRoundedRect(box, 5, 5)
        painter.setPen(QColor("#FFFFFF") if bg_hex else color)
        painter.drawText(box.adjusted(8, 2, -8, -2), Qt.AlignmentFlag.AlignVCenter, text)
        # Numbered pointer dot
        rad = max(12.0, 9.0 + width * 1.1)
        painter.setBrush(color)
        painter.setPen(QPen(QColor("#FFFFFF"), 2.0))
        painter.drawEllipse(QPointF(px, py), rad, rad)
        nf = QFont("Segoe UI", max(8, int(rad * 0.72)))
        nf.setBold(True)
        painter.setFont(nf)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(QRectF(px - rad, py - rad, rad * 2, rad * 2), Qt.AlignmentFlag.AlignCenter, str(num or ""))

    elif kind == "text":
        x = float(geom.get("x", 0))
        y = float(geom.get("y", 0))
        text = mark.get("text_content") or "Text"
        fsize = int(style.get("font_size") or max(11, int(10 + width * 2)))
        bold = bool(style.get("bold", True))
        font = QFont("Segoe UI", max(8, fsize))
        font.setBold(bold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(text) + 12
        th = fm.height() + 8
        bg_hex = str(style.get("text_bg") if "text_bg" in style else "#000000").strip()
        if bg_hex:
            painter.setBrush(_color_with_opacity(bg_hex, min(opacity, 82)))
            painter.setPen(QPen(color, 1.5))
            painter.drawRoundedRect(QRectF(x, y, tw, th), 4, 4)
            painter.setPen(QColor("#FFFFFF"))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(color)
        painter.drawText(QRectF(x + 6, y + 2, tw - 12, th - 4), Qt.AlignmentFlag.AlignVCenter, text)

    elif kind == "blur":
        r = QRectF(float(geom.get("x", 0)), float(geom.get("y", 0)), float(geom.get("w", 0)), float(geom.get("h", 0))).normalized()
        painter.setPen(QPen(QColor("#0078D4") if selected else QColor(255, 255, 255, 110), 1.5, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(r)

    elif kind == "image":
        r = QRectF(
            float(geom.get("x", 0)),
            float(geom.get("y", 0)),
            max(4.0, float(geom.get("w", 120))),
            max(4.0, float(geom.get("h", 90))),
        ).normalized()
        img_path = str(geom.get("image_path") or "").strip()
        ov_img = _load_overlay_image(img_path)
        rot = float(style.get("rotation", 0) or 0) % 360.0
        flip_h = bool(style.get("flip_h", False))
        flip_v = bool(style.get("flip_v", False))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setOpacity(max(0.0, min(1.0, opacity / 100.0)))
        cx, cy = r.center().x(), r.center().y()
        painter.translate(cx, cy)
        if rot:
            painter.rotate(rot)
        if flip_h or flip_v:
            painter.scale(-1.0 if flip_h else 1.0, -1.0 if flip_v else 1.0)
        local_rect = QRectF(-r.width() / 2.0, -r.height() / 2.0, r.width(), r.height())
        if not ov_img.isNull():
            painter.drawImage(local_rect, ov_img)
        else:
            painter.setPen(QPen(QColor("#E06C75"), 1.5, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(40, 24, 24, 180))
            painter.drawRect(local_rect)
            painter.setPen(QColor("#F3F3F3"))
            painter.setFont(QFont("Segoe UI", 9))
            painter.drawText(local_rect, Qt.AlignmentFlag.AlignCenter, "Missing image")
        painter.restore()

    # Small corner number badge for non-pointer/non-callout marks that carry a number_index
    num = mark.get("number_index")
    if num and kind not in ("pointer", "callout"):
        anchor = _mark_badge_anchor(mark)
        rad = 11.0
        painter.setBrush(QColor("#0078D4"))
        painter.setPen(QPen(QColor("#FFFFFF"), 1.6))
        painter.drawEllipse(anchor, rad, rad)
        f = QFont("Segoe UI", 8)
        f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(QRectF(anchor.x() - rad, anchor.y() - rad, rad * 2, rad * 2), Qt.AlignmentFlag.AlignCenter, str(num))

    if selected:
        b = mark_bounds(mark).adjusted(-4, -4, 4, 4)
        sel_col = QColor("#E5B567") if style.get("locked") else QColor("#0078D4")
        painter.setPen(QPen(sel_col, 1.6, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(b)
    painter.restore()


def _mark_badge_anchor(mark: dict[str, Any]) -> QPointF:
    b = mark_bounds(mark)
    return QPointF(b.left(), b.top())


def mark_bounds(mark: dict[str, Any]) -> QRectF:
    kind = mark.get("kind", "rect")
    geom = mark.get("geometry") or {}
    style = mark.get("style") or {}
    if kind in ("rect", "ellipse", "blur", "image"):
        return QRectF(float(geom.get("x", 0)), float(geom.get("y", 0)), float(geom.get("w", 0)), float(geom.get("h", 0))).normalized()
    if kind in ("line", "arrow", "measure"):
        x1, y1 = float(geom.get("x1", 0)), float(geom.get("y1", 0))
        x2, y2 = float(geom.get("x2", 0)), float(geom.get("y2", 0))
        return QRectF(QPointF(min(x1, x2), min(y1, y2)), QPointF(max(x1, x2), max(y1, y2))).adjusted(-8, -8, 8, 8)
    if kind in ("polygon", "freehand", "highlighter"):
        pts = geom.get("points") or []
        if pts:
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)).adjusted(-4, -4, 4, 4)
        return QRectF(float(geom.get("x", 0)), float(geom.get("y", 0)), float(geom.get("w", 20)), float(geom.get("h", 20))).normalized()
    if kind == "pointer":
        cx, cy = float(geom.get("x", 0)), float(geom.get("y", 0))
        return QRectF(cx - 18, cy - 18, 36, 36)
    if kind == "callout":
        px = float(geom.get("px", geom.get("x", 0)))
        py = float(geom.get("py", geom.get("y", 0)))
        tx = float(geom.get("tx", px + 56))
        ty = float(geom.get("ty", py - 32))
        txt = (mark.get("text_content") or "Callout").strip()
        fsize = int(style.get("font_size") or 12)
        tw = max(72.0, len(txt) * (fsize * 0.65) + 18)
        th = fsize + 18
        return QRectF(px - 16, py - 16, 32, 32).united(QRectF(tx, ty, tw, th))
    if kind == "text":
        x, y = float(geom.get("x", 0)), float(geom.get("y", 0))
        txt = mark.get("text_content") or "Text"
        fsize = int(style.get("font_size") or 14)
        return QRectF(x, y, max(44.0, len(txt) * (fsize * 0.65) + 16), fsize + 16)
    return QRectF(0, 0, 20, 20)


def render_annotated_qimage(
    source_path: Path,
    marks: list[dict[str, Any]],
    crop: dict[str, float] | None = None,
) -> QImage:
    """Render clean source image + blurs + visible vector marks + optional crop onto a NEW QImage."""
    img = QImage(str(source_path))
    if img.isNull():
        return QImage()
    img = img.convertToFormat(QImage.Format.Format_ARGB32)

    visible_marks = [m for m in marks if not (m.get("style") or {}).get("hidden")]

    # First apply mosaic blurs directly onto the working copy
    for m in visible_marks:
        if m.get("kind") == "blur":
            g = m.get("geometry") or {}
            apply_pixelate_blur(img, QRectF(float(g.get("x", 0)), float(g.get("y", 0)), float(g.get("w", 0)), float(g.get("h", 0))).normalized())

    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    for m in visible_marks:
        if m.get("kind") == "blur":
            num = m.get("number_index")
            if num:
                anchor = _mark_badge_anchor(m)
                rad = 11.0
                painter.setBrush(QColor("#0078D4"))
                painter.setPen(QPen(QColor("#FFFFFF"), 1.6))
                painter.drawEllipse(anchor, rad, rad)
                f = QFont("Segoe UI", 8)
                f.setBold(True)
                painter.setFont(f)
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(QRectF(anchor.x() - rad, anchor.y() - rad, rad * 2, rad * 2), Qt.AlignmentFlag.AlignCenter, str(num))
            continue
        draw_single_mark(painter, m, selected=False)
    painter.end()

    if crop and float(crop.get("w", 0)) > 2 and float(crop.get("h", 0)) > 2:
        crect = QRectF(float(crop["x"]), float(crop["y"]), float(crop["w"]), float(crop["h"])).toAlignedRect()
        crect = crect.intersected(img.rect())
        if crect.width() > 2 and crect.height() > 2:
            img = img.copy(crect)
    return img
