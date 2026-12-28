"""Reusable clickable Style Tags editor with removable chips and tag suggestions."""

from __future__ import annotations

from PySide6.QtCore import QStringListModel, Qt, Signal
from PySide6.QtWidgets import (
    QCompleter,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.ui.icons import lucide_icon
from app.ui.widgets import FlowLayout


def _parse_tags(raw: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for part in (raw or "").split(","):
        cleaned = " ".join(part.split()).strip()
        if not cleaned:
            continue
        k = cleaned.lower()
        if k not in seen:
            seen.add(k)
            out.append(cleaned)
    return out


class TagChipsEditor(QWidget):
    """Editable Style Tags field: selected removable chips + input + clickable suggestion chips."""

    tags_changed = Signal(str)
    suggestion_deleted = Signal(str)

    def __init__(self, placeholder: str = "e.g. minimal, foil", parent: QWidget | None = None):
        super().__init__(parent)
        self._tags: list[str] = []
        self._suggestions: list[str] = []
        self._loading = False
        self._max_suggestion_chips = 12

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        # Selected tag chips row (hidden when empty)
        self.selected_holder = QWidget()
        self.selected_flow = FlowLayout(self.selected_holder, margin=0, h_spacing=4, v_spacing=4)
        self.selected_holder.setVisible(False)
        outer.addWidget(self.selected_holder)

        # Input box with autocomplete from earlier tags
        self.input_edit = QLineEdit()
        self.input_edit.setPlaceholderText(placeholder)
        self.input_edit.setToolTip("Type a tag and press Enter or comma to add")
        self._model = QStringListModel([], self)
        self._completer = QCompleter(self._model, self)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._completer.activated.connect(self._on_completer_picked)
        if self._completer.popup() is not None:
            self._completer.popup().setObjectName("completerPopup")
        self.input_edit.setCompleter(self._completer)
        self.input_edit.returnPressed.connect(self._commit_input)
        self.input_edit.editingFinished.connect(self._on_editing_finished)
        self.input_edit.textChanged.connect(self._on_input_text_changed)
        outer.addWidget(self.input_edit)

        # Clickable suggestion chips from earlier tags
        self.suggest_holder = QWidget()
        s_outer = QHBoxLayout(self.suggest_holder)
        s_outer.setContentsMargins(0, 0, 0, 0)
        s_outer.setSpacing(4)
        self.suggest_chips_wrap = QWidget()
        self.suggest_flow = FlowLayout(self.suggest_chips_wrap, margin=0, h_spacing=4, v_spacing=3)
        s_outer.addWidget(self.suggest_chips_wrap, 1)
        self.suggest_holder.setVisible(False)
        outer.addWidget(self.suggest_holder)

    def setPlaceholderText(self, text: str) -> None:  # noqa: N802
        self.input_edit.setPlaceholderText(text)

    def placeholderText(self) -> str:  # noqa: N802
        return self.input_edit.placeholderText()

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        super().setEnabled(enabled)
        self.input_edit.setEnabled(enabled)
        self.selected_holder.setEnabled(enabled)
        self.suggest_holder.setEnabled(enabled)

    def tags(self) -> list[str]:
        """Return only committed tag chips (never half-typed input text)."""
        return list(self._tags)

    def flush_pending(self) -> bool:
        """Commit any pending typed tag text (e.g. when leaving the field)."""
        if not self.input_edit.text().strip():
            return False
        self._commit_input()
        return True

    def text(self) -> str:
        return ", ".join(self.tags())

    def setText(self, raw: str) -> None:  # noqa: N802
        self._loading = True
        try:
            self._tags = _parse_tags(raw)
            self.input_edit.clear()
            self._rebuild_chips()
        finally:
            self._loading = False

    def set_suggestions(self, tags: list[str]) -> None:
        cleaned: list[str] = []
        seen: set[str] = set()
        for t in tags:
            val = " ".join(str(t).split()).strip()
            if not val or val.lower() in seen:
                continue
            seen.add(val.lower())
            cleaned.append(val)
        self._suggestions = cleaned
        self._model.setStringList(cleaned)
        self._rebuild_chips()

    def add_tag(self, raw_tag: str) -> bool:
        added = False
        seen = {t.lower() for t in self._tags}
        for t in _parse_tags(raw_tag):
            if t.lower() not in seen:
                self._tags.append(t)
                seen.add(t.lower())
                added = True
        if added:
            self._rebuild_chips()
            if not self._loading:
                self.tags_changed.emit(self.text())
        return added

    def remove_tag(self, tag: str) -> None:
        low = tag.lower()
        new_tags = [t for t in self._tags if t.lower() != low]
        if len(new_tags) != len(self._tags):
            self._tags = new_tags
            self._rebuild_chips()
            if not self._loading:
                self.tags_changed.emit(self.text())

    def _on_completer_picked(self, val: str) -> None:
        self._loading = True
        try:
            self.input_edit.clear()
        finally:
            self._loading = False
        self.add_tag(val)

    def _on_input_text_changed(self, text: str) -> None:
        if self._loading:
            return
        # Save only on comma (Enter / FocusOut handled separately); never save half-typed words
        if "," in text:
            self._commit_input()

    def _on_editing_finished(self) -> None:
        if self._loading:
            return
        # Avoid committing a half-typed prefix while the user is clicking a completer popup item
        popup = self._completer.popup()
        if popup is not None and popup.isVisible():
            return
        self._commit_input()

    def _commit_input(self) -> None:
        raw = self.input_edit.text()
        if not raw.strip():
            return
        self._loading = True
        try:
            self.input_edit.clear()
        finally:
            self._loading = False
        self.add_tag(raw)

    def _clear_flow(self, flow: FlowLayout) -> None:
        while flow.count():
            item = flow.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_chip_heights()

    def _sync_chip_heights(self) -> None:
        w = max(120, self.width())
        if self.selected_holder.isVisible():
            h = self.selected_flow.heightForWidth(w)
            self.selected_holder.setFixedHeight(max(22, h))
        if self.suggest_holder.isVisible():
            h = self.suggest_flow.heightForWidth(w)
            self.suggest_chips_wrap.setFixedHeight(max(21, h))
            self.suggest_holder.setFixedHeight(max(21, h))

    def _rebuild_chips(self) -> None:
        self._clear_flow(self.selected_flow)
        for tag in self._tags:
            chip = QPushButton(f"{tag}  ×")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(f"Click to remove '{tag}'")
            chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            chip.setFixedHeight(21)
            chip.setStyleSheet(
                "QPushButton { background-color: #04395E; color: #E6F2FB; "
                "border: 1px solid #0078D4; border-radius: 10px; "
                "padding: 0px 8px; font-size: 7.5pt; font-weight: 600; min-width: 0px; }"
                "QPushButton:hover { background-color: #7A2323; border-color: #C83E37; color: #FFFFFF; }"
            )
            chip.adjustSize()
            chip.clicked.connect(lambda _c=False, t=tag: self.remove_tag(t))
            self.selected_flow.addWidget(chip)
        self.selected_holder.setVisible(bool(self._tags))

        # Suggestion chips = earlier tags not yet selected
        self._clear_flow(self.suggest_flow)
        selected_low = {t.lower() for t in self._tags}
        avail = [t for t in self._suggestions if t.lower() not in selected_low][: self._max_suggestion_chips]
        for s_tag in avail:
            s_chip = QPushButton(f"+ {s_tag}")
            s_chip.setCursor(Qt.CursorShape.PointingHandCursor)
            s_chip.setToolTip(f"Click to add '{s_tag}' · Right-click to delete suggestion")
            s_chip.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            s_chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            s_chip.setFixedHeight(20)
            s_chip.setStyleSheet(
                "QPushButton { background-color: #252526; color: #BBBBBB; "
                "border: 1px solid #3C3C3C; border-radius: 10px; "
                "padding: 0px 7px; font-size: 7.2pt; min-width: 0px; }"
                "QPushButton:hover { background-color: #04395E; border-color: #0078D4; color: #FFFFFF; }"
            )
            s_chip.adjustSize()
            s_chip.clicked.connect(lambda _c=False, t=s_tag: self.add_tag(t))
            s_chip.customContextMenuRequested.connect(
                lambda pos, btn=s_chip, t=s_tag: self._show_suggestion_menu(btn, pos, t)
            )
            self.suggest_flow.addWidget(s_chip)
        self.suggest_holder.setVisible(bool(avail))
        self._sync_chip_heights()

    def _show_suggestion_menu(self, btn: QPushButton, pos, tag: str) -> None:
        menu = QMenu(btn)
        act_add = menu.addAction(lucide_icon("plus", size=13), f"Add '{tag}'")
        act_del = menu.addAction(lucide_icon("trash", size=13), f"Delete suggestion '{tag}'")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen == act_add:
            self.add_tag(tag)
        elif chosen == act_del:
            self.suggestion_deleted.emit(tag)
