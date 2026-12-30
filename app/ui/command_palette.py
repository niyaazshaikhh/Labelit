"""Searchable Command List (Ctrl+Shift+P)."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Callable

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent, QPainter
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QStyledItemDelegate,
    QStyle,
    QWidget,
)

from app.ui.dialog_base import StyledDialog, show_error
from app.ui.theme import theme_colors

_log = logging.getLogger(__name__)

_ROLE_CMD = Qt.ItemDataRole.UserRole
_ROLE_GROUP = Qt.ItemDataRole.UserRole + 1
_ROLE_TITLE = Qt.ItemDataRole.UserRole + 2
_ROLE_SHORTCUT = Qt.ItemDataRole.UserRole + 3


@dataclass
class CommandEntry:
    title: str
    group: str
    shortcut: str
    action: Callable[[], None]


class _CommandItemDelegate(QStyledItemDelegate):
    """Paints group + title on the left and a crisp right-aligned shortcut pill badge."""

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        base = super().sizeHint(option, index)
        return QSize(base.width(), max(30, base.height() + 6))

    def paint(self, painter: QPainter, option, index) -> None:
        cmd = index.data(_ROLE_CMD)
        if cmd is None:
            super().paint(painter, option, index)
            return

        painter.save()
        is_light = option.palette.window().color().lightness() >= 128
        c = theme_colors("light" if is_light else "dark")
        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hover = bool(option.state & QStyle.StateFlag.State_MouseOver)

        rect: QRect = option.rect
        if is_selected:
            painter.fillRect(rect, QColor(c["sel_bg"]))
        elif is_hover:
            painter.fillRect(rect, QColor(c["hover_bg"]))

        group = str(index.data(_ROLE_GROUP) or "")
        title = str(index.data(_ROLE_TITLE) or "")
        shortcut = str(index.data(_ROLE_SHORTCUT) or "").strip()

        right_edge = rect.right() - 10
        if shortcut:
            mono = QFont("Consolas" if os_is_windows() else "Monospace")
            mono.setPointSizeF(max(7.0, option.font.pointSizeF() - 1.0))
            fm_mono = QFontMetrics(mono)
            pill_w = fm_mono.horizontalAdvance(shortcut) + 12
            pill_h = min(rect.height() - 10, max(18, fm_mono.height() + 4))
            pill_rect = QRect(
                right_edge - pill_w,
                rect.top() + (rect.height() - pill_h) // 2,
                pill_w,
                pill_h,
            )
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setBrush(QColor(c["insp_pill_bg"]))
            painter.setPen(QColor(c["insp_pill_border"]))
            painter.drawRoundedRect(pill_rect, 4.0, 4.0)
            painter.setFont(mono)
            painter.setPen(QColor(c["muted"] if not is_selected else c["text_strong"]))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, shortcut)
            right_edge = pill_rect.left() - 10

        left = rect.left() + 10
        avail_w = max(20, right_edge - left)
        fm = QFontMetrics(option.font)

        if group:
            prefix = f"{group}:  "
            prefix_w = fm.horizontalAdvance(prefix)
            if prefix_w < avail_w - 40:
                painter.setFont(option.font)
                painter.setPen(QColor(c["muted"]))
                painter.drawText(
                    QRect(left, rect.top(), prefix_w, rect.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    prefix,
                )
                left += prefix_w
                avail_w -= prefix_w

        bold_font = QFont(option.font)
        bold_font.setWeight(QFont.Weight.DemiBold if is_selected else QFont.Weight.Normal)
        painter.setFont(bold_font)
        painter.setPen(QColor(c["sel_text"] if is_selected else c["text"]))
        elided = QFontMetrics(bold_font).elidedText(title, Qt.TextElideMode.ElideRight, avail_w)
        painter.drawText(
            QRect(left, rect.top(), avail_w, rect.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided,
        )
        painter.restore()


def os_is_windows() -> bool:
    import sys

    return sys.platform == "win32"


class CommandPaletteDialog(StyledDialog):
    """Fuzzy-searchable list of every app command (Ctrl+Shift+P) with shortcut badges."""

    def __init__(self, commands: list[CommandEntry], parent: QWidget | None = None):
        super().__init__(
            "Command List",
            "Type to filter commands · Enter to run (Ctrl+Shift+P)",
            "terminal",
            parent=parent,
        )
        self._commands = commands

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Type a command (e.g. dark, job, backup, search)…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._reload)
        self.search_edit.installEventFilter(self)
        top_row.addWidget(self.search_edit, 1)

        self.count_label = QLabel("")
        self.count_label.setObjectName("dlgMuted")
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top_row.addWidget(self.count_label)
        self.body_layout.addLayout(top_row)

        self.list_widget = QListWidget()
        self.list_widget.setItemDelegate(_CommandItemDelegate(self.list_widget))
        self.list_widget.setMouseTracking(True)
        self.list_widget.itemActivated.connect(self._run_item)
        self.list_widget.itemClicked.connect(self._run_item)
        self.body_layout.addWidget(self.list_widget, 1)

        self.set_footer_hint("↑/↓ Select  ·  Home/End Jump  ·  Enter Run  ·  Esc Close", "keyboard")
        self.footer_layout.addStretch(1)
        self.set_preferred_size(540, 460)

        self._reload("")
        self.search_edit.setFocus()

    def _selectable_rows(self) -> list[int]:
        rows: list[int] = []
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if it is not None and (it.flags() & Qt.ItemFlag.ItemIsSelectable) and (it.flags() & Qt.ItemFlag.ItemIsEnabled):
                rows.append(i)
        return rows

    def _move_selection(self, delta: int) -> None:
        rows = self._selectable_rows()
        if not rows:
            return
        cur = self.list_widget.currentRow()
        if cur not in rows:
            self.list_widget.setCurrentRow(rows[0] if delta >= 0 else rows[-1])
            return
        pos = rows.index(cur)
        new_pos = max(0, min(len(rows) - 1, pos + delta))
        self.list_widget.setCurrentRow(rows[new_pos])

    def _jump_edge(self, *, to_end: bool) -> None:
        rows = self._selectable_rows()
        if not rows:
            return
        self.list_widget.setCurrentRow(rows[-1] if to_end else rows[0])

    def _reload(self, query: str) -> None:
        q = (query or "").strip().lower()
        tokens = q.split()
        self.list_widget.clear()
        matched = 0
        for cmd in self._commands:
            haystack = f"{cmd.group} {cmd.title} {cmd.shortcut}".lower()
            if tokens and not all(tok in haystack for tok in tokens):
                continue
            item = QListWidgetItem(f"{cmd.group}:  {cmd.title}")
            item.setData(_ROLE_CMD, cmd)
            item.setData(_ROLE_GROUP, cmd.group)
            item.setData(_ROLE_TITLE, cmd.title)
            item.setData(_ROLE_SHORTCUT, cmd.shortcut)
            tip = f"{cmd.group}: {cmd.title}"
            if cmd.shortcut:
                tip += f"\nShortcut: {cmd.shortcut}"
            item.setToolTip(tip)
            self.list_widget.addItem(item)
            matched += 1

        if matched == 0:
            empty = QListWidgetItem("No matching commands")
            empty.setFlags(empty.flags() & ~(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled))
            empty.setData(_ROLE_CMD, None)
            self.list_widget.addItem(empty)
            self.count_label.setText("0 commands")
        else:
            self.count_label.setText(f"{matched} command{'s' if matched != 1 else ''}")
            self.list_widget.setCurrentRow(0)

    def _run_item(self, item: QListWidgetItem) -> None:
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        cmd: CommandEntry | None = item.data(_ROLE_CMD)
        if cmd is None:
            return
        parent = self.parentWidget()
        self.accept()
        try:
            cmd.action()
        except Exception as exc:
            _log.exception("Command '%s' failed", cmd.title)
            show_error(parent, "Command Failed", f"Could not run '{cmd.title}'.\n\n{exc}")

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if obj is self.search_edit and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            if not mods:
                if key == Qt.Key.Key_Down:
                    self._move_selection(1)
                    return True
                if key == Qt.Key.Key_Up:
                    self._move_selection(-1)
                    return True
                if key == Qt.Key.Key_Home:
                    self._jump_edge(to_end=False)
                    return True
                if key == Qt.Key.Key_End:
                    self._jump_edge(to_end=True)
                    return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if key == Qt.Key.Key_Down:
            self._move_selection(1)
            return
        if key == Qt.Key.Key_Up:
            self._move_selection(-1)
            return
        if key == Qt.Key.Key_Home:
            self._jump_edge(to_end=False)
            return
        if key == Qt.Key.Key_End:
            self._jump_edge(to_end=True)
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            item = self.list_widget.currentItem()
            if item is not None:
                self._run_item(item)
                return
        super().keyPressEvent(event)
