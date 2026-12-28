"""Tests verifying tree, address bar, and file list always stay in sync."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton

from app.config import ensure_data_layout
from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.explorer_pane import ExplorerPane, _norm_key


def _crumb_labels(pane: ExplorerPane) -> list[str]:
    labels: list[str] = []
    for i in range(pane.crumb_buttons_layout.count()):
        w = pane.crumb_buttons_layout.itemAt(i).widget()
        if isinstance(w, QPushButton):
            labels.append(w.text())
    return labels


def _visible_names(pane: ExplorerPane) -> list[str]:
    if pane.view_mode == "list":
        return [pane.table.item(r, 0).text() for r in range(pane.table.rowCount())]
    return [pane.grid.item(i).text().splitlines()[0] for i in range(pane.grid.count())]


def _pump(app: QApplication, ticks: int = 8) -> None:
    for _ in range(ticks):
        app.processEvents()


def test_sequential_navigation_keeps_crumbs_tree_and_list_in_sync(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    root = tmp_path / "Projects"
    year_2019 = root / "2019"
    half_1 = year_2019 / "(1) January - June"
    half_2 = year_2019 / "(2) July - December"
    sept = half_2 / "09 September"
    deep = sept / "Brand A (Set 1)" / "Print" / "Final"
    deep.mkdir(parents=True)
    half_1.mkdir(parents=True)

    (half_1 / "jan_sample.cdr").write_bytes(b"a")
    (sept / "sep_overview.png").write_bytes(b"not-a-png")
    (deep / "deep_cover_front.cdr").write_bytes(b"b")
    (deep / "deep_cover_back.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")

    paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(paths["db_path"], root)
    thumbs = ThumbnailService(paths["thumb_cache_dir"])
    pane = ExplorerPane(store, thumbs, str(year_2019), view_mode="list")
    pane.show()
    _pump(app)

    # 1. Start at 2019 — sees the two half-year folders
    assert _norm_key(pane.current_folder) == _norm_key(year_2019)
    assert set(_visible_names(pane)) == {"(1) January - June", "(2) July - December"}
    assert _crumb_labels(pane)[-1] == "2019"
    assert pane.back_btn.isVisible() and pane.fwd_btn.isVisible() and pane.up_btn.isVisible() and pane.refresh_btn.isVisible()

    # 2. Double-click "(2) July - December" in LIST view
    for r in range(pane.table.rowCount()):
        if pane.table.item(r, 0).text() == "(2) July - December":
            pane._on_list_double_clicked(pane.table.item(r, 0))
            break
    _pump(app)

    assert _norm_key(pane.current_folder) == _norm_key(half_2)
    assert _crumb_labels(pane)[-1] == "(2) July - December"
    assert _visible_names(pane) == ["09 September"]
    assert pane.search_edit.placeholderText() == "Search (2) July - December"

    # 3. Switch to THUMBNAIL grid and double-click "09 September"
    pane.set_view_mode("grid")
    _pump(app)
    assert _visible_names(pane) == ["09 September"]
    pane._on_grid_double_clicked(pane.grid.item(0))
    _pump(app)

    assert _norm_key(pane.current_folder) == _norm_key(sept)
    assert _crumb_labels(pane)[-1] == "09 September"
    assert set(_visible_names(pane)) == {"Brand A (Set 1)", "sep_overview.png"}

    # 4. Navigate to the DEEPEST folder via ADDRESS BAR edit
    pane._show_path_editor()
    pane.path_edit.setText(str(deep))
    pane._commit_path_edit()
    _pump(app)

    assert _norm_key(pane.current_folder) == _norm_key(deep)
    assert _crumb_labels(pane)[-1] == "Final"
    assert set(_visible_names(pane)) == {"deep_cover_front.cdr", "deep_cover_back.svg"}

    # Verify list view also shows the deepest folder files
    pane.set_view_mode("list")
    _pump(app)
    assert set(_visible_names(pane)) == {"deep_cover_front.cdr", "deep_cover_back.svg"}

    # 5. Navigate via left TREE click back to "(1) January - June"
    tree_idx = pane.dir_model.index(str(half_1))
    if tree_idx.isValid():
        pane._on_tree_clicked(tree_idx)
        _pump(app)
        assert _norm_key(pane.current_folder) == _norm_key(half_1)
        assert _crumb_labels(pane)[-1] == "(1) January - June"
        assert _visible_names(pane) == ["jan_sample.cdr"]

    # 6. Navigate via Back & Forward & Up buttons
    pane.go_back()
    _pump(app)
    assert _norm_key(pane.current_folder) == _norm_key(deep)
    assert set(_visible_names(pane)) == {"deep_cover_front.cdr", "deep_cover_back.svg"}

    pane.go_up()
    _pump(app)
    assert _norm_key(pane.current_folder) == _norm_key(deep.parent)
    assert _visible_names(pane) == ["Final"]

    pane.go_back()
    _pump(app)
    assert _norm_key(pane.current_folder) == _norm_key(deep)
    assert set(_visible_names(pane)) == {"deep_cover_front.cdr", "deep_cover_back.svg"}

    pane.go_forward()
    _pump(app)
    assert _norm_key(pane.current_folder) == _norm_key(deep.parent)
    assert _visible_names(pane) == ["Final"]

    # 7. Breadcrumb click back to "2019" (works whether visible or collapsed behind "…")
    clicked = False
    for i in range(pane.crumb_buttons_layout.count()):
        w = pane.crumb_buttons_layout.itemAt(i).widget()
        if isinstance(w, QPushButton) and w.text() == "2019":
            w.click()
            clicked = True
            break
    if not clicked:
        match = next((t for lbl, t in pane._crumb_parts if lbl == "2019"), "")
        assert match, f"Expected '2019' in breadcrumbs: {pane._crumb_parts}"
        pane.navigate_to(match)
    _pump(app)
    assert _norm_key(pane.current_folder) == _norm_key(year_2019)
    assert set(_visible_names(pane)) == {"(1) January - June", "(2) July - December"}

    # Tree index should agree whenever dir_model has loaded the folder
    cur_idx = pane.folder_tree.currentIndex()
    if cur_idx.isValid():
        assert _norm_key(pane.dir_model.filePath(cur_idx)) == _norm_key(year_2019)

    pane.close()
    store.close()


def test_folder_with_over_1000_files_and_stale_filter_cleared(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    root = tmp_path / "LIB"
    big = root / "ManyFiles"
    other = root / "Other"
    big.mkdir(parents=True)
    other.mkdir(parents=True)
    for i in range(1050):
        (big / f"f_{i:04d}.txt").write_bytes(b"")
    (other / "visible_after_nav.cdr").write_bytes(b"z")

    paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(paths["db_path"], root)
    thumbs = ThumbnailService(paths["thumb_cache_dir"])
    pane = ExplorerPane(store, thumbs, str(big), view_mode="list")
    _pump(app)

    assert pane.table.rowCount() == 1050

    # Apply a filter that matches nothing, then navigate to `other` — filter must clear
    pane.search_edit.setText("nonexistent_filter_xyz")
    _pump(app)
    assert pane.table.rowCount() == 0

    pane.navigate_to(other)
    _pump(app)
    assert pane.search_edit.text() == ""
    assert _visible_names(pane) == ["visible_after_nav.cdr"]

    pane.close()
    store.close()


def test_network_path_2019_navigation_counts_only(tmp_path: Path) -> None:
    """Smoke-test real network drive navigation using counts only (no filenames read)."""
    target_parent = Path(r"D:\Projects\2019")
    target_child = target_parent / "(2) July - December"
    if not target_child.is_dir():
        return  # Skip gracefully if the sample library is unavailable

    app = QApplication.instance() or QApplication([])
    paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(paths["db_path"], r"D:\Projects")
    thumbs = ThumbnailService(paths["thumb_cache_dir"])
    pane = ExplorerPane(store, thumbs, str(target_parent), view_mode="list")
    _pump(app)

    parent_count = pane.table.rowCount()
    assert parent_count >= 1
    assert pane._last_error == ""

    pane.navigate_to(target_child)
    _pump(app)
    child_count = pane.table.rowCount()
    assert _norm_key(pane.current_folder) == _norm_key(target_child)
    assert _crumb_labels(pane)[-1] == "(2) July - December"
    assert pane._last_error == ""
    assert child_count >= 1
    # Verify list items actually belong to target_child, NOT stale target_parent
    first_item_path = Path(pane.table.item(0, 0).data(Qt.ItemDataRole.UserRole))
    assert _norm_key(first_item_path.parent) == _norm_key(target_child)

    pane.close()
    store.close()
