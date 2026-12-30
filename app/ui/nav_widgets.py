"""Navigation tree widget, delegate, capabilities, and async loader tasks."""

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


_MIME_QA_REORDER = "application/x-labelit-qa-reorder"
_SPRING_LOAD_MS = 600
_SPRING_TICK_MS = 100
_MAX_QA_ORDER = 100
from app.ui.dialog_base import ask_confirm
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import theme_colors


@dataclass(frozen=True)
class NodeCapabilities:
    """Single source of truth for what context-menu and keyboard actions a node supports."""

    open: bool = False
    expand_toggle: bool = False
    pin: bool = False
    unpin: bool = False
    unpin_remove: bool = False
    new_folder: bool = False
    rename: bool = False
    delete_disk: bool = False
    delete_perm: bool = False
    copy_path: bool = False
    reveal_explorer: bool = False
    refresh: bool = False
    retry: bool = False
    properties: bool = False
    is_qa: bool = False
    is_missing: bool = False
    is_offline_or_denied: bool = False


class _InlineRenameEdit(QLineEdit):
    """Inline folder-rename editor strictly isolated from tree keyboard shortcuts."""

    commit_requested = Signal()
    cancel_requested = Signal()

    def event(self, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ShortcutOverride:
            if event.key() in (
                Qt.Key.Key_Escape,
                Qt.Key.Key_Return,
                Qt.Key.Key_Enter,
                Qt.Key.Key_Backspace,
                Qt.Key.Key_Delete,
                Qt.Key.Key_F2,
                Qt.Key.Key_Space,
            ) or (event.key() == Qt.Key.Key_Z and event.modifiers() == Qt.KeyboardModifier.ControlModifier):
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        k = event.key()
        if k == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
            event.accept()
            return
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.commit_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        # Only cancel when user explicitly moves focus elsewhere (ignore window deactivation / repaint)
        if self.isVisible() and event.reason() in (
            Qt.FocusReason.MouseFocusReason,
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
        ):
            self.cancel_requested.emit()

_ROLE_PATH = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_ROLE_LOADED = Qt.ItemDataRole.UserRole + 2
_ROLE_SECTION = Qt.ItemDataRole.UserRole + 3
_ROLE_IS_CUSTOM_PIN = Qt.ItemDataRole.UserRole + 4
_ROLE_IS_KNOWN = Qt.ItemDataRole.UserRole + 5
_ROLE_DRIVE_INFO = Qt.ItemDataRole.UserRole + 6
_ROLE_NODE_STATE = Qt.ItemDataRole.UserRole + 7     # ""|"ok"|"loading"|"offline"|"denied"|"missing"|"error"
_ROLE_NODE_REASON = Qt.ItemDataRole.UserRole + 8
_ROLE_BASE_TOOLTIP = Qt.ItemDataRole.UserRole + 9

_PLACEHOLDER_KIND = "__placeholder__"
_LOADING_KIND = "__loading__"
_EMPTY_INFO_KIND = "__empty_info__"
_ERROR_INFO_KIND = "__error_info__"
_RETRY_KIND = "__retry__"

_NON_INTERACTIVE_KINDS = (
    _PLACEHOLDER_KIND,
    _LOADING_KIND,
    _EMPTY_INFO_KIND,
    _ERROR_INFO_KIND,
    "sep",
)
_VIRTUAL_ROOT_KINDS = ("this_pc", "network", "linux")
_ENUMERABLE_KINDS = (
    "pinned",
    "quick_access",
    "user_folder",
    "drive",
    "network_share",
    "wsl_distro",
    "folder",
)
_EXPANDABLE_KINDS = (*_ENUMERABLE_KINDS, *_VIRTUAL_ROOT_KINDS)

_ROW_HEIGHT = 24
_SEP_ROW_HEIGHT = 13
_SECTION_PRIORITY = {"qa": 0, "pc": 1, "net": 2, "linux": 3}
_TYPEAHEAD_RESET_MS = 700
_TYPEAHEAD_ALLOWED = set("abcdefghijklmnopqrstuvwxyz0123456789-_")
_MAX_PERSISTED_EXPANDED = 500
_CACHE_TTL_LOCAL_S = 30.0
_CACHE_TTL_NET_S = 45.0
_DEFAULT_LOCAL_TIMEOUT_MS = 3000
_DEFAULT_NET_TIMEOUT_MS = 6000
_SPINNER_INTERVAL_MS = 90

_NET_WINERRORS = {53, 64, 67, 1203, 1219, 1222, 1231, 1236, 1265, 1326}


def _norm_path_key(path_str: str) -> str:
    """Normalize a Windows path consistently while keeping drive roots like 'c:\\' intact."""
    raw = str(path_str or "").strip()
    if not raw:
        return ""
    p = os.path.normcase(os.path.normpath(raw))
    if len(p) == 2 and p[1] == ":":
        return p + "\\"
    if len(p) == 3 and p[1:3] == ":\\":
        return p
    return p.rstrip("\\/")


def _item_node_key(item: QTreeWidgetItem) -> str:
    """Stable key identifying a tree node across rebuilds and restarts."""
    kind = str(item.data(0, _ROLE_KIND) or "")
    if kind in _VIRTUAL_ROOT_KINDS:
        return f"__root__:{kind}"
    path_str = str(item.data(0, _ROLE_PATH) or "")
    pkey = _norm_path_key(path_str)
    if not pkey:
        return ""
    section = str(item.data(0, _ROLE_SECTION) or "pc")
    return f"{section}:{pkey}"


def _classify_os_error(exc: OSError, is_net: bool) -> tuple[str, str]:
    """Map an OSError to a distinct node state ('offline'|'denied'|'missing'|'error') + plain reason."""
    winerr = getattr(exc, "winerror", None)
    err = getattr(exc, "errno", None)
    if isinstance(exc, PermissionError) or err in (errno.EACCES, errno.EPERM) or winerr == 5:
        return "denied", f"Access denied ({exc.strerror or exc})"
    if winerr in _NET_WINERRORS or err in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT, errno.ECONNRESET):
        return "offline", f"Network location unreachable ({exc.strerror or exc})"
    if isinstance(exc, FileNotFoundError) or err == errno.ENOENT or winerr in (2, 3):
        if is_net:
            return "offline", f"Network path unreachable ({exc.strerror or exc})"
        return "missing", f"Folder not found or moved ({exc.strerror or exc})"
    return "error", str(exc) or exc.__class__.__name__


