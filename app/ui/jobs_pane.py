"""Jobs & Named Groups sidebar list and center Job Board view."""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import threading

from PySide6.QtCore import QEvent, QObject, QPoint, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QImage, QKeyEvent, QPixmap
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
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.db.store import JOB_STEP_LABEL_MAP, JOB_STEP_ROLES, DataStore
from app.services.thumbnails import ThumbnailService
from app.services.win_nav import get_network_drive_roots, is_network_or_unc_path
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import theme_colors
from app.ui.visuals import status_shape_icon
from app.ui.widgets import FlowLayout
from app.ui.workspace_pane import LABELIT_PATHS_MIME, extract_drop_paths

_log = logging.getLogger(__name__)


class GroupsListPane(QWidget):
    """Left-pane tab listing Jobs and Named Groups."""

    group_selected = Signal(str)  # group_id
    open_in_workspace_requested = Signal(str)  # group_id
    open_workflow_requested = Signal(str)  # group_id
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

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter jobs / groups…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self.refresh)
        layout.addWidget(self.filter_edit)

        self.list_widget = QListWidget()
        self.list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self._on_context_menu)
        self.list_widget.itemClicked.connect(self._on_clicked)
        self.list_widget.itemDoubleClicked.connect(self._on_clicked)
        self.list_widget.installEventFilter(self)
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
        needle = self.filter_edit.text().strip().lower() if hasattr(self, "filter_edit") else ""
        self.list_widget.clear()
        g_rows = self.store.list_groups()
        if not g_rows:
            tip = QListWidgetItem("No jobs yet.\nClick + Job above to create one.")
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(tip)
            return
        if needle:
            g_rows = [g for g in g_rows if needle in str(g.get("name") or "").lower()]
            if not g_rows:
                tip = QListWidgetItem("No matching jobs")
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

    def rename_selected(self) -> bool:
        gid = self.selected_group_id()
        if not gid:
            return False
        g = self.store.get_group(gid)
        if g is None:
            return False
        from app.ui.dialog_base import ask_text, show_warning

        new_name, ok = ask_text(
            self,
            "Rename Job / Group",
            "New name",
            text=g["name"],
            icon_name="briefcase" if g["kind"] == "job" else "layers",
            confirm_text="Rename",
        )
        cleaned = (new_name or "").strip() if ok else ""
        if not ok or not cleaned or cleaned == g["name"]:
            return False
        try:
            self.store.update_group(
                gid,
                name=cleaned,
                client_brand=g.get("client_brand") or "",
                status=g.get("status") or "in_progress",
                note=g.get("note") or "",
            )
        except Exception as exc:
            show_warning(self, "Could Not Rename", str(exc))
            return False
        self.refresh()
        self.groups_changed.emit()
        self.group_selected.emit(gid)
        return True

    def delete_selected(self) -> bool:
        gid = self.selected_group_id()
        if not gid:
            return False
        g = self.store.get_group(gid)
        if g is None:
            return False
        from app.ui.dialog_base import ask_confirm

        if not ask_confirm(
            self,
            "Delete Job / Group",
            f"Delete '{g['name']}'?\n\nOriginal files and their individual labels are NOT deleted.",
            confirm_text="Delete",
            danger=True,
        ):
            return False
        self.store.delete_group(gid)
        self.refresh()
        self.groups_changed.emit()
        return True

    def build_context_menu(self, gid: str | None = None) -> QMenu:
        gid = gid or self.selected_group_id()
        menu = QMenu(self)
        has_gid = bool(gid)
        c = self._colors
        a_ws = menu.addAction(lucide_icon("external-link", color=c["text"], size=13), "Open in Workspace")
        a_ws.setEnabled(has_gid)
        a_ws.triggered.connect(lambda _c=False, g=gid: self.open_in_workspace_requested.emit(g) if g else None)
        a_wf = menu.addAction(lucide_icon("workflow", color=c["text"], size=13), "Open Workflow")
        a_wf.setEnabled(has_gid)
        a_wf.triggered.connect(lambda _c=False, g=gid: self.open_workflow_requested.emit(g) if g else None)
        menu.addSeparator()
        a_ren = menu.addAction(lucide_icon("pencil", color=c["text"], size=13), "Rename\tF2")
        a_ren.setEnabled(has_gid)
        a_ren.triggered.connect(self.rename_selected)
        a_del = menu.addAction(lucide_icon("trash", color=c["text"], size=13), "Delete\tDel")
        a_del.setEnabled(has_gid)
        a_del.triggered.connect(self.delete_selected)
        return menu

    def _on_context_menu(self, pos: QPoint) -> None:
        item = self.list_widget.itemAt(pos)
        if item is not None:
            self.list_widget.setCurrentItem(item)
        gid = self.selected_group_id()
        if not gid:
            return
        self.build_context_menu(gid).exec(self.list_widget.viewport().mapToGlobal(pos))

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if obj is self.list_widget and event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            key = event.key()
            mods = event.modifiers()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                gid = self.selected_group_id()
                if gid:
                    self.group_selected.emit(gid)
                    return True
            if key == Qt.Key.Key_F2:
                self.rename_selected()
                return True
            if key == Qt.Key.Key_Delete:
                self.delete_selected()
                return True
            if key == Qt.Key.Key_Menu or (key == Qt.Key.Key_F10 and bool(mods & Qt.KeyboardModifier.ShiftModifier)):
                item = self.list_widget.currentItem()
                gid = self.selected_group_id()
                if item is not None and gid:
                    rect = self.list_widget.visualItemRect(item)
                    self.build_context_menu(gid).exec(self.list_widget.viewport().mapToGlobal(rect.bottomLeft()))
                    return True
        return super().eventFilter(obj, event)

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


