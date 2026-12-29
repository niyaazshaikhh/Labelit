"""Header-based CDR format detection and multi-location thumbnail extraction.

Never infers CDR format from file year or filename: ZIP-based .cdr containers
date back to CorelDRAW X4 (2008). Detects strictly from magic bytes.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

# Ordered preference of thumbnail locations seen across CorelDRAW X4–2024+
_PREFERRED_THUMB_PATHS = (
    "previews/thumbnail.png",
    "metadata/thumbnails/thumbnail.png",
    "metadata/thumbnails/thumbnail.bmp",
    "previews/page1.png",
    "metadata/thumbnails/page1.png",
    "metadata/thumbnails/page1.bmp",
    "previews/thumbnail.bmp",
    "previews/thumbnail.jpg",
    "metadata/thumbnails/thumbnail.jpg",
)

_IMAGE_EXTS = (".png", ".bmp", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff")


def detect_cdr_format(path: Path) -> str:
    """Detect CDR container format strictly by file header bytes.

    Returns one of: 'zip_cdr', 'riff_cdr', 'unknown_cdr'.
    Read-only: never modifies the file.
    """
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
    except OSError:
        return "unknown_cdr"

    if header.startswith(ZIP_MAGICS):
        return "zip_cdr"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:11] == b"CDR":
        return "riff_cdr"
    return "unknown_cdr"


def _pick_zip_thumbnail_member(names: list[str]) -> str | None:
    lower_map = {name.replace("\\", "/").lower(): name for name in names}
    for candidate in _PREFERRED_THUMB_PATHS:
        if candidate in lower_map:
            return lower_map[candidate]

    # Fallback: any image under previews/ or metadata/thumbnails/
    candidates: list[str] = []
    for norm, orig in lower_map.items():
        if not norm.endswith(_IMAGE_EXTS):
            continue
        if norm.startswith("previews/") or norm.startswith("metadata/thumbnails/"):
            candidates.append(orig)
    if candidates:
        candidates.sort(key=lambda s: ("thumbnail" not in s.lower(), "page1" not in s.lower(), s.lower()))
        return candidates[0]

    # Last resort: any zip entry mentioning 'thumb' or 'preview' with image ext
    fallback = [
        orig
        for norm, orig in lower_map.items()
        if norm.endswith(_IMAGE_EXTS) and ("thumb" in norm or "preview" in norm)
    ]
    if fallback:
        fallback.sort(key=str.lower)
        return fallback[0]
    return None


def _validate_and_normalize_image(data: bytes, max_size: int = 512) -> bytes | None:
    """Verify image bytes decode cleanly and return normalized PNG bytes."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            img.load()
            if img.width < 1 or img.height < 1:
                return None
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.mode else "RGB")
            img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return None


def extract_cdr_thumbnail(path: Path, max_size: int = 512) -> tuple[str, bytes | None]:
    """Detect CDR format by header and extract a PNG thumbnail if embedded.

    Returns (cdr_format, png_bytes_or_None). Never modifies the source file.
    """
    fmt = detect_cdr_format(path)
    if fmt != "zip_cdr":
        return fmt, None

    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            member = _pick_zip_thumbnail_member(names)
            if not member:
                return fmt, None
            # Guard against absurdly large embedded entries
            info = zf.getinfo(member)
            if info.file_size <= 0 or info.file_size > 25 * 1024 * 1024:
                return fmt, None
            raw = zf.read(member)
            png = _validate_and_normalize_image(raw, max_size=max_size)
            if png is not None:
                return fmt, png
            # If the preferred member was corrupt, try any other preview image
            for alt in names:
                if alt == member:
                    continue
                norm = alt.replace("\\", "/").lower()
                if norm.endswith(_IMAGE_EXTS) and ("preview" in norm or "thumb" in norm):
                    try:
                        alt_info = zf.getinfo(alt)
                        if 0 < alt_info.file_size <= 25 * 1024 * 1024:
                            alt_png = _validate_and_normalize_image(zf.read(alt), max_size=max_size)
                            if alt_png is not None:
                                return fmt, alt_png
                    except Exception:
                        continue
            return fmt, None
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile, KeyError):
        return fmt, None
