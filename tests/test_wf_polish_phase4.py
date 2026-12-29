"""Tests for Workflow Canvas Polish Phase 4:
- Right-edge & bottom-edge clamping for WorkflowMentionNoteEdit._popup
- Non-trapping Tab/Shift+Tab, Tab/Enter accept when popup open, Enter newline when closed, Esc closes popup only
- ShortcutOverride isolation while mention popup is visible
- Non-blocking broken @ref styling (wavy underline) & tooltips for removed, missing, and offline targets
- close_popups() on focusOutEvent(), hideEvent(), and load_note()
- WorkflowSearchBar keyboard polish (Up/Down, Enter jump+focus, Enter on No matches stays open, Esc focus, Ctrl+F selectAll)
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QFocusEvent, QHideEvent, QKeyEvent, QTextCharFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.theme import theme_colors
from app.ui.workflow_canvas import _FileNodeItem
from app.ui.workflow_details import WorkflowMentionNoteEdit, format_wf_ref_token


def _make_window(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    f1 = lib / "front_cover.png"
    f1.write_bytes(b"synthetic-front-cover")

    data_paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(data_paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "WF Phase 4")
    store.add_workspace_file(f1, workspace_id=ws["id"])

    cfg = AppConfig(
        library_root=str(lib),
        last_folder=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(tmp_path / "output"),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
        theme="dark_modern",
        active_workspace_id=ws["id"],
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 760)
    win.show()
    QApplication.processEvents()
    win.workspace_inspector.workflow_btn.click()
    QApplication.processEvents()
    wc = win._workflow_canvas
    assert wc is not None
    return win, wc, store, f1


def test_mention_popup_clamps_right_and_bottom_edges():
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.resize(600, 420)
    host.move(100, 100)
    ed = WorkflowMentionNoteEdit(host)
    ed.setGeometry(390, 320, 200, 90)  # Near bottom-right corner of host!
    ed.set_canvas_providers(
        lambda q: [
            {"kind": "node", "id": f"n{i}", "kind_label": "Step", "icon": "pencil", "color": "#4FC1FF", "title": f"Item {i}"}
            for i in range(6)
        ]
    )
    host.show()
    ed.setFocus()
    app.processEvents()

    QTest.keyClicks(ed, "@")
    app.processEvents()
    assert ed._popup.isVisible()

    win_tl = host.mapToGlobal(QPoint(0, 0))
    pop_geo = ed._popup.geometry()
    assert pop_geo.left() >= win_tl.x()
    assert pop_geo.top() >= win_tl.y()
    assert pop_geo.right() <= win_tl.x() + host.width()
    assert pop_geo.bottom() <= win_tl.y() + host.height()
    host.close()


def test_mention_tab_enter_escape_and_shortcut_override():
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    lay = QVBoxLayout(host)
    prev_ed = QLineEdit()
    ed = WorkflowMentionNoteEdit()
    next_ed = QLineEdit()
    lay.addWidget(prev_ed)
    lay.addWidget(ed)
    lay.addWidget(next_ed)
    ed.set_canvas_providers(
        lambda q: [
            {"kind": "node", "id": "n1", "kind_label": "File", "icon": "file", "color": "#4FC1FF", "title": "cover.cdr"},
            {"kind": "node", "id": "n2", "kind_label": "Step", "icon": "pencil", "color": "#4FC1FF", "title": "Design"},
        ]
        if "x" not in q
        else []
    )
    host.show()
    ed.setFocus()
    app.processEvents()

    # Tab advances focus when popup is closed (non-trapping!)
    assert ed.tabChangesFocus() is True
    assert ed.focusNextPrevChild(True) is True

    # Normal Enter inserts a newline when popup is closed
    ed.setFocus()
    ed.setPlainText("Line 1")
    cur = ed.textCursor()
    cur.movePosition(cur.MoveOperation.End)
    ed.setTextCursor(cur)
    QTest.keyClick(ed, Qt.Key.Key_Return)
    assert "\n" in ed.toPlainText()

    # Popup open: ShortcutOverride accepts Esc/Up/Down/Enter/Tab; focusNextPrevChild returns False
    QTest.keyClicks(ed, "@")
    app.processEvents()
    assert ed._popup.isVisible()
    assert ed.focusNextPrevChild(True) is False
    for key in (Qt.Key.Key_Escape, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Tab):
        ev = QKeyEvent(QEvent.Type.ShortcutOverride, key, Qt.KeyboardModifier.NoModifier)
        ed.event(ev)
        assert ev.isAccepted()

    # Tab accepts highlighted @ suggestion
    QTest.keyClick(ed, Qt.Key.Key_Tab)
    app.processEvents()
    assert not ed._popup.isVisible()
    assert "[[wf:node:n1|cover.cdr]]" in ed.toPlainText()

    # Esc closes popup only
    QTest.keyClicks(ed, "@")
    app.processEvents()
    assert ed._popup.isVisible()
    QTest.keyClick(ed, Qt.Key.Key_Escape)
    app.processEvents()
    assert not ed._popup.isVisible()

    # Popup closes cleanly on hideEvent(), load_note(), and focusOutEvent()
    QTest.keyClicks(ed, "@")
    assert ed._popup.isVisible()
    ed.load_note("Fresh note")
    assert not ed._popup.isVisible()

    QTest.keyClicks(ed, " @")
    assert ed._popup.isVisible()
    ed.hideEvent(QHideEvent())
    assert not ed._popup.isVisible()

    QTest.keyClicks(ed, " @")
    assert ed._popup.isVisible()
    ed.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason))
    assert not ed._popup.isVisible()
    host.close()


def test_broken_ref_styles_tooltips_and_search_bar_keyboard_polish(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, _store, f1 = _make_window(tmp_path)
    try:
        wc.add_files([f1], scene_pos=QPointF(100, 120))
        fnode = next(it for it in wc._nodes_by_id.values() if isinstance(it, _FileNodeItem))
        st = wc.add_step_node("design", scene_pos=QPointF(380, 120), title="Design Step")
        assert st is not None

        # Set cached health states directly (zero sync disk/SMB probes!)
        fnode.set_health_state("missing", "Missing file on disk")
        tok_miss = format_wf_ref_token("node", fnode.node_id, fnode.title())
        tok_gone = format_wf_ref_token("node", "deleted-id-999", "Old Node")

        # Add synthetic offline node
        rec_off = _store.add_workflow_file_node(wc.workflow_id(), r"\\192.0.2.1\s\off.cdr", x=620, y=120)[0]
        off_node = _FileNodeItem(rec_off, theme_eff="dark", colors=theme_colors("dark"))
        off_node._file_path = r"\\192.0.2.1\s\off.cdr"
        off_node.set_health_state("offline", "Network path unreachable")
        wc._register_node_item(off_node)
        tok_off = format_wf_ref_token("node", off_node.node_id, off_node.title())

        wc.scene.clearSelection()
        st.setSelected(True)
        app.processEvents()
        wc.np_note_edit.load_note(f"{tok_miss} {tok_gone} {tok_off}")

        # Inspect character formats on the 3 anchor tokens
        doc = wc.np_note_edit.document()
        blk = doc.begin()
        seen_styles: dict[str, tuple[int, str]] = {}
        while blk.isValid():
            it = blk.begin()
            while not it.atEnd():
                frag = it.fragment()
                fmt = frag.charFormat()
                href = fmt.anchorHref()
                if href:
                    seen_styles[href] = (int(fmt.underlineStyle().value), fmt.toolTip())
                it += 1
            blk = blk.next()

        wave_val = int(QTextCharFormat.UnderlineStyle.WaveUnderline.value)
        assert seen_styles[f"wf-ref://node:{fnode.node_id}"][0] == wave_val
        assert "Missing" in seen_styles[f"wf-ref://node:{fnode.node_id}"][1]
        assert seen_styles["wf-ref://node:deleted-id-999"][0] == wave_val
        assert "removed" in seen_styles["wf-ref://node:deleted-id-999"][1].lower()
        assert seen_styles[f"wf-ref://node:{off_node.node_id}"][0] == wave_val
        assert "Offline" in seen_styles[f"wf-ref://node:{off_node.node_id}"][1]

        # Clicking a broken link does NOT crash
        assert wc.jump_to_item("node", "deleted-id-999") is False

        # WorkflowSearchBar keyboard polish
        wc.open_search()
        wc.search_bar.edit.setText("nonexistent_zzz")
        app.processEvents()
        # Enter on disabled "No matches" row keeps bar open & query untouched
        QTest.keyClick(wc.search_bar.edit, Qt.Key.Key_Return)
        app.processEvents()
        assert wc.search_bar.isVisible()
        assert wc.search_bar.edit.text() == "nonexistent_zzz"

        # Re-opening search bar pre-selects existing query
        wc.search_bar.close_bar()
        wc.open_search()
        app.processEvents()
        assert wc.search_bar.edit.selectedText() == "nonexistent_zzz"

        # Matching query + Enter jumps cleanly & returns focus to view
        wc.search_bar.edit.setText("Design")
        app.processEvents()
        QTest.keyClick(wc.search_bar.edit, Qt.Key.Key_Return)
        app.processEvents()
        assert st.isSelected()
        assert wc.view.hasFocus()

        # Esc closes search bar ONLY & restores focus to view (never closes canvas!)
        wc.open_search()
        QTest.keyClick(wc.search_bar.edit, Qt.Key.Key_Escape)
        app.processEvents()
        assert not wc.search_bar.isVisible()
        assert win.is_workflow_active()
        assert wc.view.hasFocus()
    finally:
        win.close()
        app.processEvents()
