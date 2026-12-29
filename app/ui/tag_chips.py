"""Reusable clickable Style Tags editor with filled applied pills, ranked suggestion chips, hover hide & Backspace removal."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QStringListModel, Qt, Signal
from PySide6.QtWidgets import (
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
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


class _SuggestionChip(QFrame):
    """Outlined '+ tag' chip with a subtle hover '×' to hide junk suggestions."""

    add_clicked = Signal(str)
    hide_clicked = Signal(str)
    menu_requested = Signal(object, object, str)  # (widget, pos, tag)

    def __init__(self, tag: str, count: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.tag = tag
        self._count = int(count or 0)
        self.setObjectName("tagSuggestChip")
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(20)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setStyleSheet(
            "QFrame#tagSuggestChip { background-color: transparent; border: 1px solid #3C3C3C; "
            "border-radius: 10px; }"
            "QFrame#tagSuggestChip:hover { background-color: #262A2E; border-color: #0078D4; }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 0, 3, 0)
        lay.setSpacing(2)

        tip = f"Click to add '{tag}'"
        if self._count > 0:
            tip += f" (used {self._count}×)"
        tip += " · Right-click or × to hide suggestion"

        self.add_btn = QPushButton(f"+ {tag}")
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setToolTip(tip)
        self.add_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #B8B8B8; "
            "font-size: 7.2pt; padding: 0px 2px 0px 0px; min-height: 16px; min-width: 0px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        self.add_btn.clicked.connect(lambda: self.add_clicked.emit(self.tag))
        lay.addWidget(self.add_btn)

        self.hide_btn = QToolButton()
        self.hide_btn.setText("×")
        self.hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide_btn.setFixedSize(13, 13)
        self.hide_btn.setToolTip(f"Hide suggestion '{tag}' (keeps applied tags)")
        self.hide_btn.setStyleSheet(
            "QToolButton { background: transparent; border: none; color: #787878; "
            "font-size: 8.5pt; padding: 0px; min-width: 13px; max-width: 13px; "
            "min-height: 13px; max-height: 13px; border-radius: 6px; }"
            "QToolButton:hover { color: #FFFFFF; background-color: #9E2B25; }"
        )
        self.hide_btn.setVisible(False)
        self.hide_btn.clicked.connect(lambda: self.hide_clicked.emit(self.tag))
        lay.addWidget(self.hide_btn)

        self.customContextMenuRequested.connect(lambda pos: self.menu_requested.emit(self, pos, self.tag))
        self.adjustSize()

    def enterEvent(self, event) -> None:  # noqa: N802
        self.hide_btn.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.hide_btn.setVisible(False)
        super().leaveEvent(event)


class TagChipsEditor(QWidget):
    """Editable Style Tags field: filled applied pills + input + ranked outlined suggestion chips."""

    tags_changed = Signal(str)
    suggestion_deleted = Signal(str)
    manage_tags_requested = Signal()

    def __init__(self, placeholder: str = "e.g. minimal, foil", parent: QWidget | None = None):
        super().__init__(parent)
        self._tags: list[str] = []
        self._suggestions: list[tuple[str, int]] = []  # (name, usage_count)
        self._loading = False
        self._max_suggestion_chips = 8
        self._suggestions_expanded = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        # Applied tag pills row (filled accent pills clearly distinct from suggestions)
        self.selected_holder = QWidget()
        self.selected_flow = FlowLayout(self.selected_holder, margin=0, h_spacing=4, v_spacing=4)
        self.selected_holder.setVisible(False)
        outer.addWidget(self.selected_holder)

        # Input box with autocomplete from earlier tags (never commits partial prefixes!)
        self.input_edit = QLineEdit()
        self.input_edit.setPlaceholderText(placeholder)
        self.input_edit.setToolTip("Type a tag and press Enter or comma · Backspace removes last pill")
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
        self.input_edit.installEventFilter(self)
        outer.addWidget(self.input_edit)

        # Ranked outlined suggestion chips row below
        self.suggest_holder = QWidget()
        s_outer = QVBoxLayout(self.suggest_holder)
        s_outer.setContentsMargins(0, 0, 0, 0)
        s_outer.setSpacing(2)
        self.suggest_chips_wrap = QWidget()
        self.suggest_flow = FlowLayout(self.suggest_chips_wrap, margin=0, h_spacing=4, v_spacing=3)
        s_outer.addWidget(self.suggest_chips_wrap)
        self.suggest_holder.setVisible(False)
        outer.addWidget(self.suggest_holder)

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if obj is self.input_edit and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Backspace and not self.input_edit.text() and self._tags:
                self.remove_tag(self._tags[-1])
                return True
        return super().eventFilter(obj, event)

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

    def set_suggestions(self, tags: list) -> None:
        """Accept `list[str]` or `list[dict]` (`{'name': str, 'count': int}`), deduped case-insensitively."""
        cleaned: list[tuple[str, int]] = []
        seen: set[str] = set()
        for entry in tags:
            if isinstance(entry, dict):
                raw_name = str(entry.get("name") or "")
                cnt = int(entry.get("count") or 0)
            else:
                raw_name = str(entry)
                cnt = 0
            val = " ".join(raw_name.split()).strip()
            if not val or val.lower() in seen:
                continue
            seen.add(val.lower())
            cleaned.append((val, cnt))
        self._suggestions = cleaned
        self._model.setStringList([name for name, _cnt in cleaned])
        self._rebuild_chips()

    def suggestion_names(self) -> list[str]:
        return [name for name, _cnt in self._suggestions]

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

    def _toggle_suggestions_expanded(self) -> None:
        self._suggestions_expanded = not self._suggestions_expanded
        self._rebuild_chips()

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
            chip.setObjectName("tagAppliedPill")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(f"Applied tag '{tag}' — click to remove")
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

        # Ranked outlined suggestion chips = unused tags not yet applied
        self._clear_flow(self.suggest_flow)
        selected_low = {t.lower() for t in self._tags}
        avail_all = [(t, c) for t, c in self._suggestions if t.lower() not in selected_low]
        overflow = max(0, len(avail_all) - self._max_suggestion_chips)
        shown = avail_all if self._suggestions_expanded else avail_all[: self._max_suggestion_chips]
        for s_tag, s_cnt in shown:
            chip_w = _SuggestionChip(s_tag, s_cnt)
            chip_w.add_clicked.connect(self.add_tag)
            chip_w.hide_clicked.connect(self.suggestion_deleted.emit)
            chip_w.menu_requested.connect(self._show_suggestion_menu)
            self.suggest_flow.addWidget(chip_w)

        if overflow > 0:
            lbl = "Show less" if self._suggestions_expanded else f"+{overflow} more"
            self.more_toggle_btn = QPushButton(lbl)
            self.more_toggle_btn.setObjectName("tagMoreToggleBtn")
            self.more_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.more_toggle_btn.setFixedHeight(20)
            self.more_toggle_btn.setStyleSheet(
                "QPushButton { background: transparent; color: #4FC1FF; border: none; "
                "font-size: 7.2pt; font-weight: 600; padding: 0px 4px; min-width: 0px; }"
                "QPushButton:hover { color: #FFFFFF; text-decoration: underline; }"
            )
            self.more_toggle_btn.clicked.connect(self._toggle_suggestions_expanded)
            self.suggest_flow.addWidget(self.more_toggle_btn)
        else:
            self.more_toggle_btn = None

        self.suggest_holder.setVisible(bool(avail_all))
        self._sync_chip_heights()

    def _show_suggestion_menu(self, widget: QWidget, pos, tag: str) -> None:
        menu = QMenu(widget)
        act_add = menu.addAction(lucide_icon("plus", size=13), f"Add '{tag}'")
        act_hide = menu.addAction(lucide_icon("eye-off", size=13), f"Hide / Remove Suggestion '{tag}'")
        menu.addSeparator()
        act_manage = menu.addAction(lucide_icon("sliders-horizontal", size=13), "Manage Tags…")
        chosen = menu.exec(widget.mapToGlobal(pos))
        if chosen is act_add:
            self.add_tag(tag)
        elif chosen is act_hide:
            self.suggestion_deleted.emit(tag)
        elif chosen is act_manage:
            self.manage_tags_requested.emit()
