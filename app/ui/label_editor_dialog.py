"""Edit Label Panel dialog: customize fields, types, dropdowns, statuses, element/link types & job steps."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.ui.dialog_base import (
    StyledDialog,
    ask_choice,
    ask_confirm,
    ask_item,
    ask_text,
    make_action_button,
    show_warning,
)
from app.ui.icons import lucide_icon, lucide_pixmap, suggest_field_icon
from app.ui.theme import resolve_theme, theme_colors

_LIST_TABS = (
    ("status", "Statuses"),
    ("element_type", "Element Types"),
    ("link_type", "Link Types"),
    ("job_step", "Job Steps"),
)


_FIELD_TYPE_ICONS: dict[str, str] = {
    "short_text": "type",
    "long_text": "file-text",
    "dropdown": "list",
    "multi_select": "layers",
    "checkbox": "square-check",
    "number": "hash",
    "date": "clock",
    "tags": "hash",
}

# Non-destructive domain templates: rename built-in labels & add missing domain custom fields
_DOMAIN_PRESETS: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "Design & Print",
        {
            "builtins": {
                "client_brand": ("Client / Brand", "e.g. Demo Studio", "Customer or brand name"),
                "product": ("Product", "e.g. Notebook", "Product or publication"),
                "design_type": ("Design Type", "e.g. Cover", "Type of artwork"),
                "production_type": ("Production", "e.g. Offset", "Printing or cutting process"),
                "approval_status": ("Approval", "e.g. Draft", "Client sign-off state"),
                "style_tags_raw": ("Style Tags", "e.g. minimal, foil", "Filter keywords"),
            },
            "custom": [],
        },
    ),
    (
        "Software / UI",
        {
            "builtins": {
                "client_brand": ("Project / App", "e.g. Labelit", "Application or repo"),
                "product": ("Component", "e.g. Sidebar", "Module, screen, or feature"),
                "design_type": ("Platform", "e.g. Desktop", "Target platform"),
                "production_type": ("Priority", "e.g. High", "Urgency or release tier"),
                "approval_status": ("Review", "e.g. Approved", "PR / QA sign-off"),
                "style_tags_raw": ("Tags", "e.g. bug, ui, perf", "Topic tags"),
            },
            "custom": [
                ("Repository URL", "short_text", "https://github.com/…", True, []),
                ("Version", "short_text", "e.g. 1.2.0", True, []),
            ],
        },
    ),
    (
        "Photography & Video",
        {
            "builtins": {
                "client_brand": ("Client", "e.g. Studio North", "Client or publication"),
                "product": ("Subject", "e.g. Product shoot", "Shoot or scene subject"),
                "design_type": ("Camera / Format", "e.g. RAW 4K", "Capture format"),
                "production_type": ("Edit Stage", "e.g. Color Grade", "Post-production step"),
                "approval_status": ("Approval", "e.g. Select", "Client pick status"),
                "style_tags_raw": ("Tags", "e.g. moody, studio", "Look & mood keywords"),
            },
            "custom": [
                ("Shoot Date", "date", "", True, []),
                ("Location", "short_text", "e.g. Rooftop", True, []),
            ],
        },
    ),
    (
        "Architecture / CAD",
        {
            "builtins": {
                "client_brand": ("Client", "e.g. Metro Build", "Owner or developer"),
                "product": ("Building / Area", "e.g. Lobby", "Zone or structure"),
                "design_type": ("Drawing Type", "e.g. Floor Plan", "Sheet category"),
                "production_type": ("Phase", "e.g. Schematic", "Project phase"),
                "approval_status": ("Approval", "e.g. Issued", "Engineer sign-off"),
                "style_tags_raw": ("Tags", "e.g. steel, concrete", "Material tags"),
            },
            "custom": [
                ("Scale", "short_text", "e.g. 1:100", True, []),
                ("Revision", "short_text", "e.g. Rev B", True, []),
            ],
        },
    ),
    (
        "Marketing & Content",
        {
            "builtins": {
                "client_brand": ("Brand", "e.g. Acme Co", "Brand or account"),
                "product": ("Campaign", "e.g. Summer Launch", "Campaign name"),
                "design_type": ("Channel", "e.g. Instagram", "Distribution channel"),
                "production_type": ("Format", "e.g. Carousel", "Content format"),
                "approval_status": ("Approval", "e.g. Ready", "Publishing sign-off"),
                "style_tags_raw": ("Tags", "e.g. promo, reel", "Content tags"),
            },
            "custom": [
                ("Publish Date", "date", "", True, []),
                ("Target Audience", "short_text", "e.g. Founders", True, []),
            ],
        },
    ),
    (
        "Research & Docs",
        {
            "builtins": {
                "client_brand": ("Author / Source", "e.g. WHO Report", "Source or author"),
                "product": ("Topic", "e.g. Materials", "Subject area"),
                "design_type": ("Doc Type", "e.g. Paper", "Document kind"),
                "production_type": ("Stage", "e.g. Reading", "Research stage"),
                "approval_status": ("Verified", "e.g. Checked", "Fact-check status"),
                "style_tags_raw": ("Tags", "e.g. survey, 2026", "Index keywords"),
            },
            "custom": [
                ("Reference URL", "short_text", "https://…", True, []),
                ("Year", "number", "", True, []),
            ],
        },
    ),
)


class LabelEditorDialog(StyledDialog):
    """Customize the right-hand Labels panel fields and shared choice lists."""

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        super().__init__(
            "Customize Fields",
            "Adapt fields for any domain — keeps all saved data",
            "sliders-horizontal",
            parent=parent,
            scrollable_body=True,
        )
        self.store = store
        self._loading = False
        self._field_dirty = False
        self._field_row = -1
        self._guarding_switch = False
        self._allow_close = False
        self._selected_field_key: str = ""
        self._build_ui()
        self._install_keyboard_filters()
        self._reload_fields()
        self._reload_list_items()
        self._update_field_button_states()
        self._update_choice_button_states()

    def _build_ui(self) -> None:
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_fields_tab(), "Fields")
        self.tabs.addTab(self._build_lists_tab(), "Lists && Choices")
        self.body_layout.addWidget(self.tabs, 1)

        reset_btn = make_action_button(
            "Reset to Default",
            "rotate-ccw",
            tooltip="Restore default field labels, order & visibility (keeps all saved data)",
        )
        reset_btn.clicked.connect(self._reset_to_default)
        self.footer_layout.addWidget(reset_btn)
        self.footer_layout.addStretch(1)
        close_btn = make_action_button("Close", "check", primary=True, default=True)
        close_btn.clicked.connect(self.accept)
        self.footer_layout.addWidget(close_btn)
        self.set_preferred_size(780, 560)

    def _build_fields_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # 1-click Domain Preset bar (beginner-friendly setup for any industry)
        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 2)
        preset_row.setSpacing(6)
        p_ico = QLabel()
        p_ico.setPixmap(lucide_pixmap("layers", color="#4FC1FF", size=13))
        preset_row.addWidget(p_ico)
        p_lbl = QLabel("Template:")
        p_lbl.setObjectName("mutedLabel")
        preset_row.addWidget(p_lbl)
        self.preset_combo = QComboBox()
        for pname, _cfg in _DOMAIN_PRESETS:
            self.preset_combo.addItem(pname)
        self.preset_combo.setToolTip("Apply ready-made labels & custom fields for your domain (keeps all saved data)")
        preset_row.addWidget(self.preset_combo, 1)
        self.preset_apply_btn = QPushButton("Apply")
        self.preset_apply_btn.setIcon(lucide_icon("check", size=13))
        self.preset_apply_btn.setToolTip("Rename built-in fields & add missing template fields (never deletes data)")
        self.preset_apply_btn.clicked.connect(self._apply_domain_preset)
        preset_row.addWidget(self.preset_apply_btn)
        lay.addLayout(preset_row)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left.setMinimumWidth(160)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 4, 0)
        ll.setSpacing(4)

        self.fields_list = QListWidget()
        self.fields_list.currentRowChanged.connect(self._on_field_selected)
        ll.addWidget(self.fields_list, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(3)
        self.field_add_btn = QPushButton("Add Field")
        self.field_add_btn.setIcon(lucide_icon("plus", size=14))
        self.field_add_btn.setObjectName("primaryBtn")
        self.field_add_btn.clicked.connect(self._add_field)
        self.field_up_btn = QPushButton()
        self.field_up_btn.setObjectName("iconBtn")
        self.field_up_btn.setIcon(lucide_icon("arrow-up", size=14))
        self.field_up_btn.setToolTip("Move field up")
        self.field_up_btn.clicked.connect(lambda: self._move_field(-1))
        self.field_down_btn = QPushButton()
        self.field_down_btn.setObjectName("iconBtn")
        self.field_down_btn.setIcon(lucide_icon("arrow-down", size=14))
        self.field_down_btn.setToolTip("Move field down")
        self.field_down_btn.clicked.connect(lambda: self._move_field(1))
        self.field_del_btn = QPushButton("Delete")
        self.field_del_btn.setIcon(lucide_icon("trash", size=14))
        self.field_del_btn.clicked.connect(self._delete_field)
        btn_row.addWidget(self.field_add_btn)
        btn_row.addWidget(self.field_up_btn)
        btn_row.addWidget(self.field_down_btn)
        btn_row.addWidget(self.field_del_btn)
        ll.addLayout(btn_row)
        split.addWidget(left)

        right = QWidget()
        right.setMinimumWidth(220)
        rl = QFormLayout(right)
        rl.setContentsMargins(8, 2, 0, 0)
        rl.setSpacing(8)

        # Keep f_key_lbl for metadata lookup without cluttering the beginner form
        self.f_key_lbl = QLabel("")
        self.f_key_lbl.setObjectName("mutedLabel")
        self.f_key_lbl.setVisible(False)

        lbl_row = QHBoxLayout()
        lbl_row.setContentsMargins(0, 0, 0, 0)
        lbl_row.setSpacing(6)
        self.f_icon_preview = QLabel()
        self.f_icon_preview.setFixedSize(26, 26)
        self.f_icon_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.f_icon_preview.setStyleSheet(
            "background: rgba(79, 193, 255, 0.12); border: 1px solid rgba(79, 193, 255, 0.35); border-radius: 5px;"
        )
        self.f_icon_preview.setToolTip("Icon updates automatically from your label name")
        self.f_label_edit = QLineEdit()
        self.f_label_edit.setPlaceholderText("Display label…")
        self.f_label_edit.textChanged.connect(self._on_label_text_changed)
        lbl_row.addWidget(self.f_icon_preview, 0)
        lbl_row.addWidget(self.f_label_edit, 1)
        rl.addRow("Label:", lbl_row)

        self.f_error_lbl = QLabel("")
        self.f_error_lbl.setObjectName("fieldErrorLabel")
        self.f_error_lbl.setWordWrap(True)
        self.f_error_lbl.setVisible(False)
        rl.addRow("", self.f_error_lbl)

        self.f_type_combo = QComboBox()
        for key, lbl in self.store.FIELD_TYPES:
            self.f_type_combo.addItem(lucide_icon(_FIELD_TYPE_ICONS.get(key, "tag"), size=13), lbl, key)
        self.f_type_combo.currentIndexChanged.connect(self._toggle_options_box)
        self.f_type_combo.currentIndexChanged.connect(lambda _i: self._update_icon_preview())
        self.f_type_combo.currentIndexChanged.connect(self._mark_field_dirty)
        rl.addRow("Type:", self.f_type_combo)

        self.f_visible_chk = QCheckBox("Show in Label panel")
        self.f_visible_chk.toggled.connect(self._mark_field_dirty)
        rl.addRow("", self.f_visible_chk)

        self.f_adv_chk = QCheckBox("Place under 'More fields'")
        self.f_adv_chk.toggled.connect(self._mark_field_dirty)
        rl.addRow("", self.f_adv_chk)

        self.f_placeholder_edit = QLineEdit()
        self.f_placeholder_edit.setPlaceholderText("e.g. Notebook")
        self.f_placeholder_edit.setToolTip("Example text shown inside the field when it is empty")
        self.f_placeholder_edit.textChanged.connect(self._mark_field_dirty)
        rl.addRow("Example:", self.f_placeholder_edit)

        self.f_help_edit = QLineEdit()
        self.f_help_edit.setPlaceholderText("One plain sentence explaining this field…")
        self.f_help_edit.setToolTip("Shown when hovering the field's icon")
        self.f_help_edit.textChanged.connect(self._mark_field_dirty)
        rl.addRow("Explanation:", self.f_help_edit)

        self.f_opts_lbl = QLabel("Choices (one per line):")
        self.f_opts_edit = QPlainTextEdit()
        self.f_opts_edit.setMaximumHeight(130)
        self.f_opts_edit.setPlaceholderText("Option 1\nOption 2\nOption 3")
        self.f_opts_edit.textChanged.connect(self._mark_field_dirty)
        rl.addRow(self.f_opts_lbl, self.f_opts_edit)

        save_row = QHBoxLayout()
        save_row.setContentsMargins(0, 0, 0, 0)
        save_row.setSpacing(8)
        self.field_save_btn = QPushButton("Save Field")
        self.field_save_btn.setIcon(lucide_icon("check", size=14))
        self.field_save_btn.setObjectName("primaryBtn")
        self.field_save_btn.clicked.connect(self._save_current_field)
        save_row.addWidget(self.field_save_btn)
        self.field_dirty_lbl = QLabel("Unsaved changes")
        self.field_dirty_lbl.setObjectName("fieldDirtyLabel")
        self.field_dirty_lbl.setVisible(False)
        save_row.addWidget(self.field_dirty_lbl)
        save_row.addStretch(1)
        rl.addRow("", save_row)

        split.addWidget(right)
        split.setSizes([310, 390])
        lay.addWidget(split, 1)
        return tab

    def _build_lists_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.addWidget(QLabel("List to edit:"))
        self.list_kind_combo = QComboBox()
        for key, lbl in _LIST_TABS:
            self.list_kind_combo.addItem(lbl, key)
        self.list_kind_combo.currentIndexChanged.connect(self._reload_list_items)
        top.addWidget(self.list_kind_combo, 1)
        lay.addLayout(top)

        self.choices_list = QListWidget()
        self.choices_list.currentItemChanged.connect(lambda _c, _p: self._update_choice_button_states())
        self.choices_list.itemSelectionChanged.connect(self._update_choice_button_states)
        self.choices_list.itemDoubleClicked.connect(lambda _it: self._rename_choice())
        lay.addWidget(self.choices_list, 1)

        add_row = QHBoxLayout()
        self.new_choice_edit = QLineEdit()
        self.new_choice_edit.setPlaceholderText("New choice name…")
        self.new_choice_edit.textChanged.connect(lambda _t: self._update_choice_button_states())
        self.new_choice_edit.returnPressed.connect(self._add_choice)
        self.choice_add_btn = QPushButton("Add")
        self.choice_add_btn.setIcon(lucide_icon("plus", size=14))
        self.choice_add_btn.setObjectName("primaryBtn")
        self.choice_add_btn.clicked.connect(self._add_choice)
        add_row.addWidget(self.new_choice_edit, 1)
        add_row.addWidget(self.choice_add_btn)
        lay.addLayout(add_row)

        act_row = QHBoxLayout()
        self.choice_up_btn = QPushButton()
        self.choice_up_btn.setObjectName("iconBtn")
        self.choice_up_btn.setIcon(lucide_icon("arrow-up", size=14))
        self.choice_up_btn.setToolTip("Move choice up")
        self.choice_up_btn.clicked.connect(lambda: self._move_choice(-1))
        self.choice_down_btn = QPushButton()
        self.choice_down_btn.setObjectName("iconBtn")
        self.choice_down_btn.setIcon(lucide_icon("arrow-down", size=14))
        self.choice_down_btn.setToolTip("Move choice down")
        self.choice_down_btn.clicked.connect(lambda: self._move_choice(1))
        self.choice_ren_btn = QPushButton("Rename")
        self.choice_ren_btn.setToolTip("Rename selected choice (F2 or double-click)")
        self.choice_ren_btn.clicked.connect(self._rename_choice)
        self.choice_hide_btn = QPushButton("Hide / Show")
        self.choice_hide_btn.clicked.connect(self._toggle_choice_active)
        self.choice_del_btn = QPushButton("Delete")
        self.choice_del_btn.setToolTip("Delete selected choice (Delete)")
        self.choice_del_btn.setIcon(lucide_icon("trash", size=14))
        self.choice_del_btn.clicked.connect(self._delete_choice)
        act_row.addWidget(self.choice_up_btn)
        act_row.addWidget(self.choice_down_btn)
        act_row.addWidget(self.choice_ren_btn)
        act_row.addWidget(self.choice_hide_btn)
        act_row.addWidget(self.choice_del_btn)
        act_row.addStretch()
        lay.addLayout(act_row)
        return tab

    # ---- Dirty / validation / button-state helpers ----

    def _theme_palette(self) -> dict[str, str]:
        return theme_colors(resolve_theme("dark_modern"))

    def _set_label_error(self, msg: str) -> None:
        c = self._theme_palette()
        if msg:
            self.f_error_lbl.setText(msg)
            self.f_error_lbl.setStyleSheet(f"color: {c['dlg_danger']}; font-size: 8pt; font-weight: 600;")
            self.f_error_lbl.setVisible(True)
            self.f_label_edit.setStyleSheet(f"border: 1px solid {c['dlg_danger']};")
        else:
            self.f_error_lbl.setText("")
            self.f_error_lbl.setVisible(False)
            self.f_label_edit.setStyleSheet("")

    def _update_icon_preview(self) -> None:
        if not hasattr(self, "f_icon_preview"):
            return
        ftype = str(self.f_type_combo.currentData() or "")
        icon_name = suggest_field_icon(self.f_label_edit.text(), ftype)
        self.f_icon_preview.setPixmap(lucide_pixmap(icon_name, color="#4FC1FF", size=14))
        self.f_icon_preview.setToolTip(f"Auto-selected icon: {icon_name} (updates as you type)")

    def _on_label_text_changed(self, text: str) -> None:
        if text.strip() and (self.f_error_lbl.text() or not self.f_error_lbl.isHidden()):
            self._set_label_error("")
        self._update_icon_preview()
        self._mark_field_dirty()

    def _mark_field_dirty(self, *_args) -> None:
        if self._loading or not self._selected_field_key:
            return
        self._set_field_dirty(True)

    def _set_field_dirty(self, dirty: bool) -> None:
        self._field_dirty = bool(dirty)
        c = self._theme_palette()
        self.field_dirty_lbl.setVisible(self._field_dirty)
        if self._field_dirty:
            self.field_dirty_lbl.setStyleSheet(f"color: {c['unsaved_fg']}; font-size: 8pt; font-weight: 600;")
        self._update_field_button_states()

    def _update_field_button_states(self) -> None:
        row = self.fields_list.currentRow()
        count = self.fields_list.count()
        has_sel = 0 <= row < count
        self.field_up_btn.setEnabled(has_sel and row > 0)
        self.field_down_btn.setEnabled(has_sel and row < count - 1)
        self.field_del_btn.setEnabled(has_sel)
        self.field_save_btn.setEnabled(has_sel)
        c = self._theme_palette()
        if has_sel and self._field_dirty:
            self.field_save_btn.setObjectName("primaryBtn")
            self.field_save_btn.setStyleSheet(
                f"QPushButton {{ background-color: {c['primary']}; color: #FFFFFF; "
                f"border: 1px solid {c['unsaved_fg']}; font-weight: 700; }}"
            )
            self.field_save_btn.setToolTip("Unsaved changes — click to save")
        else:
            self.field_save_btn.setObjectName("primaryBtn")
            self.field_save_btn.setStyleSheet("")
            self.field_save_btn.setToolTip("Save changes to this field")
        st = self.field_save_btn.style()
        if st is not None:
            st.unpolish(self.field_save_btn)
            st.polish(self.field_save_btn)
        for w in (
            self.f_label_edit,
            self.f_visible_chk,
            self.f_adv_chk,
            self.f_placeholder_edit,
            self.f_help_edit,
            self.f_opts_edit,
        ):
            w.setEnabled(has_sel)
        if not has_sel:
            self.f_type_combo.setEnabled(False)

    def _update_choice_button_states(self) -> None:
        row = self.choices_list.currentRow()
        count = self.choices_list.count()
        has_choice = 0 <= row < count and self.choices_list.currentItem() is not None
        self.choice_up_btn.setEnabled(has_choice and row > 0)
        self.choice_down_btn.setEnabled(has_choice and row < count - 1)
        self.choice_ren_btn.setEnabled(has_choice)
        self.choice_hide_btn.setEnabled(has_choice)
        self.choice_del_btn.setEnabled(has_choice)
        self.choice_add_btn.setEnabled(bool(self.new_choice_edit.text().strip()))

    def _install_keyboard_filters(self) -> None:
        for w in (
            self,
            self.fields_list,
            self.choices_list,
            self.f_label_edit,
            self.f_type_combo,
            self.f_visible_chk,
            self.f_adv_chk,
            self.f_placeholder_edit,
            self.f_help_edit,
            self.f_opts_edit,
            self.new_choice_edit,
        ):
            w.installEventFilter(self)

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Type.ShortcutOverride:
            key = event.key()
            mods = event.modifiers()
            if (
                key == Qt.Key.Key_S
                and (mods & Qt.KeyboardModifier.ControlModifier)
                and not (mods & Qt.KeyboardModifier.AltModifier)
                and not (mods & Qt.KeyboardModifier.ShiftModifier)
            ):
                if self.tabs.currentIndex() == 0:
                    event.accept()
                    return True
        elif etype == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
            has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            if has_ctrl and not has_alt and not has_shift and key == Qt.Key.Key_S:
                if self.tabs.currentIndex() == 0:
                    self._save_current_field()
                    return True
            if isinstance(obj, (QLineEdit, QPlainTextEdit)):
                return super().eventFilter(obj, event)
            if obj is self.choices_list and not has_ctrl and not has_alt:
                if key == Qt.Key.Key_F2:
                    self._rename_choice()
                    return True
                if key == Qt.Key.Key_Delete:
                    self._delete_choice()
                    return True
            if obj is self.fields_list and not has_ctrl and not has_alt:
                if key == Qt.Key.Key_Delete:
                    self._delete_field()
                    return True
        return super().eventFilter(obj, event)

    def _confirm_discard_or_save(self, action_label: str = "switching fields") -> bool:
        if not self._field_dirty:
            return True
        choice = ask_choice(
            self,
            "Unsaved Field Changes",
            f"You have unsaved changes to this field.\n\nSave them before {action_label}?",
            [
                ("cancel", "Cancel", "x", False, False),
                ("discard", "Discard", "trash", False, True),
                ("save", "Save", "check", True, False),
            ],
            icon_name="save",
        )
        if choice == "save":
            return self._save_current_field()
        if choice == "discard":
            self._set_label_error("")
            self._set_field_dirty(False)
            return True
        return False

    def _can_close(self) -> bool:
        if self._allow_close or not self._field_dirty:
            return True
        if self._confirm_discard_or_save("closing"):
            self._allow_close = True
            return True
        return False

    def showEvent(self, event) -> None:  # noqa: N802
        self._allow_close = False
        super().showEvent(event)

    def accept(self) -> None:  # noqa: N802
        if not self._can_close():
            return
        super().accept()

    def reject(self) -> None:  # noqa: N802
        if not self._can_close():
            return
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._can_close():
            event.ignore()
            return
        super().closeEvent(event)

    # ---- Fields actions ----

    def _reload_fields(self, select_key: str = "") -> None:
        self._loading = True
        try:
            self.fields_list.clear()
            fields = self.store.list_label_fields(visible_only=False)
            target_row = 0 if fields else -1
            want_key = select_key or self._selected_field_key
            for idx, f in enumerate(fields):
                vis_tag = "" if f["visible"] else "  [hidden]"
                kind_tag = "builtin" if f["is_builtin"] else f["field_type"]
                usage = self.store.count_label_field_usage(f["field_key"])
                usage_txt = f"{usage} file{'s' if usage != 1 else ''}" if usage > 0 else "unused"
                item = QListWidgetItem(f"{f['label']}  ({kind_tag})  ·  {usage_txt}{vis_tag}")
                auto_icon = suggest_field_icon(f["label"], f.get("field_type") or "")
                item.setIcon(lucide_icon(auto_icon, color="#4FC1FF" if f["visible"] else "#6E7681", size=14))
                item.setData(Qt.ItemDataRole.UserRole, f["field_key"])
                item.setToolTip(
                    f"{f['label']} ({f['field_key']})\nType: {kind_tag} · Usage: {usage_txt}"
                    + ("" if f["visible"] else " · Hidden")
                )
                self.fields_list.addItem(item)
                if f["field_key"] == want_key:
                    target_row = idx
            if target_row >= 0:
                self.fields_list.setCurrentRow(target_row)
        finally:
            self._loading = False
        cur_row = self.fields_list.currentRow()
        if cur_row >= 0:
            self._on_field_selected(cur_row)
        else:
            self._field_row = -1
            self._selected_field_key = ""
            self._set_label_error("")
            self._set_field_dirty(False)
            self._update_field_button_states()

    def _on_field_selected(self, row: int) -> None:
        if self._guarding_switch or self._loading:
            return
        if self._field_dirty and row != self._field_row and self._field_row >= 0:
            target_item = self.fields_list.item(row) if row >= 0 else None
            target_key = str(target_item.data(Qt.ItemDataRole.UserRole)) if target_item is not None else ""
            was_dirty_action = True
            if not self._confirm_discard_or_save("switching fields"):
                self._guarding_switch = True
                prev = self.fields_list.blockSignals(True)
                self.fields_list.setCurrentRow(self._field_row)
                self.fields_list.blockSignals(prev)
                self._guarding_switch = False
                return
            if was_dirty_action and target_key:
                # Save may have reloaded fields_list; re-locate target_key safely
                for i in range(self.fields_list.count()):
                    if str(self.fields_list.item(i).data(Qt.ItemDataRole.UserRole)) == target_key:
                        row = i
                        self._guarding_switch = True
                        prev = self.fields_list.blockSignals(True)
                        self.fields_list.setCurrentRow(row)
                        self.fields_list.blockSignals(prev)
                        self._guarding_switch = False
                        break
        if row < 0:
            self._selected_field_key = ""
            self._field_row = -1
            self._set_label_error("")
            self._set_field_dirty(False)
            self._update_field_button_states()
            return
        item = self.fields_list.item(row)
        if item is None:
            return
        key = str(item.data(Qt.ItemDataRole.UserRole))
        f = self.store.get_label_field(key)
        if not f:
            return
        self._selected_field_key = key
        self._field_row = row
        self._loading = True
        try:
            self.f_key_lbl.setText(f"{key}  ({'built-in' if f['is_builtin'] else 'custom'})")
            self.f_label_edit.setToolTip(f"Field ID: {key} ({'built-in' if f['is_builtin'] else 'custom'})")
            self.f_label_edit.setText(f["label"])
            tidx = max(0, self.f_type_combo.findData(f["field_type"]))
            self.f_type_combo.setCurrentIndex(tidx)
            self.f_type_combo.setEnabled(not bool(f["is_builtin"]))
            self.f_visible_chk.setChecked(bool(f["visible"]))
            self.f_adv_chk.setChecked(bool(f["is_advanced"]))
            self.f_placeholder_edit.setText(str(f.get("placeholder") or ""))
            self.f_placeholder_edit.setCursorPosition(0)
            self.f_help_edit.setText(str(f.get("help_text") or ""))
            self.f_help_edit.setCursorPosition(0)
            self.f_opts_edit.setPlainText("\n".join(f.get("options") or []))
            self._toggle_options_box()
            self._set_label_error("")
        finally:
            self._loading = False
        self._set_field_dirty(False)
        self._update_field_button_states()

    def _toggle_options_box(self) -> None:
        ftype = str(self.f_type_combo.currentData() or "")
        show = ftype in ("dropdown", "multi_select")
        self.f_opts_lbl.setVisible(show)
        self.f_opts_edit.setVisible(show)

    def apply_domain_preset(self, preset_name: str, *, confirm: bool = True) -> int:
        """Apply a non-destructive domain preset (renames built-ins + adds missing custom fields)."""
        preset_cfg = next((cfg for name, cfg in _DOMAIN_PRESETS if name == preset_name), None)
        if preset_cfg is None:
            return 0
        if confirm and not ask_confirm(
            self,
            f"Apply '{preset_name}' Template",
            f"Update field labels for '{preset_name}' and add any missing domain fields?\n\n"
            "All existing saved values stay safe and untouched.",
            confirm_text="Apply",
            icon_name="layers",
        ):
            return 0
        changed = 0
        for fk, (lbl, ph, ht) in (preset_cfg.get("builtins") or {}).items():
            if self.store.get_label_field(fk) is not None:
                self.store.update_label_field(fk, label=lbl, placeholder=ph, help_text=ht, visible=True)
                changed += 1
        existing_labels = {str(f["label"]).strip().lower() for f in self.store.list_label_fields(visible_only=False)}
        for clbl, ctype, cph, in_more, copts in preset_cfg.get("custom") or []:
            if clbl.strip().lower() in existing_labels:
                continue
            self.store.add_custom_label_field(
                clbl,
                ctype,
                options=copts or None,
                is_advanced=in_more,
                placeholder=cph,
            )
            existing_labels.add(clbl.strip().lower())
            changed += 1
        self._set_field_dirty(False)
        self._reload_fields(select_key=self._selected_field_key)
        return changed

    def _apply_domain_preset(self) -> None:
        if not self._confirm_discard_or_save("applying a template"):
            return
        self.apply_domain_preset(self.preset_combo.currentText(), confirm=True)

    def _add_field(self) -> None:
        label, ok = ask_text(
            self, "Add Custom Field", "Field label", icon_name="plus", confirm_text="Next"
        )
        if not ok or not label.strip():
            return
        type_labels = [lbl for _, lbl in self.store.FIELD_TYPES]
        type_keys = [k for k, _ in self.store.FIELD_TYPES]
        choice, ok2 = ask_item(
            self, "Field Type", "Choose type", type_labels, current=0, icon_name="list", confirm_text="Add Field"
        )
        if not ok2:
            return
        ftype = type_keys[type_labels.index(choice)]
        f = self.store.add_custom_label_field(label.strip(), ftype)
        self._set_field_dirty(False)
        self._reload_fields(select_key=f["field_key"])

    def _save_current_field(self) -> bool:
        if not self._selected_field_key:
            return False
        label = self.f_label_edit.text().strip()
        if not label:
            self._set_label_error("Field label cannot be empty")
            self.f_label_edit.setFocus()
            return False
        self._set_label_error("")
        opts = [line.strip() for line in self.f_opts_edit.toPlainText().splitlines() if line.strip()]
        try:
            self.store.update_label_field(
                self._selected_field_key,
                label=label,
                field_type=str(self.f_type_combo.currentData()),
                options=opts,
                visible=self.f_visible_chk.isChecked(),
                is_advanced=self.f_adv_chk.isChecked(),
                placeholder=self.f_placeholder_edit.text(),
                help_text=self.f_help_edit.text(),
            )
            self._set_field_dirty(False)
            self._reload_fields(select_key=self._selected_field_key)
            return True
        except Exception as exc:
            self._set_label_error(str(exc))
            return False

    def _move_field(self, delta: int) -> None:
        row = self.fields_list.currentRow()
        if row < 0:
            return
        new_row = row + delta
        if new_row < 0 or new_row >= self.fields_list.count():
            return
        keys = [str(self.fields_list.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.fields_list.count())]
        keys[row], keys[new_row] = keys[new_row], keys[row]
        self.store.reorder_label_fields(keys)
        self._reload_fields(select_key=keys[new_row])

    def _delete_field(self) -> None:
        if not self._selected_field_key:
            return
        f = self.store.get_label_field(self._selected_field_key)
        if not f:
            return
        usage = self.store.count_label_field_usage(f["field_key"])
        if f["is_builtin"]:
            key = ask_choice(
                self,
                "Hide Built-in Field",
                f"'{f['label']}' is a built-in field ({usage} file(s) have data in it).\n\n"
                "Hide it from the Label panel instead? Your saved data stays safe.",
                [
                    ("cancel", "Cancel", "x", False, False),
                    ("hide", "Hide Instead", "eye-off", True, False),
                ],
                icon_name="eye-off",
            )
            if key == "hide":
                self.store.update_label_field(f["field_key"], visible=False)
                self._reload_fields(select_key=f["field_key"])
            return

        if usage > 0:
            key = ask_choice(
                self,
                "Field Is In Use",
                f"'{f['label']}' is used by {usage} file(s).\n\n"
                "Hide it instead so you keep seeing it when needed?",
                [
                    ("cancel", "Cancel", "x", False, False),
                    ("delete", "Delete Field", "trash", False, True),
                    ("hide", "Hide Instead", "eye-off", True, False),
                ],
                icon_name="info",
            )
            if key == "hide":
                self.store.update_label_field(f["field_key"], visible=False)
                self._reload_fields(select_key=f["field_key"])
                return
            if key != "delete":
                return
        else:
            if not ask_confirm(
                self, "Delete Field", f"Delete custom field '{f['label']}'?", confirm_text="Delete", danger=True
            ):
                return
        self.store.delete_label_field(f["field_key"])
        self._selected_field_key = ""
        self._set_field_dirty(False)
        self._reload_fields()

    # ---- Choice lists actions ----

    def _current_list_kind(self) -> str:
        return str(self.list_kind_combo.currentData() or "status")

    def _reload_list_items(self, select_key: str = "") -> None:
        kind = self._current_list_kind()
        cur_item = self.choices_list.currentItem()
        want_key = select_key
        if not want_key and cur_item is not None:
            cur_row = cur_item.data(Qt.ItemDataRole.UserRole)
            if isinstance(cur_row, dict) and cur_row.get("list_kind") == kind:
                want_key = str(cur_row.get("item_key") or "")
        self.choices_list.blockSignals(True)
        try:
            self.choices_list.clear()
            target_row = -1
            for idx, row in enumerate(self.store.list_choice_items(kind, active_only=False)):
                tag = "" if row["is_active"] else "  [hidden]"
                usage = self.store.count_choice_usage(kind, row["item_key"], row["label"])
                usage_txt = f"{usage} used" if usage > 0 else "unused"
                it = QListWidgetItem(f"{row['label']}  ·  {usage_txt}{tag}")
                it.setData(Qt.ItemDataRole.UserRole, row)
                it.setToolTip(
                    f"{row['label']} ({row['item_key']})\nUsage: {usage_txt}"
                    + ("" if row["is_active"] else " · Hidden")
                )
                self.choices_list.addItem(it)
                if want_key and str(row["item_key"]) == want_key:
                    target_row = idx
            if target_row >= 0:
                self.choices_list.setCurrentRow(target_row)
        finally:
            self.choices_list.blockSignals(False)
        self._update_choice_button_states()

    def _move_choice(self, delta: int) -> None:
        row = self.choices_list.currentRow()
        count = self.choices_list.count()
        if row < 0:
            return
        new_row = row + delta
        if new_row < 0 or new_row >= count:
            return
        keys = [
            str(self.choices_list.item(i).data(Qt.ItemDataRole.UserRole)["item_key"])
            for i in range(count)
        ]
        moved_key = keys[row]
        keys[row], keys[new_row] = keys[new_row], keys[row]
        self.store.reorder_choice_items(self._current_list_kind(), keys)
        self._reload_list_items(select_key=moved_key)

    def _add_choice(self) -> None:
        name = self.new_choice_edit.text().strip()
        if not name:
            return
        try:
            added = self.store.add_choice_item(self._current_list_kind(), name)
            self.new_choice_edit.clear()
            self._reload_list_items(select_key=str(added.get("item_key") or ""))
        except Exception as exc:
            show_warning(self, "Could Not Add", str(exc))

    def _rename_choice(self) -> None:
        it = self.choices_list.currentItem()
        if it is None:
            return
        row = it.data(Qt.ItemDataRole.UserRole)
        new_lbl, ok = ask_text(
            self, "Rename Choice", "New name", text=row["label"], icon_name="pencil", confirm_text="Rename"
        )
        if not ok or not new_lbl.strip():
            return
        try:
            self.store.update_choice_item(self._current_list_kind(), row["item_key"], label=new_lbl.strip())
            self._reload_list_items(select_key=str(row["item_key"]))
        except Exception as exc:
            show_warning(self, "Could Not Rename", str(exc))

    def _toggle_choice_active(self) -> None:
        it = self.choices_list.currentItem()
        if it is None:
            return
        row = it.data(Qt.ItemDataRole.UserRole)
        self.store.update_choice_item(
            self._current_list_kind(), row["item_key"], is_active=not bool(row["is_active"])
        )
        self._reload_list_items(select_key=str(row["item_key"]))

    def _delete_choice(self) -> None:
        it = self.choices_list.currentItem()
        if it is None:
            return
        row = it.data(Qt.ItemDataRole.UserRole)
        kind = self._current_list_kind()
        usage = self.store.count_choice_usage(kind, row["item_key"], row["label"])
        if usage > 0:
            key = ask_choice(
                self,
                "Choice Is In Use",
                f"'{row['label']}' is currently used {usage} time(s).\n\n"
                "Hide it instead so existing labels stay intact?",
                [
                    ("cancel", "Cancel", "x", False, False),
                    ("delete", "Delete Anyway", "trash", False, True),
                    ("hide", "Hide Instead", "eye-off", True, False),
                ],
                icon_name="info",
            )
            if key == "hide":
                self.store.update_choice_item(kind, row["item_key"], is_active=False)
                self._reload_list_items()
                return
            if key != "delete":
                return
        else:
            if not ask_confirm(
                self, "Delete Choice", f"Delete '{row['label']}'?", confirm_text="Delete", danger=True
            ):
                return
        self.store.delete_choice_item(kind, row["item_key"])
        self._reload_list_items()

    def _reset_to_default(self) -> None:
        if not ask_confirm(
            self,
            "Reset Label Panel to Default",
            "Restore default field labels, order, visibility, and built-in lists?\n\n"
            "Your saved labels and custom field data will NOT be deleted.",
            confirm_text="Reset",
            danger=True,
        ):
            return
        self.store.reset_label_schema_to_default()
        self._set_label_error("")
        self._set_field_dirty(False)
        self._reload_fields()
        self._reload_list_items()
