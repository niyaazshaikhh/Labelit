"""Right panel belonging to the current Workspace (title, @-note, labels, Save Prompt)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDateEdit,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.widgets import CollapsibleSection, forward_wheel_to_scroll_area
from app.ui.icons import lucide_icon, lucide_pixmap, suggest_field_icon
from app.ui.note_editor import RichNoteEditor
from app.ui.tag_chips import TagChipsEditor
from app.ui.theme import theme_colors
from app.ui.visuals import ICON_HAS_NOTE, ICON_TEMP, ICON_WORKSPACE, pill_stylesheet, status_shape_icon

_MORE_FIELDS_TITLE = "More fields"
_WS_STATUS_TOOLTIP = "Workflow progress for this workspace (separate from individual file/card dots and client approval)."
_APPROVAL_TOOLTIP = "Client / stakeholder sign-off for this design (separate from Workspace Status)."
_EXPORT_REFS_TIP = (
    "Export with References — writes prompt.md, report.pdf & labels.jsonl pointing to original paths "
    "(originals on disk stay untouched)."
)
_EXPORT_RES_TIP = (
    "Export with Resources — copies referenced files into a portable folder "
    "(copy-only; originals on disk stay untouched)."
)
_EXPORT_EMPTY_TIP = "Add items to workspace first"


def _field_header(icon_name: str, text: str, help_text: str = "") -> tuple[QWidget, QLabel, QLabel]:
    """Create a compact icon + label row with no trailing colon and icon hover help."""
    wrap = QWidget()
    wrap.setStyleSheet("background: transparent;")
    hl = QHBoxLayout(wrap)
    hl.setContentsMargins(0, 2, 0, 0)
    hl.setSpacing(5)
    ico = QLabel()
    ico.setPixmap(lucide_pixmap(icon_name, color="#8B8B8B", size=12))
    ico.setFixedSize(14, 14)
    ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
    if help_text:
        ico.setToolTip(help_text)
        wrap.setToolTip(help_text)
    hl.addWidget(ico)
    lbl = QLabel(text)
    lbl.setObjectName("mutedLabel")
    lbl.setStyleSheet("font-size: 8pt; font-weight: 600;")
    hl.addWidget(lbl)
    hl.addStretch(1)
    return wrap, lbl, ico


def _attach_clear_action(le: QLineEdit, on_clear) -> QAction:
    act = le.addAction(lucide_icon("x", color="#9E9E9E", size=12), QLineEdit.ActionPosition.TrailingPosition)
    act.setToolTip("Clear value")
    act.setVisible(bool(le.text()))
    le.textChanged.connect(lambda txt: act.setVisible(bool(txt)))
    act.triggered.connect(on_clear)
    return act


def _make_editable_combo(placeholder: str = "") -> QComboBox:
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    le = combo.lineEdit()
    if le is not None:
        if placeholder:
            le.setPlaceholderText(placeholder)
        le.setClearButtonEnabled(True)
        # Replace Qt's faint native dark-mode clear glyph with a crisp theme-matched Lucide × action
        le.setClearButtonEnabled(False)
        _attach_clear_action(le, lambda: (combo.setCurrentText(""), le.clear()))
    completer = QCompleter(combo.model(), combo)
    completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    completer.setFilterMode(Qt.MatchFlag.MatchContains)
    if completer.popup() is not None:
        completer.popup().setObjectName("completerPopup")
    combo.setCompleter(completer)
    return combo


class _ManageTagsDialog(QWidget):
    """Modal dialog for reviewing usage counts and safely pruning/hiding tag suggestions."""

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        from PySide6.QtWidgets import QDialog

        self._dlg = QDialog(parent)
        self._dlg.setWindowTitle("Manage Tag Suggestions")
        self._dlg.resize(420, 460)
        self.store = store
        self.changed = False

        lay = QVBoxLayout(self._dlg)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        info = QLabel("Hide keeps saved tags · Delete strips everywhere.")
        info.setWordWrap(True)
        info.setObjectName("mutedLabel")
        info.setStyleSheet("font-size: 8pt;")
        lay.addWidget(info)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search tags…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.reload_list)
        lay.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        lay.addWidget(self.list_widget, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.hide_btn = QPushButton("Hide Selected")
        self.hide_btn.setObjectName("secondaryBtn")
        self.hide_btn.clicked.connect(self.hide_selected)
        btn_row.addWidget(self.hide_btn)

        self.delete_btn = QPushButton("Delete Everywhere…")
        self.delete_btn.setObjectName("dangerBtn")
        self.delete_btn.clicked.connect(self.delete_selected_everywhere)
        btn_row.addWidget(self.delete_btn)

        btn_row.addStretch(1)
        close_btn = QPushButton("Done")
        close_btn.setObjectName("primaryBtn")
        close_btn.clicked.connect(self._dlg.accept)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)

        self.reload_list()

    def reload_list(self) -> None:
        q = self.search_edit.text().strip().lower()
        self.list_widget.clear()
        for st in self.store.list_tag_stats(include_hidden=False):
            name = st["name"]
            if q and q not in name.lower():
                continue
            fc = int(st["file_count"])
            wc = int(st["workspace_count"])
            total = int(st["count"])
            suffix = f"{total} use{'s' if total != 1 else ''}"
            if fc or wc:
                suffix += f" ({fc} file{'s' if fc != 1 else ''}, {wc} ws)"
            it = QListWidgetItem(f"{name}  ·  {suffix}")
            it.setData(Qt.ItemDataRole.UserRole, st)
            self.list_widget.addItem(it)

    def _selected_stats(self) -> list[dict]:
        return [it.data(Qt.ItemDataRole.UserRole) for it in self.list_widget.selectedItems()]

    def hide_selected(self) -> int:
        chosen = self._selected_stats()
        if not chosen:
            return 0
        for st in chosen:
            self.store.hide_tag_suggestion(st["name"])
        self.changed = True
        self.reload_list()
        return len(chosen)

    def delete_selected_everywhere(self) -> int:
        from app.ui.dialog_base import ask_confirm

        chosen = self._selected_stats()
        if not chosen:
            return 0
        total_used = sum(int(st["count"]) for st in chosen)
        if total_used > 0:
            names = ", ".join(st["name"] for st in chosen[:4])
            if len(chosen) > 4:
                names += f" (+{len(chosen) - 4} more)"
            if not ask_confirm(
                self._dlg,
                "Delete Tags Everywhere",
                f"Remove {len(chosen)} tag(s) ({names}) from suggestions AND strip them from "
                f"{total_used} saved file/workspace assignment(s)?",
                confirm_text="Delete Everywhere",
                danger=True,
            ):
                return 0
        for st in chosen:
            self.store.delete_tag_suggestion(st["name"], strip_applied=True)
        self.changed = True
        self.reload_list()
        return len(chosen)

    def exec(self) -> bool:
        self._dlg.exec()
        return self.changed


def _ensure_combo_option(combo: QComboBox, value: str) -> None:
    cleaned = (value or "").strip()
    if not cleaned:
        return
    for i in range(combo.count()):
        if combo.itemText(i).strip().lower() == cleaned.lower():
            return
    combo.addItem(cleaned)


class WorkspaceInspectorPane(QWidget):
    """Single workspace-scoped right panel: clicking files/cards never changes it."""

    workspace_saved = Signal(str, str)  # (workspace_id, hh:mm:ss)
    save_state_changed = Signal(str, str)  # ("saving"|"saved"|"error", display_message)
    save_prompt_requested = Signal()
    export_requested = Signal(str)  # "references" | "resources"
    workflow_requested = Signal()
    customize_fields_requested = Signal()
    domain_pack_selected = Signal(str)  # domain_id
    reference_clicked = Signal(str)  # item_id (file or screenshot)
    tag_suggestion_delete_requested = Signal(str)
    status_message = Signal(str)

    def __init__(
        self,
        store: DataStore,
        thumbnails: ThumbnailService,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.thumbnails = thumbnails
        self._workspace_id: str = ""
        self._saved_title: str = ""
        self._save_state: str = "saved"
        self._last_save_error: str = ""
        self._item_count: int = 0
        self._wf_node_count: int = 0
        self._wf_active: bool = False
        self._last_export_dir: str = ""
        self._active_export_cancel_cb = None
        self._ws_name: str = ""
        self._ws_is_temp: bool = False
        self._colors: dict[str, str] = dict(theme_colors("dark"))
        self._loading = False
        self._dirty = False
        self._custom_widgets: dict[str, tuple[str, QWidget]] = {}
        self._builtin_label_widgets: dict[str, QLabel] = {}
        self._builtin_icon_widgets: dict[str, QLabel] = {}
        self._builtin_header_widgets: dict[str, QWidget] = {}
        self._builtin_field_widgets: dict[str, QWidget] = {}

        self._autosave = QTimer(self)
        self._autosave.setSingleShot(True)
        self._autosave.setInterval(450)
        self._autosave.timeout.connect(self.flush_save)

        self._build_ui()
        self.reload_field_schema(reload_current=False)

    def set_store(self, store: DataStore) -> None:
        self.store = store
        self.note_edit.set_store(store)
        self.reload_field_schema(reload_current=False)

    def _build_ui(self) -> None:
        self.setObjectName("workspaceInspector")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- Sticky Top Header (never scrolls away) ----
        self.sticky_header = QWidget()
        self.sticky_header.setObjectName("inspStickyHeader")
        sh_lay = QVBoxLayout(self.sticky_header)
        sh_lay.setContentsMargins(10, 8, 10, 7)
        sh_lay.setSpacing(0)

        # Compact header row: workspace icon + title + count badge + Workflow Canvas icon
        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        self.ws_kind_icon = QLabel()
        self.ws_kind_icon.setPixmap(lucide_pixmap(ICON_WORKSPACE, color="#4FC1FF", size=15))
        self.ws_kind_icon.setFixedSize(18, 18)
        self.ws_kind_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.ws_kind_icon.setToolTip("Current workspace")
        title_row.addWidget(self.ws_kind_icon)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Workspace name…")
        self.title_edit.setToolTip("Workspace title (Enter commits, Esc reverts, saved automatically)")
        self.title_edit.setAccessibleName("Workspace title")
        self.title_edit.textChanged.connect(self._mark_dirty)
        self.title_edit.returnPressed.connect(self.commit_title_edit)
        self.title_edit.installEventFilter(self)
        title_row.addWidget(self.title_edit, 1)

        self.meta_label = QLabel("0")
        self.meta_label.setStyleSheet(pill_stylesheet("#CCCCCC", font_pt=7.5))
        self.meta_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.meta_label.setFixedHeight(20)
        self.meta_label.setMinimumWidth(22)
        self.meta_label.setToolTip("0 references in this workspace")
        self.meta_label.setAccessibleName("0 references in this workspace")
        title_row.addWidget(self.meta_label)

        self.workflow_btn = QPushButton()
        self.workflow_btn.setObjectName("iconBtn")
        self.workflow_btn.setIcon(lucide_icon("workflow", color="#4FC1FF", size=15))
        self.workflow_btn.setFixedSize(26, 26)
        self.workflow_btn.setCheckable(True)
        self.workflow_btn.setToolTip("Open Workflow Canvas — map process steps & links for this workspace")
        self.workflow_btn.setAccessibleName("Open Workflow Canvas")
        self.workflow_btn.clicked.connect(self.workflow_requested.emit)
        title_row.addWidget(self.workflow_btn)

        # Subtle node-count badge overlaid on top-right corner of workflow_btn
        self.workflow_count_badge = QLabel("", self.workflow_btn)
        self.workflow_count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.workflow_count_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.workflow_count_badge.setStyleSheet(
            "background-color: #0078D4; color: #FFFFFF; border-radius: 6px; "
            "font-size: 6pt; font-weight: 700; padding: 0px 2px;"
        )
        self.workflow_count_badge.setFixedHeight(12)
        self.workflow_count_badge.setMinimumWidth(12)
        self.workflow_count_badge.move(13, 0)
        self.workflow_count_badge.hide()

        # Quiet compact header overflow menu ("...")
        self.insp_more_btn = QToolButton()
        self.insp_more_btn.setObjectName("iconBtn")
        self.insp_more_btn.setIcon(lucide_icon("ellipsis", size=14))
        self.insp_more_btn.setFixedSize(24, 26)
        self.insp_more_btn.setToolTip("Workspace metadata options (Copy Summary, Clear Metadata, Manage Tags)")
        self.insp_more_btn.setAccessibleName("Workspace metadata options")
        self.insp_more_btn.clicked.connect(self._show_header_menu)
        title_row.addWidget(self.insp_more_btn)
        sh_lay.addLayout(title_row)
        outer.addWidget(self.sticky_header, 0)

        # ---- Middle isolated scroll area (fields only) ----
        self.fields_scroll = QScrollArea()
        self.fields_scroll.setWidgetResizable(True)
        self.fields_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.fields_scroll.setFrameShape(QFrame.Shape.NoFrame)

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(10, 8, 10, 14)
        lay.setSpacing(5)

        # Compact Note header with visual "@ link" pill
        note_hdr = QHBoxLayout()
        note_hdr.setSpacing(4)
        self.note_ico = QLabel()
        self.note_ico.setPixmap(lucide_pixmap(ICON_HAS_NOTE, color="#8B8B8B", size=12))
        self.note_ico.setToolTip("Notes or instructions for the design agent. Type @ to link an item.")
        note_hdr.addWidget(self.note_ico)
        self.note_lbl = QLabel("Note")
        self.note_lbl.setObjectName("mutedLabel")
        self.note_lbl.setStyleSheet("font-size: 8pt; font-weight: 600;")
        note_hdr.addWidget(self.note_lbl)
        note_hdr.addStretch(1)
        self.note_char_count = QLabel("")
        self.note_char_count.setObjectName("mutedLabel")
        self.note_char_count.setStyleSheet("font-size: 7.2pt; color: #8B8B8B; padding-right: 4px;")
        self.note_char_count.setVisible(False)
        note_hdr.addWidget(self.note_char_count)
        self.at_link_btn = QPushButton("@ link")
        self.at_link_btn.setObjectName("atLinkBtn")
        self.at_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.at_link_btn.setStyleSheet(
            "QPushButton#atLinkBtn { " + pill_stylesheet("#4FC1FF", font_pt=7.0) + " min-height: 16px; }"
            "QPushButton#atLinkBtn:hover { background-color: rgba(79, 193, 255, 0.22); }"
            "QPushButton#atLinkBtn:focus { border: 1px solid #0078D4; }"
        )
        self.at_link_btn.setToolTip("Insert @ to mention items in this workspace")
        self.at_link_btn.setAccessibleName("Insert @ link")
        self.at_link_btn.clicked.connect(self._insert_at_trigger)
        note_hdr.addWidget(self.at_link_btn)
        lay.addLayout(note_hdr)

        self.note_edit = RichNoteEditor(self.store, self.thumbnails)
        self.note_edit.setMinimumHeight(130)
        self.note_edit.setPlaceholderText("e.g. Keep foil margin 2 mm clear")
        self.note_edit.note_changed.connect(self._mark_dirty)
        self.note_edit.reference_clicked.connect(self.reference_clicked.emit)
        lay.addWidget(self.note_edit, 1)

        # Primary built-in fields (icons beside field names, no colons)
        # Clearly labeled as Workspace Status so it isn't confused with individual card dots
        self.hdr_ws_status, self.lbl_ws_status, self.ico_ws_status = _field_header(
            "layers",
            "Workspace Status",
            _WS_STATUS_TOOLTIP,
        )
        self.customize_fields_btn = QToolButton()
        self.customize_fields_btn.setObjectName("iconBtn")
        self.customize_fields_btn.setIcon(lucide_icon("sliders-horizontal", color="#8B8B8B", size=12))
        self.customize_fields_btn.setFixedSize(20, 20)
        self.customize_fields_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.customize_fields_btn.setToolTip("Customize fields — rename, add, reorder, or hide fields")
        self.customize_fields_btn.setAccessibleName("Customize fields")
        self.customize_fields_btn.clicked.connect(self.customize_fields_requested.emit)
        self.hdr_ws_status.layout().addWidget(self.customize_fields_btn)
        lay.addWidget(self.hdr_ws_status)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(4)
        self.status_combo = QComboBox()
        self.status_combo.setToolTip(_WS_STATUS_TOOLTIP)
        self.status_combo.setAccessibleName("Workspace Status")
        self.status_combo.currentIndexChanged.connect(self._on_status_combo_changed)
        status_row.addWidget(self.status_combo, 1)
        self.status_clear_btn = QToolButton()
        self.status_clear_btn.setIcon(lucide_icon("x", color="#9E9E9E", size=12))
        self.status_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.status_clear_btn.setFixedSize(22, 22)
        self.status_clear_btn.setStyleSheet(
            "QToolButton { background: transparent; border: none; border-radius: 3px; "
            "min-width: 22px; max-width: 22px; min-height: 22px; max-height: 22px; padding: 0px; }"
            "QToolButton:hover { background: rgba(255,255,255,0.12); }"
        )
        self.status_clear_btn.setToolTip("Reset Workspace Status to Unlabeled")
        self.status_clear_btn.setVisible(False)
        self.status_clear_btn.clicked.connect(self.reset_workspace_status)
        status_row.addWidget(self.status_clear_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(status_row)

        self.hdr_client, self.lbl_client, self.ico_client = _field_header(
            "briefcase", "Client / Brand", "The customer or brand name this design belongs to."
        )
        self.client_edit = QLineEdit()
        self.client_edit.setPlaceholderText("e.g. Demo Studio")
        self.client_clear_action = _attach_clear_action(self.client_edit, self.client_edit.clear)
        self.client_edit.textChanged.connect(self._mark_dirty)
        lay.addWidget(self.hdr_client)
        lay.addWidget(self.client_edit)

        # Primary custom fields container
        self.primary_custom_host = QVBoxLayout()
        self.primary_custom_host.setSpacing(4)
        lay.addLayout(self.primary_custom_host)

        # Collapsible More fields section (closed by default, remembers user's choice)
        self.more_details = CollapsibleSection(_MORE_FIELDS_TITLE, expanded=False)
        self.more_details.toggled.connect(lambda _exp: self.update_more_fields_summary())
        md_lay = QVBoxLayout()
        md_lay.setContentsMargins(0, 4, 0, 0)
        md_lay.setSpacing(4)

        self.hdr_product, self.lbl_product, self.ico_product = _field_header(
            "tag", "Product", "The product or publication this design is for."
        )
        self.product_combo = _make_editable_combo("e.g. Notebook")
        self._wire_editable_combo("product", self.product_combo)

        self.hdr_design_type, self.lbl_design_type, self.ico_design_type = _field_header(
            "layers", "Design Type", "The type of artwork you are creating."
        )
        self.design_type_combo = _make_editable_combo("e.g. Cover")
        self._wire_editable_combo("design_type", self.design_type_combo)

        self.hdr_prod_type, self.lbl_prod_type, self.ico_prod_type = _field_header(
            "sliders-horizontal", "Production", "The printing or cutting process used in production."
        )
        self.prod_type_combo = _make_editable_combo("e.g. Offset")
        self._wire_editable_combo("production_type", self.prod_type_combo)

        self.hdr_approval, self.lbl_approval, self.ico_approval = _field_header(
            "circle-check", "Approval", _APPROVAL_TOOLTIP
        )
        self.approval_combo = _make_editable_combo("e.g. Draft")
        self.approval_combo.setToolTip(_APPROVAL_TOOLTIP)
        self.approval_combo.setAccessibleName("Approval")
        self._wire_editable_combo("approval_status", self.approval_combo)

        self.hdr_tags, self.lbl_tags, self.ico_tags = _field_header(
            "hash", "Style Tags", "Short keywords to filter and find similar designs later."
        )
        self.manage_tags_btn = QPushButton("Manage Tags…")
        self.manage_tags_btn.setObjectName("manageTagsBtn")
        self.manage_tags_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.manage_tags_btn.setToolTip("Review tag usage counts and hide or delete junk suggestions")
        self.manage_tags_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #4FC1FF; "
            "font-size: 7.2pt; font-weight: 600; padding: 0px 2px; min-height: 16px; }"
            "QPushButton:hover { color: #FFFFFF; text-decoration: underline; }"
        )
        self.manage_tags_btn.clicked.connect(self.open_manage_tags_dialog)
        self.hdr_tags.layout().addWidget(self.manage_tags_btn)

        self.tags_edit = TagChipsEditor("e.g. minimal, foil")
        self.tags_edit.tags_changed.connect(self._on_tags_changed)
        self.tags_edit.suggestion_deleted.connect(self.tag_suggestion_delete_requested.emit)
        self.tags_edit.manage_tags_requested.connect(self.open_manage_tags_dialog)

        for hdr_w, w in (
            (self.hdr_product, self.product_combo),
            (self.hdr_design_type, self.design_type_combo),
            (self.hdr_prod_type, self.prod_type_combo),
            (self.hdr_approval, self.approval_combo),
            (self.hdr_tags, self.tags_edit),
        ):
            md_lay.addWidget(hdr_w)
            md_lay.addWidget(w)

        self.more_custom_host = QVBoxLayout()
        self.more_custom_host.setSpacing(4)
        md_lay.addLayout(self.more_custom_host)

        md_container = QWidget()
        md_container.setLayout(md_lay)
        self.more_details.content_layout.addWidget(md_container)
        lay.addWidget(self.more_details)

        self.save_state_label = QLabel("")
        self.save_state_label.setVisible(False)
        lay.addWidget(self.save_state_label)

        self.fields_scroll.setWidget(body)
        outer.addWidget(self.fields_scroll, 1)

        # ---- Sticky Bottom Export Footer (never scrolls away) ----
        self.sticky_footer = QWidget()
        self.sticky_footer.setObjectName("inspStickyFooter")
        fl = QVBoxLayout(self.sticky_footer)
        fl.setContentsMargins(10, 7, 10, 10)
        fl.setSpacing(5)

        exp_hdr = QHBoxLayout()
        exp_hdr.setContentsMargins(0, 0, 0, 0)
        exp_hdr.setSpacing(4)
        exp_ico = QLabel()
        exp_ico.setPixmap(lucide_pixmap("folder-output", color="#8B8B8B", size=11))
        exp_ico.setFixedSize(13, 13)
        exp_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.export_heading = QLabel("Export")
        self.export_heading.setObjectName("mutedLabel")
        self.export_heading.setStyleSheet("font-size: 7.5pt; font-weight: 600;")
        exp_hdr.addWidget(exp_ico)
        exp_hdr.addWidget(self.export_heading)
        exp_hdr.addStretch(1)
        fl.addLayout(exp_hdr)

        self.export_btns_grid = QGridLayout()
        self.export_btns_grid.setContentsMargins(0, 0, 0, 0)
        self.export_btns_grid.setSpacing(6)

        self.export_refs_btn = QPushButton("References")
        self.export_refs_btn.setObjectName("secondaryBtn")
        self.export_refs_btn.setIcon(lucide_icon("file-text", color="#CCCCCC", size=14))
        self.export_refs_btn.setMinimumHeight(32)
        self.export_refs_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.export_refs_btn.setAccessibleName("Export with References")
        self.export_refs_btn.setToolTip(_EXPORT_EMPTY_TIP)
        self.export_refs_btn.setEnabled(False)
        self.export_refs_btn.clicked.connect(lambda: self.export_requested.emit("references"))

        self.export_res_btn = QPushButton("Resources")
        self.export_res_btn.setObjectName("primaryBtn")
        self.export_res_btn.setIcon(lucide_icon("folder-output", color="#FFFFFF", size=14))
        self.export_res_btn.setMinimumHeight(32)
        self.export_res_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.export_res_btn.setAccessibleName("Export with Resources")
        self.export_res_btn.setToolTip(_EXPORT_EMPTY_TIP)
        self.export_res_btn.setEnabled(False)
        self.export_res_btn.clicked.connect(lambda: self.export_requested.emit("resources"))

        self._export_stacked: bool | None = None
        self._relayout_export_buttons(force=True)
        fl.addLayout(self.export_btns_grid)

        # Keep alias so layout/zoom/tooltip helpers stay compatible
        self.save_prompt_btn = self.export_res_btn

        # Subtle inline export progress / completion bar with Cancel or Open Folder
        self.export_status_bar = QFrame()
        self.export_status_bar.setObjectName("inspExportStatus")
        self.export_status_bar.setStyleSheet(
            "QFrame#inspExportStatus { background-color: #252526; border: 1px solid #3C3C3C; border-radius: 4px; }"
        )
        es_lay = QHBoxLayout(self.export_status_bar)
        es_lay.setContentsMargins(6, 3, 4, 3)
        es_lay.setSpacing(4)
        self.export_status_lbl = QLabel("")
        self.export_status_lbl.setWordWrap(True)
        self.export_status_lbl.setStyleSheet("font-size: 7.2pt; color: #CCCCCC; border: none; background: transparent;")
        es_lay.addWidget(self.export_status_lbl, 1)
        self.export_open_folder_btn = QPushButton("Open Folder")
        self.export_open_folder_btn.setObjectName("smallSideBtn")
        self.export_open_folder_btn.setFixedHeight(20)
        self.export_open_folder_btn.setStyleSheet(
            "QPushButton { padding: 0px 6px; font-size: 7pt; min-height: 18px; max-height: 20px; }"
        )
        self.export_open_folder_btn.clicked.connect(self._on_open_last_export_folder)
        self.export_open_folder_btn.hide()
        es_lay.addWidget(self.export_open_folder_btn)
        self.export_cancel_btn = QPushButton("Cancel")
        self.export_cancel_btn.setObjectName("smallSideBtn")
        self.export_cancel_btn.setFixedHeight(20)
        self.export_cancel_btn.setStyleSheet(
            "QPushButton { padding: 0px 6px; font-size: 7pt; min-height: 18px; max-height: 20px; }"
        )
        self.export_cancel_btn.clicked.connect(self.cancel_active_export)
        self.export_cancel_btn.hide()
        es_lay.addWidget(self.export_cancel_btn)
        self.export_status_close_btn = QToolButton()
        self.export_status_close_btn.setIcon(lucide_icon("x", color="#9E9E9E", size=11))
        self.export_status_close_btn.setFixedSize(16, 16)
        self.export_status_close_btn.setStyleSheet(
            "QToolButton { background: transparent; border: none; padding: 0px; }"
            "QToolButton:hover { background: rgba(255,255,255,0.12); border-radius: 3px; }"
        )
        self.export_status_close_btn.setToolTip("Dismiss")
        self.export_status_close_btn.clicked.connect(self.export_status_bar.hide)
        es_lay.addWidget(self.export_status_close_btn)
        self.export_status_bar.hide()
        fl.addWidget(self.export_status_bar)

        outer.addWidget(self.sticky_footer, 0)

        self._builtin_label_widgets = {
            "client_brand": self.lbl_client,
            "note": self.note_lbl,
            "product": self.lbl_product,
            "design_type": self.lbl_design_type,
            "production_type": self.lbl_prod_type,
            "approval_status": self.lbl_approval,
            "style_tags_raw": self.lbl_tags,
        }
        self._builtin_icon_widgets = {
            "client_brand": self.ico_client,
            "note": self.note_ico,
            "product": self.ico_product,
            "design_type": self.ico_design_type,
            "production_type": self.ico_prod_type,
            "approval_status": self.ico_approval,
            "style_tags_raw": self.ico_tags,
        }
        self._builtin_header_widgets = {
            "client_brand": self.hdr_client,
            "product": self.hdr_product,
            "design_type": self.hdr_design_type,
            "production_type": self.hdr_prod_type,
            "approval_status": self.hdr_approval,
            "style_tags_raw": self.hdr_tags,
        }
        self._builtin_field_widgets = {
            "client_brand": self.client_edit,
            "note": self.note_edit,
            "product": self.product_combo,
            "design_type": self.design_type_combo,
            "production_type": self.prod_type_combo,
            "approval_status": self.approval_combo,
            "style_tags_raw": self.tags_edit,
        }
        self._install_input_filters()
        self._apply_tab_order()

    def _wire_editable_combo(self, field_key: str, combo: QComboBox) -> None:
        combo.currentTextChanged.connect(self._mark_dirty)
        combo.activated.connect(lambda _idx, fk=field_key, c=combo: self._commit_combo_option(fk, c))
        le = combo.lineEdit()
        if le is not None:
            le.returnPressed.connect(lambda fk=field_key, c=combo: self._commit_combo_option(fk, c))
            le.editingFinished.connect(lambda fk=field_key, c=combo: self._commit_combo_option(fk, c))

    def _commit_combo_option(self, field_key: str, combo: QComboBox) -> None:
        """Remember dropdown option ONLY on explicit commit (Enter, pick, or blur) — never mid-typing!"""
        if self._loading:
            return
        val = combo.currentText().strip()
        if val and self.store.remember_field_option(field_key, val):
            _ensure_combo_option(combo, val)

    def _on_status_combo_changed(self) -> None:
        if hasattr(self, "status_clear_btn"):
            self.status_clear_btn.setVisible(str(self.status_combo.currentData() or "unlabeled") != "unlabeled")
        self._mark_dirty()

    def reset_workspace_status(self) -> None:
        idx = self.status_combo.findData("unlabeled")
        if idx >= 0:
            self.status_combo.setCurrentIndex(idx)

    def _on_tags_changed(self, _text: str = "") -> None:
        self.update_more_fields_summary()
        self._mark_dirty()

    def open_manage_tags_dialog(self) -> bool:
        dlg = _ManageTagsDialog(self.store, self)
        changed = dlg.exec()
        if changed:
            if self._workspace_id:
                ws = self.store.get_workspace(self._workspace_id)
                if ws is not None:
                    self.tags_edit.setText(ws.get("style_tags_raw") or "")
            self.refresh_tag_suggestions()
            self.update_more_fields_summary()
            self.status_message.emit("Updated tag suggestions.")
        return changed

    def has_open_combo_or_completer_popup(self) -> bool:
        for combo in (
            self.status_combo,
            self.product_combo,
            self.design_type_combo,
            self.prod_type_combo,
            self.approval_combo,
        ):
            v = combo.view()
            if v is not None and v.isVisible():
                return True
            comp = combo.completer()
            if comp is not None and comp.popup() is not None and comp.popup().isVisible():
                return True
        tcomp = self.tags_edit._completer
        if tcomp is not None and tcomp.popup() is not None and tcomp.popup().isVisible():
            return True
        return False

    def close_combo_or_completer_popups(self) -> bool:
        closed = False
        for combo in (
            self.status_combo,
            self.product_combo,
            self.design_type_combo,
            self.prod_type_combo,
            self.approval_combo,
        ):
            v = combo.view()
            if v is not None and v.isVisible():
                combo.hidePopup()
                closed = True
            comp = combo.completer()
            if comp is not None and comp.popup() is not None and comp.popup().isVisible():
                comp.popup().hide()
                closed = True
        tcomp = self.tags_edit._completer
        if tcomp is not None and tcomp.popup() is not None and tcomp.popup().isVisible():
            tcomp.popup().hide()
            closed = True
        return closed

    def _insert_at_trigger(self) -> None:
        self.note_edit.insert_at_trigger()

    def _update_note_char_count(self) -> None:
        if not hasattr(self, "note_char_count"):
            return
        n = len(self.note_edit.toPlainText())
        if n > 0:
            self.note_char_count.setText(f"{n}")
            self.note_char_count.setToolTip(f"{n} character{'s' if n != 1 else ''}")
            self.note_char_count.setVisible(True)
        else:
            self.note_char_count.setText("")
            self.note_char_count.setVisible(False)

    def _input_filter_targets(self) -> list[QWidget]:
        targets: list[QWidget] = [
            self.title_edit,
            self.note_edit,
            self.status_combo,
            self.client_edit,
            self.product_combo,
            self.design_type_combo,
            self.prod_type_combo,
            self.approval_combo,
            self.tags_edit.input_edit,
        ]
        for combo in (self.product_combo, self.design_type_combo, self.prod_type_combo, self.approval_combo):
            le = combo.lineEdit()
            if le is not None:
                targets.append(le)
        for _ftype, cw in self._custom_widgets.values():
            targets.append(cw)
            if isinstance(cw, QComboBox) and cw.lineEdit() is not None:
                targets.append(cw.lineEdit())
        return targets

    def _install_input_filters(self) -> None:
        for w in self._input_filter_targets():
            w.installEventFilter(self)

    def _apply_tab_order(self) -> None:
        chain: list[QWidget] = [
            self.title_edit,
            self.workflow_btn,
            self.insp_more_btn,
            self.at_link_btn,
            self.note_edit,
            self.status_combo,
            self.client_edit,
            self.more_details.toggle_btn,
            self.product_combo,
            self.design_type_combo,
            self.prod_type_combo,
            self.approval_combo,
            self.tags_edit.input_edit,
            self.export_refs_btn,
            self.export_res_btn,
        ]
        for a, b in zip(chain, chain[1:]):
            QWidget.setTabOrder(a, b)

    def _show_header_menu(self) -> None:
        from PySide6.QtCore import QPoint

        from app.services.domain_packs import load_all_packs

        menu = QMenu(self)
        a_copy = menu.addAction(lucide_icon("copy", size=13), "Copy Metadata Summary")
        a_customize = menu.addAction(lucide_icon("sliders-horizontal", size=13), "Customize Fields…")
        a_manage = menu.addAction(lucide_icon("tag", size=13), "Manage Tags…")

        # Per-workspace Domain Pack switcher (lossless; icons-first with ✓ prefix)
        domain_menu = menu.addMenu(lucide_icon("layers", size=13), "Domain Pack")
        cur_domain = (
            self.store.get_workspace_domain(self._workspace_id)
            if self._workspace_id and hasattr(self.store, "get_workspace_domain")
            else "graphic_packaging"
        )
        c = self._colors
        domain_actions: dict[object, str] = {}
        for pack in load_all_packs():
            active = pack.id == cur_domain
            text = f"✓ {pack.name}" if active else pack.name
            icon_fg = c["link_fg"] if active else c["muted"]
            act = domain_menu.addAction(lucide_icon(pack.icon, color=icon_fg, size=13), text.replace("&", "&&"))
            act.setToolTip(pack.description)
            domain_actions[act] = pack.id

        menu.addSeparator()
        a_clear = menu.addAction(lucide_icon("rotate-ccw", size=13), "Clear Metadata…")
        pos = self.insp_more_btn.mapToGlobal(QPoint(0, self.insp_more_btn.height()))
        chosen = menu.exec(pos)
        if chosen in domain_actions:
            self.domain_pack_selected.emit(domain_actions[chosen])
        elif chosen is a_copy:
            self.copy_metadata_summary()
        elif chosen is a_customize:
            self.customize_fields_requested.emit()
        elif chosen is a_manage:
            self.open_manage_tags_dialog()
        elif chosen is a_clear:
            self.clear_metadata_with_confirm()

    def format_metadata_summary(self) -> str:
        """Build a clean plain-text production brief for clipboard export."""
        ws_name = self.title_edit.text().strip() or self._ws_name or "Workspace"
        lines = [
            f"Workspace: {ws_name}",
            f"Items: {self._item_count}",
            f"Status: {self.status_combo.currentText().strip() or 'Unlabeled'}",
        ]
        for lbl, val in (
            ("Client / Brand", self.client_edit.text().strip()),
            ("Product", self.product_combo.currentText().strip()),
            ("Design Type", self.design_type_combo.currentText().strip()),
            ("Production", self.prod_type_combo.currentText().strip()),
            ("Approval", self.approval_combo.currentText().strip()),
            ("Style Tags", self.tags_edit.text().strip()),
        ):
            if val:
                lines.append(f"{lbl}: {val}")
        note_txt = self.note_edit.toPlainText().strip()
        if note_txt:
            lines.append("")
            lines.append("Note:")
            lines.append(note_txt)
        return "\n".join(lines)

    def copy_metadata_summary(self) -> str:
        txt = self.format_metadata_summary()
        QApplication.clipboard().setText(txt)
        self.status_message.emit("Copied metadata summary")
        return txt

    def clear_metadata_with_confirm(self, *, clear_note: bool | None = None) -> bool:
        """Reset metadata fields without ever removing workspace references or disk files."""
        also_note = False
        if clear_note is None:
            from app.ui.dialog_base import StyledDialog, make_action_button
            from app.ui.theme import resolve_theme, theme_colors

            c = theme_colors(resolve_theme("light" if self.palette().window().color().lightness() >= 128 else "dark_modern"))
            dlg = StyledDialog(
                "Clear Metadata",
                "References and original files on disk will stay safe",
                "trash",
                accent=c["dlg_danger"],
                parent=self,
            )
            msg = QLabel(
                "Reset Status, Client / Brand, Product, Design Type, Production, Approval, "
                "and Style Tags for this workspace?\n\n"
                "Workspace references and disk files will NOT be removed."
            )
            msg.setWordWrap(True)
            dlg.body_layout.addWidget(msg)
            chk_note = QCheckBox("Also clear Workspace Note")
            chk_note.setChecked(False)
            dlg.body_layout.addWidget(chk_note)
            dlg.footer_layout.addStretch(1)
            b_cancel = make_action_button("Cancel", "x", default=True)
            b_cancel.clicked.connect(dlg.reject)
            b_ok = make_action_button("Clear Metadata", "trash", danger=True)
            b_ok.clicked.connect(dlg.accept)
            dlg.footer_layout.addWidget(b_cancel)
            dlg.footer_layout.addWidget(b_ok)
            dlg.set_preferred_size(460, None)
            b_cancel.setFocus()
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False
            also_note = bool(chk_note.isChecked())
        else:
            also_note = bool(clear_note)

        self._loading = True
        try:
            idx = self.status_combo.findData("unlabeled")
            self.status_combo.setCurrentIndex(max(0, idx))
            if hasattr(self, "status_clear_btn"):
                self.status_clear_btn.setVisible(False)
            self.client_edit.clear()
            self.product_combo.setCurrentText("")
            self.design_type_combo.setCurrentText("")
            self.prod_type_combo.setCurrentText("")
            self.approval_combo.setCurrentText("")
            self.tags_edit.setText("")
            if also_note:
                self.note_edit.set_canonical_note("")
                self._update_note_char_count()
        finally:
            self._loading = False
        self.update_more_fields_summary()
        self._dirty = True
        self.flush_save()
        self.status_message.emit("Cleared workspace metadata (references & disk files untouched)")
        return True

    def update_workflow_badge(self, node_count: int | None = None) -> None:
        if node_count is None:
            try:
                node_count = self.store.count_workspace_workflow_nodes(self._workspace_id) if self._workspace_id else 0
            except Exception:
                node_count = 0
        self._wf_node_count = max(0, int(node_count))
        if self._wf_node_count > 0:
            txt = str(self._wf_node_count) if self._wf_node_count < 100 else "99+"
            self.workflow_count_badge.setText(txt)
            self.workflow_count_badge.adjustSize()
            bw = max(12, self.workflow_count_badge.sizeHint().width() + 2)
            self.workflow_count_badge.setFixedSize(bw, 12)
            self.workflow_count_badge.move(max(10, self.workflow_btn.width() - bw), 0)
            self.workflow_count_badge.show()
            tip = f"Open Workflow Canvas — {self._wf_node_count} linked node{'s' if self._wf_node_count != 1 else ''}"
        else:
            self.workflow_count_badge.hide()
            tip = "Open Workflow Canvas — map process steps & links for this workspace"
        self.workflow_btn.setToolTip(tip)
        self.workflow_btn.setAccessibleName(tip)

    def set_workflow_active(self, active: bool) -> None:
        self._wf_active = bool(active)
        self.workflow_btn.setChecked(self._wf_active)
        if self._wf_active:
            self.workflow_btn.setStyleSheet(
                "QPushButton { background-color: #04395E; border: 1px solid #0078D4; border-radius: 4px; }"
            )
        else:
            self.workflow_btn.setStyleSheet("")

    def set_export_progress(self, text: str, *, cancel_cb=None) -> None:
        self._active_export_cancel_cb = cancel_cb
        self.export_status_lbl.setText(text)
        self.export_status_lbl.setStyleSheet(
            "font-size: 7.2pt; color: #CCCCCC; border: none; background: transparent;"
        )
        self.export_open_folder_btn.hide()
        self.export_cancel_btn.setVisible(cancel_cb is not None)
        self.export_status_bar.show()

    def show_export_result(self, summary: str, bundle_dir: str = "", *, has_warning: bool = False) -> None:
        self._active_export_cancel_cb = None
        self._last_export_dir = str(bundle_dir or "")
        color = "#E0B060" if has_warning else "#73C991"
        self.export_status_lbl.setText(summary)
        self.export_status_lbl.setToolTip(summary + (f"\n{bundle_dir}" if bundle_dir else ""))
        self.export_status_lbl.setStyleSheet(
            f"font-size: 7.2pt; color: {color}; border: none; background: transparent;"
        )
        self.export_cancel_btn.hide()
        self.export_open_folder_btn.setVisible(bool(self._last_export_dir))
        self.export_status_bar.show()

    def cancel_active_export(self) -> bool:
        cb = self._active_export_cancel_cb
        self._active_export_cancel_cb = None
        if callable(cb):
            cb()
            self.export_status_lbl.setText("Export cancelled")
            self.export_cancel_btn.hide()
            return True
        return False

    def _on_open_last_export_folder(self) -> None:
        if not self._last_export_dir:
            return
        from pathlib import Path
        from app.services.win_nav import reveal_in_windows_explorer

        reveal_in_windows_explorer(Path(self._last_export_dir))

    def shutdown(self) -> None:
        self.cancel_active_export()
        self._autosave.stop()
        self.note_edit.close_popups()

    def save_state(self) -> str:
        return self._save_state

    def commit_title_edit(self) -> bool:
        """Trim, validate (non-empty, <=64 chars), and flush workspace title immediately."""
        if not self._workspace_id:
            return False
        raw = self.title_edit.text().strip()
        if not raw:
            self.title_edit.blockSignals(True)
            self.title_edit.setText(self._saved_title)
            self.title_edit.blockSignals(False)
            self.status_message.emit("Workspace name cannot be empty — reverted.")
            return False
        if len(raw) > 64:
            raw = raw[:64]
            self.title_edit.blockSignals(True)
            self.title_edit.setText(raw)
            self.title_edit.blockSignals(False)
            self.status_message.emit("Workspace name capped at 64 characters.")
        elif self.title_edit.text() != raw:
            self.title_edit.blockSignals(True)
            self.title_edit.setText(raw)
            self.title_edit.blockSignals(False)
        self._dirty = True
        return self.flush_save()

    def revert_title_edit(self) -> bool:
        """Revert unsaved edits in title_edit back to _saved_title."""
        if self.title_edit.text() == self._saved_title:
            return False
        self.title_edit.blockSignals(True)
        self.title_edit.setText(self._saved_title)
        self.title_edit.blockSignals(False)
        self.status_message.emit("Reverted workspace title.")
        return True

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Type.Wheel and forward_wheel_to_scroll_area(obj, event):
            return True
        if etype == QEvent.Type.ShortcutOverride:
            key = event.key()
            mods = event.modifiers()
            has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
            if has_ctrl and not has_alt and not has_shift and key == Qt.Key.Key_S:
                event.accept()
                return True
            if obj is getattr(self, "title_edit", None) and key == Qt.Key.Key_Escape:
                event.accept()
                return True
            if key == Qt.Key.Key_Escape and self.has_open_combo_or_completer_popup():
                event.accept()
                return True
            if obj is getattr(self, "note_edit", None) and self.note_edit._popup.isVisible():
                if key in (
                    Qt.Key.Key_Escape,
                    Qt.Key.Key_Up,
                    Qt.Key.Key_Down,
                    Qt.Key.Key_Return,
                    Qt.Key.Key_Enter,
                    Qt.Key.Key_Tab,
                ):
                    event.accept()
                    return True
            if not has_alt and (
                key in (
                    Qt.Key.Key_Backspace,
                    Qt.Key.Key_Delete,
                    Qt.Key.Key_Space,
                    Qt.Key.Key_Left,
                    Qt.Key.Key_Right,
                    Qt.Key.Key_Up,
                    Qt.Key.Key_Down,
                    Qt.Key.Key_Home,
                    Qt.Key.Key_End,
                )
                or (has_ctrl and key in (Qt.Key.Key_Z, Qt.Key.Key_Y, Qt.Key.Key_A, Qt.Key.Key_F))
            ):
                if isinstance(obj, (QLineEdit, QPlainTextEdit)):
                    event.accept()
                    return True
                if obj is getattr(self, "note_edit", None):
                    event.accept()
                    return True
        elif etype == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
            if has_ctrl and not has_alt and not has_shift and key == Qt.Key.Key_S:
                if self._dirty or self._save_state == "error":
                    self.flush_save()
                else:
                    stamp = datetime.now().strftime("%H:%M:%S")
                    self.save_state_changed.emit("saved", f"Saved {stamp}")
                    self.status_message.emit("All changes saved.")
                return True
            if obj is getattr(self, "title_edit", None) and key == Qt.Key.Key_Escape:
                self.revert_title_edit()
                return True
            if key == Qt.Key.Key_Escape and self.close_combo_or_completer_popups():
                return True
        return super().eventFilter(obj, event)

    def reload_field_schema(self, *, reload_current: bool = True) -> None:
        """Rebuild dropdown choices, built-in labels/visibility, and custom fields."""
        cur_status = str(self.status_combo.currentData() or "unlabeled")
        self.status_combo.blockSignals(True)
        self.status_combo.clear()
        for row in self.store.list_choice_items("status", active_only=True):
            self.status_combo.addItem(
                status_shape_icon(row["item_key"], size=13),
                row["label"],
                row["item_key"],
            )
        idx = self.status_combo.findData(cur_status)
        self.status_combo.setCurrentIndex(max(0, idx))
        self.status_combo.blockSignals(False)

        # Clear custom hosts
        for host in (self.primary_custom_host, self.more_custom_host):
            while host.count():
                item = host.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
        self._custom_widgets.clear()

        for fdef in self.store.list_label_fields(visible_only=False):
            fk = fdef["field_key"]
            vis = bool(fdef.get("visible", fdef.get("is_visible", 1)))
            if fdef.get("is_builtin"):
                lbl_w = self._builtin_label_widgets.get(fk)
                ico_w = self._builtin_icon_widgets.get(fk)
                hdr_w = self._builtin_header_widgets.get(fk)
                fld_w = self._builtin_field_widgets.get(fk)
                ph = str(fdef.get("placeholder") or "")
                ht = str(fdef.get("help_text") or "")
                if lbl_w is not None:
                    lbl_w.setText(fdef["label"])
                if ico_w is not None:
                    auto_icon = suggest_field_icon(fdef["label"], fdef.get("field_type") or "")
                    ico_w.setPixmap(lucide_pixmap(auto_icon, color=self._colors["muted"], size=12))
                    ico_w.setToolTip(ht or f"Auto-icon: {auto_icon}")
                if hdr_w is not None:
                    hdr_w.setToolTip(ht)
                    hdr_w.setVisible(vis)
                elif lbl_w is not None:
                    lbl_w.setToolTip(ht)
                    lbl_w.setVisible(vis)
                if fld_w is not None:
                    fld_w.setVisible(vis)
                    if isinstance(fld_w, QComboBox):
                        if fdef.get("options") is not None:
                            prev = fld_w.currentText()
                            fld_w.blockSignals(True)
                            fld_w.clear()
                            fld_w.addItem("")
                            for opt in fdef.get("options") or []:
                                fld_w.addItem(str(opt))
                            fld_w.setCurrentText(prev)
                            fld_w.blockSignals(False)
                        if fld_w.lineEdit() is not None and ph:
                            fld_w.lineEdit().setPlaceholderText(ph)
                    elif hasattr(fld_w, "setPlaceholderText") and ph:
                        fld_w.setPlaceholderText(ph)
                continue
            if not vis:
                continue
            ftype = fdef.get("field_type") or "short_text"
            host = self.more_custom_host if fdef.get("in_more_details") or fdef.get("is_advanced") else self.primary_custom_host
            c_ico_map = {
                "long_text": "file-text",
                "dropdown": "list",
                "multi_select": "layers",
                "number": "hash",
                "date": "clock",
                "tags": "tag",
            }
            ph = str(fdef.get("placeholder") or "")
            ht = str(fdef.get("help_text") or "")
            auto_icon = suggest_field_icon(fdef["label"], ftype)
            hdr_w, _lbl, _ico = _field_header(auto_icon, fdef["label"], ht or f"Auto-icon: {auto_icon}")
            host.addWidget(hdr_w)
            if ftype == "long_text":
                cw: QWidget = QPlainTextEdit()
                cw.setMaximumHeight(68)
                if ph:
                    cw.setPlaceholderText(ph)
                cw.textChanged.connect(self._mark_dirty)
            elif ftype == "dropdown":
                cw = _make_editable_combo(ph)
                cw.addItem("")
                for opt in fdef.get("options") or []:
                    cw.addItem(str(opt))
                cw.currentTextChanged.connect(self._mark_dirty)
            elif ftype == "tags":
                cw = TagChipsEditor(ph or "e.g. tag 1, tag 2")
                cw.set_suggestions(self.store.list_all_tags())
                cw.tags_changed.connect(self._mark_dirty)
                cw.suggestion_deleted.connect(self.tag_suggestion_delete_requested.emit)
            elif ftype == "checkbox":
                cw = QCheckBox(fdef["label"])
                hdr_w.setVisible(False)
                if ht:
                    cw.setToolTip(ht)
                cw.toggled.connect(self._mark_dirty)
            elif ftype == "number":
                cw = QDoubleSpinBox()
                cw.setRange(-1_000_000, 1_000_000)
                cw.setDecimals(2)
                cw.valueChanged.connect(self._mark_dirty)
            elif ftype == "date":
                cw = QDateEdit()
                cw.setCalendarPopup(True)
                cw.dateChanged.connect(self._mark_dirty)
            else:
                cw = QLineEdit()
                if ph:
                    cw.setPlaceholderText(ph)
                cw.textChanged.connect(self._mark_dirty)
            host.addWidget(cw)
            self._custom_widgets[fk] = (ftype, cw)

        self.refresh_tag_suggestions()
        self._install_input_filters()
        self._apply_tab_order()
        if reload_current and self._workspace_id:
            self.load_workspace(self._workspace_id)

    def refresh_tag_suggestions(self) -> None:
        stats = self.store.list_tag_stats(include_hidden=False)
        self.tags_edit.set_suggestions(stats)
        for ftype, cw in self._custom_widgets.values():
            if ftype == "tags" and isinstance(cw, TagChipsEditor):
                cw.set_suggestions(stats)

    def set_link_color(self, color_hex: str) -> None:
        self.note_edit.set_link_color(color_hex)

    def apply_theme(self, effective: str) -> None:
        self._colors = dict(theme_colors("dark" if effective != "light" else "light"))
        self.set_link_color(self._colors["link_fg"])
        self.meta_label.setStyleSheet(pill_stylesheet(self._colors["insp_pill_fg"], font_pt=7.5))
        if hasattr(self, "customize_fields_btn"):
            self.customize_fields_btn.setIcon(
                lucide_icon("sliders-horizontal", color=self._colors["muted"], size=12)
            )
        self.update_item_count(self._item_count, self._ws_name, is_temp=self._ws_is_temp)

    def update_item_count(self, count: int, ws_name: str = "", *, is_temp: bool = False) -> None:
        n = max(0, int(count))
        self._item_count = n
        if ws_name:
            self._ws_name = ws_name
        self._ws_is_temp = bool(is_temp)
        label_ws = self._ws_name or "this workspace"
        noun = "reference" if n == 1 else "references"
        tip = f"{n} {noun} in {label_ws}"
        self.meta_label.setText(str(n))
        self.meta_label.setToolTip(tip)
        self.meta_label.setAccessibleName(tip)

        can_export = n >= 1
        self.export_refs_btn.setEnabled(can_export)
        self.export_res_btn.setEnabled(can_export)
        if can_export:
            self.export_refs_btn.setText(f"References ({n})")
            self.export_res_btn.setText(f"Resources ({n})")
            self.export_refs_btn.setToolTip(_EXPORT_REFS_TIP)
            self.export_res_btn.setToolTip(_EXPORT_RES_TIP)
        else:
            self.export_refs_btn.setText("References")
            self.export_res_btn.setText("Resources")
            self.export_refs_btn.setToolTip(_EXPORT_EMPTY_TIP)
            self.export_res_btn.setToolTip(_EXPORT_EMPTY_TIP)
        self._relayout_export_buttons()

    def update_more_fields_summary(self) -> None:
        if not hasattr(self, "more_details"):
            return
        if self.more_details.is_expanded():
            self.more_details.toggle_btn.setText(_MORE_FIELDS_TITLE)
            self.more_details.toggle_btn.setToolTip("Collapse extra metadata fields")
            return
        parts: list[str] = []
        for val in (
            self.product_combo.currentText().strip(),
            self.design_type_combo.currentText().strip(),
            self.prod_type_combo.currentText().strip(),
            self.approval_combo.currentText().strip(),
        ):
            if val:
                parts.append(val)
        tags_raw = self.tags_edit.text().strip()
        if tags_raw:
            tlist = [t.strip() for t in tags_raw.split(",") if t.strip()]
            if tlist:
                parts.append(f"{len(tlist)} tag{'s' if len(tlist) != 1 else ''}")
        cf = self._read_custom_values()
        for ftype, cw in self._custom_widgets.values():
            if ftype == "checkbox" and cw.isChecked():
                parts.append(cw.text())
        for fk, val in cf.items():
            ftype = self._custom_widgets.get(fk, ("", None))[0]
            if ftype in ("checkbox", "number", "date"):
                continue
            if isinstance(val, list) and val:
                parts.append(f"{len(val)} items")
            elif isinstance(val, str) and val.strip():
                parts.append(val.strip())
        if parts:
            shown = " · ".join(parts[:3])
            extra = f" (+{len(parts) - 3})" if len(parts) > 3 else ""
            self.more_details.toggle_btn.setText(f"More · {shown}{extra}")
            self.more_details.toggle_btn.setToolTip(
                "Populated fields: " + " · ".join(parts) + "\nClick to expand."
            )
        else:
            self.more_details.toggle_btn.setText(_MORE_FIELDS_TITLE)
            self.more_details.toggle_btn.setToolTip("Expand Product, Design Type, Production, Approval, and Style Tags")

    def load_workspace(self, workspace_id: str) -> None:
        """Load the active workspace into the right panel (flushes prior edits first)."""
        if self._dirty and self._workspace_id and self._workspace_id != workspace_id:
            self.flush_save()
        ws = self.store.get_workspace(workspace_id)
        if ws is None:
            return
        self._workspace_id = workspace_id
        self._loading = True
        self._dirty = False
        try:
            loaded_name = ws.get("name") or ""
            self._saved_title = loaded_name
            self.title_edit.setText(loaded_name)
            count = int(ws.get("item_count") or 0)
            is_temp = bool(ws.get("is_temp"))
            kind_txt = "Temporary workspace" if is_temp else "Saved workspace"
            self.ws_kind_icon.setPixmap(
                lucide_pixmap(ICON_TEMP if is_temp else ICON_WORKSPACE, color="#CCA700" if is_temp else "#4FC1FF", size=15)
            )
            self.ws_kind_icon.setToolTip(kind_txt)
            self.update_item_count(count, ws.get("name") or "", is_temp=is_temp)
            self.update_workflow_badge()
            self.note_edit.close_popups()
            self.note_edit.set_workspace_id(workspace_id)
            self.note_edit.set_canonical_note(ws.get("note") or "")
            self._update_note_char_count()
            idx = self.status_combo.findData(ws.get("status") or "unlabeled")
            self.status_combo.setCurrentIndex(idx if idx >= 0 else 0)
            if hasattr(self, "status_clear_btn"):
                self.status_clear_btn.setVisible(str(self.status_combo.currentData() or "unlabeled") != "unlabeled")
            self.client_edit.setText(ws.get("client_brand") or "")
            self.product_combo.setCurrentText(ws.get("product") or "")
            self.design_type_combo.setCurrentText(ws.get("design_type") or "")
            self.prod_type_combo.setCurrentText(ws.get("production_type") or "")
            self.approval_combo.setCurrentText(ws.get("approval_status") or "")
            self.tags_edit.setText(ws.get("style_tags_raw") or "")
            self.refresh_tag_suggestions()

            cf = ws.get("custom_fields") or {}
            for fk, (ftype, cw) in self._custom_widgets.items():
                val = cf.get(fk)
                if ftype == "long_text":
                    cw.setPlainText(str(val or ""))
                elif ftype == "dropdown":
                    cw.setCurrentText(str(val or ""))
                elif ftype == "checkbox":
                    cw.setChecked(bool(val))
                elif ftype == "number":
                    try:
                        cw.setValue(float(val or 0))
                    except (TypeError, ValueError):
                        cw.setValue(0.0)
                elif ftype == "date":
                    from PySide6.QtCore import QDate

                    if val:
                        qd = QDate.fromString(str(val), Qt.DateFormat.ISODate)
                        if qd.isValid():
                            cw.setDate(qd)
                else:
                    if isinstance(val, list):
                        cw.setText(", ".join(str(x) for x in val))
                    else:
                        cw.setText(str(val or ""))
            self.save_state_label.setText("")
            self.update_more_fields_summary()
        finally:
            self._loading = False

    def _read_custom_values(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for fk, (ftype, cw) in self._custom_widgets.items():
            if ftype == "long_text":
                out[fk] = cw.toPlainText()
            elif ftype == "dropdown":
                out[fk] = cw.currentText().strip()
            elif ftype == "checkbox":
                out[fk] = bool(cw.isChecked())
            elif ftype == "number":
                out[fk] = cw.value()
            elif ftype == "date":
                out[fk] = cw.date().toString(Qt.DateFormat.ISODate)
            elif ftype in ("multi_select", "tags"):
                out[fk] = [p.strip() for p in cw.text().split(",") if p.strip()]
            else:
                out[fk] = cw.text()
        return out

    def _mark_dirty(self) -> None:
        if self._loading or not self._workspace_id:
            return
        self._dirty = True
        self._save_state = "saving"
        self.save_state_label.setText("Saving…")
        self.save_state_changed.emit("saving", "Saving…")
        self._update_note_char_count()
        self.update_more_fields_summary()
        self._autosave.start()

    def flush_save(self) -> bool:
        self._autosave.stop()
        if not self._dirty or not self._workspace_id:
            return True
        if not self.tags_edit.input_edit.hasFocus():
            self.tags_edit.flush_pending()
        raw_title = self.title_edit.text().strip()
        if not raw_title:
            safe_title = self._saved_title or None
        else:
            safe_title = raw_title[:64]
            if len(raw_title) > 64:
                self.title_edit.blockSignals(True)
                self.title_edit.setText(safe_title)
                self.title_edit.blockSignals(False)
        prod_val = self.product_combo.currentText().strip()
        dt_val = self.design_type_combo.currentText().strip()
        pt_val = self.prod_type_combo.currentText().strip()
        ap_val = self.approval_combo.currentText().strip()
        tags_val = self.tags_edit.text().strip()
        cf_vals = self._read_custom_values()
        try:
            ws = self.store.save_workspace_labels(
                self._workspace_id,
                name=safe_title,
                note=self.note_edit.get_canonical_note(),
                status=str(self.status_combo.currentData() or "unlabeled"),
                client_brand=self.client_edit.text().strip(),
                product=prod_val,
                design_type=dt_val,
                production_type=pt_val,
                approval_status=ap_val,
                style_tags_raw=tags_val,
                custom_fields=cf_vals,
            )
        except Exception as exc:
            self._dirty = True
            self._save_state = "error"
            self._last_save_error = str(exc)
            self.save_state_label.setText("Save failed — Retry")
            self.save_state_changed.emit("error", "Save failed — Retry")
            self.status_message.emit(f"Save failed: {exc}")
            return False
        self._saved_title = str(ws.get("name") or self._saved_title)
        # Note: dropdown options are recorded ONLY on explicit commit (Enter/pick/blur), never during autosave!
        self.refresh_tag_suggestions()
        self._dirty = False
        self._save_state = "saved"
        self._last_save_error = ""
        stamp = datetime.now().strftime("%H:%M:%S")
        self.save_state_label.setText(f"Saved {stamp}")
        self.save_state_changed.emit("saved", f"Saved {stamp}")
        self.workspace_saved.emit(ws["id"], stamp)
        return True

    def _relayout_export_buttons(self, *, force: bool = False) -> None:
        fm = self.export_refs_btn.fontMetrics()
        btn_h = max(32, fm.height() + 14)
        self.export_refs_btn.setFixedHeight(btn_h)
        self.export_res_btn.setFixedHeight(btn_h)
        need_each = max(
            fm.horizontalAdvance(self.export_refs_btn.text()),
            fm.horizontalAdvance(self.export_res_btn.text()),
        ) + 46  # icon + spacing + horizontal padding
        avail_w = max(0, self.width() - 20)
        want_stacked = avail_w > 0 and avail_w < (need_each * 2 + 6)
        if not force and want_stacked == self._export_stacked:
            return
        self._export_stacked = want_stacked
        self.export_btns_grid.removeWidget(self.export_refs_btn)
        self.export_btns_grid.removeWidget(self.export_res_btn)
        if want_stacked:
            self.export_btns_grid.addWidget(self.export_refs_btn, 0, 0)
            self.export_btns_grid.addWidget(self.export_res_btn, 1, 0)
            self.export_btns_grid.setColumnStretch(0, 1)
            self.export_btns_grid.setColumnStretch(1, 0)
        else:
            self.export_btns_grid.addWidget(self.export_refs_btn, 0, 0)
            self.export_btns_grid.addWidget(self.export_res_btn, 0, 1)
            self.export_btns_grid.setColumnStretch(0, 1)
            self.export_btns_grid.setColumnStretch(1, 1)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout_export_buttons()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        from PySide6.QtCore import QEvent

        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange) and hasattr(self, "export_refs_btn"):
            self._relayout_export_buttons(force=True)
