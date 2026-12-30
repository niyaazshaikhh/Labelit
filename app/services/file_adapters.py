"""Plugin-ready FileTypeAdapter registry for previews, thumbnails, icons, and LLM summaries.

Adding support for a new file type takes one small ``FileTypeAdapter`` subclass
registered via ``register_adapter()`` — zero edits to ``explorer_pane.py`` or
``main_window.py``. Heavy optional libraries (``fitz``, ``PIL``) remain strictly
lazy and are only imported inside adapter methods when actually invoked.
"""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.filesystem import (
    CDR_EXTENSIONS,
    PDF_EXTENSIONS,
    RASTER_PREVIEW_EXTENSIONS,
    SVG_EXTENSIONS,
    format_size,
    open_in_coreldraw,
    open_in_default_app,
)

# ---------------------------------------------------------------------------
# Adapter Base & Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PreviewData:
    """Compact preview payload returned by ``FileTypeAdapter.preview()``."""

    kind: str  # "image" | "text" | "table" | "document" | "media" | "none"
    summary: str = ""
    text: str = ""
    rows: tuple[tuple[str, ...], ...] = ()
    metadata: dict[str, Any] | None = None


class FileTypeAdapter:
    """Base contract for domain-agnostic file type adapters."""

    id: str = "generic"
    name: str = "Generic File"
    extensions: frozenset[str] = frozenset()
    icon: str = "file"
    editor_mode: str = "external"  # "image" | "preview" | "text" | "document" | "table" | "media" | "external"
    supports_thumbnail: bool = False

    def thumbnail(self, path: Path, size: int = 256) -> tuple[str | None, bytes | None]:
        """Return ``(format_hint_or_None, png_bytes_or_None)`` strictly read-only."""
        return None, None

    def preview(self, path: Path, *, max_lines: int = 80, max_bytes: int = 32_768) -> PreviewData:
        """Return a fast, bounded, read-only preview payload."""
        size_txt = _safe_size_label(path)
        return PreviewData(kind="none", summary=f"{self.name} · {size_txt}")

    def open_external(self, path: Path) -> tuple[bool, str]:
        """Open the file with the preferred external application."""
        return open_in_default_app(path)

    def llm_export_summary(self, path: Path, *, max_chars: int = 600) -> str:
        """Return a concise, zero-fluff LLM-readable summary of the file."""
        return f"{path.name} ({self.name}, {_safe_size_label(path)})"


def _safe_size_label(path: Path) -> str:
    try:
        return format_size(os.stat(path).st_size)
    except OSError:
        return "size unavailable"


# ---------------------------------------------------------------------------
# Built-in Adapters
# ---------------------------------------------------------------------------


class RasterImageAdapter(FileTypeAdapter):
    id = "raster_image"
    name = "Image"
    extensions = frozenset(RASTER_PREVIEW_EXTENSIONS)
    icon = "file-image"
    editor_mode = "image"
    supports_thumbnail = True

    def thumbnail(self, path: Path, size: int = 256) -> tuple[str | None, bytes | None]:
        from app.services.thumbnails import _render_raster_bytes

        return None, _render_raster_bytes(path, size)

    def preview(self, path: Path, *, max_lines: int = 80, max_bytes: int = 32_768) -> PreviewData:
        return PreviewData(kind="image", summary=f"Image · {_safe_size_label(path)}")


class SvgVectorAdapter(FileTypeAdapter):
    id = "svg_vector"
    name = "SVG Vector"
    extensions = frozenset(SVG_EXTENSIONS)
    icon = "pen-tool"
    editor_mode = "preview"
    supports_thumbnail = True

    def thumbnail(self, path: Path, size: int = 256) -> tuple[str | None, bytes | None]:
        from app.services.thumbnails import _render_svg_bytes

        return None, _render_svg_bytes(path, size)

    def preview(self, path: Path, *, max_lines: int = 80, max_bytes: int = 32_768) -> PreviewData:
        return PreviewData(kind="image", summary=f"SVG Vector · {_safe_size_label(path)}")


