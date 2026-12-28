"""Tests for header-based CDR format detection and multi-location thumbnail extraction."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from PIL import Image

from app.services.cdr_format import detect_cdr_format, extract_cdr_thumbnail
from app.services.filesystem import compute_sha256


def _make_image_bytes(fmt: str = "PNG", color: tuple[int, int, int] = (20, 140, 90)) -> bytes:
    img = Image.new("RGB", (64, 48), color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _make_zip_cdr(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", b"application/x-vnd.corel.draw.document+zip")
        for name, data in entries.items():
            zf.writestr(name, data)


def test_zip_cdr_standard_thumbnail_and_hash_unchanged(tmp_path: Path) -> None:
    cdr = tmp_path / "modern_cover.cdr"
    _make_zip_cdr(cdr, {"previews/thumbnail.png": _make_image_bytes("PNG")})
    before = compute_sha256(cdr)

    fmt, png = extract_cdr_thumbnail(cdr)

    assert fmt == "zip_cdr"
    assert png is not None
    with Image.open(io.BytesIO(png)) as img:
        assert img.width == 64 and img.height == 48
    assert compute_sha256(cdr) == before


def test_zip_cdr_alternate_bmp_location(tmp_path: Path) -> None:
    cdr = tmp_path / "x5_style.cdr"
    _make_zip_cdr(cdr, {"metadata/thumbnails/thumbnail.bmp": _make_image_bytes("BMP", (200, 60, 40))})

    fmt, png = extract_cdr_thumbnail(cdr)

    assert fmt == "zip_cdr"
    assert png is not None


def test_zip_cdr_case_insensitive_page1_fallback(tmp_path: Path) -> None:
    cdr = tmp_path / "alt_case.cdr"
    _make_zip_cdr(cdr, {"Previews/Page1.PNG": _make_image_bytes("PNG", (10, 80, 180))})

    fmt, png = extract_cdr_thumbnail(cdr)

    assert fmt == "zip_cdr"
    assert png is not None


def test_zip_cdr_without_thumbnail_returns_none(tmp_path: Path) -> None:
    cdr = tmp_path / "no_thumb.cdr"
    _make_zip_cdr(cdr, {"content/root.dat": b"dummy"})

    fmt, png = extract_cdr_thumbnail(cdr)

    assert fmt == "zip_cdr"
    assert png is None


def test_riff_cdr_detected_by_header_not_year(tmp_path: Path) -> None:
    cdr = tmp_path / "legacy_2026_name.cdr"
    # Synthetic RIFF CDR header
    cdr.write_bytes(b"RIFF\x24\x00\x00\x00CDRF" + b"\x00" * 32)
    before = compute_sha256(cdr)

    assert detect_cdr_format(cdr) == "riff_cdr"
    fmt, png = extract_cdr_thumbnail(cdr)
    assert fmt == "riff_cdr"
    assert png is None
    assert compute_sha256(cdr) == before


def test_corrupt_or_unknown_cdr(tmp_path: Path) -> None:
    cdr = tmp_path / "garbage.cdr"
    cdr.write_bytes(b"NOT A CDR FILE")

    fmt, png = extract_cdr_thumbnail(cdr)
    assert fmt == "unknown_cdr"
    assert png is None
