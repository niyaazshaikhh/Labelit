"""CM Phase 5 tests: QuickGuideDialog copy polish, Dark/Light render & accept/reject."""

from __future__ import annotations

import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QLabel

from app.ui.guide_dialog import QuickGuideDialog
from app.ui.theme import apply_theme


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_quick_guide_copy_dark_light_and_dismiss() -> None:
    app = _app()
    for mode in ("dark_modern", "light"):
        apply_theme(app, mode)
        dlg = QuickGuideDialog()
        try:
            texts = " ".join(lbl.text() for lbl in dlg.findChildren(QLabel))
            assert "other workspaces" in texts.lower()
            assert "recent files" in texts.lower()
            assert "ctrl+click or click to open" in texts.lower()
            assert "space" in texts.lower() and "quick preview" in texts.lower()
            assert "ctrl+shift+p" in texts.lower()
            assert "ctrl+p" in texts.lower()
            assert "f5" in texts.lower()
            assert dlg.ok_btn.text() == "Got It"
            assert dlg.ok_btn.isDefault() is True

            with patch.object(dlg, "accept") as mock_accept:
                dlg.ok_btn.click()
                assert mock_accept.call_count == 1

            with patch.object(dlg, "reject") as mock_reject:
                dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
                assert mock_reject.call_count == 1
        finally:
            dlg.close()
