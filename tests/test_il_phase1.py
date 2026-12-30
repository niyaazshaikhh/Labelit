"""IL Phase 1 tests: InspectorPane honest save, _shot_dirty fix, custom_fields undo, and theme parity."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QPushButton

from app.config import ensure_data_layout
from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.inspector_pane import InspectorPane
from app.ui.theme import theme_colors


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _tiny_png_bytes() -> bytes:
    img = QImage(16, 16, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0078D4"))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def _make_pane(tmp_path: Path) -> tuple[InspectorPane, DataStore, Path, dict]:
    _app()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    media_dir = data_paths["media_dir"]
    store = DataStore(data_paths["db_path"], tmp_path)
    thumbs = ThumbnailService(data_paths["cache_dir"])
    pane = InspectorPane(store, thumbs, media_dir=media_dir)
    sample = tmp_path / "sample.png"
    sample.write_bytes(_tiny_png_bytes())
    shot = store.add_workspace_screenshot(media_dir, _tiny_png_bytes(), title="Initial shot", note="Shot note")
    return pane, store, sample, shot


def test_flush_save_flushes_both_shot_and_file_dirty_without_early_return(tmp_path: Path) -> None:
    pane, store, sample, shot = _make_pane(tmp_path)
    try:
        pane.show_selection([sample])
        rec = store.get_file_by_path(sample)
        assert rec is not None

        # Simulate both a screenshot edit AND a file edit being pending at the same time
        pane._current_screenshot_id = shot["item_id"]
        pane.shot_title_edit.setText("Renamed shot")
        pane._shot_dirty = True

        pane.client_edit.setText("Sample Studio")
        assert pane._dirty is True

        ok = pane.flush_save()
        assert ok is True
        assert pane._shot_dirty is False
        assert pane._dirty is False

        updated_shot = store.get_workspace_screenshot(shot["item_id"])
        updated_file = store.get_file_record(rec["id"])
        assert updated_shot is not None and updated_shot["title"] == "Renamed shot"
        assert updated_file is not None and updated_file["client_brand"] == "Sample Studio"
        assert pane.shot_saved_label.text().startswith("✓ Saved ")
        assert pane.save_state_label.text().startswith("✓ Saved ")
    finally:
        pane.thumbnails.shutdown()
        store.close()


def test_honest_save_error_and_retry_for_file_and_screenshot(tmp_path: Path, caplog) -> None:
    pane, store, sample, shot = _make_pane(tmp_path)
    events: list[tuple[str, str]] = []
    pane.save_state_changed.connect(lambda st, msg: events.append((st, msg)))
    try:
        assert isinstance(pane.save_state_label, QPushButton)
        assert isinstance(pane.shot_saved_label, QPushButton)

        # 1. File save DB failure retains _dirty, logs error, shows clickable Retry pill, recovers on click
        pane.show_selection([sample])
        pane.client_edit.setText("Retry Brand")
        with patch.object(store, "save_file_labels", side_effect=RuntimeError("disk full")):
            ok = pane.flush_save()
        assert ok is False
        assert pane._dirty is True
        assert pane.save_state_label.objectName() == "statusError"
        assert pane.save_state_label.text() == "Save failed — Retry"
        assert "disk full" in pane.save_state_label.toolTip()
        assert any(st == "error" and "disk full" in msg for st, msg in events)
        assert "Failed to save file labels" in caplog.text

        # Clicking the error pill retries and persists cleanly
        pane.save_state_label.click()
        assert pane._dirty is False
        assert pane.save_state_label.objectName() == "statusSaved"
        assert pane.save_state_label.text().startswith("✓ Saved ")
        rec = store.get_file_by_path(sample)
        assert rec is not None and rec["client_brand"] == "Retry Brand"

        # 2. Screenshot save DB failure retains _shot_dirty, logs error, shows clickable Retry pill, recovers on click
        pane.show_workspace_screenshot(shot["item_id"])
        pane.shot_title_edit.setText("Retry Shot")
        with patch.object(store, "update_workspace_screenshot", side_effect=RuntimeError("db locked")):
            ok2 = pane.flush_save()
        assert ok2 is False
        assert pane._shot_dirty is True
        assert pane.shot_saved_label.objectName() == "statusError"
        assert pane.shot_saved_label.text() == "Save failed — Retry"
        assert "db locked" in pane.shot_saved_label.toolTip()
        assert "Failed to save screenshot" in caplog.text

        pane.shot_saved_label.click()
        assert pane._shot_dirty is False
        assert pane.shot_saved_label.objectName() == "statusSaved"
        assert pane.shot_saved_label.text().startswith("✓ Saved ")
        updated_shot = store.get_workspace_screenshot(shot["item_id"])
        assert updated_shot is not None and updated_shot["title"] == "Retry Shot"
    finally:
        pane.thumbnails.shutdown()
        store.close()


def test_undo_last_change_restores_custom_fields(tmp_path: Path) -> None:
    pane, store, sample, _shot = _make_pane(tmp_path)
    try:
        cf_text = store.add_custom_label_field("Paper Weight", "short_text")
        cf_multi = store.add_custom_label_field("Finishes", "multi_select", options=["Foil", "Emboss"])
        pane.reload_field_schema(reload_current=False)

        pane.show_selection([sample])
        rec = store.get_file_by_path(sample)
        assert rec is not None

        # First edit & flush
        pane.client_edit.setText("Brand A")
        pane._custom_widgets[cf_text["field_key"]][1].setText("180gsm")
        pane._custom_widgets[cf_multi["field_key"]][1]._line_edit.setText("Foil")
        assert pane.flush_save() is True

        # Second edit & flush
        pane.client_edit.setText("Brand B")
        pane._custom_widgets[cf_text["field_key"]][1].setText("240gsm")
        pane._custom_widgets[cf_multi["field_key"]][1]._line_edit.setText("Foil, Emboss")
        assert pane.flush_save() is True

        # Undo should restore BOTH built-in AND custom fields (and persist to DB)
        assert pane.undo_last_change() is True
        assert pane.client_edit.text() == "Brand A"
        assert pane._read_custom_fields()[cf_text["field_key"]] == "180gsm"
        assert pane._read_custom_fields()[cf_multi["field_key"]] == ["Foil"]

        reloaded = store.get_file_record(rec["id"])
        assert reloaded is not None
        assert reloaded["client_brand"] == "Brand A"
        assert reloaded["custom_fields"][cf_text["field_key"]] == "180gsm"
        assert reloaded["custom_fields"][cf_multi["field_key"]] == ["Foil"]
    finally:
        pane.thumbnails.shutdown()
        store.close()


def test_apply_theme_parity_and_no_hardcoded_footer_border(tmp_path: Path) -> None:
    pane, store, _sample, _shot = _make_pane(tmp_path)
    try:
        pane.apply_theme("dark")
        dark_c = theme_colors("dark")
        dark_footer = pane.footer.styleSheet().lower()
        assert dark_c["border"].lower() in dark_footer
        assert dark_c["hover_bg"].lower() in pane.more_details.toggle_btn.styleSheet().lower()

        pane.apply_theme("light")
        light_c = theme_colors("light")
        light_footer = pane.footer.styleSheet().lower()
        assert light_footer != dark_footer
        assert "#2b2b2b" not in light_footer
        assert light_c["border"].lower() in light_footer
        assert light_c["hover_bg"].lower() in pane.more_details.toggle_btn.styleSheet().lower()
        assert pane._large_overlay._eff_theme == "light"
    finally:
        pane.thumbnails.shutdown()
        store.close()


def test_switching_selection_and_screenshot_closes_popups(tmp_path: Path) -> None:
    pane, store, sample, shot = _make_pane(tmp_path)
    try:
        with (
            patch.object(pane.note_edit, "close_popups") as mock_note_close,
            patch.object(pane.shot_note_edit, "close_popups") as mock_shot_close,
            patch.object(pane._chip_hover, "hide") as mock_hover_hide,
        ):
            pane.show_selection([sample])
            c1_note = mock_note_close.call_count
            c1_shot = mock_shot_close.call_count
            c1_hover = mock_hover_hide.call_count
            assert c1_note >= 1 and c1_shot >= 1 and c1_hover >= 1

            pane.show_workspace_screenshot(shot["item_id"])
            c2_note = mock_note_close.call_count
            c2_shot = mock_shot_close.call_count
            c2_hover = mock_hover_hide.call_count
            assert c2_note > c1_note and c2_shot > c1_shot and c2_hover > c1_hover

            pane.show_selection([])
            assert mock_note_close.call_count > c2_note
            assert mock_shot_close.call_count > c2_shot
            assert mock_hover_hide.call_count > c2_hover
    finally:
        pane.thumbnails.shutdown()
        store.close()