class _JobProbeBridge(QObject):
    finished = Signal(int, str, str, object)  # (gen, file_id, health_state, QImage | None)


class _JobCardProbeTask(QRunnable):
    """Off-UI-thread file health probe + QImage thumbnail decode (never touches QPixmap)."""

    def __init__(
        self,
        *,
        gen: int,
        file_id: str,
        path_str: str,
        is_net: bool,
        cancel_event: threading.Event,
        bridge: _JobProbeBridge,
        probe_fn,
    ):
        super().__init__()
        self.setAutoDelete(True)
        self._gen = gen
        self._file_id = file_id
        self._path_str = path_str
        self._is_net = is_net
        self._cancel_event = cancel_event
        self._bridge = bridge
        self._probe_fn = probe_fn

    def run(self) -> None:
        if self._cancel_event.is_set():
            return
        state = "missing"
        qimg: QImage | None = None
        try:
            state, qimg = self._probe_fn(self._path_str, self._is_net, self._cancel_event)
        except Exception:
            state = "offline" if self._is_net else "missing"
            qimg = None
        if self._cancel_event.is_set():
            return
        try:
            self._bridge.finished.emit(self._gen, self._file_id, state, qimg)
        except RuntimeError:
            pass


def _default_probe_card_file(
    path_str: str, is_net: bool, cancel_event: threading.Event
) -> tuple[str, QImage | None]:
    if not path_str:
        return "missing", None
    p = Path(path_str)
    try:
        if is_net:
            anchor = p.anchor
            if anchor and not Path(anchor).exists():
                return "offline", None
        if not p.is_file():
            return "missing", None
    except OSError:
        return ("offline" if is_net else "missing"), None
    if cancel_event.is_set():
        return "ok", None
    img = QImage(path_str)
    if not img.isNull():
        img = img.scaled(
            QSize(196, 126),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        return "ok", img
    return "ok", None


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
        self._save_state = "idle"
        self._save_error_msg = ""
        self._drop_active = False
        self._undo_stack: list[dict] = []
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")
        self._load_gen = 0
        self._cancel_event = threading.Event()
        self._probe_fn = _default_probe_card_file
        self._local_timeout_ms = 3000
        self._net_timeout_ms = 6000
        self._net_roots: set[str] | None = None
        self._card_widgets: dict[str, dict] = {}
        self._card_states: dict[str, dict] = {}
        self._probe_timers: dict[str, QTimer] = {}
        self._card_gens: dict[str, int] = {}

        self._check_local_pool = QThreadPool(self)
        self._check_local_pool.setMaxThreadCount(2)
        self._check_net_pool = QThreadPool(self)
        # Allow a manual Retry probe to run even while a previously timed-out SMB call unwinds
        self._check_net_pool.setMaxThreadCount(2)
        self._probe_bridge = _JobProbeBridge(self)
        self._probe_bridge.finished.connect(self._on_probe_finished)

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

        # Header: title row + unclipped wrapping step-progress summary pill directly underneath
        self.kind_badge = QLabel("Select a job or group")
        self.kind_badge.setObjectName("titleLabel")
        self.kind_badge.setWordWrap(True)
        outer.addWidget(self.kind_badge)
        self.progress_pill = QLabel("")
        self.progress_pill.setWordWrap(True)
        self.progress_pill.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.progress_pill.setVisible(False)
        outer.addWidget(self.progress_pill)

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

        # Responsive 2-row metadata grid so inputs never clip in narrow center panes
        meta_grid = QGridLayout()
        meta_grid.setContentsMargins(0, 0, 0, 0)
        meta_grid.setHorizontalSpacing(6)
        meta_grid.setVerticalSpacing(5)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Job / group name")
        self.name_edit.setMinimumWidth(120)
        self.name_edit.textChanged.connect(self._mark_dirty)
        self.brand_edit = QLineEdit()
        self.brand_edit.setPlaceholderText("Client / brand")
        self.brand_edit.setMinimumWidth(100)
        self.brand_edit.textChanged.connect(self._mark_dirty)
        self.status_combo = QComboBox()
        self.status_combo.addItem(status_shape_icon("unlabeled", size=13), "Unlabeled", "unlabeled")
        self.status_combo.addItem(status_shape_icon("in_progress", size=13), "In Progress", "in_progress")
        self.status_combo.addItem(status_shape_icon("done", size=13), "Done", "done")
        self.status_combo.currentIndexChanged.connect(self._mark_dirty)
        self.save_btn = QPushButton("")
        self.save_btn.setObjectName("jbSaveStatusBtn")
        self.save_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.save_btn.setFixedHeight(22)
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._on_save_btn_clicked)
        self.save_label = self.save_btn

        meta_grid.addWidget(QLabel("Name:"), 0, 0)
        meta_grid.addWidget(self.name_edit, 0, 1, 1, 3)
        meta_grid.addWidget(QLabel("Brand:"), 1, 0)
        meta_grid.addWidget(self.brand_edit, 1, 1)
        meta_grid.addWidget(QLabel("Status:"), 1, 2)
        meta_grid.addWidget(self.status_combo, 1, 3)
        meta_grid.addWidget(self.save_btn, 1, 4)
        meta_grid.setColumnStretch(1, 1)
        outer.addLayout(meta_grid)

        # Job-wide note
        outer.addWidget(QLabel("Job / Group Note (covers the whole set):"))
        self.note_edit = QPlainTextEdit()
        self.note_edit.setPlaceholderText("Note for the whole job (revisions, client decisions, production notes)...")
        self.note_edit.setMaximumHeight(76)
        self.note_edit.textChanged.connect(self._mark_dirty)
        outer.addWidget(self.note_edit)

        # Inline Undo banner for file removal
        self.undo_banner = QFrame()
        self.undo_banner.setObjectName("jbUndoBanner")
        ub_lay = QHBoxLayout(self.undo_banner)
        ub_lay.setContentsMargins(8, 4, 6, 4)
        ub_lay.setSpacing(6)
        self.undo_msg_lbl = QLabel("")
        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.undo_btn.setFixedHeight(22)
        self.undo_btn.setToolTip("Restore removed file and its step role (Ctrl+Z)")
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
        outer.addWidget(self.undo_banner)

        # Responsive FlowLayout thumbnails gallery + drag-drop cue
        gal_hdr = QHBoxLayout()
        gal_hdr.addWidget(QLabel("Files in this job / group:"))
        gal_hdr.addStretch()
        self.drop_hint_lbl = QLabel("Drop files to add to job — originals untouched")
        self.drop_hint_lbl.setVisible(False)
        gal_hdr.addWidget(self.drop_hint_lbl)
        outer.addLayout(gal_hdr)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("jbGalleryScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards_container = QWidget()
        self.cards_flow = FlowLayout(self.cards_container, margin=6, h_spacing=10, v_spacing=10)
        self.scroll.setWidget(self.cards_container)
        outer.addWidget(self.scroll, 1)

        for target in (self, self.scroll, self.scroll.viewport(), self.cards_container):
            target.setAcceptDrops(True)
            target.installEventFilter(self)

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
        self.progress_pill.setStyleSheet(
            f"background: {c['chip_bg']}; color: {c['chip_fg']}; border: 1px solid {c['chip_border']}; "
            f"border-radius: 9px; padding: 1px 8px; font-size: 7.5pt; font-weight: 600;"
        )
        self.undo_close_btn.setIcon(lucide_icon("x", color=c["text"], size=12))
        self.undo_banner.setStyleSheet(
            f"QFrame#jbUndoBanner {{ background: {c['chip_bg']}; border: 1px solid {c['chip_border']}; border-radius: 5px; }}"
        )
        self.drop_hint_lbl.setStyleSheet(
            f"color: {c['link_fg']}; font-size: 7.8pt; font-weight: 600;"
        )
        self._apply_drop_visuals(self._drop_active)
        self._apply_save_btn_style()
        for btn in self.cards_container.findChildren(QPushButton):
            ico = btn.property("jbIcon")
            if ico:
                btn.setIcon(lucide_icon(str(ico), color=c["text"], size=13))
        for fid, st in list(self._card_states.items()):
            self._apply_card_health_visuals(fid, st.get("health", "checking"), st.get("pixmap"))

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

    def _stop_all_probes(self) -> None:
        self._load_gen += 1
        self._cancel_event.set()
        for t in list(self._probe_timers.values()):
            t.stop()
            t.deleteLater()
        self._probe_timers.clear()
        self._card_gens.clear()
        self._cancel_event = threading.Event()

    def shutdown(self) -> None:
        """Stop timers, cancel in-flight probes, and wait briefly on worker pools."""
        self._autosave.stop()
        self._load_gen += 1
        self._cancel_event.set()
        for t in list(self._probe_timers.values()):
            t.stop()
            t.deleteLater()
        self._probe_timers.clear()
        self._check_local_pool.clear()
        self._check_net_pool.clear()
        self._check_local_pool.waitForDone(400)
        self._check_net_pool.waitForDone(400)

    def refresh(self) -> None:
        self._stop_all_probes()
        self._clear_cards()
        self._card_widgets.clear()
        self._card_states.clear()
        # Empty-state helper message inside Job Board
        if not self._group_id:
            self.kind_badge.setText("Jobs & Groups")
            self.progress_pill.setVisible(False)
            hint = QLabel(
                "A Job groups all files from one project (design, Dai, Punch, Sheet, confirmed).\n"
                "Click '+ Job' on the left to start one."
            )
            hint.setObjectName("mutedLabel")
            hint.setWordWrap(True)
            self.cards_flow.addWidget(hint)
            self._set_enabled(False)
            return
        g = self.store.get_group(self._group_id)
        if g is None:
            self._group_id = None
            self.kind_badge.setText("Job / group not found")
            self.progress_pill.setVisible(False)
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
            self._save_state = "idle"
            self._save_error_msg = ""
            self._apply_save_btn_style()
            self._set_enabled(True)
        finally:
            self._loading = False

        items = self.store.get_group_items(self._group_id)
        if not items:
            self.progress_pill.setVisible(False)
            empty = QLabel("No files yet — add selected files or browse.")
            empty.setObjectName("mutedLabel")
            self.cards_flow.addWidget(empty)
            return

        if self._net_roots is None:
            try:
                self._net_roots = get_network_drive_roots()
            except Exception:
                self._net_roots = set()

        gen = self._load_gen
        for item in items:
            card = self._build_card(item)
            self.cards_flow.addWidget(card)
            self._start_card_probe(gen, item["entity_id"], str(item.get("resolved_path") or ""))
        self._update_progress_pill()

    def _clear_cards(self) -> None:
        while self.cards_flow.count():
            child = self.cards_flow.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

    def _is_net_path(self, path_str: str) -> bool:
        try:
            import os

            roots = {os.path.normcase(r) for r in (self._net_roots or ())}
            return bool(path_str and is_network_or_unc_path(path_str, roots))
        except Exception:
            return False

    def _start_card_probe(self, gen: int, file_id: str, path_str: str) -> None:
        is_net = self._is_net_path(path_str)
        old_t = self._probe_timers.pop(file_id, None)
        if old_t is not None:
            old_t.stop()
            old_t.deleteLater()
        self._card_gens[file_id] = gen
        st = self._card_states.get(file_id)
        if st is not None:
            st["health"] = "checking"
            st["path"] = path_str
            st["is_net"] = is_net
            st["pixmap"] = None
        self._apply_card_health_visuals(file_id, "checking", None)

        timeout_ms = self._net_timeout_ms if is_net else self._local_timeout_ms
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(timeout_ms)
        timer.timeout.connect(lambda g=gen, f=file_id, n=is_net: self._on_probe_timeout(g, f, n))
        self._probe_timers[file_id] = timer
        timer.start()

        task = _JobCardProbeTask(
            gen=gen,
            file_id=file_id,
            path_str=path_str,
            is_net=is_net,
            cancel_event=self._cancel_event,
            bridge=self._probe_bridge,
            probe_fn=self._probe_fn,
        )
        pool = self._check_net_pool if is_net else self._check_local_pool
        pool.start(task)

    def _retry_card(self, file_id: str) -> None:
        st = self._card_states.get(file_id)
        if not st:
            return
        self._load_gen += 1
        self._start_card_probe(self._load_gen, file_id, str(st.get("path") or ""))
        self._update_progress_pill()

    def _on_probe_timeout(self, gen: int, file_id: str, is_net: bool) -> None:
        if self._card_gens.get(file_id) != gen:
            return
        self._card_gens.pop(file_id, None)
        t = self._probe_timers.pop(file_id, None)
        if t is not None:
            t.deleteLater()
        health = "offline" if is_net else "missing"
        st = self._card_states.get(file_id)
        if st is not None:
            st["health"] = health
            st["pixmap"] = None
        self._apply_card_health_visuals(file_id, health, None)
        self._update_progress_pill()

    def _on_probe_finished(self, gen: int, file_id: str, state: str, qimg_obj: object) -> None:
        if self._card_gens.get(file_id) != gen:
            return
        self._card_gens.pop(file_id, None)
        t = self._probe_timers.pop(file_id, None)
        if t is not None:
            t.stop()
            t.deleteLater()
        pix: QPixmap | None = None
        if state == "ok" and isinstance(qimg_obj, QImage) and not qimg_obj.isNull():
            pix = QPixmap.fromImage(qimg_obj)
        st = self._card_states.get(file_id)
        if st is not None:
            st["health"] = state
            st["pixmap"] = pix
        self._apply_card_health_visuals(file_id, state, pix)
        self._update_progress_pill()

    def _apply_card_health_visuals(self, file_id: str, health: str, pix: QPixmap | None) -> None:
        refs = self._card_widgets.get(file_id)
        if not refs:
            return
        c = self._colors
        thumb: QLabel = refs["thumb"]
        badge: QLabel = refs["badge"]
        retry_btn: QPushButton = refs["retry_btn"]
        path_str = str((self._card_states.get(file_id) or {}).get("path") or "")

        thumb.setStyleSheet(
            f"background: {c['browser_thumb_bg']}; border: 1px solid {c['border_soft']}; border-radius: 5px;"
        )
        if health == "ok":
            badge.setVisible(False)
            retry_btn.setVisible(False)
            if pix is not None and not pix.isNull():
                thumb.setText("")
                thumb.setPixmap(pix)
            else:
                thumb.setText("")
                thumb.setPixmap(lucide_pixmap("file", color=c["muted"], size=36))
            thumb.setToolTip(path_str)
        elif health == "offline":
            thumb.setPixmap(lucide_pixmap("wifi-off", color=c["unsaved_fg"], size=30))
            thumb.setToolTip(f"Offline or unreachable network location:\n{path_str}")
            badge.setText("Offline / unreachable")
            badge.setToolTip(f"Network path could not be reached:\n{path_str}")
            badge.setStyleSheet(
                f"background: {c['chip_bg']}; color: {c['unsaved_fg']}; border: 1px solid {c['border']}; "
                f"border-radius: 4px; padding: 1px 6px; font-size: 7.2pt; font-weight: 600;"
            )
            badge.setVisible(True)
            retry_btn.setVisible(True)
        elif health == "missing":
            thumb.setPixmap(lucide_pixmap("file", color=c["dlg_danger"], size=32))
            thumb.setToolTip(f"File not found on disk:\n{path_str}")
            badge.setText("Missing file")
            badge.setToolTip(f"File missing on disk:\n{path_str}")
            badge.setStyleSheet(
                f"background: {c['dlg_danger_bg']}; color: {c['dlg_danger']}; border: 1px solid {c['dlg_danger_border']}; "
                f"border-radius: 4px; padding: 1px 6px; font-size: 7.2pt; font-weight: 600;"
            )
            badge.setVisible(True)
            retry_btn.setVisible(False)
        else:  # "checking"
            thumb.setPixmap(QPixmap())
            thumb.setText("Checking…")
            thumb.setToolTip(path_str)
            badge.setVisible(False)
            retry_btn.setVisible(False)

    def _update_progress_pill(self) -> None:
        if not self._card_states:
            self.progress_pill.setVisible(False)
            return
        role_counts: dict[str, int] = {}
        missing_n = 0
        offline_n = 0
        for st in self._card_states.values():
            role = str(st.get("step_role") or "")
            if role:
                role_counts[role] = role_counts.get(role, 0) + 1
            h = st.get("health")
            if h == "missing":
                missing_n += 1
            elif h == "offline":
                offline_n += 1
        parts: list[str] = []
        for role_val, role_lbl in JOB_STEP_ROLES:
            if not role_val:
                continue
            cnt = role_counts.get(role_val, 0)
            if cnt > 0:
                short_lbl = role_lbl.split("(")[0].strip()
                parts.append(f"{cnt} {short_lbl}")
        if missing_n > 0:
            parts.append(f"{missing_n} Missing")
        if offline_n > 0:
            parts.append(f"{offline_n} Offline")
        if not parts:
            parts.append(f"{len(self._card_states)} file(s)")
        self.progress_pill.setText("  ·  ".join(parts))
        self.progress_pill.setVisible(True)

    def _build_card(self, item: dict) -> QWidget:
        fid = item["entity_id"]
        path_str = str(item.get("resolved_path") or "")
        card = QFrame()
        card.setObjectName("cardWidget")
        card.setFixedWidth(218)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(5)

        thumb = QLabel("Checking…")
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.setFixedSize(200, 126)
        lay.addWidget(thumb)

        state_row = QHBoxLayout()
        state_row.setContentsMargins(0, 0, 0, 0)
        state_row.setSpacing(4)
        badge = QLabel("")
        badge.setVisible(False)
        retry_btn = QPushButton("Retry")
        retry_btn.setToolTip("Re-check whether this network file is reachable")
        retry_btn.setFixedHeight(20)
        retry_btn.setVisible(False)
        retry_btn.clicked.connect(lambda _c=False, f=fid: self._retry_card(f))
        state_row.addWidget(badge)
        state_row.addStretch()
        state_row.addWidget(retry_btn)
        lay.addLayout(state_row)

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

        self._card_widgets[fid] = {
            "card": card,
            "thumb": thumb,
            "badge": badge,
            "retry_btn": retry_btn,
        }
        self._card_states[fid] = {
            "step_role": str(item.get("step_role") or ""),
            "health": "checking",
            "path": path_str,
            "is_net": False,
            "pixmap": None,
        }
        return card

    def _on_step_changed(self, file_id: str, step_role: str) -> None:
        if not self._group_id:
            return
        self.store.set_group_item_step(self._group_id, file_id, step_role)
        st = self._card_states.get(file_id)
        if st is not None:
            st["step_role"] = step_role
        self._update_progress_pill()
        self.status_message.emit(f"Updated step to '{step_role or 'Unassigned'}'")

    def _apply_drop_visuals(self, active: bool) -> None:
        self._drop_active = active
        c = self._colors
        self.drop_hint_lbl.setVisible(active)
        if active:
            self.scroll.setStyleSheet(
                f"QScrollArea#jbGalleryScroll {{ border: 2px dashed {c['link_fg']}; border-radius: 6px; }}"
            )
        else:
            self.scroll.setStyleSheet("")

    def _can_accept_drop_mime(self, mime) -> bool:
        if not self._group_id or mime is None:
            return False
        return mime.hasFormat(LABELIT_PATHS_MIME) or mime.hasUrls()

    def handle_dropped_paths(self, paths: list[Path]) -> int:
        if not self._group_id or not paths:
            return 0
        file_paths = [p for p in paths if p.exists() and p.is_file()]
        if not file_paths:
            return 0
        added = int(self.store.add_files_to_group(self._group_id, file_paths))
        skipped = max(0, len(file_paths) - added)
        self.refresh()
        self.groups_changed.emit()
        if skipped > 0:
            self.status_message.emit(f"Added {added} file(s) to job/group · {skipped} already in job")
        else:
            self.status_message.emit(f"Added {added} file(s) to job/group")
        return added

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        et = event.type()
        if et == QEvent.Type.DragEnter:
            if self._can_accept_drop_mime(event.mimeData()):
                self._apply_drop_visuals(True)
                event.acceptProposedAction()
                return True
            event.ignore()
            return True
        if et == QEvent.Type.DragMove:
            if self._can_accept_drop_mime(event.mimeData()):
                event.acceptProposedAction()
                return True
            event.ignore()
            return True
        if et == QEvent.Type.DragLeave:
            self._apply_drop_visuals(False)
            return False
        if et == QEvent.Type.Drop:
            self._apply_drop_visuals(False)
            if not self._can_accept_drop_mime(event.mimeData()):
                event.ignore()
                return True
            paths = extract_drop_paths(event.mimeData())
            self.handle_dropped_paths(paths)
            event.acceptProposedAction()
            return True
        return super().eventFilter(obj, event)

    def _remove_file(self, file_id: str) -> None:
        if not self._group_id:
            return
        st = self._card_states.get(file_id) or {}
        step_role = str(st.get("step_role") or "")
        name = Path(str(st.get("path") or "")).name or file_id
        self.store.remove_from_group(self._group_id, "file", file_id)
        self._undo_stack.append(
            {"group_id": self._group_id, "file_id": file_id, "name": name, "step_role": step_role}
        )
        self.undo_msg_lbl.setText(f"Removed '{name}' from job")
        self.undo_banner.setVisible(True)
        self.refresh()
        self.groups_changed.emit()

    def undo_last_removal(self) -> bool:
        if not self._undo_stack:
            return False
        entry = self._undo_stack.pop()
        self.store.add_file_id_to_group(entry["group_id"], entry["file_id"], step_role=entry["step_role"])
        if not self._undo_stack:
            self.undo_banner.setVisible(False)
        else:
            nxt = self._undo_stack[-1]
            self.undo_msg_lbl.setText(f"Removed '{nxt['name']}' from job")
        if self._group_id == entry["group_id"]:
            self.refresh()
        self.groups_changed.emit()
        self.status_message.emit(f"Restored '{entry['name']}'")
        return True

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

    def _apply_save_btn_style(self) -> None:
        c = self._colors
        st = self._save_state
        if st == "error":
            self.save_btn.setText(self._save_error_msg if self._save_error_msg == "Job name cannot be empty" else "Save failed — Retry")
            self.save_btn.setEnabled(True)
            self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.save_btn.setToolTip(f"{self._save_error_msg or 'Save failed'}\nClick to retry.")
            self.save_btn.setStyleSheet(
                f"QPushButton#jbSaveStatusBtn {{ background: {c['dlg_danger_bg']}; color: {c['dlg_danger']}; "
                f"border: 1px solid {c['dlg_danger_border']}; border-radius: 6px; padding: 0 8px; "
                f"font-size: 7.5pt; font-weight: 600; }}"
            )
            if self._save_error_msg == "Job name cannot be empty":
                self.name_edit.setStyleSheet(f"QLineEdit {{ border: 1px solid {c['dlg_danger']}; }}")
            else:
                self.name_edit.setStyleSheet("")
        elif st == "saving":
            self.save_btn.setText("Saving…")
            self.save_btn.setEnabled(False)
            self.save_btn.setCursor(Qt.CursorShape.ArrowCursor)
            self.save_btn.setToolTip("Saving changes…")
            self.save_btn.setStyleSheet(
                f"QPushButton#jbSaveStatusBtn {{ background: transparent; color: {c['unsaved_fg']}; "
                f"border: none; padding: 0 4px; font-size: 7.5pt; font-weight: 600; }}"
            )
            self.name_edit.setStyleSheet("")
        elif st == "saved":
            self.save_btn.setText("✓ Saved")
            self.save_btn.setEnabled(False)
            self.save_btn.setCursor(Qt.CursorShape.ArrowCursor)
            self.save_btn.setToolTip("All changes saved")
            self.save_btn.setStyleSheet(
                f"QPushButton#jbSaveStatusBtn {{ background: transparent; color: {c['saved_fg']}; "
                f"border: none; padding: 0 4px; font-size: 7.5pt; font-weight: 600; }}"
            )
            self.name_edit.setStyleSheet("")
        else:
            self.save_btn.setText("")
            self.save_btn.setEnabled(False)
            self.save_btn.setStyleSheet("QPushButton#jbSaveStatusBtn { background: transparent; border: none; }")
            self.name_edit.setStyleSheet("")

    def _on_save_btn_clicked(self) -> None:
        if self._save_state == "error":
            self.flush_save()

    def _mark_dirty(self) -> None:
        if self._loading or not self._group_id:
            return
        self._dirty = True
        self._save_state = "saving"
        self._save_error_msg = ""
        self._apply_save_btn_style()
        self._autosave.start()

    def flush_save(self) -> bool:
        self._autosave.stop()
        if not self._dirty or not self._group_id:
            return True
        name = self.name_edit.text().strip()
        if not name:
            self._save_state = "error"
            self._save_error_msg = "Job name cannot be empty"
            self._apply_save_btn_style()
            self.status_message.emit("Job name cannot be empty")
            return False
        try:
            self.store.update_group(
                self._group_id,
                name=name,
                client_brand=self.brand_edit.text(),
                status=str(self.status_combo.currentData() or "in_progress"),
                note=self.note_edit.toPlainText(),
            )
            self._dirty = False
            self._save_state = "saved"
            self._save_error_msg = ""
            self._apply_save_btn_style()
            self.groups_changed.emit()
            return True
        except Exception as exc:
            _log.exception("Failed to save job/group %s", self._group_id)
            self._dirty = True
            self._save_state = "error"
            self._save_error_msg = str(exc)
            self._apply_save_btn_style()
            self.status_message.emit(f"Could not save job: {exc}")
            return False
