"""CM Phase 3 tests: SavePromptDialog inline validation, Offline SMB vs Missing, theme colors & worker wait."""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from app.services.prompt_export import ExportCancelledError
from app.ui.save_prompt_dialog import SavePromptDialog, run_prompt_export_with_progress
from app.ui.theme import theme_colors


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _base_plan() -> dict:
    return {
        "ws_name": "Demo Workspace",
        "file_recs": [{"id": "1", "name": "a.cdr"}, {"id": "2", "name": "b.cdr"}],
        "resource_map": {"1": {"exists": True}, "2": {"exists": False}},
        "missing_files": [{"id": "2", "name": "local_missing.cdr", "path": r"C:\missing\local_missing.cdr"}],
        "offline_files": [{"id": "3", "name": "smb_offline.cdr", "kind": "offline", "path": r"W:\share\smb_offline.cdr"}],
        "shot_items": [],
        "missing_screenshots": [],
        "duplicate_names": [],
        "total_bytes": 1024,
        "total_design_bytes": 1024,
        "total_screenshot_bytes": 0,
    }


def test_inline_validation_dir_and_windows_folder_name(tmp_path: Path) -> None:
    _app()
    dlg = SavePromptDialog(_base_plan(), "valid-export", "", fixed_mode="references")
    try:
        # 1. Empty dir_edit triggers inline error + danger border without modal
        with patch.object(dlg, "accept") as mock_accept:
            dlg._on_save_clicked()
            assert mock_accept.call_count == 0
            assert dlg.dir_error_lbl.isHidden() is False
            assert "choose a folder" in dlg.dir_error_lbl.text().lower()
            assert "border:" in dlg.dir_edit.styleSheet().lower()

        # Typing clears dir error immediately
        dlg.dir_edit.setText(str(tmp_path))
        assert dlg.dir_error_lbl.isHidden() is True
        assert dlg.dir_edit.styleSheet() == ""

        # 2. Forbidden chars in name_edit
        for bad in ("bad:name", "CON", "trailing."):
            dlg.name_edit.setText(bad)
            with patch.object(dlg, "accept") as mock_accept:
                dlg._on_save_clicked()
                assert mock_accept.call_count == 0
                assert dlg.name_error_lbl.isHidden() is False
                assert "border:" in dlg.name_edit.styleSheet().lower()

        # 3. Valid name + valid dir accepts cleanly
        dlg.name_edit.setText("clean-export-01")
        assert dlg.name_error_lbl.isHidden() is True
        assert dlg.name_edit.styleSheet() == ""
        with patch.object(dlg, "accept") as mock_accept:
            dlg._on_save_clicked()
            assert mock_accept.call_count == 1
    finally:
        dlg.close()


def test_summary_separates_offline_smb_and_missing_with_theme_colors(tmp_path: Path) -> None:
    _app()
    plan = _base_plan()
    # Also test a network path inside missing_files gets classified as Offline SMB
    plan["missing_files"].append(
        {"id": "4", "name": "unc_down.cdr", "path": r"\\192.0.2.1\share\unc_down.cdr"}
    )
    dlg = SavePromptDialog(plan, "export", str(tmp_path), fixed_mode="resources")
    try:
        # Dark palette
        pal_dark = dlg.palette()
        pal_dark.setColor(QPalette.ColorRole.Window, QColor("#1F1F1F"))
        dlg.setPalette(pal_dark)
        dlg._update_summary()
        html_dark = dlg.summary_label.text()
        dc = theme_colors("dark")
        assert "Offline SMB file(s) (2)" in html_dark
        assert "Missing file(s) (1)" in html_dark
        assert "smb_offline.cdr" in html_dark
        assert "unc_down.cdr" in html_dark
        assert "local_missing.cdr" in html_dark
        assert "#e06c75" not in html_dark.lower()
        assert "#73c991" not in html_dark.lower()
        assert dc["dlg_warn_fg"].lower() in html_dark.lower()
        assert dc["dlg_danger"].lower() in html_dark.lower()

        # Light palette updates colors cleanly
        pal_light = dlg.palette()
        pal_light.setColor(QPalette.ColorRole.Window, QColor("#F4F6F9"))
        dlg.setPalette(pal_light)
        dlg._update_summary()
        html_light = dlg.summary_label.text()
        lc = theme_colors("light")
        assert lc["dlg_warn_fg"].lower() in html_light.lower()
        assert lc["dlg_danger"].lower() in html_light.lower()
    finally:
        dlg.close()


def test_smb_dir_edit_skips_sync_existence_probe() -> None:
    _app()
    with (
        patch("app.ui.save_prompt_dialog.get_network_drive_roots", return_value={"w:\\"}),
        patch.object(Path, "exists", side_effect=AssertionError("must not sync-probe SMB dir")),
        patch.object(Path, "resolve", side_effect=AssertionError("must not sync-resolve SMB dir")),
    ):
        dlg = SavePromptDialog(_base_plan(), "export", r"W:\offline\exports", fixed_mode="references")
        assert dlg.git_warn_label.isHidden() is True
        dlg.close()


def test_non_existent_local_parent_shows_non_blocking_hint(tmp_path: Path) -> None:
    _app()
    missing_nested = tmp_path / "does_not_exist_parent" / "exports"
    dlg = SavePromptDialog(_base_plan(), "export", str(missing_nested), fixed_mode="references")
    try:
        assert dlg.git_warn_label.isHidden() is False
        assert "do not exist yet" in dlg.git_warn_label.text().lower()
    finally:
        dlg.close()


def test_run_prompt_export_with_progress_cancel_and_bounded_wait(tmp_path: Path) -> None:
    _app()
    parent = QWidget()

    def fake_execute(*_args, cancel_check=None, **_kwargs):
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if cancel_check and cancel_check():
                raise ExportCancelledError("cancelled")
            time.sleep(0.01)
        raise ExportCancelledError("timeout")

    def fake_exec(self_prog):
        self_prog.canceled.emit()
        return 1

    try:
        with (
            patch("app.ui.save_prompt_dialog._build_rendered_image_cache", return_value={}),
            patch("app.ui.save_prompt_dialog.execute_workspace_prompt_plan", side_effect=fake_execute),
            patch("app.ui.dialog_base.StyledProgressDialog.exec", fake_exec),
        ):
            status, payload = run_prompt_export_with_progress(
                parent,
                _base_plan(),
                tmp_path,
                "cancel-test",
                include_resources=True,
                include_report_pdf=False,
                include_labels_jsonl=False,
            )
            assert status == "cancelled"
            assert payload is None
    finally:
        parent.close()
