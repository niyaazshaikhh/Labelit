"""Disk-cached thumbnail generation and async Qt loader."""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QImageReader, QPainter, QPixmap, QPixmapCache, QPen
from PySide6.QtSvg import QSvgRenderer

from app.services.cdr_format import extract_cdr_thumbnail
from app.services.filesystem import (
    CDR_EXTENSIONS,
    RASTER_PREVIEW_EXTENSIONS,
    SVG_EXTENSIONS,
)
from app.services.win_icons import WindowsIconService
from app.services.win_nav import get_network_drive_roots, is_network_or_unc_path

_EXT_BADGE_COLORS = {
    ".cdr": "#1E8E5A",
    ".pdf": "#C93B3B",
    ".ai": "#D97706",
    ".eps": "#B45309",
    ".svg": "#0284C7",
    ".psd": "#2563EB",
    ".png": "#6366F1",
    ".jpg": "#6366F1",
    ".jpeg": "#6366F1",
    ".tif": "#4F46E5",
    ".tiff": "#4F46E5",
    ".zip": "#64748B",
    ".txt": "#475569",
    ".csv": "#0F766E",
    ".xlsx": "#15803D",
}


def make_badge_pixmap(ext: str, size: int = 128, subtitle: str = "") -> QPixmap:
    """Draw a clean vector file-type icon when no embedded preview exists."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    pad = max(6, size // 14)
    w = size - pad * 2
    h = size - pad * 2
    color = QColor(_EXT_BADGE_COLORS.get(ext.lower(), "#64748B"))

    # Card background
    painter.setBrush(QColor("#F8FAFC"))
    painter.setPen(QPen(QColor("#CBD5E1"), max(1, size // 64)))
    painter.drawRoundedRect(pad, pad, w, h, size * 0.1, size * 0.1)

    # Accent header strip
    strip_h = int(h * 0.34)
    painter.setBrush(color)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(pad, pad, w, strip_h, size * 0.08, size * 0.08)
    painter.drawRect(pad, pad + strip_h // 2, w, strip_h // 2)

    label = (ext.lstrip(".").upper() or "FILE")[:5]
    font = QFont("Segoe UI", max(8, int(size * 0.17)))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#FFFFFF"))
    painter.drawText(pad, pad, w, strip_h, Qt.AlignmentFlag.AlignCenter, label)

    sub = subtitle or ("CorelDRAW" if ext.lower() == ".cdr" else "No preview")
    sub_font = QFont("Segoe UI", max(7, int(size * 0.095)))
    painter.setFont(sub_font)
    painter.setPen(QColor("#475569"))
    painter.drawText(
        pad + 4,
        pad + strip_h + 4,
        w - 8,
        h - strip_h - 8,
        Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
        sub,
    )
    painter.end()
    return pix


_ENSURED_CACHE_DIRS: set[str] = set()


def _norm_path_key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _cache_key(path: Path, size: int) -> str:
    norm = _norm_path_key(path)
    try:
        st = os.stat(norm)
        raw = f"{norm}|{st.st_size}|{st.st_mtime_ns}|{size}"
    except OSError:
        raw = f"{norm}|{size}"
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:24]


def _render_svg_bytes(path: Path, size: int) -> bytes | None:
    try:
        renderer = QSvgRenderer(str(path))
        if not renderer.isValid():
            return None
        pix = QPixmap(size, size)
        pix.fill(QColor("#FFFFFF"))
        painter = QPainter(pix)
        view = renderer.defaultSize()
        if view.width() > 0 and view.height() > 0:
            scale = min(size / view.width(), size / view.height())
            tw = view.width() * scale
            th = view.height() * scale
            from PySide6.QtCore import QRectF

            renderer.render(painter, QRectF((size - tw) / 2, (size - th) / 2, tw, th))
        else:
            renderer.render(painter)
        painter.end()
        from PySide6.QtCore import QBuffer, QIODevice

        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pix.save(buf, "PNG")
        return bytes(buf.data())
    except Exception:
        return None


def _render_raster_bytes(path: Path, size: int) -> bytes | None:
    # Fast low-memory native Qt decode first (avoids eager PIL import & full-res buffers)
    try:
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        orig = reader.size()
        if orig.isValid() and orig.width() > 0 and orig.height() > 0:
            if orig.width() > size or orig.height() > size:
                reader.setScaledSize(orig.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio))
            img = reader.read()
            if not img.isNull():
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                if img.save(buf, "PNG"):
                    return bytes(buf.data())
    except Exception:
        pass
    # Fallback to Pillow only for exotic formats Qt couldn't decode directly
    try:
        from PIL import Image

        with Image.open(path) as img:
            img.load()
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.mode else "RGB")
            img.thumbnail((size, size), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return None


def load_or_generate_thumbnail(
    path: Path, cache_dir: Path, size: int = 256
) -> tuple[str | None, bytes | None]:
    """Return (cdr_format_or_None, png_bytes_or_None) using disk cache.

    Reads original file strictly read-only.
    """
    ext = path.suffix.lower()
    cache_key_dir = str(cache_dir)
    if cache_key_dir not in _ENSURED_CACHE_DIRS:
        cache_dir.mkdir(parents=True, exist_ok=True)
        _ENSURED_CACHE_DIRS.add(cache_key_dir)
    key = _cache_key(path, size)
    cached_png = cache_dir / f"{key}.png"

    if ext in CDR_EXTENSIONS:
        if cached_png.is_file():
            try:
                return None, cached_png.read_bytes()
            except OSError:
                pass
        fmt, png = extract_cdr_thumbnail(path, max_size=size)
        if png:
            try:
                cached_png.write_bytes(png)
            except OSError:
                pass
        return fmt, png

    if ext in RASTER_PREVIEW_EXTENSIONS:
        if cached_png.is_file():
            try:
                return None, cached_png.read_bytes()
            except OSError:
                pass
        png = _render_raster_bytes(path, size)
        if png:
            try:
                cached_png.write_bytes(png)
            except OSError:
                pass
        return None, png

    if ext in SVG_EXTENSIONS:
        if cached_png.is_file():
            try:
                return None, cached_png.read_bytes()
            except OSError:
                pass
        png = _render_svg_bytes(path, size)
        if png:
            try:
                cached_png.write_bytes(png)
            except OSError:
                pass
        return None, png

    return None, None


class _ThumbnailSignals(QObject):
    ready = Signal(int, str, str, bytes)  # (generation, abs_path, cdr_format_or_empty, png_bytes)


class _ThumbnailTask(QRunnable):
    def __init__(
        self,
        generation: int,
        gen_fn,
        path: Path,
        cache_dir: Path,
        size: int,
        signals: _ThumbnailSignals,
    ):
        super().__init__()
        self.generation = generation
        self._gen_fn = gen_fn
        self.path = path
        self.cache_dir = cache_dir
        self.size = size
        self.signals = signals

    def run(self) -> None:
        # Cancel immediately if the user already navigated to another folder
        if self._gen_fn() != self.generation:
            return
        try:
            fmt, png = load_or_generate_thumbnail(self.path, self.cache_dir, size=self.size)
        except OSError:
            return
        if self._gen_fn() != self.generation:
            return
        if png or fmt:
            self.signals.ready.emit(self.generation, str(self.path), fmt or "", png or b"")


class ThumbnailService(QObject):
    """Async thread-pooled thumbnail loader with generation cancellation & bounded cache."""

    thumbnail_ready = Signal(str, str, QIcon)  # (abs_path, cdr_format, icon)
    _MAX_MEM_CACHE = 400

    def __init__(self, cache_dir: Path, parent: QObject | None = None):
        super().__init__(parent)
        self.cache_dir = cache_dir
        self.win_icons = WindowsIconService(parent=self)
        QPixmapCache.setCacheLimit(32 * 1024)  # 32 MB global cap
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._net_pool = QThreadPool(self)
        self._net_pool.setMaxThreadCount(2)
        self._network_roots: set[str] = get_network_drive_roots()
        self._mem_cache: dict[str, QIcon] = {}
        self._preview_keys: set[str] = set()
        self._pending: set[str] = set()
        self._generation: int = 0
        self._signals = _ThumbnailSignals(self)
        self._signals.ready.connect(self._on_ready)

    def _pool_for_path(self, path: Path) -> QThreadPool:
        if is_network_or_unc_path(str(path), self._network_roots):
            return self._net_pool
        return self._pool

    def _current_generation(self) -> int:
        return self._generation

    def icon_for(self, path: Path, size: int = 128, *, enqueue: bool = True) -> QIcon:
        """Return cached thumbnail immediately, else instant Windows icon (ZERO network I/O on UI thread)."""
        key = _norm_path_key(path)
        cached = self._mem_cache.get(key)
        if cached is not None:
            self._mem_cache[key] = self._mem_cache.pop(key)  # LRU touch
            return cached
        ext = path.suffix.lower()
        if enqueue and key not in self._pending and ext in CDR_EXTENSIONS | RASTER_PREVIEW_EXTENSIONS | SVG_EXTENSIONS:
            self._pending.add(key)
            task = _ThumbnailTask(
                self._generation, self._current_generation, path, self.cache_dir, max(128, size), self._signals
            )
            self._pool_for_path(path).start(task)
        return self.win_icons.file_type_icon(ext, size=size)

    def request_thumbnail(self, path: Path, size: int = 128) -> bool:
        """Queue background thumbnail extraction if supported and not yet cached/pending."""
        key = _norm_path_key(path)
        if key in self._mem_cache or key in self._pending:
            return False
        ext = path.suffix.lower()
        if ext not in CDR_EXTENSIONS | RASTER_PREVIEW_EXTENSIONS | SVG_EXTENSIONS:
            return False
        self._pending.add(key)
        task = _ThumbnailTask(
            self._generation, self._current_generation, path, self.cache_dir, max(128, size), self._signals
        )
        self._pool_for_path(path).start(task)
        return True

    def cached_or_win_icon_pixmap(self, path: Path, max_size: QSize) -> QPixmap:
        """Non-blocking pixmap for cards: cached real preview, else instant Windows icon.

        Queues background extraction if the file supports previews and isn't cached yet.
        """
        key = _norm_path_key(path)
        cached = self._mem_cache.get(key)
        if cached is not None:
            pix = cached.pixmap(max_size)
            if not pix.isNull():
                return pix
        ext = path.suffix.lower()
        if key not in self._pending and ext in CDR_EXTENSIONS | RASTER_PREVIEW_EXTENSIONS | SVG_EXTENSIONS:
            self._pending.add(key)
            target = max(128, min(256, max(max_size.width(), max_size.height())))
            task = _ThumbnailTask(
                self._generation, self._current_generation, path, self.cache_dir, target, self._signals
            )
            self._pool_for_path(path).start(task)
        return self.win_icons.file_type_pixmap(ext, size=max(max_size.width(), max_size.height()))

    def has_cached_preview(self, path: Path) -> bool:
        """Return True only when a real image/SVG/CDR preview is cached (not a shell icon fallback)."""
        return _norm_path_key(path) in self._preview_keys

    def _store_mem_cache(self, path_str: str, icon: QIcon, *, is_real_preview: bool = False) -> None:
        norm = _norm_path_key(path_str)
        if norm in self._mem_cache:
            # Refresh LRU position
            self._mem_cache.pop(norm, None)
        elif len(self._mem_cache) >= self._MAX_MEM_CACHE:
            # Evict oldest 100 entries to keep memory strictly bounded
            for old_key in list(self._mem_cache.keys())[:100]:
                self._mem_cache.pop(old_key, None)
                self._preview_keys.discard(old_key)
        self._mem_cache[norm] = icon
        if is_real_preview:
            self._preview_keys.add(norm)
        else:
            self._preview_keys.discard(norm)

    def _on_ready(self, generation: int, path_str: str, cdr_format: str, png_bytes: bytes) -> None:
        # Always clear pending for this key, but ignore stale folder updates
        if generation != self._generation:
            return
        self._pending.discard(_norm_path_key(path_str))
        if png_bytes:
            pix = QPixmap()
            if pix.loadFromData(png_bytes, "PNG"):
                icon = QIcon(pix)
                self._store_mem_cache(path_str, icon, is_real_preview=True)
                self.thumbnail_ready.emit(path_str, cdr_format, icon)
                return
        if cdr_format:
            # No embedded preview: keep the sharp native Windows icon (e.g. CorelDRAW's icon)
            icon = self.win_icons.file_type_icon(Path(path_str).suffix.lower(), size=128)
            self._store_mem_cache(path_str, icon, is_real_preview=False)
            self.thumbnail_ready.emit(path_str, cdr_format, icon)

    def clear_pending(self) -> None:
        self._generation += 1
        self._pool.clear()
        self._net_pool.clear()
        self._pending.clear()

    def shutdown(self) -> None:
        self.clear_pending()
        self._pool.waitForDone(1500)
        self._net_pool.waitForDone(1000)
        if hasattr(self, "win_icons") and hasattr(self.win_icons, "_pool"):
            self.win_icons._pool.clear()
            self.win_icons._pool.waitForDone(1500)

    def load_preview_pixmap(self, path: Path, max_size: QSize) -> tuple[str | None, QPixmap]:
        """Synchronously load a crisp preview pixmap for the inspector box."""
        ext = path.suffix.lower()
        target = max(256, min(900, max(max_size.width(), max_size.height())))
        fmt, png = load_or_generate_thumbnail(path, self.cache_dir, size=target)
        if png:
            pix = QPixmap()
            if pix.loadFromData(png, "PNG"):
                return fmt, pix.scaled(
                    max_size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
        icon_size = min(256, max(48, min(max_size.width(), max_size.height())))
        return fmt, self.win_icons.file_type_pixmap(ext, size=icon_size)