class CorelVectorAdapter(FileTypeAdapter):
    id = "corel_cdr"
    name = "CorelDRAW"
    extensions = frozenset(CDR_EXTENSIONS)
    icon = "palette"
    editor_mode = "external"
    supports_thumbnail = True

    def thumbnail(self, path: Path, size: int = 256) -> tuple[str | None, bytes | None]:
        from app.services.cdr_format import extract_cdr_thumbnail

        return extract_cdr_thumbnail(path, max_size=size)

    def open_external(self, path: Path) -> tuple[bool, str]:
        ok, msg = open_in_coreldraw(path)
        if ok:
            return ok, msg
        return open_in_default_app(path)

    def preview(self, path: Path, *, max_lines: int = 80, max_bytes: int = 32_768) -> PreviewData:
        return PreviewData(kind="image", summary=f"CorelDRAW · {_safe_size_label(path)}")


class VectorCadAdapter(FileTypeAdapter):
    id = "vector_cad"
    name = "Vector / CAD"
    extensions = frozenset({".ai", ".eps", ".psd", ".dxf"})
    icon = "layers"
    editor_mode = "external"
    supports_thumbnail = False


class PdfDocumentAdapter(FileTypeAdapter):
    id = "pdf_document"
    name = "PDF Document"
    extensions = frozenset(PDF_EXTENSIONS)
    icon = "book-open"
    editor_mode = "document"
    supports_thumbnail = True

    def thumbnail(self, path: Path, size: int = 256) -> tuple[str | None, bytes | None]:
        # Strictly lazy fitz (PyMuPDF) import — gracefully returns None if unavailable
        try:
            import fitz  # type: ignore[import-not-found]
        except Exception:
            return None, None
        try:
            with fitz.open(str(path)) as doc:
                if doc.page_count < 1:
                    return None, None
                page = doc[0]
                rect = page.rect
                denom = max(rect.width, rect.height, 1.0)
                scale = max(0.2, min(4.0, float(size) / denom))
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                return None, pix.tobytes("png")
        except Exception:
            return None, None

    def preview(self, path: Path, *, max_lines: int = 80, max_bytes: int = 32_768) -> PreviewData:
        page_count: int | None = None
        try:
            import fitz  # type: ignore[import-not-found]

            with fitz.open(str(path)) as doc:
                page_count = doc.page_count
        except Exception:
            pass
        meta = {"page_count": page_count} if page_count is not None else None
        extra = f" · {page_count} page(s)" if page_count is not None else ""
        return PreviewData(kind="document", summary=f"PDF{extra} · {_safe_size_label(path)}", metadata=meta)


class CodeTextAdapter(FileTypeAdapter):
    id = "code_text"
    name = "Code / Text"
    extensions = frozenset(
        {
            ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml", ".toml",
            ".md", ".txt", ".sql", ".html", ".css", ".xml", ".ini", ".cfg", ".log",
            ".sh", ".ps1",
        }
    )
    icon = "file-code"
    editor_mode = "text"
    supports_thumbnail = False

    def preview(self, path: Path, *, max_lines: int = 80, max_bytes: int = 32_768) -> PreviewData:
        try:
            with path.open("rb") as fh:
                chunk = fh.read(max_bytes)
            text = chunk.decode("utf-8", errors="replace")
            lines = text.splitlines()
            clipped = "\n".join(lines[:max_lines])
            return PreviewData(
                kind="text",
                summary=f"{len(lines)} lines · {_safe_size_label(path)}",
                text=clipped,
                metadata={"lines_previewed": min(len(lines), max_lines), "truncated": len(lines) > max_lines},
            )
        except OSError:
            return PreviewData(kind="text", summary=f"Unreadable text file · {_safe_size_label(path)}")

    def llm_export_summary(self, path: Path, *, max_chars: int = 600) -> str:
        prev = self.preview(path, max_lines=20, max_bytes=4096)
        head = prev.text[:max_chars].strip()
        if not head:
            return super().llm_export_summary(path)
        return f"{path.name} ({prev.summary})\n{head}"


