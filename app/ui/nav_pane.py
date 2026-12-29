"""Windows 11 File Explorer-style left navigation pane.

Sections:
1. Quick Access  (Windows known folders + custom pinned/frequent folders from Windows Shell)
2. This PC       (local/mapped drives and devices only, lazy expandable)
3. Network       (mapped SMB shares/drives)
4. Linux         (shown only if WSL distros are installed, lazy expandable)

(Home and Gallery are intentionally omitted from the Explorer pane; the top-bar Home icon returns to the main layout.)

Phase 1 scope:
- Visual integrity, hierarchy, subtle 1px indent guides, custom-pin indicators, divider
- Distinct tokens for Rest, Hover, Active (unfocused), Keyboard Focused, Active+Focused, Disabled
- Shared active-path sync with dual-representation rule (prefer clicked entry; otherwise Quick Access)
- Rich tooltips for every row (full untruncated name, full path, drive info)
- Isolated vertical scroll container with bottom-edge safety padding
- Quiet header action hooks (reveal_active, collapse_all, refresh_windows_lists)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from PySide6.QtCore import (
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
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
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

_ROW_HEIGHT = 24
_SEP_ROW_HEIGHT = 13
_SECTION_PRIORITY = {"qa": 0, "pc": 1, "net": 2, "linux": 3}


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


class _ExplorerItemDelegate(QStyledItemDelegate):
    """Paints Explorer row icon, elided label, and subtle pin badge for custom pinned folders."""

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
    """QTreeWidget painting full-width state fills, left accent bar, divider, indent guides & focus ring."""

    def __init__(self, pane: "ExplorerNavPane"):
        super().__init__(pane)
        self.pane = pane
        self._hovered_index = QModelIndex()
        self.setObjectName("explorerTree")
        self.setMouseTracking(True)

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
        self.viewport().update()

    def focusOutEvent(self, event) -> None:  # noqa: N802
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

    def __init__(
        self,
        win_icons: WindowsIconService,
        library_root: str,
        *,
        show_hidden_items: bool = False,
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
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        lay.addWidget(self.tree, 1)

    def refresh_windows_lists(self, *, force_rebuild: bool = False) -> None:
        """Asynchronously refresh Windows Quick Access pinned folders and WSL distros."""
        if force_rebuild:
            self._rebuild_tree()
        self._pool.start(_NavLoadTask(self._load_signals))

    def reveal_active(self) -> bool:
        """Expand already-loaded ancestors and scroll the active row into view."""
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

    def _rebuild_tree(self) -> None:
        # Preserve expanded state of top-level nodes & active section preference
        was_pc_exp = True
        was_net_exp = False
        was_linux_exp = False
        prev_section = self._active_section_pref
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            k = top.data(0, _ROLE_KIND)
            if k == "this_pc":
                was_pc_exp = top.isExpanded()
            elif k == "network":
                was_net_exp = top.isExpanded()
            elif k == "linux":
                was_linux_exp = top.isExpanded()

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
            self._make_folder_item(
                pc_item,
                drv["name"],
                drv["path"],
                kind="drive",
                section="pc",
                icon=d_ic,
                expandable=True,
                drive_info=drv_info,
            )
        pc_item.setExpanded(was_pc_exp)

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
                self._make_folder_item(
                    net_item,
                    share_label,
                    drv["path"],
                    kind="network_share",
                    section="net",
                    icon=d_ic,
                    expandable=True,
                    drive_info=f"Mapped drive {drv['name']}" if drv["remote"] else "Network share",
                )
        else:
            empty_net = QTreeWidgetItem(net_item, ["(No mapped network drives)"])
            empty_net.setData(0, _ROLE_KIND, _EMPTY_INFO_KIND)
            empty_net.setToolTip(0, "No mapped network drives detected")
            empty_net.setFlags(Qt.ItemFlag.NoItemFlags)
        net_item.setExpanded(was_net_exp)

        # 4. Linux (only if WSL distros are installed)
        if self._wsl_distros:
            linux_item = QTreeWidgetItem(self.tree, ["Linux"])
            linux_item.setData(0, _ROLE_KIND, "linux")
            linux_item.setData(0, _ROLE_SECTION, "linux")
            linux_item.setIcon(0, self._ic_linux if not self._ic_linux.isNull() else self._ic_folder)
            linux_item.setToolTip(0, "Linux\nWindows Subsystem for Linux (WSL)")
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
            linux_item.setExpanded(was_linux_exp)

        self.tree.blockSignals(False)
        if self._current_path:
            target = self._resolve_item_for_path(
                self._current_path,
                prefer_section=prev_section or "qa",
            )
            if target is not None:
                self._set_active_item(target)

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        if item.data(0, _ROLE_LOADED):
            return
        kind = item.data(0, _ROLE_KIND)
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

        # If currentPath matches one of the newly expanded children, sync highlight smoothly
        if self._current_path:
            cur_key = _norm_path_key(self._current_path)
            if self._active_item is None or _norm_path_key(str(self._active_item.data(0, _ROLE_PATH) or "")) != cur_key:
                target = self._resolve_item_for_path(
                    self._current_path,
                    prefer_section=self._active_section_pref or "qa",
                )
                if target is not None:
                    self._set_active_item(target)

    def _on_item_clicked(self, item: QTreeWidgetItem) -> None:
        kind = item.data(0, _ROLE_KIND)
        if kind in _NON_INTERACTIVE_KINDS or kind in _VIRTUAL_ROOT_KINDS:
            return
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        if Path(path_str).is_dir():
            key = _norm_path_key(path_str)
            self._current_path = path_str
            self._active_section_pref = str(item.data(0, _ROLE_SECTION) or "qa")
            self._pending_tree_nav_key = key
            self._set_active_item(item)
            self.folder_selected.emit(path_str)
        else:
            self.status_message.emit(f"Folder unavailable: {path_str}")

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

        - If navigated through a tree click (`source="tree"` or echoed back right after clicking
          a row in the tree), keep the clicked entry highlighted as primary.
        - If navigated via breadcrumb, search, Back/Forward, or external change (`source="external"`),
          prefer the Quick Access entry when the path exists in both Quick Access and This PC.
        """
        self._current_path = path_str
        key = _norm_path_key(path_str)
        if not key:
            self._pending_tree_nav_key = None
            self._set_active_item(None)
            return

        # Respect the exact entry the user just clicked inside the tree when folder_changed echoes back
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
