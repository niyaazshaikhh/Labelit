"""Links, Jobs/Groups membership, and 'Mentioned in' inspector tab."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.db.mentions import extract_ref_ids, note_plain_display
from app.db.store import JOB_STEP_LABEL_MAP, LINK_TYPE_LABELS, DataStore
from app.ui.dialog_base import (
    StyledDialog,
    ask_item,
    field_label,
    make_action_button,
    make_section,
    show_info,
    show_warning,
)
from app.ui.icons import lucide_icon
from app.ui.theme import theme_colors


class AddLinkDialog(StyledDialog):
    """Search tracked files and create a typed link."""

    def __init__(self, store: DataStore, current_file_id: str, parent: QWidget | None = None):
        super().__init__(
            "Link to Another File",
            "Connect related designs, revisions, or production steps",
            "link",
            parent=parent,
        )
        self.store = store
        self.current_file_id = current_file_id

        sec, sl = make_section("link", "Relationship")
        form = QFormLayout()
        form.setSpacing(7)
        self.type_combo = QComboBox()
        for key, label in LINK_TYPE_LABELS.items():
            self.type_combo.addItem(label, key)
        self.type_combo.currentIndexChanged.connect(self._toggle_custom)
        form.addRow(field_label("link", "Link type"), self.type_combo)

        self.custom_edit = QLineEdit()
        self.custom_edit.setPlaceholderText("Custom link label…")
        self.custom_edit.setEnabled(False)
        form.addRow(field_label("tag", "Custom label"), self.custom_edit)

        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("Optional note about this relationship…")
        form.addRow(field_label("message-square", "Note"), self.note_edit)
        sl.addLayout(form)
        self.body_layout.addWidget(sec)

        sec_t, tl = make_section("search", "Target File")
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search tracked files by name, brand, or note…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._reload_candidates)
        tl.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        tl.addWidget(self.list_widget, 1)
        self.body_layout.addWidget(sec_t, 1)

        self.footer_layout.addStretch(1)
        cancel_btn = make_action_button("Cancel", "x")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = make_action_button("Add Link", "link", primary=True, default=True)
        ok_btn.clicked.connect(self._accept)
        self.footer_layout.addWidget(cancel_btn)
        self.footer_layout.addWidget(ok_btn)
        self.set_preferred_size(500, 480)

        self._reload_candidates()

    def _toggle_custom(self) -> None:
        self.custom_edit.setEnabled(self.type_combo.currentData() == "custom")

    def _reload_candidates(self) -> None:
        self.list_widget.clear()
        for rec in self.store.search_reference_candidates(
            self.search_edit.text(), exclude_file_id=self.current_file_id, limit=30
        ):
            extra = f" — {rec['client_brand']}" if rec.get("client_brand") else ""
            item = QListWidgetItem(f"{rec['name']}{extra}")
            item.setData(Qt.ItemDataRole.UserRole, rec["id"])
            item.setToolTip(rec.get("rel_path") or "")
            self.list_widget.addItem(item)

    def _accept(self) -> None:
        item = self.list_widget.currentItem()
        if item is None:
            show_info(self, "Select a File", "Choose a target file to link to.")
            return
        self.target_file_id = str(item.data(Qt.ItemDataRole.UserRole))
        self.link_type = str(self.type_combo.currentData())
        self.custom_label = self.custom_edit.text().strip() or None
        self.link_note = self.note_edit.text().strip()
        self.accept()


class LinksPane(QWidget):
    """Shows everything connected to the current file: Jobs/Groups, Manual Links, Mentioned In."""

    open_file_requested = Signal(str)  # file_id
    open_group_requested = Signal(str)  # group_id
    groups_changed = Signal()
    status_message = Signal(str)

    def __init__(self, store: DataStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._file_id: str | None = None
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")
        self._build_ui()
        self.apply_theme("dark")

    def set_store(self, store: DataStore) -> None:
        self.store = store
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(10)

        # Jobs / Groups box
        jg_box = QGroupBox("Jobs && Groups")
        jg_lay = QVBoxLayout(jg_box)
        self.groups_list = QListWidget()
        self.groups_list.setMaximumHeight(130)
        self.groups_list.itemDoubleClicked.connect(self._open_group_item)
        jg_lay.addWidget(self.groups_list)
        jg_btns = QHBoxLayout()
        self.add_to_grp_btn = QPushButton("Add to Job")
        self.add_to_grp_btn.setIcon(lucide_icon("briefcase", size=13))
        self.add_to_grp_btn.setToolTip("Add this file to a Job or Group")
        self.add_to_grp_btn.clicked.connect(self._add_to_group)
        jg_btns.addWidget(self.add_to_grp_btn)
        jg_btns.addStretch()
        jg_lay.addLayout(jg_btns)
        lay.addWidget(jg_box)

        # Manual Typed Links box
        lk_box = QGroupBox("Linked Items")
        lk_lay = QVBoxLayout(lk_box)
        self.links_list = QListWidget()
        self.links_list.setMaximumHeight(170)
        self.links_list.itemDoubleClicked.connect(self._open_link_item)
        lk_lay.addWidget(self.links_list)
        lk_btns = QHBoxLayout()
        self.add_link_btn = QPushButton("Add Link")
        self.add_link_btn.setObjectName("primaryBtn")
        self.add_link_btn.setIcon(lucide_icon("link", color="#FFFFFF", size=13))
        self.add_link_btn.setToolTip("Link this file to another item")
        self.add_link_btn.clicked.connect(self._add_link)
        self.del_link_btn = QPushButton()
        self.del_link_btn.setObjectName("iconBtn")
        self.del_link_btn.setIcon(lucide_icon("trash", size=13))
        self.del_link_btn.setFixedSize(28, 26)
        self.del_link_btn.setToolTip("Remove selected link")
        self.del_link_btn.clicked.connect(self._remove_link)
        lk_btns.addWidget(self.add_link_btn)
        lk_btns.addWidget(self.del_link_btn)
        lk_btns.addStretch()
        lk_lay.addLayout(lk_btns)
        lay.addWidget(lk_box)

        # Reverse @-mentions ("Mentioned in")
        mn_box = QGroupBox("Mentioned In (from @ notes)")
        mn_lay = QVBoxLayout(mn_box)
        self.mentions_list = QListWidget()
        self.mentions_list.setMaximumHeight(150)
        self.mentions_list.itemDoubleClicked.connect(self._open_mention_item)
        mn_lay.addWidget(self.mentions_list)
        mn_btns = QHBoxLayout()
        self.open_mention_btn = QPushButton()
        self.open_mention_btn.setObjectName("iconBtn")
        self.open_mention_btn.setIcon(lucide_icon("external-link", size=13))
        self.open_mention_btn.setFixedSize(28, 26)
        self.open_mention_btn.setToolTip("Open mentioning file")
        self.open_mention_btn.clicked.connect(self._open_selected_mention)
        self.copy_mention_note_btn = QPushButton()
        self.copy_mention_note_btn.setObjectName("iconBtn")
        self.copy_mention_note_btn.setIcon(lucide_icon("copy", size=13))
        self.copy_mention_note_btn.setFixedSize(28, 26)
        self.copy_mention_note_btn.setToolTip("Copy mentioning file's note")
        self.copy_mention_note_btn.clicked.connect(self._copy_selected_mention_note)
        mn_btns.addWidget(self.open_mention_btn)
        mn_btns.addWidget(self.copy_mention_note_btn)
        mn_btns.addStretch()
        mn_lay.addLayout(mn_btns)
        lay.addWidget(mn_box)

        lay.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll)

        self.set_file(None)

    def apply_theme(self, eff: str) -> None:
        self._eff_theme = "light" if eff == "light" else "dark"
        c = theme_colors(self._eff_theme)
        self._colors = c
        self.add_to_grp_btn.setIcon(lucide_icon("briefcase", color=c["text"], size=13))
        self.add_link_btn.setIcon(lucide_icon("link", color="#FFFFFF", size=13))
        self.del_link_btn.setIcon(lucide_icon("trash", color=c["text"], size=13))
        self.open_mention_btn.setIcon(lucide_icon("external-link", color=c["text"], size=13))
        self.copy_mention_note_btn.setIcon(lucide_icon("copy", color=c["text"], size=13))
        for i in range(self.groups_list.count()):
            it = self.groups_list.item(i)
            if it is None or not it.data(Qt.ItemDataRole.UserRole):
                continue
            is_job = bool(it.data(Qt.ItemDataRole.UserRole + 1))
            it.setIcon(
                lucide_icon("briefcase" if is_job else "layers", color=c["link_fg"] if is_job else c["muted"], size=13)
            )

    def set_file(self, file_id: str | None) -> None:
        self._file_id = file_id
        enabled = file_id is not None
        for b in (
            self.add_to_grp_btn,
            self.add_link_btn,
            self.del_link_btn,
            self.open_mention_btn,
            self.copy_mention_note_btn,
        ):
            b.setEnabled(enabled)
        self.refresh()

    def refresh(self) -> None:
        self.groups_list.clear()
        self.links_list.clear()
        self.mentions_list.clear()
        if not self._file_id:
            tip = QListWidgetItem("Select a file to see its jobs, links, and mentions.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.links_list.addItem(tip)
            return

        # Jobs & Groups
        groups = self.store.get_groups_for_file(self._file_id)
        if not groups:
            tip = QListWidgetItem("Not in any job or group yet.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.groups_list.addItem(tip)
        c = self._colors
        for g in groups:
            is_job = g["kind"] == "job"
            step = JOB_STEP_LABEL_MAP.get(g.get("step_role") or "", "")
            step_txt = f"  ·  {step}" if step and step != "Unassigned" else ""
            ic = lucide_icon("briefcase" if is_job else "layers", color=c["link_fg"] if is_job else c["muted"], size=13)
            item = QListWidgetItem(ic, f"{g['name']}{step_txt}")
            item.setData(Qt.ItemDataRole.UserRole, g["id"])
            item.setData(Qt.ItemDataRole.UserRole + 1, is_job)
            item.setToolTip(f"{'Job' if is_job else 'Group'}{step_txt}")
            self.groups_list.addItem(item)

        # Links
        links = self.store.get_links_for_entity("file", self._file_id)
        if not links:
            tip = QListWidgetItem("No links yet — click + Add Link below.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.links_list.addItem(tip)
        for lk in links:
            arrow = "→" if lk["direction"] == "outgoing" else "←"
            text = f"{arrow} {lk['display_type']}: {lk['other_name']}"
            if lk.get("note"):
                text += f"  ({lk['note']})"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, (lk["id"], lk["other_type"], lk["other_id"]))
            item.setToolTip(lk.get("other_rel_path") or "")
            self.links_list.addItem(item)

        # Mentioned In
        mentions = self.store.get_mentions_of_file(self._file_id)
        if not mentions:
            tip = QListWidgetItem("Not mentioned in any @ note yet.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.mentions_list.addItem(tip)
        for m in mentions:
            extra = f" — {m['client_brand']}" if m.get("client_brand") else ""
            item = QListWidgetItem(f"{m['name']}{extra}")
            item.setData(Qt.ItemDataRole.UserRole, m)
            note_raw = m.get("note") or ""
            lookup = self.store.get_note_name_lookup(extract_ref_ids(note_raw))
            item.setToolTip(note_plain_display(note_raw, lookup)[:240] or "(no note)")
            self.mentions_list.addItem(item)

    def _add_to_group(self) -> None:
        if not self._file_id:
            return
        groups = self.store.list_groups()
        if not groups:
            show_info(self, "No Jobs or Groups", "Create a Job or Group in the left pane first.")
            return
        labels = [f"[{'Job' if g['kind']=='job' else 'Group'}] {g['name']}" for g in groups]
        choice, ok = ask_item(
            self, "Add to Job / Group", "Choose job or group", labels, current=0, icon_name="briefcase", confirm_text="Add"
        )
        if not ok:
            return
        target = groups[labels.index(choice)]
        self.store.add_file_id_to_group(target["id"], self._file_id)
        self.refresh()
        self.groups_changed.emit()
        self.status_message.emit(f"Added to {target['name']}")

    def _add_link(self) -> None:
        if not self._file_id:
            return
        dlg = AddLinkDialog(self.store, self._file_id, parent=self)
        if dlg.exec():
            try:
                self.store.add_link(
                    "file",
                    self._file_id,
                    "file",
                    dlg.target_file_id,
                    dlg.link_type,
                    custom_label=dlg.custom_label,
                    note=dlg.link_note,
                )
                self.refresh()
                self.status_message.emit("Link added")
            except Exception as exc:
                show_warning(self, "Could Not Add Link", str(exc))

    def _open_group_item(self, item: QListWidgetItem) -> None:
        gid = item.data(Qt.ItemDataRole.UserRole)
        if gid:
            self.open_group_requested.emit(str(gid))

    def _open_link_item(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        _lid, otype, oid = data
        if otype == "file":
            self.open_file_requested.emit(str(oid))

    def _remove_link(self) -> None:
        item = self.links_list.currentItem()
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        link_id, _otype, _oid = data
        self.store.delete_link(link_id)
        self.refresh()

    def _open_mention_item(self, item: QListWidgetItem) -> None:
        rec = item.data(Qt.ItemDataRole.UserRole)
        if rec:
            self.open_file_requested.emit(rec["id"])

    def _open_selected_mention(self) -> None:
        item = self.mentions_list.currentItem()
        if item:
            self._open_mention_item(item)

    def _copy_selected_mention_note(self) -> None:
        item = self.mentions_list.currentItem()
        if not item:
            return
        rec = item.data(Qt.ItemDataRole.UserRole)
        note_raw = rec.get("note") or ""
        lookup = self.store.get_note_name_lookup(extract_ref_ids(note_raw))
        QApplication.clipboard().setText(note_plain_display(note_raw, lookup))
        self.status_message.emit(f"Copied note from {rec['name']}")