class SpreadsheetAdapter(FileTypeAdapter):
    id = "spreadsheet"
    name = "Spreadsheet"
    extensions = frozenset({".csv", ".tsv", ".xlsx", ".xls"})
    icon = "layout-grid"
    editor_mode = "table"
    supports_thumbnail = False

    def preview(self, path: Path, *, max_lines: int = 25, max_bytes: int = 32_768) -> PreviewData:
        ext = path.suffix.lower()
        if ext in (".csv", ".tsv"):
            delim = "\t" if ext == ".tsv" else ","
            rows: list[tuple[str, ...]] = []
            try:
                with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    reader = csv.reader(fh, delimiter=delim)
                    for idx, row in enumerate(reader):
                        rows.append(tuple(row))
                        if idx + 1 >= max_lines:
                            break
                return PreviewData(
                    kind="table",
                    summary=f"{len(rows)} row(s) shown · {_safe_size_label(path)}",
                    rows=tuple(rows),
                    metadata={"columns": len(rows[0]) if rows else 0},
                )
            except OSError:
                pass
        return PreviewData(kind="table", summary=f"Spreadsheet · {_safe_size_label(path)}")

    def llm_export_summary(self, path: Path, *, max_chars: int = 600) -> str:
        prev = self.preview(path, max_lines=6)
        if prev.rows:
            headers = ", ".join(prev.rows[0])
            return f"{path.name} ({prev.summary}; columns: {headers})"[:max_chars]
        return super().llm_export_summary(path)


class MediaAdapter(FileTypeAdapter):
    id = "media_av"
    name = "Audio / Video"
    extensions = frozenset(
        {".mp4", ".mov", ".mkv", ".webm", ".avi", ".mp3", ".wav", ".flac", ".m4a", ".ogg"}
    )
    icon = "clock"
    editor_mode = "media"
    supports_thumbnail = False


_GENERIC_ADAPTER = FileTypeAdapter()
_ADAPTERS_BY_ID: dict[str, FileTypeAdapter] = {}
_EXT_TO_ADAPTER: dict[str, FileTypeAdapter] = {}


def register_adapter(adapter: FileTypeAdapter) -> None:
    """Register or override a ``FileTypeAdapter`` for all of its extensions."""
    _ADAPTERS_BY_ID[adapter.id] = adapter
    for ext in adapter.extensions:
        norm = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        _EXT_TO_ADAPTER[norm] = adapter


def _ext_of(path_or_ext: str | Path) -> str:
    raw = str(path_or_ext).strip().lower()
    if raw.startswith(".") and ("/" not in raw and "\\" not in raw):
        return raw
    return Path(raw).suffix.lower()


def get_adapter(path_or_ext: str | Path) -> FileTypeAdapter:
    """Return the registered adapter for a path or extension, else ``GenericFileAdapter``."""
    return _EXT_TO_ADAPTER.get(_ext_of(path_or_ext), _GENERIC_ADAPTER)


def list_adapters() -> list[FileTypeAdapter]:
    return list(_ADAPTERS_BY_ID.values())


def thumbnail_extensions() -> frozenset[str]:
    return frozenset(ext for ext, adp in _EXT_TO_ADAPTER.items() if adp.supports_thumbnail)


def image_editor_extensions() -> frozenset[str]:
    return frozenset(ext for ext, adp in _EXT_TO_ADAPTER.items() if adp.editor_mode == "image")


def supports_thumbnail(path_or_ext: str | Path) -> bool:
    return get_adapter(path_or_ext).supports_thumbnail


def is_editable_image(path_or_ext: str | Path) -> bool:
    return get_adapter(path_or_ext).editor_mode == "image"


def adapter_icon_name(path_or_ext: str | Path) -> str:
    return get_adapter(path_or_ext).icon


# Register built-in adapters once at module import (zero heavy dependencies loaded)
for _adp in (
    RasterImageAdapter(),
    SvgVectorAdapter(),
    CorelVectorAdapter(),
    VectorCadAdapter(),
    PdfDocumentAdapter(),
    CodeTextAdapter(),
    SpreadsheetAdapter(),
    MediaAdapter(),
):
    register_adapter(_adp)