def _default_list_subdirs(path_str: str, show_hidden: bool) -> list[tuple[str, str]]:
    """Enumerate up to 300 sorted child directories (safe to call from worker threads)."""
    with os.scandir(path_str) as it:
        subdirs: list[tuple[str, str]] = []
        for entry in it:
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
                if not show_hidden and is_hidden_or_system(entry.name, st):
                    continue
                subdirs.append((entry.name, entry.path))
            except OSError:
                continue
    subdirs.sort(key=lambda pair: pair[0].lower())
    return subdirs[:300]


def _item_depth(index: QModelIndex) -> int:
    depth = 0
    cur = index.parent()
    while cur.isValid():
        depth += 1
        cur = cur.parent()
    return depth


def _is_item_alive(item: QTreeWidgetItem | None) -> bool:
    if item is None:
        return False
    try:
        _ = item.data(0, _ROLE_KIND)
        return True
    except RuntimeError:
        return False


def _is_typing_focus(widget: QObject | None) -> bool:
    cur = widget
    while isinstance(cur, QWidget):
        if isinstance(cur, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return not cur.isReadOnly()
        if isinstance(cur, QComboBox) and cur.isEditable():
            return True
        cur = cur.parentWidget()
    return False


class _ExplorerItemDelegate(QStyledItemDelegate):
    """Paints Explorer row icon, elided label, state badge, and inline Retry/status rows."""

    def __init__(self, pane: "ExplorerNavPane"):
        super().__init__(pane.tree)
        self.pane = pane

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        kind = index.data(_ROLE_KIND)
        if kind == "sep":
            return QSize(option.rect.width(), _SEP_ROW_HEIGHT)
        return QSize(option.rect.width(), _ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        kind = index.data(_ROLE_KIND)
        if kind == "sep":
            return

        tree = self.pane.tree
        colors = self.pane._colors
        item = tree.itemFromIndex(index)
        node_state = str(index.data(_ROLE_NODE_STATE) or "")
        is_disabled = (
            not bool(option.state & QStyle.StateFlag.State_Enabled)
            or kind in (_PLACEHOLDER_KIND, _LOADING_KIND, _EMPTY_INFO_KIND, _ERROR_INFO_KIND)
            or (item is not None and not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled))
        )
        is_active = (item is not None) and (item is self.pane._active_item) and not is_disabled
        has_focus = tree.hasFocus()
        is_hovered = (index == tree._hovered_index) and not is_disabled

        painter.save()
        rect = option.rect
        icon_size = tree.iconSize().width()
        x = rect.left() + 2

        # Draw icon vertically centered (smaller 13px Lucide icon for inline status/retry rows)
        if kind in (_ERROR_INFO_KIND, _RETRY_KIND):
            ic_sz = 13
            icon = index.data(Qt.ItemDataRole.DecorationRole)
            if isinstance(icon, QIcon) and not icon.isNull():
                iy = rect.top() + (rect.height() - ic_sz) // 2
                icon.paint(painter, QRect(x + 2, iy, ic_sz, ic_sz), Qt.AlignmentFlag.AlignCenter)
                x += ic_sz + 8
        else:
            icon = index.data(Qt.ItemDataRole.DecorationRole)
            if isinstance(icon, QIcon) and not icon.isNull():
                iy = rect.top() + (rect.height() - icon_size) // 2
                mode = (
                    QIcon.Mode.Disabled
                    if (is_disabled or node_state == "missing")
                    else QIcon.Mode.Normal
                )
                icon.paint(painter, QRect(x, iy, icon_size, icon_size), Qt.AlignmentFlag.AlignCenter, mode)
                x += icon_size + 6
            else:
                x += 4

        # Reserve right edge slot for state badge (offline/denied/missing/error) OR QA pin/clock badge
        badge_name = ""
        badge_color = ""
        if node_state == "offline":
            badge_name = "wifi-off"
            badge_color = colors["unsaved_fg"]
        elif node_state == "denied":
            badge_name = "lock"
            badge_color = colors["dlg_danger"]
        elif node_state == "missing":
            badge_name = "info"
            badge_color = colors["unsaved_fg"]
        elif node_state == "error":
            badge_name = "info"
            badge_color = colors["dlg_danger"]
        else:
            is_custom_pin = bool(index.data(_ROLE_IS_CUSTOM_PIN))
            is_known = bool(index.data(_ROLE_IS_KNOWN))
            if (not is_known) and (kind in ("pinned", "quick_access")):
                badge_name = "pin" if is_custom_pin else "clock"
                badge_color = (
                    colors["nav_pin_hover_fg"] if (is_hovered or is_active) else colors["nav_pin_fg"]
                )

        right_pad = 6
        badge_size = 11
        badge_rect: QRect | None = None
        if badge_name:
            bx = rect.right() - badge_size - 6
            by = rect.top() + (rect.height() - badge_size) // 2
            badge_rect = QRect(bx, by, badge_size, badge_size)
            right_pad = badge_size + 12

        text_rect = QRect(x, rect.top(), max(0, rect.right() - x - right_pad), rect.height())
        if kind == _RETRY_KIND:
            fg = QColor(colors["link_fg"])
        elif kind == _ERROR_INFO_KIND:
            err_kind = str(index.data(_ROLE_NODE_STATE) or "")
            fg = QColor(colors["dlg_danger"] if err_kind in ("denied", "error") else colors["unsaved_fg"])
        elif is_disabled or node_state == "missing":
            fg = QColor(colors["nav_disabled_fg"])
        elif is_active and has_focus:
            fg = QColor(colors["nav_active_focused_fg"])
        elif is_active:
            fg = QColor(colors["text_strong"])
        else:
            fg = QColor(colors["text"])

        painter.setFont(option.font)
        painter.setPen(fg)
        fm = QFontMetrics(option.font)
        raw_text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        elided = fm.elidedText(raw_text, Qt.TextElideMode.ElideRight, text_rect.width())
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextSingleLine),
            elided,
        )

        if badge_rect is not None and badge_name:
            pix = lucide_pixmap(badge_name, color=badge_color, size=badge_size)
            if not pix.isNull():
                painter.drawPixmap(badge_rect, pix)

        painter.restore()


