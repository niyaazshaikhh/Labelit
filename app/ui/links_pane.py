"""Links, Jobs/Groups membership, and 'Mentioned in' inspector tab."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.db.mentions import extract_ref_ids, note_plain_display
from app.db.store import JOB_STEP_LABEL_MAP, LINK_TYPE_LABELS, DataStore
from app.services.win_nav import get_network_drive_roots, is_network_or_unc_path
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

_ROLE_META = Qt.ItemDataRole.UserRole + 1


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
        self.search_edit.installEventFilter(self)
        tl.addWidget(self.search_edit)

        self.match_count_label = QLabel("")
        self.match_count_label.setObjectName("mutedLabel")
        tl.addWidget(self.match_count_label)

        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        self.list_widget.currentItemChanged.connect(lambda _c, _p: self._update_ok_enabled())
        self.list_widget.itemSelectionChanged.connect(self._update_ok_enabled)
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.list_widget.installEventFilter(self)
        tl.addWidget(self.list_widget, 1)
        self.body_layout.addWidget(sec_t, 1)

        self.set_footer_hint("Enter or double-click to link · ↓ Jump to list", "keyboard")
        self.footer_layout.addStretch(1)
        cancel_btn = make_action_button("Cancel", "x")
        cancel_btn.clicked.connect(self.reject)
        self.ok_btn = make_action_button("Add Link", "link", primary=True, default=True)
        self.ok_btn.clicked.connect(self._accept)
        self.footer_layout.addWidget(cancel_btn)
        self.footer_layout.addWidget(self.ok_btn)
        self.set_preferred_size(560, 540)

        self._reload_candidates()

    def _toggle_custom(self) -> None:
        self.custom_edit.setEnabled(self.type_combo.currentData() == "custom")

    def _has_real_selection(self) -> bool:
        item = self.list_widget.currentItem()
        return item is not None and item.data(Qt.ItemDataRole.UserRole) is not None

    def _update_ok_enabled(self) -> None:
        self.ok_btn.setEnabled(self._has_real_selection())

    def _reload_candidates(self) -> None:
        self.list_widget.clear()
        raw = self.store.search_files(self.search_edit.text(), limit=40)
        recs = [r for r in raw if r.get("id") != self.current_file_id][:30]
        self.match_count_label.setText(f"{len(recs)} matching file(s)")
        if not recs:
            tip = QListWidgetItem("No matching files")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(tip)
            self._update_ok_enabled()
            return
        for rec in recs:
            extra = f" — {rec['client_brand']}" if rec.get("client_brand") else ""
            item = QListWidgetItem(lucide_icon("file", size=14), f"{rec['name']}{extra}")
            item.setData(Qt.ItemDataRole.UserRole, rec["id"])
            item.setToolTip(rec.get("rel_path") or "")
            self.list_widget.addItem(item)
        self.list_widget.setCurrentRow(0)
        self._update_ok_enabled()

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        if item is not None and item.data(Qt.ItemDataRole.UserRole) is not None:
            self._accept()

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            key = event.key()
            if obj is self.search_edit and key == Qt.Key.Key_Down:
                if self.list_widget.count() > 0:
                    first = self.list_widget.item(0)
                    if first is not None and first.data(Qt.ItemDataRole.UserRole) is not None:
                        self.list_widget.setFocus()
                        self.list_widget.setCurrentRow(0)
                        return True
            if obj is self.list_widget and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._has_real_selection():
                    self._accept()
                    return True
        return super().eventFilter(obj, event)

    def _accept(self) -> None:
        item = self.list_widget.currentItem()
        if item is None or item.data(Qt.ItemDataRole.UserRole) is None:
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
        self._undo_stack: list[dict] = []
        self._net_roots: set[str] | None = None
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

        # Inline Undo banner for removing links / job memberships
        self.undo_banner = QFrame()
        self.undo_banner.setObjectName("lkUndoBanner")
        ub_lay = QHBoxLayout(self.undo_banner)
        ub_lay.setContentsMargins(8, 4, 6, 4)
        ub_lay.setSpacing(6)
        self.undo_msg_lbl = QLabel("")
        self.undo_msg_lbl.setWordWrap(True)
        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.undo_btn.setFixedHeight(22)
        self.undo_btn.setToolTip("Restore removed link or job membership (Ctrl+Z)")
        self.undo_btn.clicked.connect(self.undo_last_removal)
        self.undo_close_btn = QPushButton()
        self.undo_close_btn.setObjectName("iconBtn")
        self.undo_close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.undo_close_btn.setFixedSize(20, 20)
        self.undo_close_btn.setToolTip("Dismiss")
        self.undo_close_btn.clicked.connect(lambda: self.undo_banner.setVisible(False))
        ub_lay.addWidget(self.undo_msg_lbl, 1)
        ub_lay.addWidget(self.undo_btn)
        ub_lay.addWidget(self.undo_close_btn)
        self.undo_banner.setVisible(False)
        lay.addWidget(self.undo_banner)

        # Jobs / Groups box
        jg_box = QGroupBox("Jobs && Groups")
        jg_lay = QVBoxLayout(jg_box)
        self.groups_list = QListWidget()
        self.groups_list.setMaximumHeight(130)
        self.groups_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.groups_list.customContextMenuRequested.connect(self._on_groups_context_menu)
        self.groups_list.itemDoubleClicked.connect(self._open_group_item)
        self.groups_list.currentItemChanged.connect(lambda _c, _p: self._update_button_states())
        self.groups_list.itemSelectionChanged.connect(self._update_button_states)
        self.groups_list.installEventFilter(self)
        jg_lay.addWidget(self.groups_list)
        jg_btns = QHBoxLayout()
        self.add_to_grp_btn = QPushButton("Add to Job")
        self.add_to_grp_btn.setToolTip("Add this file to a Job or Group")
        self.add_to_grp_btn.clicked.connect(self._add_to_group)
        self.rem_from_grp_btn = QPushButton()
        self.rem_from_grp_btn.setObjectName("iconBtn")
        self.rem_from_grp_btn.setFixedSize(28, 26)
        self.rem_from_grp_btn.setToolTip("Remove from selected job / group (Del)")
        self.rem_from_grp_btn.clicked.connect(self._remove_from_group)
        jg_btns.addWidget(self.add_to_grp_btn)
        jg_btns.addWidget(self.rem_from_grp_btn)
        jg_btns.addStretch()
        jg_lay.addLayout(jg_btns)
        lay.addWidget(jg_box)

        # Manual Typed Links box
        lk_box = QGroupBox("Linked Items")
        lk_lay = QVBoxLayout(lk_box)
        self.links_list = QListWidget()
        self.links_list.setMaximumHeight(170)
        self.links_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.links_list.customContextMenuRequested.connect(self._on_links_context_menu)
        self.links_list.itemDoubleClicked.connect(self._open_link_item)
        self.links_list.currentItemChanged.connect(lambda _c, _p: self._update_button_states())
        self.links_list.itemSelectionChanged.connect(self._update_button_states)
        self.links_list.installEventFilter(self)
        lk_lay.addWidget(self.links_list)
        lk_btns = QHBoxLayout()
        self.add_link_btn = QPushButton("Add Link")
        self.add_link_btn.setObjectName("primaryBtn")
        self.add_link_btn.setToolTip("Link this file to another item")
        self.add_link_btn.clicked.connect(self._add_link)
        self.del_link_btn = QPushButton()
        self.del_link_btn.setObjectName("iconBtn")
        self.del_link_btn.setFixedSize(28, 26)
        self.del_link_btn.setToolTip("Remove selected link (Del)")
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
        self.mentions_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.mentions_list.customContextMenuRequested.connect(self._on_mentions_context_menu)
        self.mentions_list.itemDoubleClicked.connect(self._open_mention_item)
        self.mentions_list.currentItemChanged.connect(lambda _c, _p: self._update_button_states())
        self.mentions_list.itemSelectionChanged.connect(self._update_button_states)
        self.mentions_list.installEventFilter(self)
        mn_lay.addWidget(self.mentions_list)
        mn_btns = QHBoxLayout()
        self.open_mention_btn = QPushButton()
        self.open_mention_btn.setObjectName("iconBtn")
        self.open_mention_btn.setFixedSize(28, 26)
        self.open_mention_btn.setToolTip("Open mentioning file (Enter)")
        self.open_mention_btn.clicked.connect(self._open_selected_mention)
        self.copy_mention_note_btn = QPushButton()
        self.copy_mention_note_btn.setObjectName("iconBtn")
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
        self.rem_from_grp_btn.setIcon(lucide_icon("x", color=c["text"], size=13))
        self.add_link_btn.setIcon(lucide_icon("link", color="#FFFFFF", size=13))
        self.del_link_btn.setIcon(lucide_icon("trash", color=c["text"], size=13))
        self.open_mention_btn.setIcon(lucide_icon("external-link", color=c["text"], size=13))
        self.copy_mention_note_btn.setIcon(lucide_icon("copy", color=c["text"], size=13))
        self.undo_close_btn.setIcon(lucide_icon("x", color=c["text"], size=12))
        self.undo_banner.setStyleSheet(
            f"QFrame#lkUndoBanner {{ background: {c['chip_bg']}; border: 1px solid {c['chip_border']}; border-radius: 5px; }}"
        )
        for i in range(self.groups_list.count()):
            it = self.groups_list.item(i)
            if it is None or not it.data(Qt.ItemDataRole.UserRole):
                continue
            meta = it.data(_ROLE_META) or {}
            is_job = bool(meta.get("is_job"))
            it.setIcon(
                lucide_icon("briefcase" if is_job else "layers", color=c["link_fg"] if is_job else c["muted"], size=13)
            )

    @staticmethod
    def _real_item_data(lw: QListWidget):
        item = lw.currentItem()
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if data is not None else None

    def _update_button_states(self) -> None:
        has_file = self._file_id is not None
        self.add_to_grp_btn.setEnabled(has_file)
        self.add_link_btn.setEnabled(has_file)
        self.rem_from_grp_btn.setEnabled(has_file and self._real_item_data(self.groups_list) is not None)
        self.del_link_btn.setEnabled(has_file and self._real_item_data(self.links_list) is not None)
        has_mention = has_file and self._real_item_data(self.mentions_list) is not None
        self.open_mention_btn.setEnabled(has_mention)
        self.copy_mention_note_btn.setEnabled(has_mention)

    def _ensure_net_roots(self) -> set[str]:
        if self._net_roots is None:
            try:
                self._net_roots = {os.path.normcase(r) for r in get_network_drive_roots()}
            except Exception:
                self._net_roots = set()
        return self._net_roots

    def _target_health_hint(self, path_str: str) -> tuple[str, str]:
        """Lightweight non-blocking health cue: skips probing SMB/UNC/WSL paths."""
        if not path_str:
            return "missing", "Missing file on disk"
        roots = self._ensure_net_roots()
        norm_roots = {os.path.normcase(r) for r in roots}
        try:
            if is_network_or_unc_path(path_str, norm_roots):
                return "network", "Network path (not probed synchronously)"
        except Exception:
            pass
        try:
            if not Path(path_str).exists():
                return "missing", "Missing file on disk"
        except OSError:
            return "missing", "Missing file on disk"
        return "ok", ""

    def set_file(self, file_id: str | None) -> None:
        self._file_id = file_id
        self.refresh()

    def refresh(self) -> None:
        self.groups_list.clear()
        self.links_list.clear()
        self.mentions_list.clear()
        if not self._file_id:
            tip = QListWidgetItem("Select a file to see its jobs, links, and mentions.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.links_list.addItem(tip)
            self._update_button_states()
            return

        c = self._colors
        # Jobs & Groups
        groups = self.store.get_groups_for_file(self._file_id)
        if not groups:
            tip = QListWidgetItem("Not in any job or group yet.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.groups_list.addItem(tip)
        for g in groups:
            is_job = g["kind"] == "job"
            step_role = str(g.get("step_role") or "")
            step = JOB_STEP_LABEL_MAP.get(step_role, "")
            step_txt = f"  ·  {step}" if step and step != "Unassigned" else ""
            ic = lucide_icon("briefcase" if is_job else "layers", color=c["link_fg"] if is_job else c["muted"], size=13)
            item = QListWidgetItem(ic, f"{g['name']}{step_txt}")
            item.setData(Qt.ItemDataRole.UserRole, g["id"])
            item.setData(_ROLE_META, {"is_job": is_job, "name": g["name"], "step_role": step_role})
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
            resolved_path = str(lk.get("other_resolved_path") or "")
            health, health_tip = (
                self._target_health_hint(resolved_path) if lk["other_type"] == "file" else ("ok", "")
            )
            suffix = "  [missing]" if health == "missing" else ("  [network]" if health == "network" else "")
            text = f"{arrow} {lk['display_type']}: {lk['other_name']}{suffix}"
            if lk.get("note"):
                text += f"  ({lk['note']})"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, (lk["id"], lk["other_type"], lk["other_id"]))
            item.setData(_ROLE_META, dict(lk))
            if health == "missing":
                item.setForeground(QColor(c["unsaved_fg"]))
            elif health == "network":
                item.setForeground(QColor(c["muted"]))
            tip_parts = [p for p in (health_tip, lk.get("other_rel_path") or resolved_path) if p]
            item.setToolTip("\n".join(tip_parts))
            self.links_list.addItem(item)

        # Mentioned In
        mentions = self.store.get_mentions_of_file(self._file_id)
        if not mentions:
            tip = QListWidgetItem("Not mentioned in any @ note yet.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.mentions_list.addItem(tip)
        for m in mentions:
            resolved_path = str(m.get("resolved_path") or "")
            health, health_tip = self._target_health_hint(resolved_path)
            suffix = "  [missing]" if health == "missing" else ("  [network]" if health == "network" else "")
            extra = f" — {m['client_brand']}" if m.get("client_brand") else ""
            item = QListWidgetItem(f"{m['name']}{extra}{suffix}")
            item.setData(Qt.ItemDataRole.UserRole, m)
            if health == "missing":
                item.setForeground(QColor(c["unsaved_fg"]))
            elif health == "network":
                item.setForeground(QColor(c["muted"]))
            note_raw = m.get("note") or ""
            lookup = self.store.get_note_name_lookup(extract_ref_ids(note_raw))
            note_disp = note_plain_display(note_raw, lookup)[:240] or "(no note)"
            item.setToolTip(f"{health_tip}\n{note_disp}" if health_tip else note_disp)
            self.mentions_list.addItem(item)

        self._update_button_states()

    def _show_undo_banner(self, text: str) -> None:
        self.undo_msg_lbl.setText(text)
        self.undo_banner.setVisible(True)

    def undo_last_removal(self) -> bool:
        if not self._undo_stack:
            return False
        entry = self._undo_stack.pop()
        if entry["kind"] == "link":
            self.store.add_link(
                entry["source_type"],
                entry["source_id"],
                entry["target_type"],
                entry["target_id"],
                entry["link_type"],
                custom_label=entry.get("custom_label"),
                note=entry.get("note") or "",
            )
            self.status_message.emit(f"Restored link to '{entry['label']}'")
        elif entry["kind"] == "group":
            self.store.add_file_id_to_group(
                entry["group_id"], entry["file_id"], step_role=entry.get("step_role") or ""
            )
            self.groups_changed.emit()
            self.status_message.emit(f"Restored to '{entry['group_name']}'")
        if not self._undo_stack:
            self.undo_banner.setVisible(False)
        else:
            self.undo_msg_lbl.setText(self._undo_stack[-1].get("banner") or "Undo available")
        self.refresh()
        return True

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

    def _remove_from_group(self) -> None:
        if not self._file_id:
            return
        item = self.groups_list.currentItem()
        if item is None:
            return
        gid = item.data(Qt.ItemDataRole.UserRole)
        if not gid:
            return
        meta = item.data(_ROLE_META) or {}
        gname = str(meta.get("name") or gid)
        step_role = str(meta.get("step_role") or "")
        self.store.remove_from_group(str(gid), "file", self._file_id)
        banner = f"Removed from '{gname}'"
        self._undo_stack.append(
            {
                "kind": "group",
                "group_id": str(gid),
                "group_name": gname,
                "file_id": self._file_id,
                "step_role": step_role,
                "banner": banner,
            }
        )
        self._show_undo_banner(banner)
        self.refresh()
        self.groups_changed.emit()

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
        meta = item.data(_ROLE_META) or {}
        if meta:
            label = str(meta.get("other_name") or meta.get("display_type") or "link")
            banner = f"Removed link to '{label}'"
            self._undo_stack.append(
                {
                    "kind": "link",
                    "source_type": str(meta.get("source_type") or "file"),
                    "source_id": str(meta.get("source_id") or self._file_id or ""),
                    "target_type": str(meta.get("target_type") or "file"),
                    "target_id": str(meta.get("target_id") or _oid),
                    "link_type": str(meta.get("link_type") or "same_job"),
                    "custom_label": meta.get("custom_label"),
                    "note": str(meta.get("note") or ""),
                    "label": label,
                    "banner": banner,
                }
            )
            self._show_undo_banner(banner)
        self.store.delete_link(link_id)
        self.refresh()

    def _copy_path(self, path_str: str) -> None:
        if not path_str:
            return
        QApplication.clipboard().setText(path_str)
        self.status_message.emit(f"Copied path: {Path(path_str).name}")

    def _open_mention_item(self, item: QListWidgetItem) -> None:
        rec = item.data(Qt.ItemDataRole.UserRole)
        if rec:
            self.open_file_requested.emit(rec["id"])

    def _open_selected_mention(self) -> None:
        item = self.mentions_list.currentItem()
        if item and item.data(Qt.ItemDataRole.UserRole) is not None:
            self._open_mention_item(item)

    def _copy_selected_mention_note(self) -> None:
        item = self.mentions_list.currentItem()
        if not item:
            return
        rec = item.data(Qt.ItemDataRole.UserRole)
        if not rec:
            return
        note_raw = rec.get("note") or ""
        lookup = self.store.get_note_name_lookup(extract_ref_ids(note_raw))
        QApplication.clipboard().setText(note_plain_display(note_raw, lookup))
        self.status_message.emit(f"Copied note from {rec['name']}")

    def build_groups_context_menu(self) -> QMenu | None:
        gid = self._real_item_data(self.groups_list)
        if not gid:
            return None
        c = self._colors
        menu = QMenu(self)
        a_open = menu.addAction(lucide_icon("external-link", color=c["text"], size=13), "Open Job / Group")
        a_open.triggered.connect(lambda: self.open_group_requested.emit(str(gid)))
        a_rem = menu.addAction(lucide_icon("x", color=c["text"], size=13), "Remove from Job / Group\tDel")
        a_rem.triggered.connect(self._remove_from_group)
        return menu

    def build_links_context_menu(self) -> QMenu | None:
        item = self.links_list.currentItem()
        if item is None or item.data(Qt.ItemDataRole.UserRole) is None:
            return None
        meta = item.data(_ROLE_META) or {}
        resolved_path = str(meta.get("other_resolved_path") or "")
        c = self._colors
        menu = QMenu(self)
        a_open = menu.addAction(lucide_icon("external-link", color=c["text"], size=13), "Open Linked File")
        a_open.triggered.connect(lambda: self._open_link_item(item))
        a_cp = menu.addAction(lucide_icon("copy", color=c["text"], size=13), "Copy Path")
        a_cp.setEnabled(bool(resolved_path))
        a_cp.triggered.connect(lambda: self._copy_path(resolved_path))
        a_rem = menu.addAction(lucide_icon("trash", color=c["text"], size=13), "Remove Link\tDel")
        a_rem.triggered.connect(self._remove_link)
        return menu

    def build_mentions_context_menu(self) -> QMenu | None:
        rec = self._real_item_data(self.mentions_list)
        if not rec:
            return None
        resolved_path = str(rec.get("resolved_path") or "")
        c = self._colors
        menu = QMenu(self)
        a_open = menu.addAction(lucide_icon("external-link", color=c["text"], size=13), "Open Mentioning File")
        a_open.triggered.connect(lambda: self.open_file_requested.emit(rec["id"]))
        a_note = menu.addAction(lucide_icon("copy", color=c["text"], size=13), "Copy Note")
        a_note.triggered.connect(self._copy_selected_mention_note)
        a_cp = menu.addAction(lucide_icon("copy", color=c["text"], size=13), "Copy Path")
        a_cp.setEnabled(bool(resolved_path))
        a_cp.triggered.connect(lambda: self._copy_path(resolved_path))
        return menu

    def _on_groups_context_menu(self, pos: QPoint) -> None:
        it = self.groups_list.itemAt(pos)
        if it is not None and it.data(Qt.ItemDataRole.UserRole) is not None:
            self.groups_list.setCurrentItem(it)
        menu = self.build_groups_context_menu()
        if menu is not None:
            menu.exec(self.groups_list.viewport().mapToGlobal(pos))

    def _on_links_context_menu(self, pos: QPoint) -> None:
        it = self.links_list.itemAt(pos)
        if it is not None and it.data(Qt.ItemDataRole.UserRole) is not None:
            self.links_list.setCurrentItem(it)
        menu = self.build_links_context_menu()
        if menu is not None:
            menu.exec(self.links_list.viewport().mapToGlobal(pos))

    def _on_mentions_context_menu(self, pos: QPoint) -> None:
        it = self.mentions_list.itemAt(pos)
        if it is not None and it.data(Qt.ItemDataRole.UserRole) is not None:
            self.mentions_list.setCurrentItem(it)
        menu = self.build_mentions_context_menu()
        if menu is not None:
            menu.exec(self.mentions_list.viewport().mapToGlobal(pos))

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            key = event.key()
            mods = event.modifiers()
            if obj in (self.groups_list, self.links_list, self.mentions_list):
                item = obj.currentItem()
                has_real = item is not None and item.data(Qt.ItemDataRole.UserRole) is not None
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and has_real:
                    if obj is self.groups_list:
                        self._open_group_item(item)
                    elif obj is self.links_list:
                        self._open_link_item(item)
                    else:
                        self._open_mention_item(item)
                    return True
                if key == Qt.Key.Key_Delete and has_real:
                    if obj is self.groups_list:
                        self._remove_from_group()
                        return True
                    if obj is self.links_list:
                        self._remove_link()
                        return True
                if key == Qt.Key.Key_Menu or (key == Qt.Key.Key_F10 and bool(mods & Qt.KeyboardModifier.ShiftModifier)):
                    if has_real:
                        menu = (
                            self.build_groups_context_menu()
                            if obj is self.groups_list
                            else (
                                self.build_links_context_menu()
                                if obj is self.links_list
                                else self.build_mentions_context_menu()
                            )
                        )
                        if menu is not None:
                            rect = obj.visualItemRect(item)
                            menu.exec(obj.viewport().mapToGlobal(rect.bottomLeft()))
                            return True
        return super().eventFilter(obj, event)

