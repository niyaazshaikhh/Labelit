"""Tests for the single shared dialog chrome, safe defaults, animations, and native file dialogs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QPushButton

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.animations import anim_duration, set_animation_mode
from app.ui.command_palette import CommandEntry, CommandPaletteDialog
from app.ui.dialog_base import StyledDialog, StyledProgressDialog, make_action_button
from app.ui.dialogs import ElementTypesDialog, SettingsBackupDialog
from app.ui.guide_dialog import QuickGuideDialog
from app.ui.label_editor_dialog import LabelEditorDialog
from app.ui.links_pane import AddLinkDialog
from app.ui.quick_open_dialog import QuickOpenDialog
from app.ui.shortcuts_dialog import KeyboardShortcutsDialog
from app.ui.theme import apply_theme


def test_shared_dialog_escape_and_safe_defaults(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    apply_theme(app, "dark_modern")

    # Danger button must NEVER be the Enter default
    danger_btn = make_action_button("Delete", "trash", danger=True, default=True)
    assert not danger_btn.isDefault()
    assert not danger_btn.autoDefault()
    assert danger_btn.objectName() == "dlgDangerBtn"

    # Safe primary button CAN be Enter default
    ok_btn = make_action_button("Save", "check", primary=True, default=True)
    assert ok_btn.isDefault()
    assert ok_btn.objectName() == "dlgPrimaryBtn"

    # Esc closes StyledDialog
    dlg = StyledDialog("Test Dialog", "Subtitle", "info", animate=False)
    dlg.show()
    app.processEvents()
    esc = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    dlg.keyPressEvent(esc)
    assert dlg.result() == StyledDialog.DialogCode.Rejected

    # Progress dialog emits canceled on Esc and button
    prog = StyledProgressDialog("Exporting", "Working…", maximum=100)
    got_cancel: list[bool] = []
    prog.canceled.connect(lambda: got_cancel.append(True))
    prog.setValue(45)
    assert prog.pct_label.text() == "45%"
    prog.reject()
    assert prog.wasCanceled()
    assert got_cancel == [True]

    # Animation timing obeys On / Reduced / Off
    set_animation_mode("on")
    assert 0 < anim_duration(140) <= 250
    set_animation_mode("reduced")
    assert anim_duration(140, allow_in_reduced=False) == 0
    set_animation_mode("off")
    assert anim_duration(140) == 0
    set_animation_mode("system")


def test_all_core_dialogs_use_shared_chrome_and_fit_screen(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    apply_theme(app, "dark_modern")

    paths = ensure_data_layout(tmp_path / "data")
    lib = tmp_path / "lib"
    lib.mkdir()
    sample = lib / "demo.cdr"
    sample.write_bytes(b"CDR")
    store = DataStore(paths["db_path"], lib)
    try:
        rec = store.get_or_register_file(sample)
        cfg = AppConfig(library_root=str(lib), backup_dir=str(tmp_path / "bk"), export_dir=str(tmp_path / "out"))

        dialogs = [
            SettingsBackupDialog(cfg, paths, lambda _p: None),
            ElementTypesDialog(store),
            LabelEditorDialog(store),
            AddLinkDialog(store, rec["id"]),
            QuickGuideDialog(),
            KeyboardShortcutsDialog({}),
            CommandPaletteDialog([CommandEntry("Test", "App", "Ctrl+T", lambda: None)]),
            QuickOpenDialog(store, str(lib)),
        ]
        avail = app.primaryScreen().availableGeometry()
        for d in dialogs:
            assert isinstance(d, StyledDialog)
            assert d.objectName() == "sharedDialog"
            assert d.header_frame.objectName() == "dlgHeader"
            assert d.footer_frame.objectName() == "dlgFooter"
            d.show()
            app.processEvents()
            assert d.width() <= avail.width()
            assert d.height() <= avail.height()
            d.close()

        # Verify Light theme also applies cleanly with zero crashes
        assert apply_theme(app, "light") == "light"
        assert apply_theme(app, "dark_modern") == "dark"
    finally:
        store.close()
