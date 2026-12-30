"""Centralized icon & visual language helpers ("Let icons and visuals talk first.").

Provides one consistent icon, shape, and colour per meaning across the whole app.
Colour is ALWAYS paired with a distinct shape or icon + tooltip (never colour alone).
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

# Canonical semantic icon mapping (Lucide SVGs bundled offline under app/assets/icons/lucide/)
ICON_PATH_ONLY = "folder-open"
ICON_LINKED = "link"
ICON_SCREENSHOT = "file-image"
ICON_HAS_NOTE = "file-text"
ICON_ANNOTATE = "pencil"
ICON_LOCKED = "lock"
ICON_UNLOCKED = "unlock"
ICON_OFFLINE = "wifi-off"
ICON_TEMP = "clock"
ICON_WORKSPACE = "layers"
ICON_VISIBLE = "eye"
ICON_HIDDEN = "eye-off"

# Production step badge specs: step_key -> (short_code, display_label, hex_color)
STEP_BADGES: dict[str, tuple[str, str, str]] = {
    "design": ("DES", "Design", "#4FC1FF"),
    "dai": ("DAI", "Dai", "#E2934A"),
    "punch": ("PNC", "Punch", "#F14C4C"),
    "sheet": ("SHT", "Sheet", "#B180D7"),
    "confirmed": ("OK", "Confirmed", "#73C991"),
}

# Element type badge specs: lowercase name -> (short_code, hex_color)
ELEMENT_BADGES: dict[str, tuple[str, str]] = {
    "logo": ("LOGO", "#4FC1FF"),
    "brand name": ("NAME", "#73C991"),
    "price": ("PRCE", "#CCA700"),
    "size": ("SIZE", "#B180D7"),
    "barcode": ("CODE", "#CCCCCC"),
    "body text": ("BODY", "#9CDCFE"),
    "safe margin": ("MARGIN", "#E2934A"),
    "emboss area": ("EMBS", "#D7BA7D"),
    "foil area": ("FOIL", "#F14C4C"),
}

STATUS_LABELS: dict[str, str] = {
    "unlabeled": "Unlabeled",
    "in_progress": "In Progress",
    "done": "Done",
}

_STATUS_ICON_CACHE: dict[tuple[str, int], QIcon] = {}


def status_shape_pixmap(status: str, size: int = 14, dpr: float = 2.0) -> QPixmap:
    """Render a distinct shape + colour for status (never colour alone)."""
    key = (status or "unlabeled").lower()
    px = max(12, int(round(size * dpr)))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    cx = px / 2.0
    cy = px / 2.0
    r = px * 0.39

    if key == "done":
        p.setBrush(QColor("#73C991"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), r, r)
        pen = QPen(QColor("#112217"), max(1.4, px * 0.13))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawLine(QPointF(cx - r * 0.45, cy + r * 0.04), QPointF(cx - r * 0.10, cy + r * 0.42))
        p.drawLine(QPointF(cx - r * 0.10, cy + r * 0.42), QPointF(cx + r * 0.50, cy - r * 0.36))
    elif key == "in_progress":
        amber = QColor("#CCA700")
        p.setBrush(QColor(amber.red(), amber.green(), amber.blue(), 46))
        p.setPen(QPen(amber, max(1.2, px * 0.11)))
        p.drawEllipse(QPointF(cx, cy), r, r)
        ir = r - max(0.8, px * 0.07)
        path = QPainterPath()
        path.moveTo(cx, cy)
        path.arcTo(QRectF(cx - ir, cy - ir, ir * 2, ir * 2), 90, 180)
        path.closeSubpath()
        p.setBrush(amber)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(path)
    else:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#8B8B8B"), max(1.2, px * 0.11)))
        p.drawEllipse(QPointF(cx, cy), r - px * 0.03, r - px * 0.03)

    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def status_shape_icon(status: str, size: int = 14) -> QIcon:
    """Cached HiDPI QIcon showing a shaped coloured status indicator."""
    norm = (status or "unlabeled").lower()
    if norm not in ("unlabeled", "in_progress", "done"):
        norm = "unlabeled"
    cache_key = (norm, int(size))
    ic = _STATUS_ICON_CACHE.get(cache_key)
    if ic is not None:
        return ic
    ic = QIcon()
    ic.addPixmap(status_shape_pixmap(norm, size=size, dpr=1.0))
    ic.addPixmap(status_shape_pixmap(norm, size=size, dpr=2.0))
    _STATUS_ICON_CACHE[cache_key] = ic
    return ic


def status_tooltip(status: str) -> str:
    norm = (status or "unlabeled").lower()
    return STATUS_LABELS.get(norm, norm.replace("_", " ").title())


def step_badge_info(step: str) -> tuple[str, str, str] | None:
    """Return `(code, label, hex_color)` for a production step key/label, or None."""
    key = (step or "").strip().lower()
    if not key:
        return None
    if key in STEP_BADGES:
        return STEP_BADGES[key]
    for code, label, color in STEP_BADGES.values():
        if key == label.lower() or key == code.lower():
            return code, label, color
    return key[:3].upper(), step.strip(), "#8B8B8B"


def element_badge_info(element_type: str) -> tuple[str, str] | None:
    """Return `(short_code, hex_color)` for an element type name, or None."""
    key = (element_type or "").strip().lower()
    if not key:
        return None
    if key in ELEMENT_BADGES:
        return ELEMENT_BADGES[key]
    short = "".join(ch for ch in key if ch.isalnum())[:4].upper() or "TAG"
    return short, "#8B8B8B"


def pill_stylesheet(hex_color: str, *, font_pt: float = 6.5) -> str:
    c = QColor(hex_color)
    bg = f"rgba({c.red()}, {c.green()}, {c.blue()}, 0.16)"
    bd = f"rgba({c.red()}, {c.green()}, {c.blue()}, 0.45)"
    return (
        f"color: {c.name()}; background-color: {bg}; border: 1px solid {bd}; "
        f"border-radius: 3px; padding: 0px 4px; font-size: {font_pt}pt; font-weight: 700;"
    )


def mark_kind_icon_and_color(kind: str) -> tuple[str, str]:
    """Return consistent `(lucide_icon_name, hex_color)` for a screenshot annotation kind."""
    k = (kind or "").lower()
    if k == "rect":
        return "square", "#F14C4C"
    if k == "ellipse":
        return "circle", "#F14C4C"
    if k == "polygon":
        return "pentagon", "#B180D7"
    if k == "line":
        return "minus", "#CCCCCC"
    if k == "arrow":
        return "move-up-right", "#73C991"
    if k == "freehand":
        return "pencil", "#E2934A"
    if k == "highlighter":
        return "highlighter", "#CCA700"
    if k == "pointer":
        return "hash", "#4FC1FF"
    if k == "callout":
        return "message-square", "#4FC1FF"
    if k == "text":
        return "type", "#CCCCCC"
    if k == "measure":
        return "ruler", "#CCA700"
    if k == "blur":
        return "droplets", "#8B8B8B"
    if k == "image":
        return "file-image", "#4FC1FF"
    return "square", "#CCCCCC"
