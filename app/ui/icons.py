"""Offline HiDPI theme-aware Lucide SVG icon loader.

All icons live locally under `app/assets/icons/lucide/` (ISC License).
Zero network access at runtime.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICONS_DIR = Path(__file__).resolve().parents[1] / "assets" / "icons" / "lucide"
APP_ICON_ICO = Path(__file__).resolve().parents[1] / "assets" / "app_icon.ico"
APP_ICON_SVG = Path(__file__).resolve().parents[1] / "assets" / "app_icon.svg"
_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}
_DEFAULT_COLOR = "#CCCCCC"


def app_window_icon() -> QIcon:
    """Return the app's multi-size window/taskbar icon (black & gold cover)."""
    if APP_ICON_ICO.is_file():
        ic = QIcon(str(APP_ICON_ICO))
        if not ic.isNull():
            return ic
    if APP_ICON_SVG.is_file():
        ic = QIcon(str(APP_ICON_SVG))
        if not ic.isNull():
            return ic
    return QIcon()


def set_default_icon_color(hex_color: str) -> None:
    global _DEFAULT_COLOR
    _DEFAULT_COLOR = hex_color


def _render_svg(svg_bytes: bytes, size: int, dpr: float) -> QPixmap:
    renderer = QSvgRenderer(QByteArray(svg_bytes))
    px = max(8, int(round(size * dpr)))
    pix = QPixmap(px, px)
    pix.fill(Qt.GlobalColor.transparent)
    if renderer.isValid():
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QRectF(0, 0, px, px))
        painter.end()
    pix.setDevicePixelRatio(dpr)
    return pix


def lucide_icon(name: str, *, color: str | None = None, size: int = 16) -> QIcon:
    """Return a crisp, HiDPI (1x + 2x) QIcon for a bundled Lucide SVG."""
    fg = (color or _DEFAULT_COLOR).upper()
    key = (name, fg, int(size))
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    svg_path = ICONS_DIR / f"{name}.svg"
    if not svg_path.is_file():
        return QIcon()

    try:
        raw = svg_path.read_text(encoding="utf-8")
    except OSError:
        return QIcon()

    colored = raw.replace("currentColor", fg).encode("utf-8")
    icon = QIcon()
    icon.addPixmap(_render_svg(colored, size, 1.0))
    icon.addPixmap(_render_svg(colored, size, 2.0))
    _ICON_CACHE[key] = icon
    return icon


def lucide_pixmap(name: str, *, color: str | None = None, size: int = 24, dpr: float = 2.0) -> QPixmap:
    """Return a crisp HiDPI QPixmap for labels/empty-state headers."""
    fg = (color or _DEFAULT_COLOR).upper()
    svg_path = ICONS_DIR / f"{name}.svg"
    if not svg_path.is_file():
        return QPixmap()
    try:
        raw = svg_path.read_text(encoding="utf-8")
    except OSError:
        return QPixmap()
    return _render_svg(raw.replace("currentColor", fg).encode("utf-8"), size, dpr)


def clear_icon_cache() -> None:
    _ICON_CACHE.clear()


def file_type_icon_name(ext: str) -> str:
    e = (ext or "").lower()
    if e == ".cdr":
        return "layers"
    if e in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff", ".psd"):
        return "file-image"
    if e in (".svg", ".ai", ".eps"):
        return "file-code"
    if e in (".pdf", ".txt", ".md", ".csv", ".doc", ".docx"):
        return "file-text"
    return "file"


def status_icon_name_and_color(status: str) -> tuple[str, str]:
    if status == "done":
        return "circle-check", "#73C991"
    if status == "in_progress":
        return "clock", "#CCA700"
    return "circle", "#8B8B8B"
