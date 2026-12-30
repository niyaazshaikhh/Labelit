"""Tests for Phase 6 Universal File Preview & Adapter Plugin Registry."""

from __future__ import annotations

import sys
from pathlib import Path

from app.services import file_adapters as fa
from app.services import thumbnails
from app.ui.icons import ICONS_DIR


def test_all_builtin_adapters_registered_with_valid_icons() -> None:
    available_svgs = {p.stem for p in ICONS_DIR.glob("*.svg")}
    adapters = fa.list_adapters()
    ids = {a.id for a in adapters}
    assert {
        "raster_image",
        "svg_vector",
        "corel_cdr",
        "vector_cad",
        "pdf_document",
        "code_text",
        "spreadsheet",
        "media_av",
    }.issubset(ids)

    for adp in adapters:
        assert adp.icon in available_svgs, f"Adapter {adp.id} icon {adp.icon!r} missing SVG"
        assert adp.extensions

    # Unknown extensions fall back safely to GenericFileAdapter
    generic = fa.get_adapter("report.unknownext")
    assert generic.id == "generic"
    assert generic.supports_thumbnail is False
    assert generic.editor_mode == "external"

    # Lookup works with either full path or bare extension (case-insensitive)
    assert fa.is_editable_image("C:/Art/Banner.PNG") is True
    assert fa.is_editable_image(".jpg") is True
    assert fa.is_editable_image("file.cdr") is False
    assert fa.supports_thumbnail(".cdr") is True
    assert fa.supports_thumbnail(".pdf") is True
    assert fa.supports_thumbnail(".py") is False
    assert fa.adapter_icon_name("notes.md") == "file-code"
    assert fa.adapter_icon_name("sheet.csv") == "layout-grid"
    assert fa.adapter_icon_name("clip.mp4") == "clock"


def test_code_and_csv_adapters_preview_and_llm_summary(tmp_path: Path) -> None:
    py_file = tmp_path / "demo.py"
    py_file.write_text("\n".join(f"line_{i} = {i}" for i in range(100)), encoding="utf-8")
    py_prev = fa.get_adapter(py_file).preview(py_file, max_lines=10)
    assert py_prev.kind == "text"
    assert py_prev.metadata is not None and py_prev.metadata["truncated"] is True
    assert len(py_prev.text.splitlines()) == 10
    py_sum = fa.get_adapter(py_file).llm_export_summary(py_file)
    assert "demo.py" in py_sum and "line_0 = 0" in py_sum

    csv_file = tmp_path / "data.csv"
    csv_file.write_text("name,score,status\nalpha,98,ok\nbeta,87,review\n", encoding="utf-8")
    csv_prev = fa.get_adapter(csv_file).preview(csv_file)
    assert csv_prev.kind == "table"
    assert csv_prev.rows[0] == ("name", "score", "status")
    assert len(csv_prev.rows) == 3
    csv_sum = fa.get_adapter(csv_file).llm_export_summary(csv_file)
    assert "columns: name, score, status" in csv_sum


def test_custom_adapter_plugin_registration_and_thumbnail_routing(tmp_path: Path) -> None:
    class _Demo3DAdapter(fa.FileTypeAdapter):
        id = "demo_3d_test"
        name = "3D Model"
        extensions = frozenset({".labelit3d"})
        icon = "layers"
        editor_mode = "preview"
        supports_thumbnail = True

        def thumbnail(self, path: Path, size: int = 256) -> tuple[str | None, bytes | None]:
            return "demo3d", b"\x89PNG\r\n\x1a\nDEMO"

    fa.register_adapter(_Demo3DAdapter())
    try:
        assert fa.get_adapter("part.labelit3d").id == "demo_3d_test"
        assert ".labelit3d" in fa.thumbnail_extensions()

        sample = tmp_path / "part.labelit3d"
        sample.write_bytes(b"3d-data")
        cache_dir = tmp_path / "cache"
        fmt, png = thumbnails.load_or_generate_thumbnail(sample, cache_dir, size=128)
        assert fmt == "demo3d"
        assert png == b"\x89PNG\r\n\x1a\nDEMO"
    finally:
        # Clean up test plugin registration so other tests see clean defaults
        fa._EXT_TO_ADAPTER.pop(".labelit3d", None)
        fa._ADAPTERS_BY_ID.pop("demo_3d_test", None)


def test_file_adapters_keep_heavy_libs_lazy() -> None:
    import subprocess

    # Check in a clean interpreter so sibling test modules importing PIL don't pollute sys.modules
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from app.services import file_adapters; "
            "assert 'fitz' not in sys.modules and 'PIL' not in sys.modules",
        ],
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
