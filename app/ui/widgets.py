"""Shared UI helper widgets: CollapsibleSection and wrapping FlowLayout."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.animations import anim_duration, animate_height, cancel_animation


class FlowLayout(QLayout):
    """Responsive wrapping layout that flows cards into rows and grows vertically."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, h_spacing: int = 8, v_spacing: int = 8):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self) -> None:
        item = self.takeAt(0)
        while item is not None:
            item = self.takeAt(0)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def horizontalSpacing(self) -> int:  # noqa: N802
        return self._h_space

    def verticalSpacing(self) -> int:  # noqa: N802
        return self._v_space

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_height = 0
        for item in self._items:
            w = item.widget()
            space_x = self._h_space
            space_y = self._v_space
            if w is not None and w.isHidden():
                continue
            item_size = item.sizeHint()
            next_x = x + item_size.width() + space_x
            if next_x - space_x > eff.right() and line_height > 0:
                x = eff.x()
                y = y + line_height + space_y
                next_x = x + item_size.width() + space_x
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), item_size))
            x = next_x
            line_height = max(line_height, item_size.height())
        return y + line_height - rect.y() + m.bottom()


class CollapsibleSection(QWidget):
    """Simple foldable panel keeping advanced options out of the way until needed."""

    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        *,
        expanded: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._title = title

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 2, 0, 2)
        outer.setSpacing(4)

        self.toggle_btn = QToolButton()
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setChecked(expanded)
        self.toggle_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle_btn.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.toggle_btn.setText(title)
        self.toggle_btn.setStyleSheet(
            "QToolButton { background: transparent; border: none; font-weight: 600; padding: 3px 2px; }"
            "QToolButton:hover { background: #2A2D2E; border-radius: 4px; }"
        )
        self.toggle_btn.toggled.connect(self._on_toggled)
        outer.addWidget(self.toggle_btn)

        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(8, 2, 2, 4)
        self.content_layout.setSpacing(6)
        self.content.setVisible(expanded)
        outer.addWidget(self.content)

    def is_expanded(self) -> bool:
        return self.toggle_btn.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self.toggle_btn.setChecked(bool(expanded))

    def _on_toggled(self, checked: bool) -> None:
        self.toggle_btn.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow
        )
        # Skip animation when not yet shown or when animations are off
        if not self.isVisible() or anim_duration(160, allow_in_reduced=False) <= 0:
            cancel_animation(self.content, "height")
            self.content.setMaximumHeight(16777215)
            self.content.setVisible(checked)
            self.toggled.emit(checked)
            return
        if checked:
            self.content.setVisible(True)
            self.content.setMaximumHeight(16777215)
            target_h = max(1, self.content.sizeHint().height())
            start_h = min(self.content.height(), target_h) if self.content.maximumHeight() < 100000 else 0
            self.content.setMaximumHeight(start_h)
            animate_height(
                self.content,
                start_h,
                target_h,
                160,
                unlock_max_on_finish=True,
            )
        else:
            start_h = max(0, self.content.height() or self.content.sizeHint().height())
            animate_height(
                self.content,
                start_h,
                0,
                140,
                unlock_max_on_finish=False,
                on_finished=lambda: (
                    self.content.setVisible(False),
                    self.content.setMaximumHeight(16777215),
                ),
            )
        self.toggled.emit(checked)


def forward_wheel_to_scroll_area(obj: object, event: QWheelEvent) -> bool:
    """Stop closed combos/spinboxes/date edits from changing values on wheel; scroll parent QScrollArea instead."""
    if not isinstance(obj, QWidget) or not isinstance(event, QWheelEvent):
        return False
    if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
        return False
    combo: QComboBox | None = None
    if isinstance(obj, QComboBox):
        combo = obj
    elif isinstance(obj, QLineEdit) and isinstance(obj.parentWidget(), QComboBox):
        combo = obj.parentWidget()
    if combo is not None:
        v = combo.view()
        if v is not None and v.isVisible():
            return False
        comp = combo.completer()
        if comp is not None and comp.popup() is not None and comp.popup().isVisible():
            return False
    elif not isinstance(obj, QAbstractSpinBox):
        return False

    parent = obj.parentWidget()
    while parent is not None and not isinstance(parent, QScrollArea):
        parent = parent.parentWidget()
    if parent is not None:
        QApplication.sendEvent(parent.viewport(), event)
        return True
    event.ignore()
    return True
