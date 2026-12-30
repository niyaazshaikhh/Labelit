"""Offline HiDPI theme-aware Lucide SVG icon loader.

All icons live locally under `app/assets/icons/lucide/` (ISC License).
Zero network access at runtime.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICONS_DIR = Path(__file__).resolve().parents[1] / "assets" / "icons" / "lucide"
APP_ICON_ICO = Path(__file__).resolve().parents[1] / "assets" / "app_icon.ico"
APP_ICON_SVG = Path(__file__).resolve().parents[1] / "assets" / "app_icon.svg"
_SVG_TEXT_CACHE: dict[str, str] = {}
_SVG_PACK_LOADED = False
_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}
_PIXMAP_CACHE: dict[tuple[str, str, int, float], QPixmap] = {}
_APP_ICON_CACHE: QIcon | None = None
_DEFAULT_COLOR = "#CCCCCC"


def _svg_pack_cache_path() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    base = (Path(local) / "Labelit" / "cache") if local else (Path.home() / ".labelit" / "cache")
    return base / "lucide_svg_pack.json"


def _ensure_svg_pack_loaded() -> None:
    """Load all bundled Lucide SVGs in one fast local-SSD read (avoids ~60 SMB round-trips at startup)."""
    global _SVG_PACK_LOADED
    if _SVG_PACK_LOADED:
        return
    _SVG_PACK_LOADED = True
    pack_path = _svg_pack_cache_path()
    try:
        if pack_path.is_file():
            data = json.loads(pack_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("dir") == str(ICONS_DIR) and isinstance(data.get("svgs"), dict):
                _SVG_TEXT_CACHE.update({str(k): str(v) for k, v in data["svgs"].items()})
                return
    except (OSError, json.JSONDecodeError):
        pass
    # Build once from ICONS_DIR and persist to local SSD cache (never inside Git!)
    try:
        svgs: dict[str, str] = {}
        with os.scandir(ICONS_DIR) as it:
            for entry in it:
                if entry.name.endswith(".svg") and entry.is_file(follow_symlinks=False):
                    stem = entry.name[:-4]
                    try:
                        svgs[stem] = Path(entry.path).read_text(encoding="utf-8")
                    except OSError:
                        continue
        if svgs:
            _SVG_TEXT_CACHE.update(svgs)
            pack_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = pack_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"dir": str(ICONS_DIR), "svgs": svgs}), encoding="utf-8")
            tmp.replace(pack_path)
    except OSError:
        pass


def _load_svg_text(name: str) -> str:
    """Read and cache a bundled Lucide SVG once in memory (avoids repeated SMB I/O)."""
    _ensure_svg_pack_loaded()
    cached = _SVG_TEXT_CACHE.get(name)
    if cached is not None:
        return cached
    svg_path = ICONS_DIR / f"{name}.svg"
    try:
        raw = svg_path.read_text(encoding="utf-8")
    except OSError:
        raw = ""
    _SVG_TEXT_CACHE[name] = raw
    return raw


def app_window_icon() -> QIcon:
    """Return the app's multi-size window/taskbar icon (cached in memory)."""
    global _APP_ICON_CACHE
    if _APP_ICON_CACHE is not None:
        return _APP_ICON_CACHE
    if APP_ICON_ICO.is_file():
        ic = QIcon(str(APP_ICON_ICO))
        if not ic.isNull():
            _APP_ICON_CACHE = ic
            return ic
    if APP_ICON_SVG.is_file():
        ic = QIcon(str(APP_ICON_SVG))
        if not ic.isNull():
            _APP_ICON_CACHE = ic
            return ic
    _APP_ICON_CACHE = QIcon()
    return _APP_ICON_CACHE


def set_default_icon_color(hex_color: str) -> None:
    global _DEFAULT_COLOR
    _DEFAULT_COLOR = hex_color


def _render_with_renderer(renderer: QSvgRenderer, size: int, dpr: float) -> QPixmap:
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


def _render_svg(svg_bytes: bytes, size: int, dpr: float) -> QPixmap:
    return _render_with_renderer(QSvgRenderer(QByteArray(svg_bytes)), size, dpr)


