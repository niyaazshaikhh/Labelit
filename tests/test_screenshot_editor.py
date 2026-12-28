"""Tests for non-destructive Screenshot & Image Editor and Save Prompt clean+marked export."""

from __future__ import annotations

import io
import os
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.services.filesystem import compute_sha256
from app.services.image_render import render_annotated_qimage
from app.services.prompt_export import save_workspace_prompt_bundle
from app.ui.main_window import MainWindow


def _make_png(path: Path | None = None, size=(420, 260), color=(35, 65, 110)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    if path is not None:
        path.write_bytes(data)
    return data


def test_editor_marks_crop_undo_redo_and_export_clean_and_marked(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    img_file = lib / "sample_cover.png"
    _make_png(img_file, size=(420, 260), color=(45, 75, 120))
    orig_hash = compute_sha256(img_file)

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    ws_shot = store.add_workspace_screenshot(
        data_paths["media_dir"], _make_png(), title="Foil Shot", note="Overall shot note."
    )
    shot_path = data_paths["media_dir"] / Path(*ws_shot["record"]["image_relpath"].split("/"))
    shot_orig_hash = compute_sha256(shot_path)

    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    # Double-click screenshot opens editor large & Esc closes back to Files
    win._open_image_editor("screenshot", ws_shot["item_id"])
    assert win.is_editor_active() is True
    assert win.center_stack.currentIndex() == 4

    ed = win.shot_editor
    ed.push_undo()
    m1 = ed.new_mark_dict("rect", {"x": 30, "y": 40, "w": 120, "h": 70}, color="#FF3B30", width=3)
    m1["element_type"] = "logo"
    m1["note"] = "Keep 5mm clear around logo."
    ed._marks.append(m1)
    m2 = ed.new_mark_dict("arrow", {"x1": 220, "y1": 180, "x2": 150, "y2": 110}, color="#0078D4", width=4)
    m2["element_type"] = "foil area"
    m2["note"] = "Raised gold foil here."
    ed._marks.append(m2)
    m3 = ed.new_mark_dict("blur", {"x": 280, "y": 30, "w": 90, "h": 50}, color="#FFFFFF", width=2)
    m3["note"] = "Hide phone number."
    ed._marks.append(m3)
    m4 = ed.new_mark_dict("pointer", {"x": 90, "y": 200}, color="#22C55E", width=3)
    m4["element_type"] = "safe margin"
    m4["note"] = "8mm safe margin."
    ed._marks.append(m4)
    ed._crop = {"x": 10, "y": 10, "w": 390, "h": 230}
    ed._persist()
    ed._refresh_marks_list()
    assert [m["number_index"] for m in ed._marks] == [1, 2, 3, 4]

    # Duplicate + Copy/Paste + Delete + Undo/Redo
    ed.canvas._selected_id = m1["id"]
    ed.duplicate_selected_mark()
    assert len(ed._marks) == 5
    ed.undo()
    assert len(ed._marks) == 4
    ed.redo()
    assert len(ed._marks) == 5
    ed.delete_selected_mark()
    assert len(ed._marks) == 4

    # Verify Esc returns to Files
    win._on_escape()
    assert win.is_editor_active() is False
    assert win.center_stack.currentIndex() == 0

    # Original files MUST remain byte-for-byte untouched
    assert compute_sha256(shot_path) == shot_orig_hash
    assert compute_sha256(img_file) == orig_hash

    # Verify persistence after closing & reopening editor
    marks_loaded = store.get_image_marks("screenshot", ws_shot["item_id"])
    crop_loaded = store.get_image_crop("screenshot", ws_shot["item_id"])
    assert len(marks_loaded) == 4
    assert crop_loaded is not None and crop_loaded["w"] == 390

    # Render annotated cropped output directly
    rendered = render_annotated_qimage(shot_path, marks_loaded, crop_loaded)
    assert not rendered.isNull()
    assert rendered.width() == 390 and rendered.height() == 230

    # Verify Save Prompt exports BOTH clean & marked pictures + numbered legend matching marks
    out_dir = tmp_path / "output"
    bundle = save_workspace_prompt_bundle(
        store, data_paths["media_dir"], out_dir, bundle_name="editor-test", now_dt=datetime(2026, 12, 28, 16, 0, 0)
    )
    imgs = sorted(p.name for p in (bundle / "images").glob("*.png"))
    assert any("_clean.png" in n for n in imgs)
    assert any("_marked.png" in n for n in imgs)

    md = (bundle / "prompt.md").read_text(encoding="utf-8")
    assert "clean.png" in md and "marked.png" in md
    assert "[logo]" in md and "Keep 5mm clear around logo." in md
    assert "[foil area]" in md and "Raised gold foil here." in md
    assert "Hide phone number." in md
    assert "[safe margin]" in md and "8mm safe margin." in md

    win.close()
    app.processEvents()


def test_fullscreen_editor_autofit_enlarges_small_images_and_manual_zoom_locks(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    # Tiny 120x80 screenshot should enlarge cleanly beyond 1.0x (and even >4.0x) to fill canvas
    ws_shot = store.add_workspace_screenshot(
        data_paths["media_dir"], _make_png(size=(120, 80)), title="Tiny Cover", note="Original note"
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1200, 760)
    win.show()
    app.processEvents()

    win._open_image_editor("screenshot", ws_shot["item_id"])
    app.processEvents()
    ed = win.shot_editor
    c = ed.canvas
    # First measure auto-fit zoom with side panel open, then collapse side panel -> zoom enlarges past old 4x cap!
    assert c._auto_fit is True
    assert c._zoom > 3.5

    # Resize while auto-fit is ON (via side-panel collapse/expand inside live splitter)
    zoom_with_side = c._zoom
    ed.set_side_panel_visible(False)
    app.processEvents()
    c.fit_to_view()
    assert c._zoom > zoom_with_side
    assert c._zoom > 4.0  # enlarged past old 4x cap!

    # Manual zoom locks auto-fit OFF so resizing does NOT override user's zoom
    c.set_zoom(2.0, manual=True)
    assert c._auto_fit is False
    ed.set_side_panel_visible(True)
    app.processEvents()
    assert abs(c._zoom - 2.0) < 0.01

    # Fit button restores auto-fit
    c.fit_to_view()
    assert c._auto_fit is True
    assert abs(c._zoom - zoom_with_side) < 0.05

    # Ctrl+S menu action remains enabled in full-screen editor
    win._update_file_menu_state()
    assert win.act_save_prompt.isEnabled()

    ed.item_note_edit.setPlainText("Saved via Ctrl+S")
    ed.flush_meta()
    assert store.get_workspace_screenshot(ws_shot["item_id"])["note"] == "Saved via Ctrl+S"

    ed.close_editor()
    app.processEvents()
    assert win.left_panel.isVisible() and win.workspace.isVisible() and win.right_panel.isVisible()
    win.close()
    app.processEvents()