class _ExplorerTreeWidget(QTreeWidget):
    """QTreeWidget with Phase 1 visuals, Phase 2 mouse/keyboard engine, and Phase 3 spinner/refresh."""

    def __init__(self, pane: "ExplorerNavPane"):
        super().__init__(pane)
        self.pane = pane
        self._hovered_index = QModelIndex()
        self._press_on_chevron = False
        self._suppress_next_click = False
        self._drag_start_pos: QPoint | None = None
        self._drop_hover_item: QTreeWidgetItem | None = None
        self._drop_hover_valid = False
        self._drop_hover_mode = ""  # "move" | "copy" | ""
        self._qa_reorder_insert_row: int = -1
        self._spring_target_item: QTreeWidgetItem | None = None
        self._spring_progress = 0.0
        self._spring_timer = QTimer(self)
        self._spring_timer.setSingleShot(True)
        self._spring_timer.setInterval(_SPRING_LOAD_MS)
        self._spring_timer.timeout.connect(self._on_spring_timeout)
        self._spring_anim_timer = QTimer(self)
        self._spring_anim_timer.setInterval(_SPRING_TICK_MS)
        self._spring_anim_timer.timeout.connect(self._on_spring_tick)
        self._typeahead_buf = ""
        self._typeahead_timer = QTimer(self)
        self._typeahead_timer.setSingleShot(True)
        self._typeahead_timer.setInterval(_TYPEAHEAD_RESET_MS)
        self._typeahead_timer.timeout.connect(self._clear_typeahead)

        self.setObjectName("explorerTree")
        self.setMouseTracking(True)
        self.setTabKeyNavigation(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setExpandsOnDoubleClick(False)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setAccessibleName("Explorer navigation tree")
        self.setAccessibleDescription(
            "Folders, pinned Quick Access locations, drives, and network shares"
        )

    def _cancel_spring_load(self) -> None:
        if self._spring_timer.isActive():
            self._spring_timer.stop()
        if self._spring_anim_timer.isActive():
            self._spring_anim_timer.stop()
        if self._spring_target_item is not None or self._spring_progress != 0.0:
            self._spring_target_item = None
            self._spring_progress = 0.0
            self.viewport().update()

    def _schedule_spring_load(self, item: QTreeWidgetItem | None) -> None:
        if (
            item is None
            or not _is_item_alive(item)
            or not self._is_expandable_item(item)
            or item.isExpanded()
        ):
            self._cancel_spring_load()
            return
        if item is self._spring_target_item and self._spring_timer.isActive():
            return
        self._spring_target_item = item
        self._spring_progress = 0.15
        self._spring_timer.start()
        if not self._spring_anim_timer.isActive():
            self._spring_anim_timer.start()
        self.viewport().update()

    def _on_spring_tick(self) -> None:
        if self._spring_target_item is None or not self._spring_timer.isActive():
            self._spring_anim_timer.stop()
            return
        self._spring_progress = min(1.0, self._spring_progress + (_SPRING_TICK_MS / _SPRING_LOAD_MS))
        self.viewport().update()

    def _on_spring_timeout(self) -> None:
        item = self._spring_target_item
        self._cancel_spring_load()
        if item is not None and _is_item_alive(item) and not item.isExpanded():
            item.setExpanded(True)
            self.viewport().update()

    def _clear_drag_feedback(self) -> None:
        self._cancel_spring_load()
        changed = (
            self._drop_hover_item is not None
            or self._qa_reorder_insert_row != -1
            or bool(self._drop_hover_mode)
        )
        self._drop_hover_item = None
        self._drop_hover_valid = False
        self._drop_hover_mode = ""
        self._qa_reorder_insert_row = -1
        self.viewport().unsetCursor()
        if changed:
            self.viewport().update()

    def _clear_typeahead(self) -> None:
        self._typeahead_buf = ""
        if self._typeahead_timer.isActive():
            self._typeahead_timer.stop()

    def typeahead_buffer(self) -> str:
        return self._typeahead_buf

    def _is_interactive_item(self, item: QTreeWidgetItem | None) -> bool:
        if not _is_item_alive(item):
            return False
        kind = str(item.data(0, _ROLE_KIND) or "")
        return kind not in _NON_INTERACTIVE_KINDS

    def _is_expandable_item(self, item: QTreeWidgetItem | None) -> bool:
        if not _is_item_alive(item):
            return False
        kind = str(item.data(0, _ROLE_KIND) or "")
        if kind == _RETRY_KIND:
            return False
        return kind in _EXPANDABLE_KINDS or item.childCount() > 0

    def _visible_interactive_items(self) -> list[QTreeWidgetItem]:
        """Return all currently visible interactive items (including inline Retry rows)."""
        out: list[QTreeWidgetItem] = []

        def _walk(item: QTreeWidgetItem) -> None:
            if item.isHidden():
                return
            if self._is_interactive_item(item):
                out.append(item)
            if item.isExpanded():
                for i in range(item.childCount()):
                    _walk(item.child(i))

        for i in range(self.topLevelItemCount()):
            _walk(self.topLevelItem(i))
        return out

    def _first_interactive_child(self, item: QTreeWidgetItem) -> QTreeWidgetItem | None:
        for i in range(item.childCount()):
            child = item.child(i)
            if not child.isHidden() and self._is_interactive_item(child):
                return child
        return None

    def _focus_item(self, item: QTreeWidgetItem | None) -> None:
        """Move keyboard focus ring (`currentItem`) without changing `_active_item` or navigating."""
        if item is None or not self._is_interactive_item(item):
            return
        self.blockSignals(True)
        self.setCurrentItem(item)
        self.blockSignals(False)
        self.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)
        self.viewport().update()

    def _is_chevron_hit(self, pos, index: QModelIndex) -> bool:
        """Return True strictly inside this row's own chevron slot `[vr.left() - indent, vr.left())`."""
        if not index.isValid():
            return False
        item = self.itemFromIndex(index)
        if not self._is_expandable_item(item):
            return False
        vr = self.visualRect(index)
        if not vr.isValid():
            return False
        left_edge = max(0, vr.left() - self.indentation())
        return left_edge <= pos.x() < vr.left() and vr.top() <= pos.y() <= vr.bottom()

    def _handle_typeahead(self, ch: str) -> bool:
        ch_low = ch.lower()
        # Exclude inline Retry rows from random type-ahead jumps
        items = [
            it
            for it in self._visible_interactive_items()
            if str(it.data(0, _ROLE_KIND) or "") != _RETRY_KIND
        ]
        if not items:
            return False

        cur = self.currentItem()
        cur_idx = items.index(cur) if cur in items else -1

        if len(ch_low) == 1 and self._typeahead_buf == ch_low:
            matches = [it for it in items if it.text(0).lower().startswith(ch_low)]
            if matches:
                nxt = matches[(matches.index(cur) + 1) % len(matches)] if cur in matches else matches[0]
                self._focus_item(nxt)
            self._typeahead_timer.start()
            return True

        candidate = self._typeahead_buf + ch_low
        start = (cur_idx + 1) if (not self._typeahead_buf and cur_idx >= 0) else 0
        ordered = items[start:] + items[:start] if start else items
        match = next((it for it in ordered if it.text(0).lower().startswith(candidate)), None)
        if match is not None:
            self._typeahead_buf = candidate
            self._typeahead_timer.start()
            self._focus_item(match)
            return True
        self._typeahead_buf = candidate
        self._typeahead_timer.start()
        return True

    def event(self, event) -> bool:  # noqa: N802
        # Keep tree-scoped shortcuts here while focused (never leak/collide with MainWindow)
        if event.type() == QEvent.Type.ShortcutOverride and self.hasFocus():
            k = event.key()
            m = event.modifiers()
            if k in (Qt.Key.Key_Escape, Qt.Key.Key_F2, Qt.Key.Key_Delete, Qt.Key.Key_Menu):
                event.accept()
                return True
            if k == Qt.Key.Key_F10 and m == Qt.KeyboardModifier.ShiftModifier:
                event.accept()
                return True
            if k == Qt.Key.Key_F5 and m == Qt.KeyboardModifier.NoModifier:
                event.accept()
                return True
            if k == Qt.Key.Key_R and m == Qt.KeyboardModifier.ControlModifier:
                event.accept()
                return True
            if k == Qt.Key.Key_F and m == Qt.KeyboardModifier.ControlModifier:
                event.accept()
                return True
            if k == Qt.Key.Key_Z and m == Qt.KeyboardModifier.ControlModifier:
                event.accept()
                return True
            if k == Qt.Key.Key_C and m == (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.pane.is_renaming() or not self.hasFocus() or _is_typing_focus(QApplication.focusWidget()):
            super().keyPressEvent(event)
            return

        key = event.key()
        mods = event.modifiers()
        alt_only = mods == Qt.KeyboardModifier.AltModifier
        ctrl_only = mods == Qt.KeyboardModifier.ControlModifier
        ctrl_shift = mods == (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        no_mods = mods in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
        shift_only = mods == Qt.KeyboardModifier.ShiftModifier

        # Shift+F10 / Menu key -> context menu anchored to focused row
        if (key == Qt.Key.Key_F10 and shift_only) or (key == Qt.Key.Key_Menu and no_mods):
            self._clear_typeahead()
            cur = self.currentItem()
            if cur is not None and _is_item_alive(cur):
                vr = self.visualRect(self.indexFromItem(cur))
                pos = vr.center() if vr.isValid() else QPoint(24, 24)
            else:
                pos = QPoint(24, 24)
            self.pane._show_context_menu_at(cur, pos)
            event.accept()
            return

        # Ctrl+Shift+C -> Copy full path
        if key == Qt.Key.Key_C and ctrl_shift:
            self._clear_typeahead()
            cur = self.currentItem()
            if cur is not None:
                self.pane.copy_path(cur)
            event.accept()
            return

        # Ctrl+F -> open inline tree filter (strictly while tree has focus; never hijacks center Search!)
        if key == Qt.Key.Key_F and ctrl_only:
            self._clear_typeahead()
            self.pane.open_inline_filter()
            event.accept()
            return

        # Ctrl+Z -> focus-scoped Undo (rename / pin / unpin / move / QA reorder)
        if key == Qt.Key.Key_Z and ctrl_only:
            self._clear_typeahead()
            self.pane.undo_last_action()
            event.accept()
            return

        # F2 -> Inline Rename
        if key == Qt.Key.Key_F2 and no_mods:
            self._clear_typeahead()
            cur = self.currentItem()
            if cur is not None:
                self.pane.start_inline_rename(cur)
            event.accept()
            return

        # Delete (safe QA unpin OR Recycle Bin confirm) / Shift+Delete (permanent confirm)
        if key == Qt.Key.Key_Delete and (no_mods or shift_only):
            self._clear_typeahead()
            cur = self.currentItem()
            if cur is not None:
                self.pane.delete_item(cur, permanent=shift_only, from_key=True)
            event.accept()
            return

        # F5 / Ctrl+R: refresh focused node or full tree
        if (key == Qt.Key.Key_F5 and no_mods) or (key == Qt.Key.Key_R and ctrl_only):
            self._clear_typeahead()
            cur = self.currentItem()
            if cur is not None and _is_item_alive(cur):
                ckind = str(cur.data(0, _ROLE_KIND) or "")
                if ckind == _RETRY_KIND and cur.parent() is not None:
                    self.pane.refresh_node(cur.parent())
                elif ckind in _ENUMERABLE_KINDS:
                    self.pane.refresh_node(cur)
                else:
                    self.pane.refresh_all()
            else:
                self.pane.refresh_all()
            event.accept()
            return

        # History / Parent navigation shortcuts
        if alt_only:
            if key == Qt.Key.Key_Left:
                self._clear_typeahead()
                self.pane.back_requested.emit()
                event.accept()
                return
            if key == Qt.Key.Key_Right:
                self._clear_typeahead()
                self.pane.forward_requested.emit()
                event.accept()
                return
            if key == Qt.Key.Key_Up:
                self._clear_typeahead()
                self.pane.up_requested.emit()
                event.accept()
                return
            super().keyPressEvent(event)
            return

        # Leave other Ctrl/Meta shortcuts (Ctrl+B, Ctrl+K, Ctrl+F, etc.) to MainWindow
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            super().keyPressEvent(event)
            return

        if key == Qt.Key.Key_Escape:
            if self.pane.is_filter_open():
                self.pane.close_inline_filter()
                event.accept()
                return
            self._clear_typeahead()
            self.setFocus()
            event.accept()
            return

        if key == Qt.Key.Key_Backspace and no_mods:
            self._clear_typeahead()
            self.pane.up_requested.emit()
            event.accept()
            return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and no_mods:
            self._clear_typeahead()
            cur = self.currentItem()
            if cur is not None and self._is_interactive_item(cur):
                self.pane.activate_item(cur)
            event.accept()
            return

        if key == Qt.Key.Key_Space and no_mods:
            if self._typeahead_buf and self._typeahead_timer.isActive():
                self._handle_typeahead(" ")
                event.accept()
                return
            cur = self.currentItem()
            if cur is not None and _is_item_alive(cur):
                if str(cur.data(0, _ROLE_KIND) or "") == _RETRY_KIND:
                    self.pane.activate_item(cur)
                elif self._is_expandable_item(cur):
                    cur.setExpanded(not cur.isExpanded())
                    self.viewport().update()
            event.accept()
            return

        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and no_mods:
            self._clear_typeahead()
            items = self._visible_interactive_items()
            if not items:
                event.accept()
                return
            cur = self.currentItem()
            if cur in items:
                idx = items.index(cur)
                nxt_idx = max(0, idx - 1) if key == Qt.Key.Key_Up else min(len(items) - 1, idx + 1)
            else:
                nxt_idx = 0 if key == Qt.Key.Key_Down else len(items) - 1
            self._focus_item(items[nxt_idx])
            event.accept()
            return

        if key == Qt.Key.Key_Home and no_mods:
            self._clear_typeahead()
            items = self._visible_interactive_items()
            if items:
                self._focus_item(items[0])
            event.accept()
            return

        if key == Qt.Key.Key_End and no_mods:
            self._clear_typeahead()
            items = self._visible_interactive_items()
            if items:
                self._focus_item(items[-1])
            event.accept()
            return

        if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) and no_mods:
            self._clear_typeahead()
            items = self._visible_interactive_items()
            if not items:
                event.accept()
                return
            step = max(1, self.viewport().height() // max(1, _ROW_HEIGHT))
            cur = self.currentItem()
            idx = items.index(cur) if cur in items else 0
            nxt_idx = max(0, idx - step) if key == Qt.Key.Key_PageUp else min(len(items) - 1, idx + step)
            self._focus_item(items[nxt_idx])
            event.accept()
            return

        if key == Qt.Key.Key_Right and no_mods:
            self._clear_typeahead()
            cur = self.currentItem()
            if cur is not None and self._is_expandable_item(cur):
                if not cur.isExpanded():
                    cur.setExpanded(True)
                    self.viewport().update()
                else:
                    first_child = self._first_interactive_child(cur)
                    if first_child is not None:
                        self._focus_item(first_child)
            event.accept()
            return

        if key == Qt.Key.Key_Left and no_mods:
            self._clear_typeahead()
            cur = self.currentItem()
            if cur is not None:
                if cur.isExpanded():
                    cur.setExpanded(False)
                    self.viewport().update()
                else:
                    parent = cur.parent()
                    if parent is not None and self._is_interactive_item(parent):
                        self._focus_item(parent)
            event.accept()
            return

        if no_mods or shift_only:
            txt = event.text()
            if len(txt) == 1 and txt.lower() in _TYPEAHEAD_ALLOWED:
                self._handle_typeahead(txt)
                event.accept()
                return

        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # Suppress accidental scroll orb on middle-click over folder rows
        if event.button() == Qt.MouseButton.MiddleButton:
            pos = event.position().toPoint()
            idx = self.indexAt(pos)
            if idx.isValid():
                event.accept()
                return
            super().mousePressEvent(event)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position().toPoint()
        idx = self.indexAt(pos)
        if idx.isValid() and self._is_chevron_hit(pos, idx):
            self._press_on_chevron = True
            self._suppress_next_click = True
            item = self.itemFromIndex(idx)
            if item is not None and self._is_expandable_item(item):
                item.setExpanded(not item.isExpanded())
                self.viewport().update()
            event.accept()
            return
        self._press_on_chevron = False
        self._suppress_next_click = False
        self._drag_start_pos = pos
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_start_pos = None
        if event.button() == Qt.MouseButton.LeftButton and self._press_on_chevron:
            self._press_on_chevron = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        pos = event.position().toPoint()
        idx = self.indexAt(pos)
        if not idx.isValid():
            super().mouseDoubleClickEvent(event)
            return
        item = self.itemFromIndex(idx)
        if self._is_chevron_hit(pos, idx):
            if item is not None and self._is_expandable_item(item):
                item.setExpanded(not item.isExpanded())
                self.viewport().update()
            event.accept()
            return
        if item is not None and self._is_interactive_item(item) and self._is_expandable_item(item):
            item.setExpanded(not item.isExpanded())
            self.viewport().update()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if (
            self._drag_start_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (pos - self._drag_start_pos).manhattanLength() >= QApplication.startDragDistance()
        ):
            idx = self.indexAt(self._drag_start_pos)
            item = self.itemFromIndex(idx) if idx.isValid() else None
            self._drag_start_pos = None
            if item is not None and _is_item_alive(item):
                kind = str(item.data(0, _ROLE_KIND) or "")
                sec = str(item.data(0, _ROLE_SECTION) or "")
                path_str = str(item.data(0, _ROLE_PATH) or "")
                if path_str and kind in _ENUMERABLE_KINDS:
                    mime = QMimeData()
                    mime.setUrls([QUrl.fromLocalFile(path_str)])
                    if sec == "qa" and item.parent() is None and kind in ("pinned", "quick_access"):
                        mime.setData(_MIME_QA_REORDER, _norm_path_key(path_str).encode("utf-8"))
                    drag = QDrag(self)
                    drag.setMimeData(mime)
                    drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.MoveAction)
                    self._clear_drag_feedback()
                    return
        idx = self.indexAt(pos)
        if idx != self._hovered_index:
            self._hovered_index = idx
            self.viewport().update()
        super().mouseMoveEvent(event)

    def _qa_drop_insert_row(self, pos: QPoint, item: QTreeWidgetItem | None) -> int:
        """Return insertion row index inside Quick Access block when dragging near an edge, else -1."""
        sep_idx = self.pane._qa_separator_index()
        if sep_idx <= 0 or item is None or item.parent() is not None:
            return -1
        kind = str(item.data(0, _ROLE_KIND) or "")
        if kind not in ("pinned", "quick_access"):
            return -1
        row_idx = self.indexOfTopLevelItem(item)
        if row_idx < 0 or row_idx >= sep_idx:
            return -1
        vr = self.visualRect(self.indexFromItem(item))
        if not vr.isValid():
            return -1
        rel_y = pos.y() - vr.top()
        edge = max(5, int(vr.height() * 0.25))
        if rel_y <= edge:
            return row_idx
        if rel_y >= vr.height() - edge:
            return row_idx + 1
        return -1

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime.hasFormat(_MIME_QA_REORDER) or mime.hasUrls():
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        pos = event.position().toPoint()
        item = self.itemAt(pos)

        # Case 1: Quick Access vertical drag-to-reorder (edge zones show 2px insertion line)
        if mime.hasFormat(_MIME_QA_REORDER):
            ins = self._qa_drop_insert_row(pos, item)
            if ins >= 0:
                self._cancel_spring_load()
                self._drop_hover_item = None
                self._drop_hover_mode = ""
                self._qa_reorder_insert_row = ins
                self.viewport().unsetCursor()
                self.viewport().update()
                event.setDropAction(Qt.DropAction.MoveAction)
                event.accept()
                return
            self._qa_reorder_insert_row = -1

        # Case 2: Internal or OS Explorer file/folder drop onto a sidebar folder
        if mime.hasUrls():
            src_paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()]
            valid, _reason = self.pane.validate_drop_target(item, src_paths)
            self._drop_hover_item = item
            self._drop_hover_valid = valid
            if valid and item is not None:
                dest_dir = str(item.data(0, _ROLE_PATH) or "")
                mods = event.modifiers()
                mode = compute_drop_effect(
                    src_paths,
                    dest_dir,
                    ctrl=bool(mods & Qt.KeyboardModifier.ControlModifier),
                    shift=bool(mods & Qt.KeyboardModifier.ShiftModifier),
                )
                self._drop_hover_mode = mode
                self.viewport().unsetCursor()
                self._schedule_spring_load(item)
                event.setDropAction(
                    Qt.DropAction.MoveAction if mode == "move" else Qt.DropAction.CopyAction
                )
                event.accept()
            else:
                self._drop_hover_mode = ""
                self._cancel_spring_load()
                self.viewport().setCursor(Qt.CursorShape.ForbiddenCursor)
                event.ignore()
            self.viewport().update()
            return

        self._clear_drag_feedback()
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._clear_drag_feedback()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        try:
            # QA drag-to-reorder takes priority when dropped on an edge zone
            if mime.hasFormat(_MIME_QA_REORDER):
                ins = self._qa_drop_insert_row(pos, item)
                if ins >= 0:
                    key_bytes = bytes(mime.data(_MIME_QA_REORDER))
                    src_key = key_bytes.decode("utf-8", errors="ignore")
                    if self.pane.reorder_quick_access(src_key, ins):
                        event.setDropAction(Qt.DropAction.MoveAction)
                        event.accept()
                        return

            if mime.hasUrls():
                src_paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()]
                valid, reason = self.pane.validate_drop_target(item, src_paths)
                if not valid or item is None:
                    if reason:
                        self.pane.status_message.emit(reason)
                    event.ignore()
                    return
                dest_dir = str(item.data(0, _ROLE_PATH) or "")
                mods = event.modifiers()
                mode = compute_drop_effect(
                    src_paths,
                    dest_dir,
                    ctrl=bool(mods & Qt.KeyboardModifier.ControlModifier),
                    shift=bool(mods & Qt.KeyboardModifier.ShiftModifier),
                )
                ok = self.pane.execute_drop(src_paths, item, mode=mode)
                if ok:
                    event.setDropAction(
                        Qt.DropAction.MoveAction if mode == "move" else Qt.DropAction.CopyAction
                    )
                    event.accept()
                else:
                    event.ignore()
                return
            event.ignore()
        finally:
            self._clear_drag_feedback()

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hovered_index.isValid():
            self._hovered_index = QModelIndex()
            self.viewport().update()
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        cur = self.currentItem()
        if cur is None or not self._is_interactive_item(cur):
            target = self.pane.active_item()
            if target is not None and self._is_interactive_item(target):
                self._focus_item(target)
            else:
                items = self._visible_interactive_items()
                if items:
                    self._focus_item(items[0])
        self.viewport().update()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._clear_typeahead()
        super().focusOutEvent(event)
        self.viewport().update()

    def drawRow(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:  # noqa: N802
        kind = index.data(_ROLE_KIND)
        colors = self.pane._colors
        vw = self.viewport().width()
        row_rect = QRect(0, option.rect.top(), vw, option.rect.height())

        if kind == "sep":
            painter.save()
            mid_y = row_rect.top() + row_rect.height() // 2
            painter.setPen(QPen(QColor(colors["nav_divider"]), 1))
            painter.drawLine(8, mid_y, max(8, vw - 8), mid_y)
            painter.restore()
            return

        item = self.itemFromIndex(index)
        node_state = str(index.data(_ROLE_NODE_STATE) or "")
        is_disabled = (
            kind in (_PLACEHOLDER_KIND, _LOADING_KIND, _EMPTY_INFO_KIND, _ERROR_INFO_KIND)
            or (item is not None and not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled))
        )
        has_focus = self.hasFocus()
        is_active = (item is not None) and (item is self.pane._active_item) and not is_disabled
        is_hovered = (index == self._hovered_index) and not is_disabled
        is_kb_focused = has_focus and (item is not None) and (item is self.currentItem()) and not is_disabled

        # 1. Full-width state background & thin left accent bar
        row_bg: QColor | None = None
        painter.save()
        if is_active and has_focus:
            row_bg = QColor(colors["nav_active_focused_bg"])
            painter.fillRect(row_rect, row_bg)
            painter.fillRect(
                QRect(0, row_rect.top() + 2, 2, max(1, row_rect.height() - 4)),
                QColor(colors["nav_active_accent"]),
            )
        elif is_active:
            row_bg = QColor(colors["nav_active_bg"])
            painter.fillRect(row_rect, row_bg)
            painter.fillRect(
                QRect(0, row_rect.top() + 2, 2, max(1, row_rect.height() - 4)),
                QColor(colors["nav_active_accent"]),
            )
        elif is_hovered:
            row_bg = QColor(colors["nav_hover_bg"])
            painter.fillRect(row_rect, row_bg)

        # 2. Subtle 1px vertical indent guides for expanded levels (depth >= 1)
        depth = _item_depth(index)
        if depth >= 1:
            indent = self.indentation()
            guide_pen = QPen(QColor(colors["nav_guide"]), 1)
            painter.setPen(guide_pen)
            for lvl in range(depth):
                gx = lvl * indent + (indent // 2)
                painter.drawLine(gx, row_rect.top(), gx, row_rect.bottom())
        painter.restore()

        # Subtle hairline separating Windows known folders (Desktop-Videos) from custom Quick Access folders
        if (
            index.parent().isValid() is False
            and kind in ("pinned", "quick_access")
            and not bool(index.data(_ROLE_IS_KNOWN))
            and index.row() > 0
        ):
            prev_item = self.topLevelItem(index.row() - 1)
            if prev_item is not None and bool(prev_item.data(0, _ROLE_IS_KNOWN)):
                painter.save()
                painter.setPen(QPen(QColor(colors["nav_divider"]), 1))
                painter.drawLine(12, row_rect.top(), max(12, vw - 12), row_rect.top())
                painter.restore()

        # 3. Suppress default Qt selection/focus fill and let Qt draw branch chevron + delegate
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.StateFlag.State_Selected
        opt.state &= ~QStyle.StateFlag.State_HasFocus
        super().drawRow(painter, opt, index)

        # 4. Replace branch chevron with inline rotating spinner ONLY on actively loading node
        if node_state == "loading" and kind in _ENUMERABLE_KINDS:
            vr = self.visualRect(index)
            indent = self.indentation()
            slot_x = max(0, vr.left() - indent)
            slot_rect = QRect(slot_x + 1, row_rect.top() + 1, max(10, indent - 2), row_rect.height() - 2)
            painter.save()
            painter.fillRect(slot_rect, row_bg or QColor(colors["side"]))
            sz = 10
            cx = slot_rect.center().x()
            cy = slot_rect.center().y()
            arc_rect = QRect(cx - sz // 2, cy - sz // 2, sz, sz)
            pen = QPen(QColor(colors["nav_active_accent"]), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(pen)
            start_angle = -self.pane._spinner_frame * 45 * 16
            painter.drawArc(arc_rect, start_angle, 240 * 16)
            painter.restore()

        # 5. Crisp 1px inset keyboard focus ring, context-menu outline, or drop target feedback
        is_drop_target = item is not None and item is self._drop_hover_item
        is_ctx_target = (
            item is not None
            and item is self.pane._context_target_item
            and item is not self.pane._active_item
        )
        if is_drop_target:
            painter.save()
            if self._drop_hover_valid:
                tint = QColor(colors["primary"])
                tint.setAlpha(38)
                painter.fillRect(row_rect, tint)
                painter.setPen(QPen(QColor(colors["primary"]), 1))
                painter.drawRect(row_rect.adjusted(0, 0, -1, -1))
                if self._drop_hover_mode:
                    badge_txt = "Move" if self._drop_hover_mode == "move" else "Copy"
                    fm = QFontMetrics(option.font)
                    bw = fm.horizontalAdvance(badge_txt) + 10
                    br = QRect(row_rect.right() - bw - 6, row_rect.top() + 3, bw, max(14, row_rect.height() - 6))
                    painter.fillRect(br, QColor(colors["primary"]))
                    painter.setPen(QColor("#FFFFFF"))
                    painter.drawText(br, int(Qt.AlignmentFlag.AlignCenter), badge_txt)
            else:
                tint = QColor(colors["dlg_danger"])
                tint.setAlpha(36)
                painter.fillRect(row_rect, tint)
                painter.setPen(QPen(QColor(colors["dlg_danger"]), 1))
                painter.drawRect(row_rect.adjusted(0, 0, -1, -1))
            painter.restore()
        elif is_ctx_target:
            painter.save()
            pen = QPen(QColor(colors["nav_focus_ring"]), 1, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRect(row_rect.adjusted(0, 0, -1, -1))
            painter.restore()
        elif is_kb_focused:
            painter.save()
            painter.setPen(QPen(QColor(colors["nav_focus_ring"]), 1))
            painter.drawRect(row_rect.adjusted(0, 0, -1, -1))
            painter.restore()

        # 6. Spring-loaded auto-expand progress bar (subtle 2px accent underline)
        if item is not None and item is self._spring_target_item and self._spring_progress > 0.0:
            painter.save()
            pw = max(6, int(row_rect.width() * min(1.0, self._spring_progress)))
            painter.fillRect(QRect(0, row_rect.bottom() - 2, pw, 2), QColor(colors["primary"]))
            painter.restore()

        # 7. Crisp 2px horizontal insertion line during Quick Access drag-to-reorder
        if self._qa_reorder_insert_row >= 0 and not index.parent().isValid():
            r_idx = index.row()
            if r_idx == self._qa_reorder_insert_row:
                painter.save()
                painter.fillRect(QRect(6, row_rect.top(), max(10, vw - 12), 2), QColor(colors["primary"]))
                painter.restore()
            elif r_idx + 1 == self._qa_reorder_insert_row:
                painter.save()
                painter.fillRect(QRect(6, row_rect.bottom() - 1, max(10, vw - 12), 2), QColor(colors["primary"]))
                painter.restore()


class _NavLoadSignals(QObject):
    loaded = Signal(int, list, list)  # (shell_gen, pinned_folders, wsl_distros)


class _NavLoadTask(QRunnable):
    def __init__(
        self,
        shell_gen: int,
        cancel_event: threading.Event,
        signals: _NavLoadSignals,
    ):
        super().__init__()
        self.shell_gen = shell_gen
        self.cancel_event = cancel_event
        self.signals = signals

    def run(self) -> None:
        if self.cancel_event.is_set():
            return
        pinned = fetch_quick_access_pinned(cancel_event=self.cancel_event)
        if self.cancel_event.is_set():
            return
        distros = fetch_wsl_distros(cancel_event=self.cancel_event)
        if self.cancel_event.is_set():
            return
        self.signals.loaded.emit(self.shell_gen, pinned, distros)


class _ChildLoadSignals(QObject):
    # (node_key, node_gen, global_gen, path_str, ok, subdirs, err_state, err_reason)
    done = Signal(str, int, int, str, bool, list, str, str)


class _ChildLoadTask(QRunnable):
    def __init__(
        self,
        node_key: str,
        node_gen: int,
        global_gen: int,
        path_str: str,
        show_hidden: bool,
        is_net: bool,
        dir_lister: Callable[[str], list[tuple[str, str]]] | None,
        cancel_event: threading.Event,
        signals: _ChildLoadSignals,
    ):
        super().__init__()
        self.node_key = node_key
        self.node_gen = node_gen
        self.global_gen = global_gen
        self.path_str = path_str
        self.show_hidden = show_hidden
        self.is_net = is_net
        self.dir_lister = dir_lister
        self.cancel_event = cancel_event
        self.signals = signals

    def run(self) -> None:
        if self.cancel_event.is_set():
            return
        try:
            if self.dir_lister is not None:
                subdirs = list(self.dir_lister(self.path_str))
            else:
                subdirs = _default_list_subdirs(self.path_str, self.show_hidden)
            if self.cancel_event.is_set():
                return
            self.signals.done.emit(
                self.node_key, self.node_gen, self.global_gen, self.path_str, True, subdirs, "ok", ""
            )
        except OSError as exc:
            if self.cancel_event.is_set():
                return
            state, reason = _classify_os_error(exc, self.is_net)
            self.signals.done.emit(
                self.node_key, self.node_gen, self.global_gen, self.path_str, False, [], state, reason
            )
        except Exception as exc:
            if self.cancel_event.is_set():
                return
            self.signals.done.emit(
                self.node_key, self.node_gen, self.global_gen, self.path_str, False, [], "error", str(exc)
            )


class _PinOpSignals(QObject):
    done = Signal(bool, str)


class _PinOpTask(QRunnable):
    def __init__(self, path: Path, pin: bool, cancel_event: threading.Event, signals: _PinOpSignals):
        super().__init__()
        self.path = path
        self.pin = pin
        self.cancel_event = cancel_event
        self.signals = signals

    def run(self) -> None:
        if self.cancel_event.is_set():
            return
        ok, msg = (
            pin_folder_to_quick_access(self.path)
            if self.pin
            else unpin_folder_from_quick_access(self.path)
        )
        if not self.cancel_event.is_set():
            self.signals.done.emit(ok, msg)
