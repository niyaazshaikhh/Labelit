"""Windows 11 File Explorer-style left navigation pane.

Sections:
1. Quick Access  (Windows known folders + custom pinned/frequent folders from Windows Shell)
2. This PC       (local/mapped drives and devices only, lazy expandable)
3. Network       (mapped SMB shares/drives)
4. Linux         (shown only if WSL distros are installed, lazy expandable)

(Home and Gallery are intentionally omitted from the Explorer pane; the top-bar Home icon returns to the main layout.)

Phase 1–3 scope:
- Visual integrity, hierarchy, subtle 1px indent guides, custom-pin/recent indicators, divider
- Distinct tokens for Rest, Hover, Active (unfocused), Keyboard Focused, Active+Focused, Disabled
- Shared active-path sync with dual-representation rule (prefer clicked/activated entry; otherwise QA)
- Single Tab stop, mouse semantics (chevron-only, row click, double-click), full keyboard matrix & type-ahead
- Isolated async pools (Shell / Local / Network-UNC-WSL), per-node generation tokens & deadlines/timeouts
- Inline loading spinner (replaces chevron on loading node only), caching with TTL, duplicate-read guard
- Distinct offline/unreachable, access-denied, empty, missing-path, and error states + inline Retry row
- F5 / Ctrl+R refresh shortcuts, safe incremental Quick Access reconciliation & clean shutdown()
"""

from __future__ import annotations

