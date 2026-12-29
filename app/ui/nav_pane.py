"""Windows 11 File Explorer-style left navigation pane.

Sections:
1. Quick Access  (Windows known folders + custom pinned/frequent folders from Windows Shell)
2. This PC       (local/mapped drives and devices only, lazy expandable)
3. Network       (mapped SMB shares/drives)
4. Linux         (shown only if WSL distros are installed, lazy expandable)

(Home and Gallery are intentionally omitted from the Explorer pane; the top-bar Home icon returns to the main layout.)

Phase 1 + Phase 2 scope:
- Visual integrity, hierarchy, subtle 1px indent guides, custom-pin/recent indicators, divider
- Distinct tokens for Rest, Hover, Active (unfocused), Keyboard Focused, Active+Focused, Disabled
- Shared active-path sync with dual-representation rule (prefer clicked/activated entry; otherwise QA)
- Single Tab stop with Qt tree accessibility metadata
- Mouse semantics: chevron-only toggles expand/collapse; row label/icon navigates; double-click toggles
- Full focus-scoped keyboard matrix + 700ms type-ahead jump with repeated-letter cycling
- Rebuild & restart preservation of nested expanded keys, scroll position, active & focused items
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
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
    fetch_quick_access_pinned,
    fetch_wsl_distros,
    get_drive_icon,
    get_known_user_folders,
    get_local_and_mapped_drives,
    get_virtual_shell_icon,
    pin_folder_to_quick_access,
    unpin_folder_from_quick_access,
)
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import theme_colors

_ROLE_PATH = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_ROLE_LOADED = Qt.ItemDataRole.UserRole + 2
_ROLE_SECTION = Qt.ItemDataRole.UserRole + 3
_ROLE_IS_CUSTOM_PIN = Qt.ItemDataRole.UserRole + 4
_ROLE_IS_KNOWN = Qt.ItemDataRole.UserRole + 5
_ROLE_DRIVE_INFO = Qt.ItemDataRole.UserRole + 6

_PLACEHOLDER_KIND = "__placeholder__"
_EMPTY_INFO_KIND = "__empty_info__"
_NON_INTERACTIVE_KINDS = (_PLACEHOLDER_KIND, _EMPTY_INFO_KIND, "sep")
_VIRTUAL_ROOT_KINDS = ("this_pc", "network", "linux")
_EXPANDABLE_KINDS = (
    "pinned",
    "quick_access",
    "user_folder",
    "drive",
    "network_share",
    "wsl_distro",
    "folder",
    *_VIRTUAL_ROOT_KINDS,
)

_ROW_HEIGHT = 24
_SEP_ROW_HEIGHT = 13
_SECTION_PRIORITY = {"qa": 0, "pc": 1, "net": 2, "linux": 3}
_TYPEAHEAD_RESET_MS = 700
_TYPEAHEAD_ALLOWED = set("abcdefghijklmnopqrstuvwxyz0123456789-_")
_MAX_PERSISTED_EXPANDED = 500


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
    """Paints Explorer row icon, elided label, and subtle badge for custom Quick Access folders."""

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
        is_disabled = (
            not bool(option.state & QStyle.StateFlag.State_Enabled)
            or kind in (_PLACEHOLDER_KIND, _EMPTY_INFO_KIND)
            or (item is not None and not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled))
        )
        is_active = (item is not None) and (item is self.pane._active_item) and not is_disabled
        has_focus = tree.hasFocus()
        is_hovered = (index == tree._hovered_index) and not is_disabled

        painter.save()
        rect = option.rect
        icon_size = tree.iconSize().width()
        x = rect.left() + 2

        # Draw native icon vertically centered
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QIcon) and not icon.isNull():
            iy = rect.top() + (rect.height() - icon_size) // 2
            mode = QIcon.Mode.Disabled if is_disabled else QIcon.Mode.Normal
            icon.paint(painter, QRect(x, iy, icon_size, icon_size), Qt.AlignmentFlag.AlignCenter, mode)
            x += icon_size + 6
        else:
            x += 4

        # Reserve right edge slot for subtle indicator on custom Quick Access folders (not Windows known folders)
        is_custom_pin = bool(index.data(_ROLE_IS_CUSTOM_PIN))
        is_known = bool(index.data(_ROLE_IS_KNOWN))
        is_qa_custom = (not is_known) and (kind in ("pinned", "quick_access"))
        right_pad = 6
        badge_size = 11
        badge_rect: QRect | None = None
        if is_qa_custom:
            bx = rect.right() - badge_size - 6
            by = rect.top() + (rect.height() - badge_size) // 2
            badge_rect = QRect(bx, by, badge_size, badge_size)
            right_pad = badge_size + 12

        text_rect = QRect(x, rect.top(), max(0, rect.right() - x - right_pad), rect.height())
        if is_disabled:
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

        # Draw subtle pin icon for pinned custom folders, or muted clock icon for frequent/recent QA folders
        if badge_rect is not None and not is_disabled:
            badge_color = colors["nav_pin_hover_fg"] if (is_hovered or is_active) else colors["nav_pin_fg"]
            icon_name = "pin" if is_custom_pin else "clock"
            pix = lucide_pixmap(icon_name, color=badge_color, size=badge_size)
            if not pix.isNull():
                painter.drawPixmap(badge_rect, pix)

        painter.restore()


class _ExplorerTreeWidget(QTreeWidget):
    """QTreeWidget with Phase 1 visual painting and Phase 2 mouse & keyboard navigation engine."""

    def __init__(self, pane: "ExplorerNavPane"):
        super().__init__(pane)
        self.pane = pane
        self._hovered_index = QModelIndex()
        self._press_on_chevron = False
        self._suppress_next_click = False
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
        self.setAccessibleName("Explorer navigation tree")
        self.setAccessibleDescription(
            "Folders, pinned Quick Access locations, drives, and network shares"
        )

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
        return kind in _EXPANDABLE_KINDS or item.childCount() > 0

    def _visible_interactive_items(self) -> list[QTreeWidgetItem]:
        """Return all currently visible interactive items in visual top-to-bottom order."""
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
        """Return True when pointer `pos` lands inside the expand/collapse chevron branch area."""
        if not index.isValid():
            return False
        item = self.itemFromIndex(index)
        if not self._is_expandable_item(item):
            return False
        vr = self.visualRect(index)
        if not vr.isValid():
            return False
        return 0 <= pos.x() < vr.left() and vr.top() <= pos.y() <= vr.bottom()

    def _handle_typeahead(self, ch: str) -> bool:
        ch_low = ch.lower()
        items = self._visible_interactive_items()
        if not items:
            return False

        cur = self.currentItem()
        cur_idx = items.index(cur) if cur in items else -1

        # Repeating the same single letter cycles through matching visible nodes
        if len(ch_low) == 1 and self._typeahead_buf == ch_low:
            matches = [it for it in items if it.text(0).lower().startswith(ch_low)]
            if matches:
                if cur in matches:
                    nxt = matches[(matches.index(cur) + 1) % len(matches)]
                else:
                    nxt = matches[0]
                self._focus_item(nxt)
            self._typeahead_timer.start()
            return True

        # Start or extend prefix buffer
        candidate = self._typeahead_buf + ch_low
        start = (cur_idx + 1) if (not self._typeahead_buf and cur_idx >= 0) else 0
        ordered = items[start:] + items[:start] if start else items
        match = next((it for it in ordered if it.text(0).lower().startswith(candidate)), None)
        if match is not None:
            self._typeahead_buf = candidate
            self._typeahead_timer.start()
            self._focus_item(match)
            return True
        # No match for extended buffer — keep timer alive briefly so user can press Esc or pause
        self._typeahead_buf = candidate
        self._typeahead_timer.start()
        return True

    def event(self, event) -> bool:  # noqa: N802
        # When the tree has focus, keep Esc scoped here (clears type-ahead, never leaks or loses focus)
        if event.type() == QEvent.Type.ShortcutOverride and self.hasFocus():
            if event.key() == Qt.Key.Key_Escape:
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if not self.hasFocus() or _is_typing_focus(QApplication.focusWidget()):
            super().keyPressEvent(event)
            return

        key = event.key()
        mods = event.modifiers()
        alt_only = mods == Qt.KeyboardModifier.AltModifier
        no_mods = mods in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
        shift_only = mods == Qt.KeyboardModifier.ShiftModifier

        # History / Parent navigation shortcuts (also wired in MainWindow menus)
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

        # Leave Ctrl/Meta shortcuts (like Ctrl+B, Ctrl+K, Ctrl+F) to MainWindow
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            super().keyPressEvent(event)
            return

        if key == Qt.Key.Key_Escape:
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
            # Space mid-buffer continues type-ahead; empty buffer toggles expand/collapse only
            if self._typeahead_buf and self._typeahead_timer.isActive():
                self._handle_typeahead(" ")
                event.accept()
                return
            cur = self.currentItem()
            if cur is not None and self._is_expandable_item(cur):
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

        # Type-ahead jump: a-z, 0-9, -, _
        if no_mods or shift_only:
            txt = event.text()
            if len(txt) == 1 and txt.lower() in _TYPEAHEAD_ALLOWED:
                self._handle_typeahead(txt)
                event.accept()
                return

        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # Never swallow mouse side buttons (test_unified_navigation.py uses global filter)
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
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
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
        if self._is_chevron_hit(pos, idx):
            item = self.itemFromIndex(idx)
            if item is not None and self._is_expandable_item(item):
                item.setExpanded(not item.isExpanded())
                self.viewport().update()
            event.accept()
            return
        item = self.itemFromIndex(idx)
        if item is not None and self._is_interactive_item(item) and self._is_expandable_item(item):
            # Navigation already happened on 1st click; double-click toggles expand/collapse cleanly
            item.setExpanded(not item.isExpanded())
            self.viewport().update()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        idx = self.indexAt(event.position().toPoint())
        if idx != self._hovered_index:
            self._hovered_index = idx
            self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hovered_index.isValid():
            self._hovered_index = QModelIndex()
            self.viewport().update()
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        # Ensure a valid interactive row holds the keyboard focus ring when entering via Tab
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

        # Clean crisp 1px horizontal divider separating Quick Access from This PC
        if kind == "sep":
            painter.save()
            mid_y = row_rect.top() + row_rect.height() // 2
            painter.setPen(QPen(QColor(colors["nav_divider"]), 1))
            painter.drawLine(8, mid_y, max(8, vw - 8), mid_y)
            painter.restore()
            return

        item = self.itemFromIndex(index)
        is_disabled = (
            kind in (_PLACEHOLDER_KIND, _EMPTY_INFO_KIND)
            or (item is not None and not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled))
        )
        has_focus = self.hasFocus()
        is_active = (item is not None) and (item is self.pane._active_item) and not is_disabled
        is_hovered = (index == self._hovered_index) and not is_disabled
        is_kb_focused = has_focus and (item is not None) and (item is self.currentItem()) and not is_disabled

        # 1. Full-width state background & thin left accent bar
        painter.save()
        if is_active and has_focus:
            painter.fillRect(row_rect, QColor(colors["nav_active_focused_bg"]))
            painter.fillRect(
                QRect(0, row_rect.top() + 2, 2, max(1, row_rect.height() - 4)),
                QColor(colors["nav_active_accent"]),
            )
        elif is_active:
            painter.fillRect(row_rect, QColor(colors["nav_active_bg"]))
            painter.fillRect(
                QRect(0, row_rect.top() + 2, 2, max(1, row_rect.height() - 4)),
                QColor(colors["nav_active_accent"]),
            )
        elif is_hovered:
            painter.fillRect(row_rect, QColor(colors["nav_hover_bg"]))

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

        # 3. Suppress default Qt selection/focus fill and let Qt draw branch chevron + our delegate
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.StateFlag.State_Selected
        opt.state &= ~QStyle.StateFlag.State_HasFocus
        super().drawRow(painter, opt, index)

        # 4. Crisp 1px inset keyboard focus ring
        if is_kb_focused:
            painter.save()
            painter.setPen(QPen(QColor(colors["nav_focus_ring"]), 1))
            painter.drawRect(row_rect.adjusted(0, 0, -1, -1))
            painter.restore()


class _NavLoadSignals(QObject):
    loaded = Signal(list, list)  # (pinned_folders, wsl_distros)


class _NavLoadTask(QRunnable):
    def __init__(self, signals: _NavLoadSignals):
        super().__init__()
        self.signals = signals

    def run(self) -> None:
        pinned = fetch_quick_access_pinned()
        distros = fetch_wsl_distros()
        self.signals.loaded.emit(pinned, distros)


class _PinOpSignals(QObject):
    done = Signal(bool, str)


class _PinOpTask(QRunnable):
    def __init__(self, path: Path, pin: bool, signals: _PinOpSignals):
        super().__init__()
        self.path = path
        self.pin = pin
        self.signals = signals

    def run(self) -> None:
        ok, msg = (
            pin_folder_to_quick_access(self.path)
            if self.pin
            else unpin_folder_from_quick_access(self.path)
        )
        self.signals.done.emit(ok, msg)


class ExplorerNavPane(QWidget):
    """Native Windows File Explorer-like navigation tree."""

    folder_selected = Signal(str)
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
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.win_icons = win_icons
        self.library_root = library_root
        self._show_hidden_items = bool(show_hidden_items)
        self._colors = dict(theme_colors("dark"))
        known_folders = get_known_user_folders()
        self._known_folder_keys: set[str] = {_norm_path_key(d["path"]) for d in known_folders}
        # Seed local Windows known folders immediately so frame 1 is never empty before async Shell load
        self._pinned: list[dict[str, str]] = [
            {"name": d["name"], "path": d["path"], "pinned": True} for d in known_folders
        ]
        self._pinned_keys: set[str] = set(self._known_folder_keys)
        self._wsl_distros: list[str] = []
        self._current_path: str = ""
        self._active_item: QTreeWidgetItem | None = None
        self._active_section_pref: str | None = None
        self._pending_tree_nav_key: str | None = None
        self._expanded_keys: set[str] = set(initial_expanded_keys or ["__root__:this_pc"])
        if "__root__:this_pc" not in self._expanded_keys and not initial_expanded_keys:
            self._expanded_keys.add("__root__:this_pc")
        self._rebuilding = False
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._load_signals = _NavLoadSignals(self)
        self._load_signals.loaded.connect(self._on_async_loaded)
        self._pin_signals = _PinOpSignals(self)
        self._pin_signals.done.connect(self._on_pin_op_done)
        self.win_icons.path_icon_ready.connect(self._on_path_icon_ready)
        self._items_by_path: dict[str, list[QTreeWidgetItem]] = {}

        # Load native virtual icons once (fast registry + ExtractIconExW)
        self._ic_this_pc = get_virtual_shell_icon(CLSID_THIS_PC, 20)
        self._ic_network = get_virtual_shell_icon(CLSID_NETWORK, 20)
        self._ic_linux = get_virtual_shell_icon(CLSID_LINUX, 20)
        self._ic_folder = self.win_icons.generic_folder_icon(20)

        self._build_ui()
        self._rebuild_tree()
        self.refresh_windows_lists()

        # Keep Quick Access list in sync without spamming PowerShell/WSL during active work
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(60_000)
        self._refresh_timer.timeout.connect(self.refresh_windows_lists)
        self._refresh_timer.start()

    def apply_theme(self, effective: Literal["light", "dark"]) -> None:
        self._colors = dict(theme_colors(effective))
        self.tree.viewport().update()

    def set_library_root(self, library_root: str) -> None:
        self.library_root = library_root

    def set_show_hidden_items(self, show: bool) -> None:
        self._show_hidden_items = bool(show)

    def active_item(self) -> QTreeWidgetItem | None:
        return self._active_item if _is_item_alive(self._active_item) else None

    def active_section(self) -> str | None:
        item = self.active_item()
        if item is None:
            return None
        return str(item.data(0, _ROLE_SECTION) or "") or None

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

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        # Keep bottom padding on the layout so QSS repolishes never reset viewport margins to 0
        lay.setContentsMargins(0, 2, 0, 10)
        lay.setSpacing(0)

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

    def refresh_windows_lists(self, *, force_rebuild: bool = False) -> None:
        """Asynchronously refresh Windows Quick Access pinned folders and WSL distros."""
        if force_rebuild:
            self._rebuild_tree()
        self._pool.start(_NavLoadTask(self._load_signals))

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
        """Collapse all expanded nodes in the Explorer tree."""
        self.tree.collapseAll()
        self._expanded_keys.clear()
        self.tree.viewport().update()

    def _on_async_loaded(self, pinned: list[dict], distros: list[str]) -> None:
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
                }
            )
        new_sig = [(_norm_path_key(d["path"]), bool(d["pinned"])) for d in deduped]
        old_sig = [(_norm_path_key(d["path"]), bool(d.get("pinned", True))) for d in self._pinned]
        if new_sig != old_sig or distros != self._wsl_distros:
            self._pinned = deduped
            self._pinned_keys = {
                _norm_path_key(d["path"]) for d in deduped if d.get("pinned", True)
            }
            self._wsl_distros = list(distros)
            self._rebuild_tree()

    def _register_item_path(self, item: QTreeWidgetItem, path_str: str) -> None:
        key = _norm_path_key(path_str)
        if not key:
            return
        self._items_by_path.setdefault(key, []).append(item)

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
        parent: QTreeWidgetItem | QTreeWidget,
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
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent, [label])
        item.setData(0, _ROLE_PATH, path_str)
        item.setData(0, _ROLE_KIND, kind)
        item.setData(0, _ROLE_LOADED, False)
        item.setData(0, _ROLE_SECTION, section)
        item.setData(0, _ROLE_IS_KNOWN, bool(is_known))
        item.setData(0, _ROLE_IS_CUSTOM_PIN, bool(is_custom_pin))
        item.setData(0, _ROLE_DRIVE_INFO, drive_info)
        item.setToolTip(
            0,
            self._build_tooltip(
                label,
                path_str,
                kind=kind,
                is_known=is_known,
                is_custom_pin=is_custom_pin,
                drive_info=drive_info,
            ),
        )
        if icon is not None and not icon.isNull():
            item.setIcon(0, icon)
        else:
            item.setIcon(0, self.win_icons.folder_icon_for_path(Path(path_str), size=20))
        self._register_item_path(item, path_str)
        if expandable:
            self._add_placeholder(item)
        return item

    def _populate_children(self, item: QTreeWidgetItem) -> None:
        if item.data(0, _ROLE_LOADED):
            return
        kind = str(item.data(0, _ROLE_KIND) or "")
        if kind not in (
            "pinned",
            "quick_access",
            "user_folder",
            "drive",
            "network_share",
            "wsl_distro",
            "folder",
        ):
            return
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        section = str(item.data(0, _ROLE_SECTION) or "pc")
        item.setData(0, _ROLE_LOADED, True)
        # Clear placeholder
        while item.childCount():
            item.removeChild(item.child(0))
        try:
            with os.scandir(path_str) as it:
                subdirs = []
                for entry in it:
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if not self._show_hidden_items and is_hidden_or_system(entry.name, st):
                            continue
                        subdirs.append((entry.name, entry.path))
                    except OSError:
                        continue
            subdirs.sort(key=lambda pair: pair[0].lower())
            for name, full_path in subdirs[:300]:
                self._make_folder_item(
                    item,
                    name,
                    full_path,
                    kind="folder",
                    section=section,
                    icon=self._ic_folder,
                    expandable=True,
                )
        except OSError as exc:
            err = QTreeWidgetItem(item, ["(Unavailable)"])
            err.setData(0, _ROLE_KIND, _EMPTY_INFO_KIND)
            err.setToolTip(0, f"Unavailable\n{path_str}\n{exc}")
            err.setFlags(Qt.ItemFlag.NoItemFlags)

    def _restore_expanded_subtree(
        self,
        item: QTreeWidgetItem,
        expanded_keys: set[str],
        *,
        depth: int = 0,
    ) -> None:
        if depth > 12:
            return
        nk = _item_node_key(item)
        if not nk or nk not in expanded_keys:
            return
        self._populate_children(item)
        item.setExpanded(True)
        for i in range(item.childCount()):
            child = item.child(i)
            ck = _item_node_key(child)
            if ck and ck in expanded_keys:
                self._restore_expanded_subtree(child, expanded_keys, depth=depth + 1)

    def _rebuild_tree(self) -> None:
        # Snapshot nested expanded keys, scroll position, active item & keyboard-focused item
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

            self.tree.blockSignals(True)
            self.tree.clear()
            self._items_by_path.clear()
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
                it = self._make_folder_item(
                    self.tree,
                    label,
                    path_str,
                    kind="pinned" if is_pin else "quick_access",
                    section="qa",
                    expandable=True,
                    is_known=is_known,
                    is_custom_pin=is_custom_pin,
                )
                it.setIcon(0, self.win_icons.folder_icon_for_path(Path(path_str), size=20))
                self._restore_expanded_subtree(it, expanded_to_restore)

            # Visual divider row before This PC (rendered as crisp 1px horizontal line)
            sep = QTreeWidgetItem(self.tree, ["─"])
            sep.setFlags(Qt.ItemFlag.NoItemFlags)
            sep.setData(0, _ROLE_KIND, "sep")

            # 2. This PC (drives and devices only — matches Windows 11 File Explorer)
            pc_item = QTreeWidgetItem(self.tree, ["This PC"])
            pc_item.setData(0, _ROLE_KIND, "this_pc")
            pc_item.setData(0, _ROLE_SECTION, "pc")
            pc_item.setToolTip(0, "This PC\nLocal and mapped drives")
            pc_item.setIcon(0, self._ic_this_pc if not self._ic_this_pc.isNull() else self._ic_folder)
            drives = get_local_and_mapped_drives()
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
                    self._restore_expanded_subtree(drv_item, expanded_to_restore)
            pc_item.setExpanded("__root__:this_pc" in expanded_to_restore)

            # 3. Network (mapped SMB shares/hosts)
            net_item = QTreeWidgetItem(self.tree, ["Network"])
            net_item.setData(0, _ROLE_KIND, "network")
            net_item.setData(0, _ROLE_SECTION, "net")
            net_item.setIcon(0, self._ic_network if not self._ic_network.isNull() else self._ic_folder)
            net_item.setToolTip(0, "Network\nMapped network drives and SMB shares")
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
                        self._restore_expanded_subtree(net_child, expanded_to_restore)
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
                        self._restore_expanded_subtree(linux_child, expanded_to_restore)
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
            self._populate_children(item)
        # If currentPath matches one of the newly expanded children, sync highlight smoothly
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

    def _on_item_collapsed(self, item: QTreeWidgetItem) -> None:
        if self._rebuilding:
            return
        nk = _item_node_key(item)
        if nk:
            self._expanded_keys.discard(nk)

    def activate_item(self, item: QTreeWidgetItem) -> None:
        """Activate a tree node (used by both row left-click and Enter/Return)."""
        if not _is_item_alive(item):
            return
        kind = str(item.data(0, _ROLE_KIND) or "")
        if kind in _NON_INTERACTIVE_KINDS:
            return
        if kind in _VIRTUAL_ROOT_KINDS:
            item.setExpanded(not item.isExpanded())
            self.tree.viewport().update()
            return
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        if Path(path_str).is_dir():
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
        else:
            self.status_message.emit(f"Folder unavailable: {path_str}")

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
        """Highlight the matching node for `path_str` with dual-representation preference.

        - If navigated through a tree click/Enter (`source="tree"` or echoed back right after
          activating a row under This PC/Network/Linux), keep that entry highlighted as primary.
        - If navigated via breadcrumb, search, Back/Forward, or external change (`source="external"`),
          prefer the Quick Access entry when the path exists in both Quick Access and This PC.
        """
        self._current_path = path_str
        key = _norm_path_key(path_str)
        if not key:
            self._pending_tree_nav_key = None
            self._set_active_item(None)
            return

        # Respect the exact entry the user just activated inside the tree when folder_changed echoes back
        if (
            source == "external"
            and self._pending_tree_nav_key == key
            and _is_item_alive(self._active_item)
            and _norm_path_key(str(self._active_item.data(0, _ROLE_PATH) or "")) == key
        ):
            self._pending_tree_nav_key = None
            return

        self._pending_tree_nav_key = None
        if source == "tree":
            prefer = self._active_section_pref or "qa"
        else:
            prefer = "qa"
        target = self._resolve_item_for_path(path_str, prefer_section=prefer)
        if target is not None:
            self._set_active_item(target)
        else:
            # Clear stale highlight if the new folder is not currently represented in the loaded tree
            self._set_active_item(None)

    def _is_pinned(self, path_str: str) -> bool:
        return _norm_path_key(path_str) in self._pinned_keys

    def _on_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is None:
            return
        kind = item.data(0, _ROLE_KIND)
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if kind in _NON_INTERACTIVE_KINDS or kind in _VIRTUAL_ROOT_KINDS or not path_str:
            return
        p = Path(path_str)
        menu = QMenu(self)
        pinned = self._is_pinned(path_str)
        if pinned:
            a_pin = menu.addAction(lucide_icon("x", size=14), "Unpin from Quick Access")
        else:
            a_pin = menu.addAction(lucide_icon("plus", size=14), "Pin to Quick Access")
        a_open = menu.addAction(lucide_icon("external-link", size=14), "Open in File Explorer")
        a_refresh = menu.addAction(lucide_icon("refresh-cw", size=14), "Refresh Pinned List")
        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen is a_pin:
            self._pool.start(_PinOpTask(p, not pinned, self._pin_signals))
        elif chosen is a_open:
            open_in_default_app(p)
        elif chosen is a_refresh:
            self.refresh_windows_lists(force_rebuild=True)

    def _on_pin_op_done(self, ok: bool, msg: str) -> None:
        self.status_message.emit(msg)
        if ok:
            QTimer.singleShot(300, self.refresh_windows_lists)