def lucide_icon(name: str, *, color: str | None = None, size: int = 16) -> QIcon:
    """Return a crisp, HiDPI (1x + 2x) QIcon for a bundled Lucide SVG (fully cached)."""
    fg = (color or _DEFAULT_COLOR).upper()
    key = (name, fg, int(size))
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    raw = _load_svg_text(name)
    if not raw:
        icon = QIcon()
        _ICON_CACHE[key] = icon
        return icon

    colored = raw.replace("currentColor", fg).encode("utf-8")
    # Parse the SVG XML once and paint both 1x and 2x pixmaps with the same renderer
    renderer = QSvgRenderer(QByteArray(colored))
    icon = QIcon()
    icon.addPixmap(_render_with_renderer(renderer, size, 1.0))
    icon.addPixmap(_render_with_renderer(renderer, size, 2.0))
    _ICON_CACHE[key] = icon
    return icon


def lucide_pixmap(name: str, *, color: str | None = None, size: int = 24, dpr: float = 2.0) -> QPixmap:
    """Return a crisp HiDPI QPixmap for labels/empty-state headers (fully cached)."""
    fg = (color or _DEFAULT_COLOR).upper()
    key = (name, fg, int(size), float(dpr))
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    raw = _load_svg_text(name)
    if not raw:
        pix = QPixmap()
        _PIXMAP_CACHE[key] = pix
        return pix
    pix = _render_svg(raw.replace("currentColor", fg).encode("utf-8"), size, dpr)
    _PIXMAP_CACHE[key] = pix
    return pix


def clear_icon_cache() -> None:
    _ICON_CACHE.clear()
    _PIXMAP_CACHE.clear()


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


_FIELD_ICON_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    # Domain-agnostic keyword -> bundled Lucide icon (checked in priority order)
    (("palette", "color", "colour", "pantone", "swatch", "shade", "ink", "foil", "finish", "paint"), "palette"),
    (("approv", "review", "signoff", "sign-off", "verify", "valid", "confirm", "audit", "passed", "qa", "ready", "final"), "circle-check"),
    (("deadline", "due", "date", "time", "schedule", "eta", "calendar", "created", "updated", "year", "month", "week"), "clock"),
    (("client", "brand", "customer", "company", "vendor", "owner", "author", "agent", "team", "person", "patient", "lead", "assigned", "doctor", "lawyer", "account"), "briefcase"),
    (("link", "url", "website", "repo", "github", "http", "source", "reference"), "link"),
    (("location", "address", "folder", "path", "dir", "city", "country", "region", "site", "store", "branch", "archive", "room"), "folder"),
    (("size", "dim", "width", "height", "length", "weight", "measure", "scale", "gsm", "area", "depth", "margin", "bleed"), "ruler"),
    (("qty", "quantity", "count", "number", "num", "amount", "price", "cost", "budget", "rate", "score", "rating", "age", "tag", "hashtag", "keyword", "style tag"), "hash"),
    (("image", "photo", "picture", "visual", "render", "mockup", "preview", "thumbnail", "logo", "media", "artwork", "gallery"), "file-image"),
    (("code", "script", "json", "api", "sku", "serial", "isbn", "format", "syntax", "ext", "spec"), "file-code"),
    (("note", "desc", "summary", "comment", "remark", "brief", "instruct", "detail", "reason", "prompt", "message", "feedback", "bio", "caption"), "file-text"),
    (("lock", "secret", "private", "restrict", "security", "confidential", "license", "password"), "lock"),
    (("pin", "bookmark", "flag", "priority", "featured", "important", "urgent"), "pin"),
    (("search", "query", "lookup", "filter", "find"), "search"),
    (("production", "process", "method", "mode", "print", "cut", "press", "workflow", "setting", "config", "param", "option", "tool", "machine"), "sliders-horizontal"),
    (("design type", "type", "layer", "stage", "phase", "step", "version", "level", "tier", "class", "dept", "department", "group", "campaign", "project", "category", "material"), "layers"),
    (("product", "item", "publication", "part", "asset", "model", "label", "badge", "format"), "tag"),
    (("draw", "brush", "pen", "craft", "sketch", "edit"), "pen-tool"),
    (("eye", "view", "watch", "visible"), "eye"),
    (("setting", "pref"), "settings"),
)

_FIELD_TYPE_ICON_FALLBACK: dict[str, str] = {
    "long_text": "file-text",
    "dropdown": "list",
    "multi_select": "layers",
    "number": "hash",
    "date": "clock",
    "tags": "hash",
    "checkbox": "square-check",
}


def suggest_field_icon(label: str, field_type: str = "") -> str:
    """Pick the best bundled Lucide icon name automatically from any field's label & type."""
    lbl = (label or "").strip().lower()
    if lbl:
        for keywords, icon_name in _FIELD_ICON_RULES:
            if any(kw in lbl for kw in keywords):
                return icon_name
    return _FIELD_TYPE_ICON_FALLBACK.get((field_type or "").lower(), "tag")
