"""Tests for AppEventBus live sync, Explorer QFileSystemWatcher, icons-first polish, and PLAN rules."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow


def _pump_until(app: QApplication, pred, timeout_s: float = 3.5) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.03)
    return bool(pred())


def test_explorer_watcher_auto_syncs_external_create_rename_delete(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    initial = lib / "first.cdr"
    initial.write_bytes(b"RIFF1")

    paths = ensure_data_layout(tmp_path / "data")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "bk"),
        export_dir=str(tmp_path / "out"),
        last_folder=str(lib),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    win = MainWindow(cfg, paths, store)
    try:
        win.show()
        win.explorer.navigate_to(lib)
        app.processEvents()
        assert str(initial) in win.explorer._row_by_path

        # External create in Windows Explorer (no manual Refresh!)
        created = lib / "added_externally.cdr"
        created.write_bytes(b"RIFF2")
        assert _pump_until(app, lambda: str(created) in win.explorer._row_by_path, timeout_s=3.5)

        # External rename in Windows Explorer (no manual Refresh!)
        renamed = lib / "renamed_externally.cdr"
        created.rename(renamed)
        assert _pump_until(
            app,
            lambda: str(renamed) in win.explorer._row_by_path and str(created) not in win.explorer._row_by_path,
            timeout_s=3.5,
        )

        # External delete in Windows Explorer (no manual Refresh!)
        renamed.unlink()
        assert _pump_until(app, lambda: str(renamed) not in win.explorer._row_by_path, timeout_s=3.5)
    finally:
        win.close()


def test_event_bus_keeps_views_in_sync_and_icons_first_applied(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    f1 = lib / "cover_demo.cdr"
    f1.write_bytes(b"RIFF")

    paths = ensure_data_layout(tmp_path / "data")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "bk"),
        export_dir=str(tmp_path / "out"),
        last_folder=str(lib),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    rec = store.get_or_register_file(f1)
    grp = store.create_group("Summer Cover Job", kind="job")
    store.add_files_to_group(grp["id"], [f1], step_role="design")

    win = MainWindow(cfg, paths, store)
    try:
        # PLAN.md documents both standing rules
        plan_text = (Path(__file__).resolve().parents[1] / "docs" / "PLAN.md").read_text(encoding="utf-8")
        assert "ICONS FIRST" in plan_text
        assert "ALWAYS IN SYNC" in plan_text

        # Icons-first: Jobs list uses icon (no '[Job]' prefix), Links uses 'Add to Job' + icon, Search concise
        win.bus.jobs_changed.emit()
        app.processEvents()
        it0 = win.groups_list.list_widget.item(0)
        assert it0 is not None
        assert not it0.text().startswith("[Job]")
        assert not it0.icon().isNull()
        assert "Summer Cover Job" in it0.text()

        win.links_pane.set_file(rec["id"])
        assert win.links_pane.add_to_grp_btn.text() == "Add to Job"
        lit0 = win.links_pane.groups_list.item(0)
        assert lit0 is not None and not lit0.text().startswith("[Job]") and not lit0.icon().isNull()
        assert win.search_pane.more_filters.toggle_btn.text().strip().endswith("More filters")

        # Tag sync via bus propagates to both inspectors
        store.save_file_labels(rec["id"], style_tags_raw="syncedtag")
        win.bus.tags_changed.emit()
        app.processEvents()
        assert "syncedtag" in win.workspace_inspector.tags_edit._suggestions
        assert "syncedtag" in win.inspector.tags_edit._suggestions

        # Hidden SearchPane does NOT waste queries during typing/labels_changed
        calls = {"n": 0}
        orig_run = win.search_pane.run_search
        win.search_pane.run_search = lambda: calls.__setitem__("n", calls["n"] + 1)
        win.search_pane.setVisible(False)
        win.bus.labels_changed.emit(rec["id"])
        assert calls["n"] == 0
        win.search_pane.run_search = orig_run
    finally:
        win.close()