import errno
import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from PySide6.QtCore import (
    QEvent,
    QMimeData,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QDrag, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services.filesystem import open_in_default_app
from app.services.win_icons import WindowsIconService, is_hidden_or_system
from app.services.win_nav import (
    CLSID_LINUX,
    CLSID_NETWORK,
    CLSID_THIS_PC,
    compute_drop_effect,
    fetch_quick_access_pinned,
    fetch_wsl_distros,
    get_drive_icon,
    get_known_user_folders,
    get_local_and_mapped_drives,
    get_virtual_shell_icon,
    is_network_or_unc_path,
    is_same_or_descendant,
    next_new_folder_name,
    open_windows_properties,
    pin_folder_to_quick_access,
    resolve_collision_path,
    reveal_in_windows_explorer,
    send_folder_to_recycle_bin,
    unpin_folder_from_quick_access,
    validate_windows_folder_name,
)

from app.ui.dialog_base import ask_confirm
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import theme_colors
from app.ui.nav_widgets import (
    _MIME_QA_REORDER,
    _SPRING_LOAD_MS,
    _SPRING_TICK_MS,
    _MAX_QA_ORDER,
    NodeCapabilities,
    _InlineRenameEdit,
    _ROLE_PATH,
    _ROLE_KIND,
    _ROLE_LOADED,
    _ROLE_SECTION,
    _ROLE_IS_CUSTOM_PIN,
    _ROLE_IS_KNOWN,
    _ROLE_DRIVE_INFO,
    _ROLE_NODE_STATE,
    _ROLE_NODE_REASON,
    _ROLE_BASE_TOOLTIP,
    _PLACEHOLDER_KIND,
    _LOADING_KIND,
    _EMPTY_INFO_KIND,
    _ERROR_INFO_KIND,
    _RETRY_KIND,
    _NON_INTERACTIVE_KINDS,
    _VIRTUAL_ROOT_KINDS,
    _ENUMERABLE_KINDS,
    _EXPANDABLE_KINDS,
    _ROW_HEIGHT,
    _SEP_ROW_HEIGHT,
    _SECTION_PRIORITY,
    _TYPEAHEAD_RESET_MS,
    _TYPEAHEAD_ALLOWED,
    _MAX_PERSISTED_EXPANDED,
    _CACHE_TTL_LOCAL_S,
    _CACHE_TTL_NET_S,
    _DEFAULT_LOCAL_TIMEOUT_MS,
    _DEFAULT_NET_TIMEOUT_MS,
    _SPINNER_INTERVAL_MS,
    _NET_WINERRORS,
    _norm_path_key,
    _item_node_key,
    _classify_os_error,
    _default_list_subdirs,
    _item_depth,
    _is_item_alive,
    _is_typing_focus,
    _ExplorerItemDelegate,
    _ExplorerTreeWidget,
    _NavLoadSignals,
    _NavLoadTask,
    _ChildLoadSignals,
    _ChildLoadTask,
    _PinOpSignals,
    _PinOpTask,
)


class ExplorerNavPane(QWidget):
    """Native Windows File Explorer-like navigation tree."""

    folder_selected = Signal(str)
    folder_renamed = Signal(str, str)   # (old_path, new_path)
    folder_deleted = Signal(str, str)   # (deleted_path, fallback_parent_path)
    fs_mutated = Signal(str)            # (parent_dir_path)
    status_message = Signal(str)
    back_requested = Signal()
    forward_requested = Signal()
    up_requested = Signal()

    def __init__(
        self,
        win_icons: WindowsIconService,
        library_root: str,
        *,
        show_hidden_items: bool = False,
        initial_expanded_keys: list[str] | None = None,
        initial_qa_order: list[str] | None = None,
        dir_lister: Callable[[str], list[tuple[str, str]]] | None = None,
        local_timeout_ms: int = _DEFAULT_LOCAL_TIMEOUT_MS,
        net_timeout_ms: int = _DEFAULT_NET_TIMEOUT_MS,
        rename_fn: Callable[[str, str], None] | None = None,
        mkdir_fn: Callable[[Path], None] | None = None,
        recycle_fn: Callable[[Path], tuple[bool, str]] | None = None,
        perm_delete_fn: Callable[[Path], None] | None = None,
        confirm_fn: Callable[..., bool] | None = None,
        pin_op_fn: Callable[[Path, bool], tuple[bool, str]] | None = None,
        reveal_fn: Callable[[Path], tuple[bool, str]] | None = None,
        properties_fn: Callable[[Path], tuple[bool, str]] | None = None,
        move_fn: Callable[[str, str], None] | None = None,
        copy_fn: Callable[[str, str], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.win_icons = win_icons
        self.library_root = library_root
        self._show_hidden_items = bool(show_hidden_items)
        self._dir_lister = dir_lister
        self._local_timeout_ms = max(20, int(local_timeout_ms))
        self._net_timeout_ms = max(20, int(net_timeout_ms))
        self._rename_fn = rename_fn
        self._mkdir_fn = mkdir_fn
        self._recycle_fn = recycle_fn
        self._perm_delete_fn = perm_delete_fn
        self._confirm_fn = confirm_fn
        self._pin_op_fn = pin_op_fn
        self._reveal_fn = reveal_fn
        self._properties_fn = properties_fn
        self._move_fn = move_fn
        self._copy_fn = copy_fn
        self._qa_order: list[str] = [
            _norm_path_key(k) for k in (initial_qa_order or []) if _norm_path_key(k)
        ][:_MAX_QA_ORDER]
        self._pending_rename_path: str = ""
        self._pre_filter_expanded: set[str] | None = None
        self._context_target_item: QTreeWidgetItem | None = None
        self._rename_item: QTreeWidgetItem | None = None
        self._rename_edit: _InlineRenameEdit | None = None
        self._rename_err_label: QLabel | None = None
        self._undo_stack: list[dict] = []
        self._colors = dict(theme_colors("dark"))

        known_folders = get_known_user_folders()
        self._known_folder_keys: set[str] = {_norm_path_key(d["path"]) for d in known_folders}
        # Seed local Windows known folders immediately so frame 1 is never empty before async Shell load
        self._pinned: list[dict] = [
            {"name": d["name"], "path": d["path"], "pinned": True, "exists": True}
            for d in known_folders
        ]
        self._pinned_keys: set[str] = set(self._known_folder_keys)
        self._wsl_distros: list[str] = []
        self._network_roots: set[str] = set()
        self._current_path: str = ""
        self._active_item: QTreeWidgetItem | None = None
        self._active_section_pref: str | None = None
        self._pending_tree_nav_key: str | None = None
        self._expanded_keys: set[str] = set(initial_expanded_keys or ["__root__:this_pc"])
        if "__root__:this_pc" not in self._expanded_keys and not initial_expanded_keys:
            self._expanded_keys.add("__root__:this_pc")
        self._rebuilding = False
        self._shutting_down = False
        self._global_gen = 0
        self._shell_gen = 0
        self._node_gen: dict[str, int] = {}
        self._inflight_loads: dict[str, tuple[int, QTimer]] = {}
        self._children_cache: dict[str, tuple[float, list[tuple[str, str]]]] = {}
        self._node_states: dict[str, tuple[str, str]] = {}
        self._cancel_event = threading.Event()
        self._spinner_frame = 0

        # Isolated thread pools: hung SMB calls never starve local drives or Shell updates
        self._shell_pool = QThreadPool(self)
        self._shell_pool.setMaxThreadCount(1)
        self._local_pool = QThreadPool(self)
        self._local_pool.setMaxThreadCount(2)
        self._net_pool = QThreadPool(self)
        self._net_pool.setMaxThreadCount(2)

        self._load_signals = _NavLoadSignals(self)
        self._load_signals.loaded.connect(self._on_async_loaded)
        self._child_signals = _ChildLoadSignals(self)
        self._child_signals.done.connect(self._on_children_loaded)
        self._pin_signals = _PinOpSignals(self)
        self._pin_signals.done.connect(self._on_pin_op_done)
        self.win_icons.path_icon_ready.connect(self._on_path_icon_ready)
        self._items_by_path: dict[str, list[QTreeWidgetItem]] = {}
        self._items_by_node_key: dict[str, QTreeWidgetItem] = {}

        # Load native virtual icons once (fast registry + ExtractIconExW)
        self._ic_this_pc = get_virtual_shell_icon(CLSID_THIS_PC, 20)
        self._ic_network = get_virtual_shell_icon(CLSID_NETWORK, 20)
        self._ic_linux = get_virtual_shell_icon(CLSID_LINUX, 20)
        self._ic_folder = self.win_icons.generic_folder_icon(20)

        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(_SPINNER_INTERVAL_MS)
        self._spinner_timer.timeout.connect(self._on_spinner_tick)

        self._build_ui()
        self._rebuild_tree()
        self.refresh_windows_lists()

        # Keep Quick Access list in sync without spamming PowerShell/WSL during active work
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(60_000)
        self._refresh_timer.timeout.connect(self.refresh_windows_lists)
        self._refresh_timer.start()

    def shutdown(self) -> None:
        """Cancel all timers, bump generation tokens, kill in-flight subprocesses & join pools."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._global_gen += 1
        self._cancel_event.set()
        if hasattr(self, "_refresh_timer"):
            self._refresh_timer.stop()
        if hasattr(self, "_spinner_timer"):
            self._spinner_timer.stop()
        if hasattr(self, "tree"):
            self.tree._clear_drag_feedback()
        self._pre_filter_expanded = None
        for _nk, (_g, t) in list(self._inflight_loads.items()):
            t.stop()
            t.deleteLater()
        self._inflight_loads.clear()
        for pool in (self._shell_pool, self._local_pool, self._net_pool):
            pool.clear()
            pool.waitForDone(800)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.shutdown()
        super().closeEvent(event)

    def _on_spinner_tick(self) -> None:
        if not self._inflight_loads:
            self._spinner_timer.stop()
            return
        self._spinner_frame = (self._spinner_frame + 1) % 8
        self.tree.viewport().update()

    def apply_theme(self, effective: Literal["light", "dark"]) -> None:
        self._colors = dict(theme_colors(effective))
        self.tree.viewport().update()

    def set_library_root(self, library_root: str) -> None:
        self.library_root = library_root

    def set_show_hidden_items(self, show: bool) -> None:
        self._show_hidden_items = bool(show)
        self._children_cache.clear()

    def active_item(self) -> QTreeWidgetItem | None:
        return self._active_item if _is_item_alive(self._active_item) else None

    def active_section(self) -> str | None:
        item = self.active_item()
        if item is None:
            return None
        return str(item.data(0, _ROLE_SECTION) or "") or None

    def node_state(self, item: QTreeWidgetItem) -> str:
        if not _is_item_alive(item):
            return ""
        return str(item.data(0, _ROLE_NODE_STATE) or "")

    def is_node_loading(self, item: QTreeWidgetItem) -> bool:
        nk = _item_node_key(item)
        return nk in self._inflight_loads

    def get_expanded_keys(self) -> list[str]:
        """Return persisted expanded node keys (stable across rebuilds & app restarts)."""
        keys = set(self._expanded_keys)
        keys.update(self._collect_expanded_keys())
        return sorted(k for k in keys if k)[:_MAX_PERSISTED_EXPANDED]

    def _collect_expanded_keys(self) -> set[str]:
        found: set[str] = set()

        def _walk(item: QTreeWidgetItem) -> None:
            if item.isExpanded():
                nk = _item_node_key(item)
                if nk:
                    found.add(nk)
                for i in range(item.childCount()):
                    _walk(item.child(i))

        for i in range(self.tree.topLevelItemCount()):
            _walk(self.tree.topLevelItem(i))
        return found

    def get_qa_order(self) -> list[str]:
        return list(self._qa_order[:_MAX_QA_ORDER])

    def _apply_qa_order(self, rows: list[dict]) -> list[dict]:
        if not self._qa_order:
            return rows
        rank = {k: i for i, k in enumerate(self._qa_order)}
        tail_start = len(self._qa_order)
        indexed = [
            (rank.get(_norm_path_key(str(d.get("path") or "")), tail_start + idx), idx, d)
            for idx, d in enumerate(rows)
        ]
        indexed.sort(key=lambda t: (t[0], t[1]))
        return [t[2] for t in indexed]

    def _qa_separator_index(self) -> int:
        for i in range(self.tree.topLevelItemCount()):
            if str(self.tree.topLevelItem(i).data(0, _ROLE_KIND) or "") == "sep":
                return i
        return -1

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        # Keep bottom padding on the layout so QSS repolishes never reset viewport margins to 0
        lay.setContentsMargins(0, 2, 0, 10)
        lay.setSpacing(2)

        # Compact inline Ctrl+F filter bar (hidden by default; zero jump to status bar)
        self.filter_bar = QFrame(self)
        self.filter_bar.setObjectName("explorerFilterBar")
        fb_lay = QHBoxLayout(self.filter_bar)
        fb_lay.setContentsMargins(6, 2, 4, 2)
        fb_lay.setSpacing(4)
        fb_ico = QLabel()
        fb_ico.setPixmap(lucide_pixmap("search", color=self._colors["muted"], size=12))
        fb_ico.setFixedSize(14, 14)
        fb_lay.addWidget(fb_ico)
        self.filter_edit = QLineEdit(self.filter_bar)
        self.filter_edit.setPlaceholderText("Filter folders…")
        self.filter_edit.setFixedHeight(22)
        self.filter_edit.textChanged.connect(self._apply_inline_filter)
        self.filter_edit.installEventFilter(self)
        fb_lay.addWidget(self.filter_edit, 1)
        self.filter_count_lbl = QLabel("")
        self.filter_count_lbl.setStyleSheet(f"color: {self._colors['muted']}; font-size: 7.5pt;")
        fb_lay.addWidget(self.filter_count_lbl)
        self.filter_close_btn = QPushButton()
        self.filter_close_btn.setObjectName("explorerHdrBtn")
        self.filter_close_btn.setIcon(lucide_icon("x", size=12))
        self.filter_close_btn.setFixedSize(18, 18)
        self.filter_close_btn.setToolTip("Close filter (Esc)")
        self.filter_close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.filter_close_btn.clicked.connect(self.close_inline_filter)
        fb_lay.addWidget(self.filter_close_btn)
        self.filter_bar.setVisible(False)
        lay.addWidget(self.filter_bar)

        self.tree = _ExplorerTreeWidget(self)
        self.tree.setHeaderHidden(True)
        self.tree.setIconSize(QSize(18, 18))
        self.tree.setIndentation(16)
        self.tree.setAnimated(False)
        self.tree.setUniformRowHeights(False)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.setItemDelegate(_ExplorerItemDelegate(self))
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemCollapsed.connect(self._on_item_collapsed)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        lay.addWidget(self.tree, 1)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, "filter_edit", None):
            if event.type() == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:
                event.accept()
                return True
            if event.type() == QEvent.Type.KeyPress:
                if event.key() == Qt.Key.Key_Escape:
                    self.close_inline_filter()
                    return True
                if event.key() == Qt.Key.Key_Down:
                    self.tree.setFocus()
                    items = self.tree._visible_interactive_items()
                    if items:
                        self.tree._focus_item(items[0])
                    return True
        return super().eventFilter(obj, event)

    def is_filter_open(self) -> bool:
        return hasattr(self, "filter_bar") and self.filter_bar.isVisible()

    def open_inline_filter(self) -> None:
        if self._pre_filter_expanded is None:
            self._pre_filter_expanded = self._collect_expanded_keys()
        self.filter_bar.setVisible(True)
        self.filter_edit.setFocus()
        self.filter_edit.selectAll()
        self._apply_inline_filter(self.filter_edit.text())

    def close_inline_filter(self) -> None:
        if not self.is_filter_open() and not self.filter_edit.text():
            return
        self.filter_edit.blockSignals(True)
        self.filter_edit.clear()
        self.filter_edit.blockSignals(False)
        self.filter_bar.setVisible(False)
        self.filter_count_lbl.setText("")

        # Unhide every item and restore exact pre-filter expansion state
        saved_exp = self._pre_filter_expanded
        self._pre_filter_expanded = None

        def _restore(item: QTreeWidgetItem) -> None:
            item.setHidden(False)
            if saved_exp is not None:
                nk = _item_node_key(item)
                if nk:
                    item.setExpanded(nk in saved_exp)
            for i in range(item.childCount()):
                _restore(item.child(i))

        self._rebuilding = True
        try:
            for i in range(self.tree.topLevelItemCount()):
                _restore(self.tree.topLevelItem(i))
        finally:
            self._rebuilding = False
        self.tree.setFocus()
        self.tree.viewport().update()

    def _apply_inline_filter(self, raw_query: str) -> None:
        q = (raw_query or "").strip().lower()
        if not q:
            def _unhide(item: QTreeWidgetItem) -> None:
                item.setHidden(False)
                for i in range(item.childCount()):
                    _unhide(item.child(i))

            for i in range(self.tree.topLevelItemCount()):
                _unhide(self.tree.topLevelItem(i))
            self.filter_count_lbl.setText("")
            return

        matches = 0

        def _filter_node(item: QTreeWidgetItem) -> bool:
            nonlocal matches
            kind = str(item.data(0, _ROLE_KIND) or "")
            if kind in _NON_INTERACTIVE_KINDS or kind == _RETRY_KIND:
                item.setHidden(True)
                return False
            self_match = q in item.text(0).lower()
            child_match = False
            for i in range(item.childCount()):
                if _filter_node(item.child(i)):
                    child_match = True
            visible = self_match or child_match
            item.setHidden(not visible)
            if self_match:
                matches += 1
            if child_match:
                item.setExpanded(True)
            return visible

        self._rebuilding = True
        try:
            for i in range(self.tree.topLevelItemCount()):
                _filter_node(self.tree.topLevelItem(i))
        finally:
            self._rebuilding = False

        self.filter_count_lbl.setText("No matches" if matches == 0 else str(matches))
        self.tree.viewport().update()

    def refresh_windows_lists(self, *, force_rebuild: bool = False) -> None:
        """Asynchronously refresh Windows Quick Access pinned folders and WSL distros."""
        if self._shutting_down:
            return
        if force_rebuild:
            self._rebuild_tree()
        self._shell_gen += 1
        self._shell_pool.start(
            _NavLoadTask(self._shell_gen, self._cancel_event, self._load_signals)
        )

    def refresh_all(self) -> None:
        """Clear all caches/error states, re-probe drives & Quick Access, and reload open folders."""
        if self._shutting_down:
            return
        self._children_cache.clear()
        self._node_states.clear()
        self._cancel_all_inflight()
        self._rebuild_tree()
        self.refresh_windows_lists(force_rebuild=False)

    def refresh_node(self, item: QTreeWidgetItem) -> None:
        """Invalidate cache & error state for `item` and reload its children asynchronously."""
        if self._shutting_down or not _is_item_alive(item):
            return
        kind = str(item.data(0, _ROLE_KIND) or "")
        if kind not in _ENUMERABLE_KINDS:
            return
        path_str = str(item.data(0, _ROLE_PATH) or "")
        pkey = _norm_path_key(path_str)
        if pkey:
            self._children_cache.pop(pkey, None)
            self._node_states.pop(pkey, None)
        nk = _item_node_key(item)
        self._cancel_node_load(nk)
        item.setData(0, _ROLE_LOADED, False)
        self._set_node_visual_state(item, "", "")
        self._start_node_load(item, force=True)

    def reveal_active(self) -> bool:
        """Expand already-loaded ancestors, focus the active row, and scroll it into view."""
        target = self._resolve_item_for_path(
            self._current_path,
            prefer_section=self._active_section_pref or "qa",
        )
        if target is None:
            return False
        parent = target.parent()
        while parent is not None:
            if not parent.isExpanded():
                parent.setExpanded(True)
            parent = parent.parent()
        self._set_active_item(target)
        self.tree.scrollToItem(target, QAbstractItemView.ScrollHint.PositionAtCenter)
        return True

    def collapse_all(self) -> None:
        """Collapse all expanded nodes and cancel any pending in-flight loads."""
        self._cancel_all_inflight()
        self.tree.collapseAll()
        self._expanded_keys.clear()
        self.tree.viewport().update()

    def _is_network_path(self, path_str: str, item: QTreeWidgetItem | None = None) -> bool:
        if item is not None and _is_item_alive(item):
            kind = str(item.data(0, _ROLE_KIND) or "")
            if kind in ("network_share", "wsl_distro"):
                return True
            if str(item.data(0, _ROLE_SECTION) or "") in ("net", "linux"):
                return True
        return is_network_or_unc_path(path_str, self._network_roots)

    def _set_node_visual_state(self, item: QTreeWidgetItem, state: str, reason: str) -> None:
        if not _is_item_alive(item):
            return
        item.setData(0, _ROLE_NODE_STATE, state)
        item.setData(0, _ROLE_NODE_REASON, reason)
        base_tip = str(item.data(0, _ROLE_BASE_TOOLTIP) or item.toolTip(0) or "")
        if state == "offline":
            tip = f"{base_tip}\nUnreachable: {reason}" if reason else f"{base_tip}\nUnreachable"
        elif state == "denied":
            tip = f"{base_tip}\nAccess denied: {reason}" if reason else f"{base_tip}\nAccess denied"
        elif state == "missing":
            tip = f"{base_tip}\nFolder missing or moved: {reason}" if reason else f"{base_tip}\nFolder missing or moved"
        elif state == "error":
            tip = f"{base_tip}\nError: {reason}" if reason else f"{base_tip}\nError reading folder"
        elif state == "loading":
            tip = f"{base_tip}\nLoading…"
        else:
            tip = base_tip
        item.setToolTip(0, tip)
        self.tree.viewport().update()

    def _clear_children(self, item: QTreeWidgetItem) -> None:
        while item.childCount():
            child = item.removeChild(item.child(0)) if False else item.takeChild(0)
            if child is not None:
                # Prune stale pointers from path & node-key maps
                self._unindex_subtree(child)

    def _unindex_subtree(self, item: QTreeWidgetItem) -> None:
        for i in range(item.childCount()):
            self._unindex_subtree(item.child(i))
        path_str = str(item.data(0, _ROLE_PATH) or "")
        pkey = _norm_path_key(path_str)
        if pkey and pkey in self._items_by_path:
            self._items_by_path[pkey] = [x for x in self._items_by_path[pkey] if x is not item]
            if not self._items_by_path[pkey]:
                self._items_by_path.pop(pkey, None)
        nk = _item_node_key(item)
        if nk and self._items_by_node_key.get(nk) is item:
            self._items_by_node_key.pop(nk, None)
        if item is self._active_item:
            self._active_item = None

    def _cancel_node_load(self, node_key: str) -> None:
        if not node_key:
            return
        entry = self._inflight_loads.pop(node_key, None)
        if entry is not None:
            _gen, timer = entry
            timer.stop()
            timer.deleteLater()
        self._node_gen[node_key] = self._node_gen.get(node_key, 0) + 1
        if not self._inflight_loads and self._spinner_timer.isActive():
            self._spinner_timer.stop()

    def _cancel_all_inflight(self) -> None:
        for nk in list(self._inflight_loads.keys()):
            self._cancel_node_load(nk)

    def _populate_item_with_subdirs(
        self,
        item: QTreeWidgetItem,
        subdirs: list[tuple[str, str]],
        expanded_to_restore: set[str] | None = None,
    ) -> None:
        self._clear_children(item)
        item.setData(0, _ROLE_LOADED, True)
        self._set_node_visual_state(item, "ok", "")
        section = str(item.data(0, _ROLE_SECTION) or "pc")
        if not subdirs:
            empty = QTreeWidgetItem(item, ["(no subfolders)"])
            empty.setData(0, _ROLE_KIND, _EMPTY_INFO_KIND)
            empty.setToolTip(0, "This folder contains no visible subfolders")
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
        else:
            restore_set = expanded_to_restore if expanded_to_restore is not None else self._expanded_keys
            for name, full_path in subdirs:
                child = self._make_folder_item(
                    item,
                    name,
                    full_path,
                    kind="folder",
                    section=section,
                    icon=self._ic_folder,
                    expandable=True,
                )
                ck = _item_node_key(child)
                if ck and ck in restore_set:
                    self._start_node_load(child)
                    child.setExpanded(True)

        # Sync active highlight if newly revealed child matches `_current_path`
        if not self._rebuilding and self._current_path:
            cur_key = _norm_path_key(self._current_path)
            if (
                self._active_item is None
                or not _is_item_alive(self._active_item)
                or _norm_path_key(str(self._active_item.data(0, _ROLE_PATH) or "")) != cur_key
            ):
                target = self._resolve_item_for_path(
                    self._current_path,
                    prefer_section=self._active_section_pref or "qa",
                )
                if target is not None:
                    self._set_active_item(target)

        # Auto-enter inline rename when a freshly created folder finishes loading
        if self._pending_rename_path:
            target_key = _norm_path_key(self._pending_rename_path)
            for i in range(item.childCount()):
                child = item.child(i)
                if _norm_path_key(str(child.data(0, _ROLE_PATH) or "")) == target_key:
                    self._pending_rename_path = ""
                    self.tree._focus_item(child)
                    self.start_inline_rename(child)
                    break

    def _populate_item_with_error(self, item: QTreeWidgetItem, state: str, reason: str) -> None:
        if not _is_item_alive(item):
            return
        self._clear_children(item)
        item.setData(0, _ROLE_LOADED, True)
        self._set_node_visual_state(item, state, reason)
        path_str = str(item.data(0, _ROLE_PATH) or "")
        pkey = _norm_path_key(path_str)
        if pkey:
            self._node_states[pkey] = (state, reason)

        if state == "offline":
            label = "Unreachable / timed out"
            ic = lucide_icon("wifi-off", color=self._colors["unsaved_fg"], size=13)
        elif state == "denied":
            label = "Access denied"
            ic = lucide_icon("lock", color=self._colors["dlg_danger"], size=13)
        elif state == "missing":
            label = "Folder not found"
            ic = lucide_icon("info", color=self._colors["unsaved_fg"], size=13)
        else:
            label = "Could not read folder"
            ic = lucide_icon("info", color=self._colors["dlg_danger"], size=13)

        err = QTreeWidgetItem(item, [label])
        err.setData(0, _ROLE_KIND, _ERROR_INFO_KIND)
        err.setData(0, _ROLE_NODE_STATE, state)
        err.setIcon(0, ic)
        err.setToolTip(0, f"{label}\n{path_str}\n{reason}" if reason else f"{label}\n{path_str}")
        err.setFlags(Qt.ItemFlag.NoItemFlags)

        retry = QTreeWidgetItem(item, ["Retry"])
        retry.setData(0, _ROLE_KIND, _RETRY_KIND)
        retry.setData(0, _ROLE_PATH, path_str)
        retry.setIcon(0, lucide_icon("rotate-ccw", color=self._colors["link_fg"], size=13))
        retry.setToolTip(0, f"Retry loading {path_str}")
        self.tree.viewport().update()

    def _start_node_load(self, item: QTreeWidgetItem, *, force: bool = False) -> None:
        if self._shutting_down or not _is_item_alive(item):
            return
        kind = str(item.data(0, _ROLE_KIND) or "")
        if kind not in _ENUMERABLE_KINDS:
            return
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        node_key = _item_node_key(item)
        if not node_key:
            return
        # Duplicate-read guard
        if node_key in self._inflight_loads:
            return

        pkey = _norm_path_key(path_str)
        is_net = self._is_network_path(path_str, item)
        ttl = _CACHE_TTL_NET_S if is_net else _CACHE_TTL_LOCAL_S

        if not force and pkey in self._children_cache:
            ts, cached_subdirs = self._children_cache[pkey]
            if (time.monotonic() - ts) < ttl:
                self._populate_item_with_subdirs(item, cached_subdirs)
                return

        gen = self._node_gen.get(node_key, 0) + 1
        self._node_gen[node_key] = gen
        global_gen = self._global_gen

        self._clear_children(item)
        loading = QTreeWidgetItem(item, ["Loading…"])
        loading.setData(0, _ROLE_KIND, _LOADING_KIND)
        loading.setToolTip(0, f"Loading {path_str}…")
        loading.setFlags(Qt.ItemFlag.NoItemFlags)
        self._set_node_visual_state(item, "loading", "")

        timeout_ms = self._net_timeout_ms if is_net else self._local_timeout_ms
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(timeout_ms)
        timer.timeout.connect(
            lambda nk=node_key, g=gen, gg=global_gen, net=is_net, tms=timeout_ms: self._on_node_load_timeout(
                nk, g, gg, net, tms
            )
        )
        self._inflight_loads[node_key] = (gen, timer)
        timer.start()
        if not self._spinner_timer.isActive():
            self._spinner_timer.start()

        pool = self._net_pool if is_net else self._local_pool
        pool.start(
            _ChildLoadTask(
                node_key,
                gen,
                global_gen,
                path_str,
                self._show_hidden_items,
                is_net,
                self._dir_lister,
                self._cancel_event,
                self._child_signals,
            )
        )

    def _on_node_load_timeout(
        self,
        node_key: str,
        node_gen: int,
        global_gen: int,
        is_net: bool,
        timeout_ms: int,
    ) -> None:
        if self._shutting_down or global_gen != self._global_gen:
            return
        if self._node_gen.get(node_key) != node_gen:
            return
        # Advance generation so late worker result is silently discarded
        self._node_gen[node_key] = node_gen + 1
        entry = self._inflight_loads.pop(node_key, None)
        if entry is not None:
            entry[1].deleteLater()
        if not self._inflight_loads and self._spinner_timer.isActive():
            self._spinner_timer.stop()

        item = self._items_by_node_key.get(node_key)
        if item is None or not _is_item_alive(item):
            return
        secs = timeout_ms / 1000.0
        label = f"{secs:g}s" if secs >= 1.0 else f"{timeout_ms}ms"
        if is_net:
            self._populate_item_with_error(item, "offline", f"Timed out reaching network location ({label})")
        else:
            self._populate_item_with_error(item, "error", f"Timed out reading folder ({label})")

    def _on_children_loaded(
        self,
        node_key: str,
        node_gen: int,
        global_gen: int,
        path_str: str,
        ok: bool,
        subdirs: list,
        err_state: str,
        err_reason: str,
    ) -> None:
        if self._shutting_down or global_gen != self._global_gen:
            return
        if self._node_gen.get(node_key) != node_gen:
            # Stale result (collapsed, cancelled, retried, or timed out) -> silently discard
            return
        entry = self._inflight_loads.pop(node_key, None)
        if entry is not None:
            entry[1].stop()
            entry[1].deleteLater()
        if not self._inflight_loads and self._spinner_timer.isActive():
            self._spinner_timer.stop()

        item = self._items_by_node_key.get(node_key)
        if item is None or not _is_item_alive(item):
            return
        if ok:
            pkey = _norm_path_key(path_str)
            if pkey:
                self._children_cache[pkey] = (time.monotonic(), list(subdirs))
                self._node_states.pop(pkey, None)
            self._populate_item_with_subdirs(item, subdirs)
        else:
            self._populate_item_with_error(item, err_state or "error", err_reason)

    def _on_async_loaded(
        self,
        shell_gen: int | list[dict],
        pinned: list[dict] | list[str],
        distros: list[str] | None = None,
    ) -> None:
        """Safely reconcile Quick Access & WSL updates without wiping live expanded items."""
        # Support direct 2-arg calls from legacy tests: _on_async_loaded(pinned, distros)
        if isinstance(shell_gen, list):
            return self._apply_shell_snapshot(shell_gen, list(pinned))  # type: ignore[arg-type]
        if self._shutting_down or shell_gen < self._shell_gen:
            return
        self._apply_shell_snapshot(list(pinned), list(distros or []))  # type: ignore[arg-type]

    def _apply_shell_snapshot(self, pinned: list[dict], distros: list[str]) -> None:
        deduped: list[dict] = []
        seen: set[str] = set()
        for d in pinned:
            raw_path = str(d.get("path") or "").strip()
            if not raw_path:
                continue
            key = _norm_path_key(raw_path)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(
                {
                    "name": str(d.get("name") or Path(raw_path).name),
                    "path": raw_path,
                    "pinned": bool(d.get("pinned", True)),
                    "exists": bool(d.get("exists", True)),
                }
            )
        new_sig = [
            (_norm_path_key(d["path"]), bool(d["pinned"]), bool(d.get("exists", True)))
            for d in deduped
        ]
        old_sig = [
            (_norm_path_key(d["path"]), bool(d.get("pinned", True)), bool(d.get("exists", True)))
            for d in self._pinned
        ]
        if new_sig == old_sig and distros == self._wsl_distros:
            return
        self._pinned = self._apply_qa_order(deduped)
        self._pinned_keys = {
            _norm_path_key(d["path"]) for d in self._pinned if d.get("pinned", True)
        }
        self._wsl_distros = list(distros)

        # Incremental reconciliation keeps live `This PC`, `Network`, and expanded subtrees intact
        if self.tree.topLevelItemCount() > 0:
            self._reconcile_quick_access_and_linux()
        else:
            self._rebuild_tree()

    def _reconcile_quick_access_and_linux(self) -> None:
        """Update Quick Access top-level entries and Linux root in place without clearing the tree."""
        sep_idx = -1
        existing_qa: dict[str, QTreeWidgetItem] = {}
        linux_item_ref: QTreeWidgetItem | None = None
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            kind = str(top.data(0, _ROLE_KIND) or "")
            if kind == "sep":
                sep_idx = i
            elif sep_idx == -1 and kind in ("pinned", "quick_access"):
                pk = _norm_path_key(str(top.data(0, _ROLE_PATH) or ""))
                if pk:
                    existing_qa[pk] = top
            elif kind == "linux":
                linux_item_ref = top
        if sep_idx == -1:
            self._rebuild_tree()
            return

        self.tree.blockSignals(True)
        try:
            desired_keys = [_norm_path_key(p["path"]) for p in self._pinned]
            desired_set = set(desired_keys)

            # Remove QA rows no longer in Windows list (skipping any row currently mid-load)
            for pk, item in list(existing_qa.items()):
                if pk not in desired_set:
                    nk = _item_node_key(item)
                    if nk in self._inflight_loads:
                        continue
                    idx = self.tree.indexOfTopLevelItem(item)
                    if idx >= 0:
                        self._unindex_subtree(item)
                        self.tree.takeTopLevelItem(idx)
                        existing_qa.pop(pk, None)
                        sep_idx -= 1

            # Update existing rows in place, insert new ones right before `sep`, reorder gently
            insert_pos = 0
            for p in self._pinned:
                pk = _norm_path_key(p["path"])
                is_pin = bool(p.get("pinned", True))
                is_known = pk in self._known_folder_keys
                is_custom_pin = is_pin and not is_known
                exists = bool(p.get("exists", True))
                kind = "pinned" if is_pin else "quick_access"
                if pk in existing_qa:
                    it = existing_qa[pk]
                    it.setText(0, p["name"])
                    it.setData(0, _ROLE_KIND, kind)
                    it.setData(0, _ROLE_IS_KNOWN, is_known)
                    it.setData(0, _ROLE_IS_CUSTOM_PIN, is_custom_pin)
                    base_tip = self._build_tooltip(
                        p["name"], p["path"], kind=kind, is_known=is_known, is_custom_pin=is_custom_pin
                    )
                    it.setData(0, _ROLE_BASE_TOOLTIP, base_tip)
                    if not exists:
                        self._set_node_visual_state(it, "missing", "Folder no longer exists")
                    elif self.node_state(it) == "missing":
                        self._set_node_visual_state(it, "ok", "")
                    else:
                        it.setToolTip(0, base_tip)
                    cur_idx = self.tree.indexOfTopLevelItem(it)
                    if cur_idx != insert_pos and insert_pos <= sep_idx:
                        # Reorder only when needed without deleting item or children
                        was_exp = it.isExpanded()
                        self.tree.takeTopLevelItem(cur_idx)
                        self.tree.insertTopLevelItem(insert_pos, it)
                        it.setExpanded(was_exp)
                else:
                    new_it = self._make_folder_item(
                        None,
                        p["name"],
                        p["path"],
                        kind=kind,
                        section="qa",
                        expandable=True,
                        is_known=is_known,
                        is_custom_pin=is_custom_pin,
                        exists=exists,
                    )
                    self.tree.insertTopLevelItem(insert_pos, new_it)
                    sep_idx += 1
                    existing_qa[pk] = new_it
                insert_pos += 1

            # Reconcile Linux root in place (using item ref so QA inserts/removals never shift index)
            if self._wsl_distros:
                if linux_item_ref is None:
                    linux_item = QTreeWidgetItem(self.tree, ["Linux"])
                    linux_item.setData(0, _ROLE_KIND, "linux")
                    linux_item.setData(0, _ROLE_SECTION, "linux")
                    linux_item.setIcon(0, self._ic_linux if not self._ic_linux.isNull() else self._ic_folder)
                    linux_item.setToolTip(0, "Linux\nWindows Subsystem for Linux (WSL)")
                    linux_item.setData(0, _ROLE_BASE_TOOLTIP, "Linux\nWindows Subsystem for Linux (WSL)")
                    for distro in self._wsl_distros:
                        wsl_path = f"\\\\wsl.localhost\\{distro}"
                        self._make_folder_item(
                            linux_item,
                            distro,
                            wsl_path,
                            kind="wsl_distro",
                            section="linux",
                            icon=self._ic_linux if not self._ic_linux.isNull() else self._ic_folder,
                            expandable=True,
                            drive_info="WSL distribution",
                        )
                    linux_item.setExpanded("__root__:linux" in self._expanded_keys)
                else:
                    # Sync distros under existing Linux node
                    litem = linux_item_ref
                    existing_d = {
                        str(litem.child(j).text(0)): litem.child(j) for j in range(litem.childCount())
                    }
                    for dname in list(existing_d.keys()):
                        if dname not in self._wsl_distros:
                            ch = existing_d.pop(dname)
                            self._unindex_subtree(ch)
                            litem.removeChild(ch)
                    for distro in self._wsl_distros:
                        if distro not in existing_d:
                            self._make_folder_item(
                                litem,
                                distro,
                                f"\\\\wsl.localhost\\{distro}",
                                kind="wsl_distro",
                                section="linux",
                                icon=self._ic_linux if not self._ic_linux.isNull() else self._ic_folder,
                                expandable=True,
                                drive_info="WSL distribution",
                            )
            elif linux_item_ref is not None:
                cur_li = self.tree.indexOfTopLevelItem(linux_item_ref)
                self._unindex_subtree(linux_item_ref)
                if cur_li >= 0:
                    self.tree.takeTopLevelItem(cur_li)
        finally:
            self.tree.blockSignals(False)
            self.tree.viewport().update()

    def _register_item_path(self, item: QTreeWidgetItem, path_str: str) -> None:
        key = _norm_path_key(path_str)
        if not key:
            return
        self._items_by_path.setdefault(key, []).append(item)
        nk = _item_node_key(item)
        if nk:
            self._items_by_node_key[nk] = item

    def _on_path_icon_ready(self, path_str: str, icon: QIcon) -> None:
        key = _norm_path_key(path_str)
        for item in self._items_by_path.get(key, []):
            try:
                item.setIcon(0, icon)
            except RuntimeError:
                pass

    def _add_placeholder(self, parent: QTreeWidgetItem) -> None:
        ph = QTreeWidgetItem(parent, [""])
        ph.setData(0, _ROLE_KIND, _PLACEHOLDER_KIND)
        ph.setFlags(Qt.ItemFlag.NoItemFlags)

    @staticmethod
    def _build_tooltip(
        label: str,
        path_str: str,
        *,
        kind: str,
        is_known: bool = False,
        is_custom_pin: bool = False,
        drive_info: str = "",
    ) -> str:
        lines = [label] if label else []
        if path_str and path_str != label:
            lines.append(path_str)
        if drive_info:
            lines.append(drive_info)
        elif kind == "pinned":
            lines.append("Quick Access · Known folder" if is_known else "Pinned to Quick Access")
        elif kind == "quick_access":
            lines.append("Quick Access · Known folder" if is_known else "Quick Access · Recent")
        elif is_custom_pin:
            lines.append("Pinned to Quick Access")
        return "\n".join(lines)

    def _make_folder_item(
        self,
        parent: QTreeWidgetItem | QTreeWidget | None,
        label: str,
        path_str: str,
        *,
        kind: str = "folder",
        section: str = "qa",
        icon: QIcon | None = None,
        expandable: bool = True,
        is_known: bool = False,
        is_custom_pin: bool = False,
        drive_info: str = "",
        exists: bool = True,
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent, [label]) if parent is not None else QTreeWidgetItem([label])
        item.setData(0, _ROLE_PATH, path_str)
        item.setData(0, _ROLE_KIND, kind)
        item.setData(0, _ROLE_LOADED, False)
        item.setData(0, _ROLE_SECTION, section)
        item.setData(0, _ROLE_IS_KNOWN, bool(is_known))
        item.setData(0, _ROLE_IS_CUSTOM_PIN, bool(is_custom_pin))
        item.setData(0, _ROLE_DRIVE_INFO, drive_info)
        base_tip = self._build_tooltip(
            label,
            path_str,
            kind=kind,
            is_known=is_known,
            is_custom_pin=is_custom_pin,
            drive_info=drive_info,
        )
        item.setData(0, _ROLE_BASE_TOOLTIP, base_tip)
        item.setToolTip(0, base_tip)
        if icon is not None and not icon.isNull():
            item.setIcon(0, icon)
        else:
            item.setIcon(0, self.win_icons.folder_icon_for_path(Path(path_str), size=20))
        self._register_item_path(item, path_str)
        if expandable:
            self._add_placeholder(item)
        pkey = _norm_path_key(path_str)
        if not exists:
            self._set_node_visual_state(item, "missing", "Folder no longer exists")
        elif pkey in self._node_states:
            st, rsn = self._node_states[pkey]
            self._set_node_visual_state(item, st, rsn)
        return item

    def _rebuild_tree(self) -> None:
        self._rebuilding = True
        try:
            current_expanded = self._collect_expanded_keys()
            if self.tree.topLevelItemCount() > 0:
                expanded_to_restore = current_expanded
                self._expanded_keys = set(current_expanded)
            else:
                expanded_to_restore = set(self._expanded_keys)
            prev_scroll = self.tree.verticalScrollBar().value()

            prev_active = self.active_item()
            prev_active_path = str(prev_active.data(0, _ROLE_PATH) or "") if prev_active else self._current_path
            prev_active_section = (
                str(prev_active.data(0, _ROLE_SECTION) or "") if prev_active else (self._active_section_pref or "qa")
            )

            prev_cur = self.tree.currentItem()
            prev_cur_alive = _is_item_alive(prev_cur)
            prev_cur_kind = str(prev_cur.data(0, _ROLE_KIND) or "") if prev_cur_alive else ""
            prev_cur_path = str(prev_cur.data(0, _ROLE_PATH) or "") if prev_cur_alive else ""
            prev_cur_section = str(prev_cur.data(0, _ROLE_SECTION) or "") if prev_cur_alive else ""

            self._cancel_all_inflight()
            self.tree.blockSignals(True)
            self.tree.clear()
            self._items_by_path.clear()
            self._items_by_node_key.clear()
            self._active_item = None

            # 1. Quick Access folders: Windows known folders + custom pinned/frequent (no duplicates)
            qa_seen: set[str] = set()
            for p in self._pinned:
                label = p["name"]
                path_str = p["path"]
                pkey = _norm_path_key(path_str)
                if not pkey or pkey in qa_seen:
                    continue
                qa_seen.add(pkey)
                is_pin = bool(p.get("pinned", True))
                is_known = pkey in self._known_folder_keys
                is_custom_pin = is_pin and not is_known
                exists = bool(p.get("exists", True))
                it = self._make_folder_item(
                    self.tree,
                    label,
                    path_str,
                    kind="pinned" if is_pin else "quick_access",
                    section="qa",
                    expandable=True,
                    is_known=is_known,
                    is_custom_pin=is_custom_pin,
                    exists=exists,
                )
                nk = _item_node_key(it)
                if nk in expanded_to_restore:
                    self._start_node_load(it)
                    it.setExpanded(True)

            # Visual divider row before This PC (rendered as crisp 1px horizontal line)
            sep = QTreeWidgetItem(self.tree, ["─"])
            sep.setFlags(Qt.ItemFlag.NoItemFlags)
            sep.setData(0, _ROLE_KIND, "sep")

            # 2. This PC (drives and devices only — matches Windows 11 File Explorer)
            pc_item = QTreeWidgetItem(self.tree, ["This PC"])
            pc_item.setData(0, _ROLE_KIND, "this_pc")
            pc_item.setData(0, _ROLE_SECTION, "pc")
            pc_item.setToolTip(0, "This PC\nLocal and mapped drives")
            pc_item.setData(0, _ROLE_BASE_TOOLTIP, "This PC\nLocal and mapped drives")
            pc_item.setIcon(0, self._ic_this_pc if not self._ic_this_pc.isNull() else self._ic_folder)
            drives = get_local_and_mapped_drives()
            self._network_roots = {
                _norm_path_key(d["path"]) for d in drives if d["kind"] == "network"
            }
            for drv in drives:
                d_ic = get_drive_icon(drv["kind"], drv["path"], size=20)
                if drv["kind"] == "network":
                    drv_info = f"Network drive · {drv['remote']}" if drv["remote"] else "Network drive"
                elif drv["kind"] == "removable":
                    drv_info = "Removable drive"
                else:
                    drv_info = "Local fixed drive"
                drv_item = self._make_folder_item(
                    pc_item,
                    drv["name"],
                    drv["path"],
                    kind="drive",
                    section="pc",
                    icon=d_ic,
                    expandable=True,
                    drive_info=drv_info,
                )
                if "__root__:this_pc" in expanded_to_restore:
                    dk = _item_node_key(drv_item)
                    if dk in expanded_to_restore:
                        self._start_node_load(drv_item)
                        drv_item.setExpanded(True)
            pc_item.setExpanded("__root__:this_pc" in expanded_to_restore)

            # 3. Network (mapped SMB shares/hosts)
            net_item = QTreeWidgetItem(self.tree, ["Network"])
            net_item.setData(0, _ROLE_KIND, "network")
            net_item.setData(0, _ROLE_SECTION, "net")
            net_item.setIcon(0, self._ic_network if not self._ic_network.isNull() else self._ic_folder)
            net_item.setToolTip(0, "Network\nMapped network drives and SMB shares")
            net_item.setData(0, _ROLE_BASE_TOOLTIP, "Network\nMapped network drives and SMB shares")
            net_drives = [d for d in drives if d["kind"] == "network"]
            if net_drives:
                for drv in net_drives:
                    d_ic = get_drive_icon("network", drv["path"], size=20)
                    share_label = drv["remote"] or drv["name"]
                    net_child = self._make_folder_item(
                        net_item,
                        share_label,
                        drv["path"],
                        kind="network_share",
                        section="net",
                        icon=d_ic,
                        expandable=True,
                        drive_info=f"Mapped drive {drv['name']}" if drv["remote"] else "Network share",
                    )
                    if "__root__:network" in expanded_to_restore:
                        nk = _item_node_key(net_child)
                        if nk in expanded_to_restore:
                            self._start_node_load(net_child)
                            net_child.setExpanded(True)
            else:
                empty_net = QTreeWidgetItem(net_item, ["(No mapped network drives)"])
                empty_net.setData(0, _ROLE_KIND, _EMPTY_INFO_KIND)
                empty_net.setToolTip(0, "No mapped network drives detected")
                empty_net.setFlags(Qt.ItemFlag.NoItemFlags)
            net_item.setExpanded("__root__:network" in expanded_to_restore)

            # 4. Linux (only if WSL distros are installed)
            if self._wsl_distros:
                linux_item = QTreeWidgetItem(self.tree, ["Linux"])
                linux_item.setData(0, _ROLE_KIND, "linux")
                linux_item.setData(0, _ROLE_SECTION, "linux")
                linux_item.setIcon(0, self._ic_linux if not self._ic_linux.isNull() else self._ic_folder)
                linux_item.setToolTip(0, "Linux\nWindows Subsystem for Linux (WSL)")
                linux_item.setData(0, _ROLE_BASE_TOOLTIP, "Linux\nWindows Subsystem for Linux (WSL)")
                for distro in self._wsl_distros:
                    wsl_path = f"\\\\wsl.localhost\\{distro}"
                    linux_child = self._make_folder_item(
                        linux_item,
                        distro,
                        wsl_path,
                        kind="wsl_distro",
                        section="linux",
                        icon=self._ic_linux if not self._ic_linux.isNull() else self._ic_folder,
                        expandable=True,
                        drive_info="WSL distribution",
                    )
                    if "__root__:linux" in expanded_to_restore:
                        lk = _item_node_key(linux_child)
                        if lk in expanded_to_restore:
                            self._start_node_load(linux_child)
                            linux_child.setExpanded(True)
                linux_item.setExpanded("__root__:linux" in expanded_to_restore)

            # Restore active item (persistent highlight)
            if prev_active_path:
                active_target = self._resolve_item_for_path(
                    prev_active_path,
                    prefer_section=prev_active_section or "qa",
                )
                if active_target is not None:
                    self._active_item = active_target
                    self._active_section_pref = str(active_target.data(0, _ROLE_SECTION) or "qa")

            # Restore keyboard focus ring independently of `_active_item`
            cur_target: QTreeWidgetItem | None = None
            if prev_cur_kind in _VIRTUAL_ROOT_KINDS:
                for i in range(self.tree.topLevelItemCount()):
                    top = self.tree.topLevelItem(i)
                    if top.data(0, _ROLE_KIND) == prev_cur_kind:
                        cur_target = top
                        break
            elif prev_cur_path:
                cur_target = self._resolve_item_for_path(
                    prev_cur_path,
                    prefer_section=prev_cur_section or "qa",
                )
            elif self._active_item is not None:
                cur_target = self._active_item
            if cur_target is not None:
                self.tree.setCurrentItem(cur_target)

            self.tree.blockSignals(False)
            self.tree.doItemsLayout()
            self.tree.verticalScrollBar().setValue(prev_scroll)
            QTimer.singleShot(0, lambda v=prev_scroll: self.tree.verticalScrollBar().setValue(v))
        finally:
            self._rebuilding = False

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        nk = _item_node_key(item)
        if nk:
            self._expanded_keys.add(nk)
        if not item.data(0, _ROLE_LOADED):
            self._start_node_load(item)

    def _on_item_collapsed(self, item: QTreeWidgetItem) -> None:
        if self._rebuilding:
            return
        nk = _item_node_key(item)
        if nk:
            self._expanded_keys.discard(nk)
            if nk in self._inflight_loads:
                # Cancel/abandon pending load and restore placeholder for clean re-expand
                self._cancel_node_load(nk)
                self._clear_children(item)
                self._add_placeholder(item)
                item.setData(0, _ROLE_LOADED, False)
                self._set_node_visual_state(item, "", "")

    def activate_item(self, item: QTreeWidgetItem) -> None:
        """Activate a tree node (row click, Enter/Return, or inline Retry)."""
        if not _is_item_alive(item):
            return
        kind = str(item.data(0, _ROLE_KIND) or "")
        if kind in _NON_INTERACTIVE_KINDS:
            return
        if kind == _RETRY_KIND:
            parent = item.parent()
            if parent is not None:
                self.refresh_node(parent)
            return
        if kind in _VIRTUAL_ROOT_KINDS:
            item.setExpanded(not item.isExpanded())
            self.tree.viewport().update()
            return
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        if self._is_network_path(path_str, item):
            # Avoid synchronous SMB stat blocking on click — delegate to explorer / report offline if known
            st = self.node_state(item)
            if st == "offline":
                self.status_message.emit(f"Network location unreachable: {path_str}")
                return
        elif not Path(path_str).is_dir():
            self._set_node_visual_state(item, "missing", "Folder not found or moved")
            self.status_message.emit(f"Folder unavailable: {path_str}")
            return
        key = _norm_path_key(path_str)
        self._current_path = path_str
        section = str(item.data(0, _ROLE_SECTION) or "qa")
        self._active_section_pref = section
        if section in ("pc", "net", "linux"):
            self._pending_tree_nav_key = key
        else:
            self._pending_tree_nav_key = None
        self._set_active_item(item)
        self.folder_selected.emit(path_str)

    def _on_item_clicked(self, item: QTreeWidgetItem) -> None:
        if self.tree._suppress_next_click:
            self.tree._suppress_next_click = False
            return
        self.activate_item(item)

    def _resolve_item_for_path(
        self,
        path_str: str,
        *,
        prefer_section: str = "qa",
    ) -> QTreeWidgetItem | None:
        key = _norm_path_key(path_str)
        if not key:
            return None
        matches = [it for it in self._items_by_path.get(key, []) if _is_item_alive(it)]
        if not matches:
            return None
        for it in matches:
            if str(it.data(0, _ROLE_SECTION) or "") == prefer_section:
                return it
        matches.sort(key=lambda it: _SECTION_PRIORITY.get(str(it.data(0, _ROLE_SECTION) or ""), 99))
        return matches[0]

    def _set_active_item(self, item: QTreeWidgetItem | None) -> None:
        changed = item is not self._active_item
        self._active_item = item
        if item is not None:
            self._active_section_pref = str(item.data(0, _ROLE_SECTION) or "qa")
            if self.tree.currentItem() is not item:
                self.tree.blockSignals(True)
                self.tree.setCurrentItem(item)
                self.tree.blockSignals(False)
                changed = True
        if changed:
            self.tree.viewport().update()

    def sync_to_path(self, path_str: str, *, source: str = "external") -> None:
        """Highlight the matching node for `path_str` with dual-representation preference."""
        self._current_path = path_str
        key = _norm_path_key(path_str)
        if not key:
            self._pending_tree_nav_key = None
            self._set_active_item(None)
            return

        if (
            source == "external"
            and self._pending_tree_nav_key == key
            and _is_item_alive(self._active_item)
            and _norm_path_key(str(self._active_item.data(0, _ROLE_PATH) or "")) == key
        ):
            self._pending_tree_nav_key = None
            return

        self._pending_tree_nav_key = None
        prefer = (self._active_section_pref or "qa") if source == "tree" else "qa"
        target = self._resolve_item_for_path(path_str, prefer_section=prefer)
        self._set_active_item(target)

    def _is_pinned(self, path_str: str) -> bool:
        return _norm_path_key(path_str) in self._pinned_keys

    def is_renaming(self) -> bool:
        return self._rename_edit is not None and self._rename_edit.isVisible()

    def node_capabilities(self, item: QTreeWidgetItem | None) -> NodeCapabilities:
        """Single source of truth evaluating allowed actions for any tree row."""
        if item is None or not _is_item_alive(item):
            return NodeCapabilities()
        kind = str(item.data(0, _ROLE_KIND) or "")
        if kind in _NON_INTERACTIVE_KINDS:
            return NodeCapabilities()
        if kind == _RETRY_KIND:
            return NodeCapabilities(retry=True)
        if kind in _VIRTUAL_ROOT_KINDS:
            return NodeCapabilities(expand_toggle=True, refresh=True)

        section = str(item.data(0, _ROLE_SECTION) or "")
        path_str = str(item.data(0, _ROLE_PATH) or "")
        state = self.node_state(item)
        is_known = bool(item.data(0, _ROLE_IS_KNOWN))
        is_pin = self._is_pinned(path_str)
        is_qa = section == "qa"
        is_net = self._is_network_path(path_str, item)

        if kind == "drive":
            off = state in ("offline", "denied")
            return NodeCapabilities(
                open=not off,
                expand_toggle=True,
                copy_path=bool(path_str),
                reveal_explorer=bool(path_str) and not off,
                refresh=True,
                retry=off,
                properties=bool(path_str) and not off,
                is_offline_or_denied=off,
            )

        if state == "missing":
            return NodeCapabilities(
                unpin=is_qa and is_pin,
                unpin_remove=is_qa and not is_pin,
                copy_path=bool(path_str),
                refresh=True,
                retry=True,
                is_qa=is_qa,
                is_missing=True,
            )

        if state in ("offline", "denied"):
            return NodeCapabilities(
                copy_path=bool(path_str),
                retry=True,
                refresh=True,
                is_qa=is_qa,
                is_offline_or_denied=True,
            )

        if is_known:
            return NodeCapabilities(
                open=True,
                expand_toggle=True,
                unpin=is_pin,
                new_folder=True,
                copy_path=bool(path_str),
                reveal_explorer=bool(path_str),
                refresh=True,
                is_qa=is_qa,
            )

        if kind in ("network_share", "wsl_distro"):
            return NodeCapabilities(
                open=True,
                expand_toggle=True,
                pin=not is_pin,
                unpin=is_pin,
                copy_path=bool(path_str),
                reveal_explorer=bool(path_str),
                refresh=True,
            )

        # Custom Quick Access folder OR regular folder under pc/net/linux
        return NodeCapabilities(
            open=True,
            expand_toggle=True,
            pin=not is_pin,
            unpin=is_pin,
            new_folder=True,
            rename=True,
            delete_disk=True,
            delete_perm=not is_net,
            copy_path=bool(path_str),
            reveal_explorer=bool(path_str),
            refresh=True,
            is_qa=is_qa,
        )

    def _confirm(
        self,
        title: str,
        message: str,
        *,
        confirm_text: str = "Confirm",
        danger: bool = False,
    ) -> bool:
        if self._confirm_fn is not None:
            return bool(self._confirm_fn(title, message, confirm_text=confirm_text, danger=danger))
        return ask_confirm(self, title, message, confirm_text=confirm_text, danger=danger)

    def _push_undo(self, entry: dict) -> None:
        self._undo_stack.append(entry)
        if len(self._undo_stack) > 30:
            self._undo_stack.pop(0)

    def _remap_path_prefix(self, value: str, old_path: str, new_path: str) -> str:
        val_norm = _norm_path_key(value)
        old_norm = _norm_path_key(old_path)
        if not val_norm or not old_norm:
            return value
        if val_norm == old_norm:
            return new_path
        prefix = old_norm.rstrip("\\/") + "\\"
        if val_norm.startswith(prefix):
            rel = value[len(old_path.rstrip("\\/")) :].lstrip("\\/")
            return str(Path(new_path) / rel)
        return value

    def _apply_rename_in_tree(self, old_path: str, new_path: str) -> None:
        old_norm = _norm_path_key(old_path)
        new_name = Path(new_path).name

        # Update expanded keys covering old_path and descendants
        updated_exp: set[str] = set()
        for k in self._expanded_keys:
            if ":" in k and not k.startswith("__root__:"):
                sec, p = k.split(":", 1)
                if p == old_norm:
                    updated_exp.add(f"{sec}:{_norm_path_key(new_path)}")
                elif p.startswith(old_norm.rstrip("\\/") + "\\"):
                    suffix = p[len(old_norm.rstrip("\\/")) :]
                    updated_exp.add(f"{sec}:{_norm_path_key(new_path).rstrip(chr(92))}{suffix}")
                else:
                    updated_exp.add(k)
            else:
                updated_exp.add(k)
        self._expanded_keys = updated_exp

        # Update Quick Access metadata
        for d in self._pinned:
            remapped = self._remap_path_prefix(str(d.get("path") or ""), old_path, new_path)
            if remapped != d.get("path"):
                d["path"] = remapped
                if _norm_path_key(remapped) == _norm_path_key(new_path):
                    d["name"] = new_name
        self._pinned_keys = {
            _norm_path_key(d["path"]) for d in self._pinned if d.get("pinned", True)
        }

        # Update cached children keys referencing old_path or descendants
        old_parent_key = _norm_path_key(str(Path(old_path).parent))
        self._children_cache.pop(old_parent_key, None)
        self._children_cache.pop(old_norm, None)

        # Update live tree items matching old_path or descendants
        def _walk_update(item: QTreeWidgetItem) -> None:
            ps = str(item.data(0, _ROLE_PATH) or "")
            if ps:
                remapped = self._remap_path_prefix(ps, old_path, new_path)
                if remapped != ps:
                    item.setData(0, _ROLE_PATH, remapped)
                    if _norm_path_key(remapped) == _norm_path_key(new_path):
                        item.setText(0, new_name)
                    base_tip = self._build_tooltip(
                        item.text(0),
                        remapped,
                        kind=str(item.data(0, _ROLE_KIND) or "folder"),
                        is_known=bool(item.data(0, _ROLE_IS_KNOWN)),
                        is_custom_pin=bool(item.data(0, _ROLE_IS_CUSTOM_PIN)),
                        drive_info=str(item.data(0, _ROLE_DRIVE_INFO) or ""),
                    )
                    item.setData(0, _ROLE_BASE_TOOLTIP, base_tip)
                    item.setToolTip(0, base_tip)
            for j in range(item.childCount()):
                _walk_update(item.child(j))

        self._items_by_path.clear()
        self._items_by_node_key.clear()

        def _reindex(item: QTreeWidgetItem) -> None:
            ps = str(item.data(0, _ROLE_PATH) or "")
            if ps and str(item.data(0, _ROLE_KIND) or "") not in _NON_INTERACTIVE_KINDS:
                self._register_item_path(item, ps)
            for j in range(item.childCount()):
                _reindex(item.child(j))

        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            _walk_update(top)
            _reindex(top)

        if self._current_path:
            self._current_path = self._remap_path_prefix(self._current_path, old_path, new_path)

    def _ensure_rename_widgets(self) -> tuple[_InlineRenameEdit, QLabel]:
        if self._rename_edit is None:
            ed = _InlineRenameEdit(self.tree.viewport())
            ed.setObjectName("explorerRenameEdit")
            ed.commit_requested.connect(self.commit_inline_rename)
            ed.cancel_requested.connect(self.cancel_inline_rename)
            ed.hide()
            self._rename_edit = ed
        if self._rename_err_label is None:
            lbl = QLabel(self.tree.viewport())
            lbl.setWordWrap(True)
            lbl.hide()
            self._rename_err_label = lbl
        return self._rename_edit, self._rename_err_label

    def start_inline_rename(self, item: QTreeWidgetItem) -> bool:
        """Open inline rename editor on `item` if its capabilities allow rename."""
        caps = self.node_capabilities(item)
        if not caps.rename or not _is_item_alive(item):
            return False
        self.cancel_inline_rename(restore_focus=False)
        self.tree._clear_typeahead()
        self._rename_item = item
        ed, err_lbl = self._ensure_rename_widgets()
        vr = self.tree.visualRect(self.tree.indexFromItem(item))
        icon_w = self.tree.iconSize().width() + 8
        vw = self.tree.viewport().width()
        x = min(max(2, vr.left() + icon_w), max(2, vw - 80)) if vr.isValid() else 24
        y = max(0, vr.top() + 1) if vr.isValid() else 0
        w = max(80, vw - x - 6)
        h = max(20, (vr.height() - 2) if vr.isValid() else 22)
        ed.setGeometry(x, y, w, h)
        ed.setStyleSheet(
            f"background-color: {self._colors['input_bg']}; "
            f"color: {self._colors['text_strong']}; "
            f"border: 1px solid {self._colors['primary']}; "
            "border-radius: 2px; padding: 0px 4px;"
        )
        ed.setText(item.text(0))
        ed.selectAll()
        err_lbl.hide()
        ed.show()
        ed.setFocus()
        return True

    def cancel_inline_rename(self, *, restore_focus: bool = True) -> None:
        self._rename_item = None
        if self._rename_edit is not None:
            self._rename_edit.hide()
        if self._rename_err_label is not None:
            self._rename_err_label.hide()
        if restore_focus:
            self.tree.setFocus()

    def _show_rename_error(self, message: str) -> None:
        ed, err_lbl = self._ensure_rename_widgets()
        ed.setStyleSheet(
            f"background-color: {self._colors['input_bg']}; "
            f"color: {self._colors['text_strong']}; "
            f"border: 1px solid {self._colors['dlg_danger']}; "
            "border-radius: 2px; padding: 0px 4px;"
        )
        ed.setToolTip(message)
        err_lbl.setText(message)
        err_lbl.setStyleSheet(
            f"background-color: {self._colors['dlg_danger_bg']}; "
            f"color: {self._colors['dlg_danger']}; "
            f"border: 1px solid {self._colors['dlg_danger_border']}; "
            "border-radius: 3px; padding: 2px 6px; font-size: 7.5pt;"
        )
        g = ed.geometry()
        err_lbl.setGeometry(g.x(), g.bottom() + 2, max(160, g.width()), 24)
        err_lbl.adjustSize()
        err_lbl.show()
        err_lbl.raise_()

    def commit_inline_rename(self) -> bool:
        item = self._rename_item
        ed = self._rename_edit
        if item is None or ed is None or not _is_item_alive(item):
            self.cancel_inline_rename()
            return False
        old_path = str(item.data(0, _ROLE_PATH) or "")
        old_name = Path(old_path).name
        new_name = ed.text()

        # Collect sibling names for duplicate check
        siblings: list[str] = []
        parent_dir = Path(old_path).parent
        try:
            siblings = [p.name for p in parent_dir.iterdir()]
        except OSError:
            par_it = item.parent()
            if par_it is not None:
                siblings = [
                    par_it.child(i).text(0)
                    for i in range(par_it.childCount())
                    if par_it.child(i) is not item
                ]

        ok, err = validate_windows_folder_name(new_name, siblings, current_name=old_name)
        if not ok:
            self._show_rename_error(err)
            return False
        if new_name == old_name:
            self.cancel_inline_rename()
            return True

        new_path = str(parent_dir / new_name)
        try:
            if self._rename_fn is not None:
                self._rename_fn(old_path, new_path)
            else:
                os.rename(old_path, new_path)
        except OSError as exc:
            self._show_rename_error(f"Rename failed: {exc}")
            return False

        self.cancel_inline_rename()
        self._apply_rename_in_tree(old_path, new_path)
        self._push_undo({"kind": "rename", "old_path": old_path, "new_path": new_path})
        self.folder_renamed.emit(old_path, new_path)
        self.fs_mutated.emit(str(parent_dir))
        self.status_message.emit(f"Renamed '{old_name}' to '{new_name}'.")
        return True

    def create_new_folder(self, parent_item: QTreeWidgetItem) -> str | None:
        caps = self.node_capabilities(parent_item)
        if not caps.new_folder:
            return None
        parent_path = Path(str(parent_item.data(0, _ROLE_PATH) or ""))
        new_name = next_new_folder_name(parent_path)
        new_path = parent_path / new_name
        try:
            if self._mkdir_fn is not None:
                self._mkdir_fn(new_path)
            else:
                new_path.mkdir(parents=False, exist_ok=False)
        except OSError as exc:
            self.status_message.emit(f"Could not create folder: {exc}")
            return None
        pkey = _norm_path_key(str(parent_path))
        self._children_cache.pop(pkey, None)
        self._pending_rename_path = str(new_path)
        self.refresh_node(parent_item)
        parent_item.setExpanded(True)
        self.fs_mutated.emit(str(parent_path))
        self.status_message.emit(f"Created '{new_name}'.")
        return str(new_path)

    def copy_path(self, item: QTreeWidgetItem) -> bool:
        caps = self.node_capabilities(item)
        if not caps.copy_path:
            return False
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return False
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(path_str)
        self.status_message.emit(f"Copied path: {path_str}")
        return True

    def reveal_item(self, item: QTreeWidgetItem) -> None:
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        fn = self._reveal_fn or reveal_in_windows_explorer
        _ok, msg = fn(Path(path_str))
        self.status_message.emit(msg)

    def show_properties(self, item: QTreeWidgetItem) -> None:
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        fn = self._properties_fn or open_windows_properties
        _ok, msg = fn(Path(path_str))
        self.status_message.emit(msg)

    def toggle_pin(
        self,
        item_or_path: QTreeWidgetItem | str,
        *,
        pin: bool,
        record_undo: bool = True,
    ) -> None:
        path_str = (
            item_or_path
            if isinstance(item_or_path, str)
            else str(item_or_path.data(0, _ROLE_PATH) or "")
        )
        if not path_str:
            return
        p = Path(path_str)
        if self._pin_op_fn is not None:
            ok, msg = self._pin_op_fn(p, pin)
            if ok:
                pkey = _norm_path_key(path_str)
                if pin:
                    self._pinned_keys.add(pkey)
                else:
                    self._pinned_keys.discard(pkey)
                if record_undo:
                    self._push_undo({"kind": "pin", "path": path_str, "was_pinned": not pin})
            self.status_message.emit(msg)
            return
        if record_undo:
            self._push_undo({"kind": "pin", "path": path_str, "was_pinned": not pin})
        self._shell_pool.start(_PinOpTask(p, pin, self._cancel_event, self._pin_signals))

    def _remove_qa_entry_locally(self, item: QTreeWidgetItem) -> None:
        path_str = str(item.data(0, _ROLE_PATH) or "")
        pkey = _norm_path_key(path_str)
        was_pinned = self._is_pinned(path_str)
        self._pinned = [d for d in self._pinned if _norm_path_key(str(d.get("path") or "")) != pkey]
        self._pinned_keys.discard(pkey)
        self._reconcile_quick_access_and_linux()
        if was_pinned:
            self.toggle_pin(path_str, pin=False, record_undo=True)
        else:
            self.status_message.emit(f"Removed '{Path(path_str).name or path_str}' from Quick Access.")

    def delete_item(
        self,
        item: QTreeWidgetItem,
        *,
        permanent: bool = False,
        from_key: bool = False,
    ) -> bool:
        caps = self.node_capabilities(item)
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return False

        # Safe Delete key rule: on Quick Access rows, Del ONLY unpins/removes from QA (never deletes from disk!)
        if from_key and caps.is_qa and not permanent:
            if caps.unpin:
                self.toggle_pin(item, pin=False, record_undo=True)
                return True
            if caps.unpin_remove or caps.pin:
                self._remove_qa_entry_locally(item)
                return True
            return False

        if permanent:
            if not caps.delete_perm:
                return False
            name = Path(path_str).name or path_str
            if not self._confirm(
                "Permanently Delete Folder?",
                f"Permanently delete '{name}' and all its contents from disk?\n\nThis cannot be undone.",
                confirm_text="Delete Permanently",
                danger=True,
            ):
                return False
            try:
                if self._perm_delete_fn is not None:
                    self._perm_delete_fn(Path(path_str))
                else:
                    shutil.rmtree(path_str)
            except OSError as exc:
                self.status_message.emit(f"Permanent delete failed: {exc}")
                return False
            self._after_folder_deleted(item, path_str, f"Permanently deleted '{name}'.")
            return True

        if not caps.delete_disk:
            return False
        name = Path(path_str).name or path_str
        if not self._confirm(
            "Move Folder to Recycle Bin?",
            f"Move '{name}' to the Windows Recycle Bin?\n\nYou can restore it later from the Recycle Bin.",
            confirm_text="Move to Recycle Bin",
            danger=True,
        ):
            return False
        fn = self._recycle_fn or send_folder_to_recycle_bin
        ok, msg = fn(Path(path_str))
        if not ok:
            self.status_message.emit(msg)
            return False
        self._after_folder_deleted(item, path_str, msg)
        return True

    def _after_folder_deleted(self, item: QTreeWidgetItem, deleted_path: str, msg: str) -> None:
        parent_path = str(Path(deleted_path).parent)
        parent_item = item.parent() if _is_item_alive(item) else None
        del_norm = _norm_path_key(deleted_path)
        self._children_cache.pop(_norm_path_key(parent_path), None)
        self._children_cache.pop(del_norm, None)

        # Navigate safely to nearest surviving parent if active folder or ancestor was deleted
        cur_norm = _norm_path_key(self._current_path)
        fallback_parent = ""
        if cur_norm and (cur_norm == del_norm or cur_norm.startswith(del_norm.rstrip("\\/") + "\\")):
            fallback_parent = parent_path
            self._current_path = parent_path

        if parent_item is not None and _is_item_alive(parent_item):
            self.refresh_node(parent_item)
        else:
            self._reconcile_quick_access_and_linux()
        self.folder_deleted.emit(deleted_path, fallback_parent)
        self.fs_mutated.emit(parent_path)
        self.status_message.emit(msg)

    def undo_last_action(self) -> bool:
        """Focus-scoped Undo stack for safe reversible Explorer ops (rename, pin/unpin)."""
        if not self._undo_stack:
            self.status_message.emit("Nothing to undo in Explorer.")
            return False
        op = self._undo_stack.pop()
        kind = op.get("kind")
        if kind == "rename":
            old_path = str(op["old_path"])
            new_path = str(op["new_path"])
            try:
                if self._rename_fn is not None:
                    self._rename_fn(new_path, old_path)
                else:
                    os.rename(new_path, old_path)
            except OSError as exc:
                self.status_message.emit(f"Undo rename failed: {exc}")
                return False
            self._apply_rename_in_tree(new_path, old_path)
            self.folder_renamed.emit(new_path, old_path)
            self.fs_mutated.emit(str(Path(old_path).parent))
            self.status_message.emit(f"Undid rename: restored '{Path(old_path).name}'.")
            return True
        if kind == "pin":
            path_str = str(op["path"])
            was_pinned = bool(op["was_pinned"])
            self.toggle_pin(path_str, pin=was_pinned, record_undo=False)
            self.status_message.emit(
                f"Undid: {'pinned' if was_pinned else 'unpinned'} '{Path(path_str).name}'."
            )
            return True
        if kind == "qa_reorder":
            prev_order = list(op.get("prev_order") or [])
            self._qa_order = list(prev_order[:_MAX_QA_ORDER])
            if prev_order:
                self._pinned = self._apply_qa_order(self._pinned)
            self._reconcile_quick_access_and_linux()
            self.status_message.emit("Undid Quick Access reorder.")
            return True
        if kind == "move":
            moves = list(op.get("moves") or [])
            restored = 0
            touched_parents: set[str] = set()
            for orig_src, cur_dst in reversed(moves):
                try:
                    if Path(orig_src).exists():
                        continue
                    if self._move_fn is not None:
                        self._move_fn(cur_dst, orig_src)
                    else:
                        shutil.move(cur_dst, orig_src)
                    restored += 1
                    touched_parents.add(str(Path(orig_src).parent))
                    touched_parents.add(str(Path(cur_dst).parent))
                except OSError:
                    continue
            for pp in touched_parents:
                pk = _norm_path_key(pp)
                self._children_cache.pop(pk, None)
                pit = self._resolve_item_for_path(pp)
                if pit is not None:
                    self.refresh_node(pit)
                self.fs_mutated.emit(pp)
            if restored:
                self.status_message.emit(f"Undid move ({restored} item{'s' if restored != 1 else ''}).")
                return True
            self.status_message.emit("Could not undo move (destination already exists or unavailable).")
            return False
        return False

    def validate_drop_target(
        self,
        item: QTreeWidgetItem | None,
        src_paths: list[str],
    ) -> tuple[bool, str]:
        """Validate whether `src_paths` may be dropped onto `item` using centralized capabilities."""
        if item is None or not _is_item_alive(item) or not src_paths:
            return False, ""
        caps = self.node_capabilities(item)
        state = self.node_state(item)
        if state in ("missing", "offline", "denied") or not caps.open:
            return False, f"Cannot drop onto '{item.text(0)}' ({state or 'unavailable'})."
        dest_dir = str(item.data(0, _ROLE_PATH) or "")
        if not dest_dir:
            return False, "Invalid destination folder."
        dest_norm = _norm_path_key(dest_dir)
        all_same_parent = True
        for sp in src_paths:
            if not sp:
                continue
            if is_same_or_descendant(dest_dir, sp):
                return False, "Cannot drop a folder into itself or one of its subfolders."
            if _norm_path_key(str(Path(sp).parent)) != dest_norm:
                all_same_parent = False
        if all_same_parent:
            return False, "Items are already in this folder."
        return True, ""

    def execute_drop(
        self,
        src_paths: list[str],
        dest_item: QTreeWidgetItem,
        *,
        mode: str = "copy",
    ) -> bool:
        """Execute a validated Move or Copy drop with collision protection and Undo support."""
        dest_dir = Path(str(dest_item.data(0, _ROLE_PATH) or ""))
        if not str(dest_dir):
            return False
        moved_pairs: list[tuple[str, str]] = []
        done_count = 0
        renamed_count = 0
        touched_parents: set[str] = {str(dest_dir)}

        for raw_src in src_paths:
            src = Path(raw_src)
            target, was_renamed = resolve_collision_path(dest_dir, src.name)
            try:
                if mode == "move":
                    if self._move_fn is not None:
                        self._move_fn(str(src), str(target))
                    else:
                        shutil.move(str(src), str(target))
                    moved_pairs.append((str(src), str(target)))
                    touched_parents.add(str(src.parent))
                else:
                    if self._copy_fn is not None:
                        self._copy_fn(str(src), str(target))
                    elif src.is_dir():
                        shutil.copytree(str(src), str(target))
                    else:
                        shutil.copy2(str(src), str(target))
                done_count += 1
                if was_renamed:
                    renamed_count += 1
            except OSError as exc:
                self.status_message.emit(f"{mode.title()} failed for '{src.name}': {exc}")

        if done_count <= 0:
            return False
        if mode == "move" and moved_pairs:
            self._push_undo({"kind": "move", "moves": moved_pairs})

        for pp in touched_parents:
            pk = _norm_path_key(pp)
            self._children_cache.pop(pk, None)
            pit = self._resolve_item_for_path(pp)
            if pit is not None and pit.isExpanded():
                self.refresh_node(pit)
            self.fs_mutated.emit(pp)

        verb = "Moved" if mode == "move" else "Copied"
        suffix = f" ({renamed_count} auto-renamed)" if renamed_count else ""
        self.status_message.emit(
            f"{verb} {done_count} item{'s' if done_count != 1 else ''} to '{dest_dir.name}'{suffix}."
        )
        return True

    def reorder_quick_access(self, src_norm_key: str, insert_row: int) -> bool:
        """Reorder a top-level Quick Access item cleanly, persist order, and push Undo."""
        sep_idx = self._qa_separator_index()
        if sep_idx <= 0:
            return False
        cur_keys = [
            _norm_path_key(str(self.tree.topLevelItem(i).data(0, _ROLE_PATH) or ""))
            for i in range(sep_idx)
        ]
        src_key = _norm_path_key(src_norm_key)
        if src_key not in cur_keys:
            return False
        old_idx = cur_keys.index(src_key)
        target_idx = max(0, min(sep_idx, int(insert_row)))
        if target_idx == old_idx or target_idx == old_idx + 1:
            return False

        prev_order = list(cur_keys)
        new_keys = list(cur_keys)
        moved = new_keys.pop(old_idx)
        if target_idx > old_idx:
            target_idx -= 1
        new_keys.insert(target_idx, moved)

        self._qa_order = new_keys[:_MAX_QA_ORDER]
        self._pinned = self._apply_qa_order(self._pinned)
        self._reconcile_quick_access_and_linux()
        self._push_undo({"kind": "qa_reorder", "prev_order": prev_order})
        self.status_message.emit("Reordered Quick Access.")
        return True

    def build_context_menu(self, item: QTreeWidgetItem | None) -> tuple[QMenu, dict[str, object]]:
        """Build a capability-aware context menu for `item` (or panel menu if empty area)."""
        menu = QMenu(self)
        actions: dict[str, object] = {}

        if item is None or not _is_item_alive(item) or str(item.data(0, _ROLE_KIND) or "") in _NON_INTERACTIVE_KINDS:
            actions["refresh_all"] = menu.addAction(lucide_icon("refresh-cw", size=14), "Refresh All\tF5")
            actions["collapse_all"] = menu.addAction(lucide_icon("chevrons-down-up", size=14), "Collapse All")
            actions["reveal_active"] = menu.addAction(lucide_icon("locate-fixed", size=14), "Reveal Active Folder")
            return menu, actions

        caps = self.node_capabilities(item)
        kind = str(item.data(0, _ROLE_KIND) or "")

        if kind == _RETRY_KIND:
            actions["retry"] = menu.addAction(lucide_icon("rotate-ccw", size=14), "Retry")
            return menu, actions

        if kind in _VIRTUAL_ROOT_KINDS:
            exp_lbl = "Collapse" if item.isExpanded() else "Expand"
            actions["expand_toggle"] = menu.addAction(lucide_icon("folder-open", size=14), exp_lbl)
            actions["refresh_all"] = menu.addAction(lucide_icon("refresh-cw", size=14), "Refresh\tF5")
            return menu, actions

        # Open
        a_open = menu.addAction(lucide_icon("folder-open", size=14), "Open\tEnter")
        a_open.setEnabled(caps.open)
        actions["open"] = a_open

        if caps.retry:
            a_retry = menu.addAction(lucide_icon("rotate-ccw", size=14), "Retry")
            actions["retry"] = a_retry

        # Pin / Unpin (clearly separated from filesystem delete!)
        if caps.pin or caps.unpin or caps.unpin_remove:
            menu.addSeparator()
            if caps.unpin:
                actions["unpin"] = menu.addAction(lucide_icon("x", size=14), "Unpin from Quick Access")
            elif caps.unpin_remove:
                actions["unpin_remove"] = menu.addAction(lucide_icon("x", size=14), "Remove from Quick Access")
            elif caps.pin:
                actions["pin"] = menu.addAction(lucide_icon("pin", size=14), "Pin to Quick Access")

        menu.addSeparator()
        if kind != "drive":
            a_new = menu.addAction(lucide_icon("folder-plus", size=14), "New Folder")
            a_new.setEnabled(caps.new_folder)
            actions["new_folder"] = a_new

            a_ren = menu.addAction(lucide_icon("pencil", size=14), "Rename…\tF2")
            a_ren.setEnabled(caps.rename)
            actions["rename"] = a_ren

        a_copy = menu.addAction(lucide_icon("copy", size=14), "Copy Path\tCtrl+Shift+C")
        a_copy.setEnabled(caps.copy_path)
        actions["copy_path"] = a_copy

        a_rev = menu.addAction(lucide_icon("external-link", size=14), "Reveal in Windows Explorer")
        a_rev.setEnabled(caps.reveal_explorer)
        actions["reveal_explorer"] = a_rev

        a_ref = menu.addAction(lucide_icon("refresh-cw", size=14), "Refresh\tF5")
        a_ref.setEnabled(caps.refresh)
        actions["refresh"] = a_ref

        if caps.properties:
            actions["properties"] = menu.addAction(lucide_icon("info", size=14), "Properties")

        if kind != "drive":
            menu.addSeparator()
            del_lbl = (
                "Delete Folder (Recycle Bin)…" if caps.is_qa else "Delete (Recycle Bin)…\tDel"
            )
            a_del = menu.addAction(lucide_icon("trash", size=14), del_lbl)
            a_del.setEnabled(caps.delete_disk)
            actions["delete_disk"] = a_del

        return menu, actions

    def _dispatch_context_action(
        self,
        item: QTreeWidgetItem | None,
        chosen: object,
        actions: dict[str, object],
    ) -> None:
        if chosen is None:
            return
        if chosen is actions.get("refresh_all"):
            self.refresh_all()
        elif chosen is actions.get("collapse_all"):
            self.collapse_all()
        elif chosen is actions.get("reveal_active"):
            self.reveal_active()
        elif item is None or not _is_item_alive(item):
            return
        elif chosen is actions.get("open"):
            self.activate_item(item)
        elif chosen is actions.get("expand_toggle"):
            item.setExpanded(not item.isExpanded())
        elif chosen is actions.get("retry"):
            target = item.parent() if str(item.data(0, _ROLE_KIND) or "") == _RETRY_KIND else item
            if target is not None:
                self.refresh_node(target)
        elif chosen is actions.get("pin"):
            self.toggle_pin(item, pin=True)
        elif chosen is actions.get("unpin"):
            self.toggle_pin(item, pin=False)
        elif chosen is actions.get("unpin_remove"):
            self._remove_qa_entry_locally(item)
        elif chosen is actions.get("new_folder"):
            self.create_new_folder(item)
        elif chosen is actions.get("rename"):
            self.start_inline_rename(item)
        elif chosen is actions.get("copy_path"):
            self.copy_path(item)
        elif chosen is actions.get("reveal_explorer"):
            self.reveal_item(item)
        elif chosen is actions.get("refresh"):
            self.refresh_node(item)
        elif chosen is actions.get("properties"):
            self.show_properties(item)
        elif chosen is actions.get("delete_disk"):
            self.delete_item(item, permanent=False, from_key=False)

    def _show_context_menu_at(self, item: QTreeWidgetItem | None, pos: QPoint) -> None:
        self._context_target_item = (
            item if (item is not None and _is_item_alive(item) and item is not self._active_item) else None
        )
        self.tree.viewport().update()
        menu, actions = self.build_context_menu(item)
        try:
            chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        finally:
            self._context_target_item = None
            self.tree.viewport().update()
            self.tree.setFocus()
        self._dispatch_context_action(item, chosen, actions)

    def _on_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        self._show_context_menu_at(item, pos)

    def _on_pin_op_done(self, ok: bool, msg: str) -> None:
        if self._shutting_down:
            return
        self.status_message.emit(msg)
        if ok:
            QTimer.singleShot(300, self.refresh_windows_lists)
