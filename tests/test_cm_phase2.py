"""CM Phase 2 tests: KeyboardShortcutsDialog Enter safety, empty state, conflicts & theme colors."""

from __future__ import annotations

import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPalette
from PySide6.QtWidgets import QApplication

from app.ui.shortcuts import DEFAULT_SHORTCUTS
from app.ui.shortcuts_dialog import KeyboardShortcutsDialog
from app.ui.theme import theme_colors


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_search_edit_enter_and_down_focus_table_without_closing() -> None:
    _app()
    dlg = KeyboardShortcutsDialog({})
    try:
        assert dlg.save_btn.isDefault() is False
        assert dlg.save_btn.autoDefault() is False

        with patch.object(dlg, "accept", side_effect=AssertionError("Enter must not accept/close")):
            ent = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
            assert dlg.eventFilter(dlg.search_edit, ent) is True
            assert dlg.table.currentRow() == 0

            dlg.table.setCurrentCell(-1, -1)
            dn = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier)
            assert dlg.eventFilter(dlg.search_edit, dn) is True
            assert dlg.table.currentRow() == 0
    finally:
        dlg.close()


def test_selection_aware_buttons_empty_state_and_match_count() -> None:
    _app()
    dlg = KeyboardShortcutsDialog({})
    try:
        assert dlg.count_label.text() == f"{len(DEFAULT_SHORTCUTS)} shortcuts"
        dlg.table.setCurrentCell(-1, -1)
        assert dlg.clear_btn.isEnabled() is False
        assert dlg.reset_one_btn.isEnabled() is False

        dlg.table.setCurrentCell(0, 0)
        assert dlg.clear_btn.isEnabled() is True
        assert dlg.reset_one_btn.isEnabled() is True

        # Empty query result shows single spanned non-selectable row & disables row buttons
        dlg.search_edit.setText("zzzz_no_such_shortcut")
        assert dlg.count_label.text() == "0 matching"
        assert dlg.table.rowCount() == 1
        assert dlg.table.columnSpan(0, 0) == 4
        empty_it = dlg.table.item(0, 0)
        assert empty_it.text() == "No matching shortcuts"
        assert empty_it.flags() == Qt.ItemFlag.NoItemFlags
        assert dlg._selected_action_id() is None
        assert dlg.clear_btn.isEnabled() is False
        assert dlg.reset_one_btn.isEnabled() is False
    finally:
        dlg.close()


def test_save_shortcuts_conflict_confirmation_and_clean_accept() -> None:
    _app()
    # Clean shortcuts accept immediately without prompt
    clean = KeyboardShortcutsDialog({})
    try:
        with (
            patch("app.ui.shortcuts_dialog.ask_confirm", side_effect=AssertionError("no prompt expected")),
            patch.object(clean, "accept") as mock_accept,
        ):
            clean._on_save_clicked()
            assert mock_accept.call_count == 1
    finally:
        clean.close()

    # Force a real conflict between two same-scope shortcuts
    a = DEFAULT_SHORTCUTS[0]
    b = next(s for s in DEFAULT_SHORTCUTS[1:] if s.scope == a.scope)
    conflicted = KeyboardShortcutsDialog({b.action_id: a.default_key})
    try:
        assert len(conflicted._conflicts) >= 2
        assert conflicted.conflict_banner.isHidden() is False

        # Go Back keeps dialog open
        with (
            patch("app.ui.shortcuts_dialog.ask_confirm", return_value=False) as mock_ask,
            patch.object(conflicted, "accept") as mock_accept,
        ):
            conflicted._on_save_clicked()
            assert mock_ask.call_count == 1
            assert mock_accept.call_count == 0

        # Save Anyway accepts
        with (
            patch("app.ui.shortcuts_dialog.ask_confirm", return_value=True) as mock_ask,
            patch.object(conflicted, "accept") as mock_accept,
        ):
            conflicted._on_save_clicked()
            assert mock_ask.call_count == 1
            assert mock_accept.call_count == 1
    finally:
        conflicted.close()


def test_theme_aware_conflict_custom_and_default_colors() -> None:
    _app()
    a = DEFAULT_SHORTCUTS[0]
    b = next(s for s in DEFAULT_SHORTCUTS[1:] if s.scope == a.scope)
    c_def = next(s for s in DEFAULT_SHORTCUTS if s.action_id not in (a.action_id, b.action_id))
    c_cust = next(
        s
        for s in DEFAULT_SHORTCUTS
        if s.action_id not in (a.action_id, b.action_id, c_def.action_id)
    )
    dlg = KeyboardShortcutsDialog({b.action_id: a.default_key, c_cust.action_id: "Ctrl+Alt+Shift+9"})
    try:
        row_by_id = {s.action_id: i for i, s in enumerate(dlg._visible_defs)}

        # Dark palette
        pal_dark = dlg.palette()
        pal_dark.setColor(QPalette.ColorRole.Window, QColor("#1F1F1F"))
        dlg.setPalette(pal_dark)
        dlg._refresh_conflict_status()
        dc = theme_colors("dark")
        assert dlg.table.item(row_by_id[a.action_id], 3).foreground().color().name().lower() == dc["dlg_danger"].lower()
        assert dlg.table.item(row_by_id[c_cust.action_id], 3).foreground().color().name().lower() == dc["link_fg"].lower()
        assert dlg.table.item(row_by_id[c_def.action_id], 3).foreground().color().name().lower() == dc["muted"].lower()

        # Light palette
        pal_light = dlg.palette()
        pal_light.setColor(QPalette.ColorRole.Window, QColor("#F4F6F9"))
        dlg.setPalette(pal_light)
        dlg._refresh_conflict_status()
        lc = theme_colors("light")
        assert dlg.table.item(row_by_id[a.action_id], 3).foreground().color().name().lower() == lc["dlg_danger"].lower()
        assert dlg.table.item(row_by_id[c_cust.action_id], 3).foreground().color().name().lower() == lc["link_fg"].lower()
        assert dlg.table.item(row_by_id[c_def.action_id], 3).foreground().color().name().lower() == lc["muted"].lower()
        assert dc["dlg_danger"].lower() != lc["dlg_danger"].lower()
        assert dc["link_fg"].lower() != lc["link_fg"].lower()
    finally:
        dlg.close()
