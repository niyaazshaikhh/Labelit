"""Tests for Workspace-owned right panel, @ mentions, card note badges, and Save Prompt order."""

from __future__ import annotations

import io
import os
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.mentions import format_ref_token
from app.db.store import DataStore
from app.services.prompt_export import save_workspace_prompt_bundle_detailed
from app.ui.main_window import MainWindow


def _png_bytes(color=(30, 120, 210)) -> bytes:
    img = Image.new("RGB", (80, 60), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_right_panel_belongs_to_workspace_not_selected_item(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "front.cdr"
    f2 = lib / "back.cdr"
    f1.write_bytes(b"front-data")
    f2.write_bytes(b"back-data")

    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    r1 = store.get_or_register_file(f1, compute_hash=True)
    store.save_file_labels(r1["id"], status="done", note="Keep foil offset 2mm.")
    store.add_workspace_file(f1)
    store.add_workspace_file(f2)
    shot = store.add_workspace_screenshot(
        data_paths["media_dir"], _png_bytes(), title="Collar Shot", note="Check stitch."
    )
    store.replace_image_state(
        "screenshot",
        shot["item_id"],
        [
            {
                "kind": "pointer",
                "geometry": {"x": 20, "y": 20},
                "style": {"color": "#FF3B30", "width": 3},
                "element_type": "logo",
                "note": "Logo center",
                "number_index": 1,
            }
        ],
        None,
    )

    ws1_id = store.get_active_workspace_id()
    ws2 = store.create_workspace("Second Set", is_temp=False, activate=False)
    store.save_workspace_labels(ws2["id"], note="Second workspace instructions.", client_brand="Beta")

    win = MainWindow(cfg, data_paths, store)
    win.show()
    app.processEvents()

    try:
        # Visible right panel hosts WorkspaceInspectorPane (NOT InspectorPane)
        assert win.workspace_inspector.isVisible()
        assert win.workspace_inspector.save_prompt_btn.isVisible()

        # Enter Workspace 1 title, note (with @ ref), and brand
        win.workspace_inspector.title_edit.setText("Summer Collection")
        win.workspace_inspector.client_edit.setText("Demo Studio")
        win.workspace_inspector.note_edit.set_canonical_note(
            f"Overall brief referencing {format_ref_token(r1['id'], 'front.cdr')} "
            f"and {format_ref_token(shot['item_id'], 'Collar Shot')}."
        )
        win.workspace_inspector._dirty = True
        win.workspace_inspector.flush_save()
        app.processEvents()

        # Clicking files in Explorer or Workspace cards MUST NOT change right panel!
        win._on_selection_changed([f1])
        win._on_workspace_item_selected("file", r1["id"])
        win._on_workspace_item_selected("screenshot", shot["item_id"])
        app.processEvents()
        assert win.workspace_inspector.title_edit.text() == "Summer Collection"
        assert win.workspace_inspector.client_edit.text() == "Demo Studio"
        assert "@front.cdr" in win.workspace_inspector.note_edit.toPlainText()

        # Typing @ in workspace note opens autocomplete listing items in THIS workspace
        ne = win.workspace_inspector.note_edit
        ne.setFocus()
        ne.moveCursor(ne.textCursor().MoveOperation.End)
        app.sendEvent(ne, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_At, Qt.KeyboardModifier.ShiftModifier, "@"))
        app.processEvents()
        assert ne._popup.isVisible()
        assert ne._popup.count() == 3  # front.cdr, back.cdr, Collar Shot
        ne._popup.hide()

        # Existing item notes & screenshot marks remain completely intact!
        assert store.get_file_record(r1["id"])["note"] == "Keep foil offset 2mm."
        assert store.get_workspace_screenshot(shot["item_id"])["note"] == "Check stitch."
        assert len(store.get_image_marks("screenshot", shot["item_id"])) == 1

        # Small note icon shown ONLY on cards that have a note (front.cdr & Collar Shot, NOT back.cdr)
        cards = [
            win.workspace.cards_layout.itemAt(i).widget()
            for i in range(win.workspace.cards_layout.count())
        ]
        by_type_id = {(c.item_type, c.item_id): c for c in cards if hasattr(c, "item_type")}
        assert by_type_id[("file", r1["id"])].note_icon is not None
        assert by_type_id[("screenshot", shot["item_id"])].note_icon is not None
        r2 = store.get_file_by_path(f2)
        assert by_type_id[("file", r2["id"])].note_icon is None

        # Switching workspace DOES update the right panel
        win.workspace.switch_workspace(ws2["id"])
        app.processEvents()
        assert win.workspace_inspector.title_edit.text() == "Second Set"
        assert win.workspace_inspector.client_edit.text() == "Beta"
        assert "Second workspace instructions." in win.workspace_inspector.note_edit.toPlainText()

        # Save Prompt for ws1 writes Workspace note & labels FIRST, then each item with its note & marks
        res = save_workspace_prompt_bundle_detailed(
            store,
            data_paths["media_dir"],
            tmp_path / "output",
            workspace_id=ws1_id,
            bundle_name="ws-order-check",
            include_resources=False,
            now_dt=datetime(2026, 12, 28, 19, 0, 0),
        )
        md = res.prompt_path.read_text(encoding="utf-8")
        idx_ws = md.index("## Workspace Notes & Labels")
        idx_files = md.index("## Workspace Files")
        idx_shots = md.index("## Screenshots")
        assert idx_ws < idx_files < idx_shots
        assert "Demo Studio" in md[idx_ws:idx_files]
        assert "Overall brief referencing" in md[idx_ws:idx_files]
        assert "Keep foil offset 2mm." in md[idx_files:idx_shots]
        assert "Check stitch." in md[idx_shots:]
        assert "Logo center" in md[idx_shots:]
    finally:
        win.close()
        app.processEvents()
