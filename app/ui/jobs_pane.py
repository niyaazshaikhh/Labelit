"""Jobs & Named Groups sidebar list and center Job Board view."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.db.store import JOB_STEP_ROLES, DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.icons import lucide_icon
from app.ui.theme import theme_colors
from app.ui.visuals import status_shape_icon


class GroupsListPane(QWidget):
    """Left-pane tab listing Jobs and Named Groups."""

    group_selected = Signal(str)  # group_id
    groups_changed = Signal()

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")
        self._build_ui()
        self.apply_theme("dark")
        self.refresh()

    def set_store(self, store: DataStore) -> None:
        self.store = store
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        btn_row = QHBoxLayout()
        self.new_job_btn = QPushButton("Job")
        self.new_job_btn.setObjectName("primaryBtn")
        self.new_job_btn.setIcon(lucide_icon("briefcase", color="#FFFFFF", size=13))
        self.new_job_btn.setToolTip("Create a multi-file job (design, Dai, Punch, Sheet, confirmed)")
        self.new_job_btn.clicked.connect(lambda: self._create("job"))
        self.new_grp_btn = QPushButton("Group")
        self.new_grp_btn.setToolTip("Create a named group of files")
        self.new_grp_btn.clicked.connect(lambda: self._create("group"))
        btn_row.addWidget(self.new_job_btn)
        btn_row.addWidget(self.new_grp_btn)
        layout.addLayout(btn_row)

        self.list_widget = QListWidget()
        self.list_widget.itemClicked.connect(self._on_clicked)
        self.list_widget.itemDoubleClicked.connect(self._on_clicked)
        layout.addWidget(self.list_widget, 1)

    def apply_theme(self, eff: str) -> None:
        self._eff_theme = "light" if eff == "light" else "dark"
        c = theme_colors(self._eff_theme)
        self._colors = c
        self.new_job_btn.setIcon(lucide_icon("briefcase", color="#FFFFFF", size=13))
        self.new_grp_btn.setIcon(lucide_icon("layers", color=c["text"], size=13))
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if it is None or not it.data(Qt.ItemDataRole.UserRole):
                continue
            is_job = bool(it.data(Qt.ItemDataRole.UserRole + 1))
            it.setIcon(
                lucide_icon("briefcase" if is_job else "layers", color=c["link_fg"] if is_job else c["muted"], size=13)
            )

    def refresh(self) -> None:
        current_id = self.selected_group_id()
        self.list_widget.clear()
        g_rows = self.store.list_groups()
        if not g_rows:
            tip = QListWidgetItem("No jobs yet.\nClick + Job above to create one.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(tip)
            return
        c = self._colors
        for g in g_rows:
            is_job = g["kind"] == "job"
            ic = lucide_icon("briefcase" if is_job else "layers", color=c["link_fg"] if is_job else c["muted"], size=13)
            item = QListWidgetItem(ic, f"{g['name']}  ({g['member_count']})")
            item.setData(Qt.ItemDataRole.UserRole, g["id"])
            item.setData(Qt.ItemDataRole.UserRole + 1, is_job)
            kind_lbl = "Job" if is_job else "Group"
            tip_lines = [f"{kind_lbl} · {g['member_count']} file(s)"]
            if g["client_brand"]:
                tip_lines.append(f"Brand: {g['client_brand']}")
            tip_lines.append(f"Status: {g['status']}")
            item.setToolTip("\n".join(tip_lines))
            self.list_widget.addItem(item)
            if g["id"] == current_id:
                self.list_widget.setCurrentItem(item)

    def selected_group_id(self) -> str | None:
        item = self.list_widget.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _create(self, kind: str) -> None:
        from app.ui.dialog_base import ask_text, show_warning

        title = "New Job" if kind == "job" else "New Group"
        name, ok = ask_text(
            self, title, f"{title} name", icon_name="briefcase" if kind == "job" else "layers", confirm_text="Create"
        )
        if not ok or not name.strip():
            return
        try:
            g = self.store.create_group(name.strip(), kind=kind)
        except Exception as exc:
            show_warning(self, f"Could Not Create {kind.title()}", str(exc))
            return
        self.refresh()
        self.groups_changed.emit()
        self.group_selected.emit(g["id"])

    def _on_clicked(self, item: QListWidgetItem) -> None:
        gid = item.data(Qt.ItemDataRole.UserRole)
        if gid:
            self.group_selected.emit(str(gid))


class JobBoardPane(QWidget):
    """Center-pane view showing all files of a Job/Group with thumbnails, steps, and job note."""

    open_file_requested = Signal(str)  # file_id
    open_in_workspace_requested = Signal(str)  # group_id
    open_workflow_requested = Signal(str)  # group_id
    groups_changed = Signal()
    status_message = Signal(str)

    def __init__(
        self,
        store: DataStore,
        thumbnails: ThumbnailService,
        get_selected_explorer_paths,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.thumbnails = thumbnails
        self.get_selected_explorer_paths = get_selected_explorer_paths
        self._group_id: str | None = None
        self._loading = False
        self._dirty = False
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")

        self._autosave = QTimer(self)
        self._autosave.setSingleShot(True)
        self._autosave.setInterval(500)
        self._autosave.timeout.connect(self.flush_save)

        self._build_ui()
        self.apply_theme("dark")

    def set_store(self, store: DataStore) -> None:
        self.store = store
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        # Header: title row + clean unclipped action buttons row
        self.kind_badge = QLabel("Select a job or group")
        self.kind_badge.setObjectName("titleLabel")
        self.kind_badge.setWordWrap(False)
        outer.addWidget(self.kind_badge)

        hdr = QHBoxLayout()
        hdr.setSpacing(5)
        self.open_ws_btn = QPushButton("Workspace")
        self.open_ws_btn.setIcon(lucide_icon("external-link", size=13))
        self.open_ws_btn.setToolTip("Open all files from this Job/Group inside a Workspace")
        self.open_ws_btn.clicked.connect(self._open_in_workspace)
        self.open_wf_btn = QPushButton("Workflow")
        self.open_wf_btn.setIcon(lucide_icon("workflow", size=13))
        self.open_wf_btn.setToolTip("Open (or create) a linked Workflow Canvas for this Job")
        self.open_wf_btn.clicked.connect(self._open_workflow)
        self.add_sel_btn = QPushButton("Add")
        self.add_sel_btn.setObjectName("primaryBtn")
        self.add_sel_btn.setIcon(lucide_icon("plus", color="#FFFFFF", size=13))
        self.add_sel_btn.setToolTip("Add currently selected Files into this Job/Group")
        self.add_sel_btn.clicked.connect(self._add_explorer_selection)
        self.browse_btn = QPushButton()
        self.browse_btn.setObjectName("iconBtn")
        self.browse_btn.setFixedSize(28, 26)
        self.browse_btn.setIcon(lucide_icon("folder-open", size=14))
        self.browse_btn.setToolTip("Browse and add files from any folder")
        self.browse_btn.clicked.connect(self._browse_and_add)
        self.delete_btn = QPushButton()
        self.delete_btn.setObjectName("iconBtn")
        self.delete_btn.setFixedSize(28, 26)
        self.delete_btn.setIcon(lucide_icon("trash", size=14))
        self.delete_btn.setToolTip("Delete this Job/Group (keeps original files and labels)")
        self.delete_btn.clicked.connect(self._delete_current)
        hdr.addWidget(self.open_ws_btn)
        hdr.addWidget(self.open_wf_btn)
        hdr.addWidget(self.add_sel_btn)
        hdr.addWidget(self.browse_btn)
        hdr.addWidget(self.delete_btn)
        hdr.addStretch()
        outer.addLayout(hdr)

        # Editable metadata row
        meta = QHBoxLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Job / group name")
        self.name_edit.textChanged.connect(self._mark_dirty)
        self.brand_edit = QLineEdit()
        self.brand_edit.setPlaceholderText("Client / brand")
        self.brand_edit.textChanged.connect(self._mark_dirty)
        self.status_combo = QComboBox()
        self.status_combo.addItem(status_shape_icon("unlabeled", size=13), "Unlabeled", "unlabeled")
        self.status_combo.addItem(status_shape_icon("in_progress", size=13), "In Progress", "in_progress")
        self.status_combo.addItem(status_shape_icon("done", size=13), "Done", "done")
        self.status_combo.currentIndexChanged.connect(self._mark_dirty)
        self.save_label = QLabel("")
        self.save_label.setObjectName("statusSaved")

        meta.addWidget(QLabel("Name:"))
        meta.addWidget(self.name_edit, 2)
        meta.addWidget(QLabel("Brand:"))
        meta.addWidget(self.brand_edit, 1)
        meta.addWidget(QLabel("Status:"))
        meta.addWidget(self.status_combo)
        meta.addWidget(self.save_label)
        outer.addLayout(meta)

        # Job-wide note
        outer.addWidget(QLabel("Job / Group Note (covers the whole set):"))
        self.note_edit = QPlainTextEdit()
        self.note_edit.setPlaceholderText("Note for the whole job (revisions, client decisions, production notes)...")
        self.note_edit.setMaximumHeight(95)
        self.note_edit.textChanged.connect(self._mark_dirty)
        outer.addWidget(self.note_edit)

        # Thumbnails gallery
        outer.addWidget(QLabel("Files in this job / group:"))
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.cards_container = QWidget()
        self.cards_grid = QGridLayout(self.cards_container)
        self.cards_grid.setSpacing(10)
        self.cards_grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.scroll.setWidget(self.cards_container)
        outer.addWidget(self.scroll, 1)

        self._set_enabled(False)

    def apply_theme(self, eff: str) -> None:
        self._eff_theme = "light" if eff == "light" else "dark"
        c = theme_colors(self._eff_theme)
        self._colors = c
        self.open_ws_btn.setIcon(lucide_icon("external-link", color=c["text"], size=13))
        self.open_wf_btn.setIcon(lucide_icon("workflow", color=c["text"], size=13))
        self.add_sel_btn.setIcon(lucide_icon("plus", color="#FFFFFF", size=13))
        self.browse_btn.setIcon(lucide_icon("folder-open", color=c["text"], size=14))
        self.delete_btn.setIcon(lucide_icon("trash", color=c["text"], size=14))
        for btn in self.cards_container.findChildren(QPushButton):
            ico = btn.property("jbIcon")
            if ico:
                btn.setIcon(lucide_icon(str(ico), color=c["text"], size=13))

    def _set_enabled(self, enabled: bool) -> None:
        for w in (
            self.name_edit,
            self.brand_edit,
            self.status_combo,
            self.note_edit,
            self.open_ws_btn,
            self.open_wf_btn,
            self.add_sel_btn,
            self.browse_btn,
            self.delete_btn,
        ):
            w.setEnabled(enabled)

    def load_group(self, group_id: str | None) -> None:
        self.flush_save()
        self._group_id = group_id
        self.refresh()

    def refresh(self) -> None:
        self._clear_cards()
        # Empty-state helper message inside Job Board
        if not self._group_id:
            self.kind_badge.setText("Jobs & Groups")
            hint = QLabel(
                "A Job groups all files from one project (design, Dai, Punch, Sheet, confirmed).\n"
                "Click '+ Job' on the left to start one."
            )
            hint.setObjectName("mutedLabel")
            hint.setWordWrap(True)
            self.cards_grid.addWidget(hint, 0, 0)
            self._set_enabled(False)
            return
        g = self.store.get_group(self._group_id)
        if g is None:
            self._group_id = None
            self.kind_badge.setText("Job / group not found")
            self._set_enabled(False)
            return

        self._loading = True
        try:
            kind_txt = "JOB" if g["kind"] == "job" else "GROUP"
            self.kind_badge.setText(f"{kind_txt}: {g['name']}  ({g['member_count']} files)")
            self.name_edit.setText(g["name"])
            self.brand_edit.setText(g.get("client_brand") or "")
            idx = max(0, self.status_combo.findData(g.get("status") or "in_progress"))
            self.status_combo.setCurrentIndex(idx)
            self.note_edit.setPlainText(g.get("note") or "")
            self.save_label.setText("")
            self._set_enabled(True)
        finally:
            self._loading = False

        items = self.store.get_group_items(self._group_id)
        if not items:
            empty = QLabel("No files yet — add selected files or browse.")
            empty.setObjectName("mutedLabel")
            self.cards_grid.addWidget(empty, 0, 0)
            return

        cols = 3
        for i, item in enumerate(items):
            card = self._build_card(item)
            self.cards_grid.addWidget(card, i // cols, i % cols)

    def _clear_cards(self) -> None:
        while self.cards_grid.count():
            child = self.cards_grid.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

    def _build_card(self, item: dict) -> QWidget:
        card = QFrame()
        card.setObjectName("cardWidget")
        card.setFixedWidth(220)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        thumb = QLabel()
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.setFixedSize(202, 130)
        resolved = Path(item["resolved_path"]) if item.get("resolved_path") else None
        if resolved and resolved.is_file():
            _, pix = self.thumbnails.load_preview_pixmap(resolved, QSize(196, 126))
            thumb.setPixmap(pix)
        else:
            thumb.setText("Missing file")
        lay.addWidget(thumb)

        name_lbl = QLabel(item.get("name") or "(unknown)")
        name_lbl.setWordWrap(True)
        name_lbl.setStyleSheet("font-weight: 600;")
        lay.addWidget(name_lbl)

        rel_lbl = QLabel(item.get("rel_path") or "")
        rel_lbl.setObjectName("mutedLabel")
        rel_lbl.setWordWrap(True)
        lay.addWidget(rel_lbl)

        step_combo = QComboBox()
        for value, label in JOB_STEP_ROLES:
            step_combo.addItem(label, value)
        cur_idx = max(0, step_combo.findData(item.get("step_role") or ""))
        step_combo.setCurrentIndex(cur_idx)
        fid = item["entity_id"]
        step_combo.currentIndexChanged.connect(
            lambda _i, f=fid, cb=step_combo: self._on_step_changed(f, str(cb.currentData() or ""))
        )
        step_row = QHBoxLayout()
        step_row.addWidget(QLabel("Step:"))
        step_row.addWidget(step_combo, 1)
        lay.addLayout(step_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        open_btn = QPushButton()
        open_btn.setObjectName("iconBtn")
        open_btn.setProperty("jbIcon", "external-link")
        open_btn.setIcon(lucide_icon("external-link", color=self._colors["text"], size=13))
        open_btn.setFixedSize(26, 24)
        open_btn.setToolTip("Open file")
        open_btn.clicked.connect(lambda _c=False, f=fid: self.open_file_requested.emit(f))
        rem_btn = QPushButton()
        rem_btn.setObjectName("iconBtn")
        rem_btn.setProperty("jbIcon", "x")
        rem_btn.setIcon(lucide_icon("x", color=self._colors["text"], size=13))
        rem_btn.setFixedSize(26, 24)
        rem_btn.setToolTip("Remove from job / group (original file untouched)")
        rem_btn.clicked.connect(lambda _c=False, f=fid: self._remove_file(f))
        btn_row.addWidget(open_btn)
        btn_row.addWidget(rem_btn)
        lay.addLayout(btn_row)
        return card

    def _on_step_changed(self, file_id: str, step_role: str) -> None:
        if not self._group_id:
            return
        self.store.set_group_item_step(self._group_id, file_id, step_role)
        self.status_message.emit(f"Updated step to '{step_role or 'Unassigned'}'")

    def _remove_file(self, file_id: str) -> None:
        if not self._group_id:
            return
        self.store.remove_from_group(self._group_id, "file", file_id)
        self.refresh()
        self.groups_changed.emit()

    def _open_in_workspace(self) -> None:
        if self._group_id:
            self.open_in_workspace_requested.emit(self._group_id)

    def _open_workflow(self) -> None:
        if self._group_id:
            self.open_workflow_requested.emit(self._group_id)

    def _add_explorer_selection(self) -> None:
        if not self._group_id:
            return
        paths = self.get_selected_explorer_paths()
        if not paths:
            from app.ui.dialog_base import show_info

            show_info(
                self, "No Files Selected", "Select one or more files in Files first, or click Browse Files…"
            )
            return
        added = self.store.add_files_to_group(self._group_id, paths)
        self.refresh()
        self.groups_changed.emit()
        self.status_message.emit(f"Added {added} file(s) to job/group")

    def _browse_and_add(self) -> None:
        if not self._group_id:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Add Files to Job / Group")
        if not files:
            return
        added = self.store.add_files_to_group(self._group_id, [Path(f) for f in files])
        self.refresh()
        self.groups_changed.emit()
        self.status_message.emit(f"Added {added} file(s) to job/group")

    def _delete_current(self) -> None:
        if not self._group_id:
            return
        g = self.store.get_group(self._group_id)
        if g is None:
            return
        from app.ui.dialog_base import ask_confirm

        if not ask_confirm(
            self,
            "Delete Job / Group",
            f"Delete '{g['name']}'?\n\nOriginal files and their individual labels are NOT deleted.",
            confirm_text="Delete",
            danger=True,
        ):
            return
        self.store.delete_group(self._group_id)
        self._group_id = None
        self.refresh()
        self.groups_changed.emit()

    def _mark_dirty(self) -> None:
        if self._loading or not self._group_id:
            return
        self._dirty = True
        self.save_label.setText("Saving…")
        self._autosave.start()

    def flush_save(self) -> None:
        self._autosave.stop()
        if not self._dirty or not self._group_id:
            return
        name = self.name_edit.text().strip()
        if not name:
            return
        try:
            self.store.update_group(
                self._group_id,
                name=name,
                client_brand=self.brand_edit.text(),
                status=str(self.status_combo.currentData() or "in_progress"),
                note=self.note_edit.toPlainText(),
            )
            self._dirty = False
            self.save_label.setText(f"Saved {datetime.now().strftime('%H:%M:%S')}")
            self.groups_changed.emit()
        except Exception as exc:
            self.save_label.setText("Save failed")
            self.status_message.emit(f"Could not save job: {exc}")
