"""Right-hand preview, labels, tag chips, @-reference note, and multi-select apply-all."""

from __future__ import annotations

import copy
from datetime import datetime
import logging
import os
from pathlib import Path
import threading

from PySide6.QtCore import QEvent, QObject, QPoint, QRunnable, QSize, QStringListModel, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QCursor, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.db.mentions import extract_ref_ids, note_plain_display
from app.db.store import DataStore
from app.services.corel_preview import CorelPreviewService
from app.services.filesystem import format_size, open_in_coreldraw, open_in_default_app
from app.services.thumbnails import ThumbnailService, load_or_generate_thumbnail
from app.services.win_nav import get_network_drive_roots, is_network_or_unc_path
from app.ui.icons import lucide_icon
from app.ui.note_editor import HoverPreviewCard, RichNoteEditor
from app.ui.preview_overlay import InteractivePreviewLabel, LargePreviewOverlay
from app.ui.tag_chips import TagChipsEditor
from app.ui.theme import theme_colors
from app.ui.widgets import CollapsibleSection, forward_wheel_to_scroll_area
from app.ui.workspace_inspector import (
    _ManageTagsDialog,
    _attach_clear_action,
    _ensure_combo_option,
    _make_editable_combo,
)

_log = logging.getLogger(__name__)
_MORE_DETAILS_TITLE = "More details (product, type, tags)"
_MULTI_LOCAL_TIMEOUT_MS = 3000
_MULTI_NET_TIMEOUT_MS = 6000
_PREVIEW_NET_TIMEOUT_MS = 6000


class _InspectorAsyncBridge(QObject):
    """Thread-safe signal bridge for off-UI-thread size and preview probes."""

    multi_size_ready = Signal(int, int, int, int, bool)  # (gen, total_bytes, ok_cnt, skipped_cnt, had_offline)
    preview_probe_ready = Signal(int, str, bool, str, object, object)  # (gen, path_str, ok, err, fmt, png_bytes)


class _MultiSizeTask(QRunnable):
    """Sum file sizes off the UI thread with cancel & per-item error tolerance."""

    def __init__(
        self,
        gen: int,
        paths: list[Path],
        cancel_event: threading.Event,
        net_roots: set[str],
        bridge: _InspectorAsyncBridge,
        partial: dict,
    ):
        super().__init__()
        self._gen = gen
        self._paths = paths
        self._cancel = cancel_event
        self._net_roots = net_roots
        self._bridge = bridge
        self._partial = partial

    def run(self) -> None:
        total_bytes = 0
        ok_cnt = 0
        skipped_cnt = 0
        had_offline = False
        for p in self._paths:
            if self._cancel.is_set():
                return
            is_net = is_network_or_unc_path(str(p), self._net_roots)
            try:
                if p.is_file():
                    sz = int(p.stat().st_size)
                    total_bytes += max(0, sz)
                    ok_cnt += 1
                else:
                    skipped_cnt += 1
                    if is_net:
                        had_offline = True
            except OSError:
                skipped_cnt += 1
                if is_net:
                    had_offline = True
            self._partial["total_bytes"] = total_bytes
            self._partial["ok_cnt"] = ok_cnt
            self._partial["skipped_cnt"] = skipped_cnt
            self._partial["had_offline"] = had_offline
        if self._cancel.is_set():
            return
        try:
            self._bridge.multi_size_ready.emit(self._gen, total_bytes, ok_cnt, skipped_cnt, had_offline)
        except RuntimeError:
            pass


class _PreviewProbeTask(QRunnable):
    """Probe reachability and load thumbnail PNG bytes for a single network path off the UI thread."""

    def __init__(
        self,
        gen: int,
        target: Path,
        cache_dir: Path,
        max_px: int,
        cancel_event: threading.Event,
        bridge: _InspectorAsyncBridge,
    ):
        super().__init__()
        self._gen = gen
        self._target = target
        self._cache_dir = cache_dir
        self._max_px = max_px
        self._cancel = cancel_event
        self._bridge = bridge

    def run(self) -> None:
        if self._cancel.is_set():
            return
        try:
            reachable = self._target.is_file()
        except OSError as exc:
            if self._cancel.is_set():
                return
            try:
                self._bridge.preview_probe_ready.emit(
                    self._gen,
                    str(self._target),
                    False,
                    str(exc) or "Offline / unreachable network path",
                    None,
                    None,
                )
            except RuntimeError:
                pass
            return
        if not reachable:
            if self._cancel.is_set():
                return
            try:
                self._bridge.preview_probe_ready.emit(
                    self._gen,
                    str(self._target),
                    False,
                    "Offline / unreachable network path",
                    None,
                    None,
                )
            except RuntimeError:
                pass
            return
        if self._cancel.is_set():
            return
        fmt: str | None = None
        png_bytes: bytes | None = None
        try:
            fmt, png_bytes = load_or_generate_thumbnail(self._target, self._cache_dir, size=self._max_px)
        except Exception as exc:
            _log.warning("Network preview load failed for %s: %s", self._target, exc)
            if self._cancel.is_set():
                return
            try:
                self._bridge.preview_probe_ready.emit(
                    self._gen,
                    str(self._target),
                    False,
                    "Offline / unreachable network path",
                    None,
                    None,
                )
            except RuntimeError:
                pass
            return
        if self._cancel.is_set():
            return
        try:
            self._bridge.preview_probe_ready.emit(
                self._gen,
                str(self._target),
                True,
                "",
                fmt,
                png_bytes,
            )
        except RuntimeError:
            pass

PRODUCT_SUGGESTIONS = ["", "Notebook", "Catalog", "Calendar", "Journal"]
DESIGN_TYPE_SUGGESTIONS = ["", "Cover", "Banner", "Poster", "Logo"]
PRODUCTION_SUGGESTIONS = ["", "Offset", "Dai", "Punch", "Sheet"]
APPROVAL_SUGGESTIONS = ["", "Draft", "Sent", "Changes asked", "Approved", "Rejected"]


class _RefChipButton(QPushButton):
    """Clickable reference chip with hover thumbnail/note popup."""

    hovered = Signal(str, QPoint)
    unhovered = Signal()

    def __init__(self, text: str, file_id: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.file_id = file_id
        self.setObjectName("refChip")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(self.file_id, QCursor.pos())
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.unhovered.emit()
        super().leaveEvent(event)


class InspectorPane(QWidget):
    """Side panel for single-file labels/@-notes AND multi-select apply-to-all."""

    saved = Signal(str, str, str)  # (abs_path, status, hh:mm:ss)
    save_state_changed = Signal(str, str)  # ("saving" | "saved" | "error", message)
    status_message = Signal(str)
    file_id_changed = Signal(str)  # "" when none/multi
    reference_clicked = Signal(str)  # target file_id
    back_requested = Signal()
    bulk_add_to_job_requested = Signal(list)  # list[Path]
    bulk_updated = Signal(list)  # list[dict]
    save_prompt_requested = Signal()
    screenshot_updated = Signal(str)  # screenshot_id
    preview_height_changed = Signal(int)
    tag_suggestion_delete_requested = Signal(str)

    def __init__(
        self,
        store: DataStore,
        thumbnails: ThumbnailService,
        media_dir: Path | None = None,
        corel_preview: CorelPreviewService | None = None,
        preview_height: int = 195,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.thumbnails = thumbnails
        self.media_dir = media_dir
        self.corel_preview = corel_preview
        self._saved_preview_height = max(110, min(520, int(preview_height or 195)))
        self._preview_status_text = ""

        self._current_file_id: str | None = None
        self._current_path: Path | None = None
        self._current_screenshot_id: str | None = None
        self._multi_paths: list[Path] = []
        self._loading: bool = False
        self._dirty: bool = False
        self._shot_dirty: bool = False
        self._file_save_state: str = "idle"
        self._shot_save_state: str = "idle"
        self._file_save_err: str = ""
        self._shot_save_err: str = ""
        self._eff_theme: str = "dark"
        self._colors: dict[str, str] = dict(theme_colors("dark"))
        self._undo_stack: list[dict] = []  # snapshots of single-file label state
        self._last_snapshot: dict | None = None
        self._shutting_down: bool = False
        self._net_roots: set[str] = {os.path.normcase(r) for r in get_network_drive_roots()}
        self._offline_target: Path | None = None
        self._multi_gen: int = 0
        self._multi_cancel: threading.Event = threading.Event()
        self._multi_partial: dict = {}
        self._multi_total_count: int = 0
        self._multi_local_timeout_ms: int = _MULTI_LOCAL_TIMEOUT_MS
        self._multi_net_timeout_ms: int = _MULTI_NET_TIMEOUT_MS
        self._preview_gen: int = 0
        self._preview_cancel: threading.Event = threading.Event()
        self._preview_target: Path | None = None
        self._preview_net_timeout_ms: int = _PREVIEW_NET_TIMEOUT_MS
        self._preview_is_offline: bool = False

        self._async_bridge = _InspectorAsyncBridge(self)
        self._async_bridge.multi_size_ready.connect(
            self._on_multi_size_ready, Qt.ConnectionType.QueuedConnection
        )
        self._async_bridge.preview_probe_ready.connect(
            self._on_preview_probe_ready, Qt.ConnectionType.QueuedConnection
        )
        self._multi_pool = QThreadPool(self)
        self._multi_pool.setMaxThreadCount(2)
        self._preview_pool = QThreadPool(self)
        self._preview_pool.setMaxThreadCount(2)

        self._multi_timeout_timer = QTimer(self)
        self._multi_timeout_timer.setSingleShot(True)
        self._multi_timeout_timer.timeout.connect(self._on_multi_size_timeout)
        self._preview_timeout_timer = QTimer(self)
        self._preview_timeout_timer.setSingleShot(True)
        self._preview_timeout_timer.timeout.connect(self._on_preview_probe_timeout)

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(500)
        self._autosave_timer.timeout.connect(self.flush_save)

        self._chip_hover = HoverPreviewCard(self)
        self._large_overlay = LargePreviewOverlay(self)
        self._custom_widgets: dict[str, tuple[str, QWidget]] = {}
        self._builtin_label_widgets: dict[str, QLabel] = {}
        self._builtin_field_widgets: dict[str, QWidget] = {}
        if self.corel_preview is not None:
            self.corel_preview.preview_ready.connect(self._on_corel_preview_ready)
            self.corel_preview.preview_status.connect(self._on_corel_preview_status)
        self._build_ui()
        self.apply_theme("dark")
        self._set_enabled_fields(False)

    def get_preview_height(self) -> int:
        if hasattr(self, "preview_box") and self.preview_box.height() >= 90:
            self._saved_preview_height = self.preview_box.height()
        return self._saved_preview_height

    def set_preview_height(self, height: int) -> None:
        h = max(110, min(520, int(height or 195)))
        self._saved_preview_height = h
        if hasattr(self, "preview_splitter"):
            total = max(self.preview_splitter.height(), h + 260)
            self.preview_splitter.setSizes([h, max(200, total - h)])

    def set_store(self, store: DataStore) -> None:
        self.store = store
        self.note_edit.set_store(store)
        self.shot_note_edit.set_store(store)
        self.refresh_tag_suggestions()

    def set_link_color(self, hex_color: str) -> None:
        self.note_edit.set_link_color(hex_color)
        self.shot_note_edit.set_link_color(hex_color)

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        st = widget.style()
        if st is not None:
            st.unpolish(widget)
            st.polish(widget)
        widget.update()

    def _close_all_popups(self) -> None:
        for editor in (getattr(self, "note_edit", None), getattr(self, "shot_note_edit", None)):
            if editor is not None:
                editor.close_popups()
        hover = getattr(self, "_chip_hover", None)
        if hover is not None:
            hover.hide()

    def _make_save_pill(self, kind: str) -> QPushButton:
        btn = QPushButton("")
        btn.setObjectName("statusSaved")
        btn.setFlat(True)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.ArrowCursor)
        btn.clicked.connect(lambda _c=False, k=kind: self._on_save_pill_clicked(k))
        return btn

    def _apply_save_pill_style(self, btn: QPushButton, state: str, text: str, err: str = "") -> None:
        c = self._colors
        if state == "error":
            obj_name = "statusError"
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            tip = f"Save failed: {err}\nClick to retry." if err else "Save failed. Click to retry."
            btn.setToolTip(tip)
            btn.setStyleSheet(
                f"QPushButton {{ text-align: left; background-color: {c['dlg_danger_bg']}; "
                f"color: {c['dlg_danger']}; border: 1px solid {c['dlg_danger_border']}; "
                f"border-radius: 4px; padding: 2px 6px; font-size: 8.5pt; font-weight: 600; }}"
                f"QPushButton:hover {{ background-color: {c['dlg_danger_hover']}; color: #FFFFFF; "
                f"border-color: {c['dlg_danger_hover']}; }}"
            )
        elif state == "saving":
            obj_name = "statusUnsaved"
            btn.setCursor(Qt.CursorShape.ArrowCursor)
            btn.setToolTip("Saving changes…")
            btn.setStyleSheet(
                f"QPushButton {{ text-align: left; background: transparent; "
                f"color: {c['unsaved_fg']}; border: none; padding: 1px 0px; font-size: 8.5pt; }}"
            )
        else:
            obj_name = "statusSaved"
            btn.setCursor(Qt.CursorShape.ArrowCursor)
            btn.setToolTip("Changes are saved automatically." if text else "")
            btn.setStyleSheet(
                f"QPushButton {{ text-align: left; background: transparent; "
                f"color: {c['saved_fg']}; border: none; padding: 1px 0px; font-size: 8.5pt; }}"
            )
        btn.setObjectName(obj_name)
        btn.setText(text)
        self._repolish(btn)

    def _set_file_save_state(
        self, state: str, text: str, err: str = "", *, emit_signal: bool = True
    ) -> None:
        self._file_save_state = state
        self._file_save_err = err
        self._apply_save_pill_style(self.save_state_label, state, text, err)
        if emit_signal:
            self.save_state_changed.emit(state, err or text)

    def _set_shot_save_state(
        self, state: str, text: str, err: str = "", *, emit_signal: bool = True
    ) -> None:
        self._shot_save_state = state
        self._shot_save_err = err
        self._apply_save_pill_style(self.shot_saved_label, state, text, err)
        if emit_signal:
            self.save_state_changed.emit(state, err or text)

    def _on_save_pill_clicked(self, kind: str) -> None:
        if kind == "shot":
            if self._shot_save_state == "error" or self._shot_dirty:
                self.flush_save()
        else:
            if self._file_save_state == "error" or self._dirty:
                self.flush_save()

    def shutdown(self) -> None:
        """Stop timers, cancel in-flight size/preview probes, close popups, and wait briefly on pools."""
        self._shutting_down = True
        self._autosave_timer.stop()
        self._multi_timeout_timer.stop()
        self._preview_timeout_timer.stop()
        self._multi_gen += 1
        self._preview_gen += 1
        self._multi_cancel.set()
        self._preview_cancel.set()
        self._close_all_popups()
        if hasattr(self, "_large_overlay"):
            self._large_overlay.close_overlay()
        self._multi_pool.waitForDone(400)
        self._preview_pool.waitForDone(400)

    def _apply_preview_hint_style(self, *, offline: bool = False) -> None:
        c = self._colors
        if not hasattr(self, "preview_hint_label"):
            return
        if offline:
            self.preview_hint_label.setStyleSheet(
                f"font-size: 7.5pt; font-weight: 600; color: {c['dlg_warn_fg']}; "
                f"background-color: {c['dlg_warn_bg']}; border: 1px solid {c['dlg_warn_border']}; "
                "border-radius: 4px; padding: 2px 6px;"
            )
        else:
            self.preview_hint_label.setStyleSheet(
                f"font-size: 7.5pt; color: {c['muted']}; background: transparent; border: none; padding: 0px;"
            )

    def _apply_preview_retry_style(self) -> None:
        c = self._colors
        if not hasattr(self, "preview_retry_btn"):
            return
        self.preview_retry_btn.setIcon(lucide_icon("rotate-cw", color=c["dlg_warn_fg"], size=12))
        self.preview_retry_btn.setStyleSheet(
            f"QPushButton {{ font-size: 7.5pt; font-weight: 600; color: {c['dlg_warn_fg']}; "
            f"background-color: {c['dlg_warn_bg']}; border: 1px solid {c['dlg_warn_border']}; "
            "border-radius: 4px; padding: 2px 8px; }"
            f"QPushButton:hover {{ background-color: {c['hover_bg']}; color: {c['text_strong']}; }}"
        )

    def apply_theme(self, eff: str) -> None:
        self._eff_theme = "light" if eff == "light" else "dark"
        self._colors = dict(theme_colors(self._eff_theme))
        c = self._colors
        self.set_link_color(c["link_fg"])
        self.open_corel_btn.setIcon(lucide_icon("external-link", color=c["text"], size=14))
        self.open_default_btn.setIcon(lucide_icon("file", color=c["text"], size=14))
        self.save_prompt_btn.setIcon(lucide_icon("save", color="#FFFFFF", size=16))
        if hasattr(self, "footer"):
            self.footer.setStyleSheet(f"border-top: 1px solid {c['border']};")
        if hasattr(self, "more_details"):
            self.more_details.toggle_btn.setStyleSheet(
                f"QToolButton {{ background: transparent; border: none; color: {c['text']}; "
                f"font-weight: 600; padding: 3px 2px; }}"
                f"QToolButton:hover {{ background: {c['hover_bg']}; border-radius: 4px; }}"
            )
        if hasattr(self, "status_clear_btn"):
            self.status_clear_btn.setIcon(lucide_icon("x", color=c["muted"], size=12))
            self.status_clear_btn.setStyleSheet(
                "QToolButton { background: transparent; border: none; border-radius: 3px; "
                "min-width: 22px; max-width: 22px; min-height: 22px; max-height: 22px; padding: 0px; }"
                f"QToolButton:hover {{ background: {c['hover_bg']}; }}"
            )
        if hasattr(self, "client_clear_action"):
            self.client_clear_action.setIcon(lucide_icon("x", color=c["muted"], size=12))
        for combo in (
            getattr(self, "product_combo", None),
            getattr(self, "design_type_combo", None),
            getattr(self, "prod_type_combo", None),
            getattr(self, "approval_combo", None),
        ):
            if combo is not None and combo.lineEdit() is not None:
                for act in combo.lineEdit().actions():
                    if act.toolTip() == "Clear value":
                        act.setIcon(lucide_icon("x", color=c["muted"], size=12))
        if hasattr(self, "manage_tags_btn"):
            self.manage_tags_btn.setStyleSheet(
                f"QPushButton {{ background: transparent; border: none; color: {c['link_fg']}; "
                "font-size: 7.2pt; font-weight: 600; padding: 0px 2px; min-height: 16px; }"
                f"QPushButton:hover {{ color: {c['text_strong']}; text-decoration: underline; }}"
            )
        if hasattr(self, "note_char_count"):
            self.note_char_count.setStyleSheet(
                f"font-size: 7.2pt; color: {c['muted']}; padding-right: 2px;"
            )
        if hasattr(self, "multi_status_label"):
            self.multi_status_label.setStyleSheet(
                f"font-size: 7.5pt; color: {c['dlg_warn_fg']};"
            )
        self._apply_preview_hint_style(offline=self._preview_is_offline)
        self._apply_preview_retry_style()
        if hasattr(self, "tags_edit"):
            self.tags_edit._rebuild_chips()
        for ftype, cw in self._custom_widgets.values():
            if ftype == "tags" and isinstance(cw, TagChipsEditor):
                cw._rebuild_chips()
            elif ftype == "dropdown" and isinstance(cw, QComboBox) and cw.lineEdit() is not None:
                for act in cw.lineEdit().actions():
                    if act.toolTip() == "Clear value":
                        act.setIcon(lucide_icon("x", color=c["muted"], size=12))
            elif ftype == "multi_select":
                for tb in cw.findChildren(QToolButton):
                    tb.setIcon(lucide_icon("plus", color=c["text"], size=13))
        if hasattr(self, "save_state_label"):
            self._apply_save_pill_style(
                self.save_state_label,
                self._file_save_state,
                self.save_state_label.text(),
                self._file_save_err,
            )
        if hasattr(self, "shot_saved_label"):
            self._apply_save_pill_style(
                self.shot_saved_label,
                self._shot_save_state,
                self.shot_saved_label.text(),
                self._shot_save_err,
            )
        if hasattr(self, "_large_overlay"):
            self._large_overlay.apply_theme(self._eff_theme, c)

    def set_back_enabled(self, enabled: bool) -> None:
        self.back_ref_btn.setVisible(enabled)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)

        # Page 0: Single-file inspector (vertical splitter: resizable preview top, form bottom)
        single_page = QWidget()
        sp_lay = QVBoxLayout(single_page)
        sp_lay.setContentsMargins(6, 4, 6, 4)
        sp_lay.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setSpacing(3)
        self.file_title = QLabel("Select a file")
        self.file_title.setObjectName("titleLabel")
        self.file_title.setWordWrap(True)
        self.open_corel_btn = QPushButton()
        self.open_corel_btn.setObjectName("iconBtn")
        self.open_corel_btn.setIcon(lucide_icon("external-link", size=14))
        self.open_corel_btn.setFixedSize(26, 26)
        self.open_corel_btn.setToolTip("Open in CorelDRAW")
        self.open_corel_btn.clicked.connect(self._open_corel)
        self.open_default_btn = QPushButton()
        self.open_default_btn.setObjectName("iconBtn")
        self.open_default_btn.setIcon(lucide_icon("file", size=14))
        self.open_default_btn.setFixedSize(26, 26)
        self.open_default_btn.setToolTip("Open in Default App")
        self.open_default_btn.clicked.connect(self._open_default)
        self.back_ref_btn = QPushButton("← Back")
        self.back_ref_btn.setToolTip("Return to the previous file")
        self.back_ref_btn.setVisible(False)
        self.back_ref_btn.clicked.connect(self.back_requested.emit)
        title_row.addWidget(self.file_title, 1)
        title_row.addWidget(self.open_corel_btn)
        title_row.addWidget(self.open_default_btn)
        title_row.addWidget(self.back_ref_btn)
        sp_lay.addLayout(title_row)

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("mutedLabel")
        self.meta_label.setWordWrap(True)
        sp_lay.addWidget(self.meta_label)

        self.preview_splitter = QSplitter(Qt.Orientation.Vertical)
        self.preview_splitter.setChildrenCollapsible(False)
        self.preview_splitter.splitterMoved.connect(self._on_preview_splitter_moved)

        self.preview_box = QWidget()
        pb_lay = QVBoxLayout(self.preview_box)
        pb_lay.setContentsMargins(0, 0, 0, 2)
        pb_lay.setSpacing(2)
        self.preview_label = InteractivePreviewLabel("Select a file to preview and label.")
        self.preview_label.setObjectName("previewFrame")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setWordWrap(True)
        self.preview_label.setMinimumHeight(90)
        self.preview_label.open_large_requested.connect(self._open_large_preview)
        self.preview_label.hold_started.connect(self._open_large_preview)
        self.preview_label.hold_ended.connect(self._large_overlay.close_overlay)
        pb_lay.addWidget(self.preview_label, 1)

        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(0, 0, 0, 0)
        hint_row.setSpacing(4)
        self.preview_hint_label = QLabel("")
        self.preview_hint_label.setObjectName("mutedLabel")
        self.preview_hint_label.setStyleSheet("font-size: 7.5pt;")
        self.preview_hint_label.setWordWrap(True)
        self.preview_hint_label.setVisible(False)
        hint_row.addWidget(self.preview_hint_label, 1)
        self.preview_retry_btn = QPushButton("Retry")
        self.preview_retry_btn.setObjectName("previewRetryBtn")
        self.preview_retry_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_retry_btn.setToolTip("Retry loading this network file")
        self.preview_retry_btn.setVisible(False)
        self.preview_retry_btn.clicked.connect(self.retry_offline_preview)
        hint_row.addWidget(self.preview_retry_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        pb_lay.addLayout(hint_row)
        self.preview_splitter.addWidget(self.preview_box)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 2, 0, 4)
        layout.setSpacing(5)

        group = QGroupBox("Label")
        form_wrap = QVBoxLayout(group)
        form_wrap.setSpacing(4)
        common_form = QFormLayout()
        common_form.setSpacing(4)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(4)
        self.status_combo = QComboBox()
        self.status_combo.setToolTip("Track your progress on this file")
        self.status_combo.currentIndexChanged.connect(self._on_status_combo_changed)
        status_row.addWidget(self.status_combo, 1)
        self.status_clear_btn = QToolButton()
        self.status_clear_btn.setObjectName("statusClearBtn")
        self.status_clear_btn.setIcon(lucide_icon("x", color="#9E9E9E", size=12))
        self.status_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.status_clear_btn.setFixedSize(22, 22)
        self.status_clear_btn.setToolTip("Reset status to Unlabeled")
        self.status_clear_btn.setAccessibleName("Reset status to Unlabeled")
        self.status_clear_btn.setVisible(False)
        self.status_clear_btn.clicked.connect(self.reset_status)
        status_row.addWidget(self.status_clear_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._status_lbl = QLabel("Status:")
        common_form.addRow(self._status_lbl, status_row)

        self.client_edit = QLineEdit()
        self.client_edit.setPlaceholderText("e.g. Client / brand name")
        self.client_clear_action = _attach_clear_action(self.client_edit, self.client_edit.clear)
        self.client_edit.textChanged.connect(self._mark_dirty)
        self._client_lbl = QLabel("Client / Brand:")
        common_form.addRow(self._client_lbl, self.client_edit)

        self._common_form = common_form
        form_wrap.addLayout(common_form)

        # Dynamic custom fields placed in the primary Label panel
        self._custom_main_form = QFormLayout()
        self._custom_main_form.setSpacing(4)
        form_wrap.addLayout(self._custom_main_form)

        note_hdr_row = QHBoxLayout()
        note_hdr_row.setContentsMargins(0, 2, 0, 0)
        note_hdr_row.setSpacing(4)
        self._note_hdr = QLabel("Note (type @ to link):")
        self._note_hdr.setStyleSheet("font-weight: 600;")
        note_hdr_row.addWidget(self._note_hdr)
        note_hdr_row.addStretch(1)
        self.note_char_count = QLabel("")
        self.note_char_count.setObjectName("mutedLabel")
        self.note_char_count.setStyleSheet("font-size: 7.2pt; padding-right: 2px;")
        self.note_char_count.setVisible(False)
        note_hdr_row.addWidget(self.note_char_count)
        form_wrap.addLayout(note_hdr_row)

        self.note_edit = RichNoteEditor(self.store, self.thumbnails)
        self.note_edit.setMinimumHeight(105)
        self.note_edit.note_changed.connect(self._on_note_changed)
        self.note_edit.reference_clicked.connect(self.reference_clicked.emit)
        self.note_edit.copy_note_requested.connect(
            lambda _fid: self.status_message.emit("Copied referenced note to clipboard")
        )
        form_wrap.addWidget(self.note_edit)

        # Referenced files strip (quick click & copy note)
        self.refs_container = QWidget()
        self.refs_layout = QVBoxLayout(self.refs_container)
        self.refs_layout.setContentsMargins(0, 2, 0, 0)
        self.refs_layout.setSpacing(3)
        form_wrap.addWidget(self.refs_container)

        # Collapsible advanced details (keeps common screen calm for beginners)
        self.more_details = CollapsibleSection(_MORE_DETAILS_TITLE, expanded=False)
        self.more_details.toggled.connect(lambda _exp: self.update_more_details_summary())
        adv_form = QFormLayout()
        adv_form.setSpacing(6)
        self._adv_form = adv_form

        self.product_combo = self._editable_combo(PRODUCT_SUGGESTIONS, "e.g. Notebook", field_key="product")
        self._product_lbl = QLabel("Product:")
        adv_form.addRow(self._product_lbl, self.product_combo)

        self.design_type_combo = self._editable_combo(DESIGN_TYPE_SUGGESTIONS, "e.g. Cover", field_key="design_type")
        self._design_type_lbl = QLabel("Design Type:")
        adv_form.addRow(self._design_type_lbl, self.design_type_combo)

        self.prod_type_combo = self._editable_combo(PRODUCTION_SUGGESTIONS, "e.g. Offset", field_key="production_type")
        self._prod_type_lbl = QLabel("Production:")
        adv_form.addRow(self._prod_type_lbl, self.prod_type_combo)

        self.approval_combo = self._editable_combo(APPROVAL_SUGGESTIONS, "e.g. Draft", field_key="approval_status")
        self._approval_lbl = QLabel("Approval:")
        adv_form.addRow(self._approval_lbl, self.approval_combo)

        # Clickable reusable tags chips + input + suggestions + Manage Tags…
        self._tags_wrap = QWidget()
        tags_wrap_lay = QVBoxLayout(self._tags_wrap)
        tags_wrap_lay.setContentsMargins(0, 0, 0, 0)
        tags_wrap_lay.setSpacing(2)
        manage_row = QHBoxLayout()
        manage_row.setContentsMargins(0, 0, 0, 0)
        manage_row.addStretch(1)
        self.manage_tags_btn = QPushButton("Manage Tags…")
        self.manage_tags_btn.setObjectName("manageTagsBtn")
        self.manage_tags_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.manage_tags_btn.setToolTip("Review tag usage counts and hide or delete junk suggestions")
        self.manage_tags_btn.clicked.connect(self.open_manage_tags_dialog)
        manage_row.addWidget(self.manage_tags_btn)
        tags_wrap_lay.addLayout(manage_row)

        self.tags_edit = TagChipsEditor("e.g. minimal, foil")
        self.tags_edit.tags_changed.connect(self._on_tags_changed)
        self.tags_edit.suggestion_deleted.connect(self.tag_suggestion_delete_requested.emit)
        self.tags_edit.manage_tags_requested.connect(self.open_manage_tags_dialog)
        tags_wrap_lay.addWidget(self.tags_edit)

        self._tags_lbl = QLabel("Style Tags:")
        adv_form.addRow(self._tags_lbl, self._tags_wrap)

        self.more_details.content_layout.addLayout(adv_form)

        # Dynamic custom fields placed under 'More details'
        self._custom_adv_form = QFormLayout()
        self._custom_adv_form.setSpacing(4)
        self.more_details.content_layout.addLayout(self._custom_adv_form)

        self._builtin_label_widgets = {
            "client_brand": self._client_lbl,
            "note": self._note_hdr,
            "product": self._product_lbl,
            "design_type": self._design_type_lbl,
            "production_type": self._prod_type_lbl,
            "approval_status": self._approval_lbl,
            "style_tags_raw": self._tags_lbl,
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
        self.reload_field_schema(reload_current=False)

        form_wrap.addWidget(self.more_details)

        self.save_state_label = self._make_save_pill("file")
        form_wrap.addWidget(self.save_state_label)

        layout.addWidget(group)
        layout.addStretch(1)
        scroll.setWidget(body)
        self.preview_splitter.addWidget(scroll)
        self.preview_splitter.setStretchFactor(0, 0)
        self.preview_splitter.setStretchFactor(1, 1)
        self.preview_splitter.setSizes([self._saved_preview_height, 420])
        sp_lay.addWidget(self.preview_splitter, 1)
        self.stack.addWidget(single_page)

        # Page 1: Multi-select apply-to-all panel
        self.stack.addWidget(self._build_multi_page())
        # Page 2: Workspace screenshot editor
        self.stack.addWidget(self._build_screenshot_page())

        # Anchored bottom footer holding the SINGLE blue Save Prompt button
        self.footer = QWidget()
        fl = QVBoxLayout(self.footer)
        fl.setContentsMargins(6, 5, 6, 6)
        fl.setSpacing(3)
        self.save_prompt_btn = QPushButton("Save Prompt")
        self.save_prompt_btn.setIcon(lucide_icon("save", color="#FFFFFF", size=16))
        self.save_prompt_btn.setObjectName("savePromptBtn")
        self.save_prompt_btn.setToolTip(
            "Save the current Workspace as output/<date>_<workspace>/prompt.md + images/ (Ctrl+S)"
        )
        self.save_prompt_btn.clicked.connect(self.save_prompt_requested.emit)
        fl.addWidget(self.save_prompt_btn)
        outer.addWidget(self.footer)

        self.refresh_tag_suggestions()
        self.update_more_details_summary()
        self._install_input_filters()
        self._apply_tab_order()

    def _build_screenshot_page(self) -> QWidget:
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        hdr = QLabel("WORKSPACE SCREENSHOT")
        hdr.setObjectName("sectionHdr")
        lay.addWidget(hdr)

        self.shot_preview = QLabel()
        self.shot_preview.setObjectName("previewFrame")
        self.shot_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.shot_preview.setMinimumHeight(180)
        self.shot_preview.setMaximumHeight(240)
        lay.addWidget(self.shot_preview)

        lay.addWidget(QLabel("Title:"))
        self.shot_title_edit = QLineEdit()
        self.shot_title_edit.setPlaceholderText("e.g. Foil clearance close-up")
        self.shot_title_edit.textChanged.connect(self._mark_shot_dirty)
        lay.addWidget(self.shot_title_edit)

        lay.addWidget(QLabel("Note for this screenshot:"))
        self.shot_note_edit = RichNoteEditor(self.store, self.thumbnails)
        self.shot_note_edit.setMinimumHeight(150)
        self.shot_note_edit.note_changed.connect(self._mark_shot_dirty)
        lay.addWidget(self.shot_note_edit, 1)

        self.shot_saved_label = self._make_save_pill("shot")
        self.shot_saved_label.setText("Saved automatically")
        lay.addWidget(self.shot_saved_label)

        draw_hint = QLabel("Double-click to edit marks")
        draw_hint.setObjectName("mutedLabel")
        draw_hint.setStyleSheet("font-size: 8pt;")
        lay.addWidget(draw_hint)

        lay.addStretch(1)
        page.setWidget(body)
        return page

    def show_workspace_screenshot(self, screenshot_id: str) -> None:
        self.flush_save()
        self._close_all_popups()
        srec = self.store.get_workspace_screenshot(screenshot_id)
        if srec is None:
            return
        self._loading = True
        self._current_file_id = None
        self._current_path = None
        self._multi_paths = []
        self._current_screenshot_id = screenshot_id
        self._shot_dirty = False
        try:
            self.shot_title_edit.setText(srec.get("title") or "")
            self.shot_note_edit.set_current_file_id(screenshot_id)
            self.shot_note_edit.set_canonical_note(srec.get("note") or "")
            if self.media_dir:
                img_path = self.media_dir / Path(*srec["image_relpath"].split("/"))
                if img_path.is_file():
                    from PySide6.QtGui import QPixmap

                    pix = QPixmap(str(img_path)).scaled(
                        QSize(340, 225),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    self.shot_preview.setPixmap(pix)
                else:
                    self.shot_preview.setText("Image missing")
            self._set_shot_save_state("idle", "Saved automatically", emit_signal=False)
            self.stack.setCurrentIndex(2)
            self.file_id_changed.emit("")
        finally:
            self._loading = False

    def _mark_shot_dirty(self) -> None:
        if self._loading or not self._current_screenshot_id:
            return
        self._shot_dirty = True
        self._set_shot_save_state("saving", "Saving…")
        self._autosave_timer.start()

    def _build_multi_page(self) -> QWidget:
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        self.multi_title = QLabel("0 files selected")
        self.multi_title.setObjectName("titleLabel")
        self.multi_meta = QLabel("")
        self.multi_meta.setObjectName("mutedLabel")
        lay.addWidget(self.multi_title)
        lay.addWidget(self.multi_meta)

        add_job_btn = QPushButton("+ Add Selected Files to Job / Group")
        add_job_btn.setObjectName("corelBtn")
        add_job_btn.clicked.connect(lambda: self.bulk_add_to_job_requested.emit(list(self._multi_paths)))
        lay.addWidget(add_job_btn)

        box = QGroupBox("Apply to All Selected")
        bl = QVBoxLayout(box)
        hint = QLabel("Overwrite checked:")
        hint.setObjectName("mutedLabel")
        bl.addWidget(hint)

        self.m_status_chk = QCheckBox("Status:")
        self.m_status_combo = QComboBox()
        self.m_status_combo.addItem("Unlabeled", "unlabeled")
        self.m_status_combo.addItem("In Progress", "in_progress")
        self.m_status_combo.addItem("Done", "done")

        self.m_brand_chk = QCheckBox("Client / Brand:")
        self.m_brand_edit = QLineEdit()

        self.m_product_chk = QCheckBox("Product:")
        self.m_product_combo = QComboBox()
        self.m_product_combo.setEditable(True)
        self.m_product_combo.addItems(PRODUCT_SUGGESTIONS)

        self.m_design_chk = QCheckBox("Design Type:")
        self.m_design_combo = QComboBox()
        self.m_design_combo.setEditable(True)
        self.m_design_combo.addItems(DESIGN_TYPE_SUGGESTIONS)

        self.m_prod_chk = QCheckBox("Production:")
        self.m_prod_combo = QComboBox()
        self.m_prod_combo.setEditable(True)
        self.m_prod_combo.addItems(PRODUCTION_SUGGESTIONS)

        self.m_approval_chk = QCheckBox("Approval:")
        self.m_approval_combo = QComboBox()
        self.m_approval_combo.setEditable(True)
        self.m_approval_combo.addItems(APPROVAL_SUGGESTIONS)

        self.m_add_tags_chk = QCheckBox("Add tags:")
        self.m_add_tags_edit = QLineEdit()
        self.m_add_tags_edit.setPlaceholderText("comma-separated")

        self.m_rem_tags_chk = QCheckBox("Remove tags:")
        self.m_rem_tags_edit = QLineEdit()
        self.m_rem_tags_edit.setPlaceholderText("comma-separated")

        self.m_note_chk = QCheckBox("Append note:")
        self.m_note_edit = QPlainTextEdit()
        self.m_note_edit.setMaximumHeight(85)

        pairs = [
            (self.m_status_chk, self.m_status_combo),
            (self.m_brand_chk, self.m_brand_edit),
            (self.m_product_chk, self.m_product_combo),
            (self.m_design_chk, self.m_design_combo),
            (self.m_prod_chk, self.m_prod_combo),
            (self.m_approval_chk, self.m_approval_combo),
            (self.m_add_tags_chk, self.m_add_tags_edit),
            (self.m_rem_tags_chk, self.m_rem_tags_edit),
        ]
        form = QFormLayout()
        for chk, widget in pairs:
            form.addRow(chk, widget)
        bl.addLayout(form)
        bl.addWidget(self.m_note_chk)
        bl.addWidget(self.m_note_edit)

        self.apply_multi_btn = QPushButton("Apply")
        self.apply_multi_btn.setIcon(lucide_icon("check", size=14))
        self.apply_multi_btn.setToolTip("Apply checked fields to all selected files")
        self.apply_multi_btn.setObjectName("primaryBtn")
        self.apply_multi_btn.clicked.connect(self._apply_multi)
        bl.addWidget(self.apply_multi_btn)

        self.multi_status_label = QLabel("")
        self.multi_status_label.setObjectName("multiStatusLabel")
        self.multi_status_label.setWordWrap(True)
        self.multi_status_label.setVisible(False)
        bl.addWidget(self.multi_status_label)

        for chk, _w in pairs:
            chk.toggled.connect(lambda _c=False: self.multi_status_label.setVisible(False))
        self.m_note_chk.toggled.connect(lambda _c=False: self.multi_status_label.setVisible(False))

        lay.addWidget(box)
        lay.addStretch(1)
        page.setWidget(body)
        return page

    def _apply_multi(self) -> None:
        if not self._multi_paths:
            return
        kwargs: dict = {}
        if self.m_status_chk.isChecked():
            kwargs["status"] = str(self.m_status_combo.currentData())
        if self.m_brand_chk.isChecked():
            kwargs["client_brand"] = self.m_brand_edit.text()
        if self.m_product_chk.isChecked():
            kwargs["product"] = self.m_product_combo.currentText()
        if self.m_design_chk.isChecked():
            kwargs["design_type"] = self.m_design_combo.currentText()
        if self.m_prod_chk.isChecked():
            kwargs["production_type"] = self.m_prod_combo.currentText()
        if self.m_approval_chk.isChecked():
            kwargs["approval_status"] = self.m_approval_combo.currentText()
        if self.m_add_tags_chk.isChecked():
            kwargs["add_tags"] = self.store.parse_tags(self.m_add_tags_edit.text())
        if self.m_rem_tags_chk.isChecked():
            kwargs["remove_tags"] = self.store.parse_tags(self.m_rem_tags_edit.text())
        if self.m_note_chk.isChecked():
            kwargs["append_note"] = self.m_note_edit.toPlainText()

        if not kwargs:
            msg = "Choose at least one field to apply"
            self.multi_status_label.setText(msg)
            self.multi_status_label.setVisible(True)
            self.status_message.emit(msg)
            return

        self.multi_status_label.setVisible(False)
        updated = self.store.apply_labels_to_many(self._multi_paths, **kwargs)
        self.refresh_tag_suggestions()
        self.bulk_updated.emit(updated)
        self.status_message.emit(f"Applied changes to {len(updated)} file(s)")

    def _editable_combo(
        self,
        items: list[str],
        placeholder: str = "",
        *,
        field_key: str = "",
    ) -> QComboBox:
        combo = _make_editable_combo(placeholder)
        combo.addItems(items)
        if field_key:
            self._wire_editable_combo(field_key, combo)
        else:
            combo.currentTextChanged.connect(self._on_field_changed)
        return combo

    def _wire_editable_combo(self, field_key: str, combo: QComboBox) -> None:
        combo.currentTextChanged.connect(self._on_field_changed)
        combo.activated.connect(lambda _idx, fk=field_key, c=combo: self._commit_combo_option(fk, c))
        le = combo.lineEdit()
        if le is not None:
            le.returnPressed.connect(lambda fk=field_key, c=combo: self._commit_combo_option(fk, c))
            le.editingFinished.connect(lambda fk=field_key, c=combo: self._on_combo_editing_finished(fk, c))
        comp = combo.completer()
        if comp is not None:
            comp.activated[str].connect(
                lambda text, fk=field_key, c=combo: self._commit_combo_option(fk, c, override_val=text)
            )

    def _on_combo_editing_finished(self, field_key: str, combo: QComboBox) -> None:
        comp = combo.completer()
        if comp is not None and comp.popup() is not None and comp.popup().isVisible():
            return
        self._commit_combo_option(field_key, combo)

    def _commit_combo_option(
        self,
        field_key: str,
        combo: QComboBox,
        *,
        override_val: str | None = None,
    ) -> None:
        """Remember dropdown option ONLY on explicit commit (Enter, pick, or blur) — never mid-typing!"""
        if self._loading or not field_key:
            return
        val = (override_val if override_val is not None else combo.currentText()).strip()
        if val and self.store.remember_field_option(field_key, val):
            _ensure_combo_option(combo, val)

    def _on_status_combo_changed(self) -> None:
        if hasattr(self, "status_clear_btn"):
            self.status_clear_btn.setVisible(
                str(self.status_combo.currentData() or "unlabeled") != "unlabeled"
            )
        self._mark_dirty()

    def reset_status(self) -> None:
        idx = self.status_combo.findData("unlabeled")
        if idx >= 0:
            self.status_combo.setCurrentIndex(idx)

    def _on_field_changed(self, _val=None) -> None:
        self.update_more_details_summary()
        self._mark_dirty()

    def _on_tags_changed(self, _text: str = "") -> None:
        self.update_more_details_summary()
        self._mark_dirty()

    def _on_note_changed(self) -> None:
        self._update_note_char_count()
        self._mark_dirty()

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

    def update_more_details_summary(self) -> None:
        if not hasattr(self, "more_details"):
            return
        if self.more_details.is_expanded():
            self.more_details.toggle_btn.setText(_MORE_DETAILS_TITLE)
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
        cf = self._read_custom_fields()
        for fk, (ftype, cw) in self._custom_widgets.items():
            val = cf.get(fk)
            if ftype == "checkbox" and isinstance(cw, QCheckBox):
                if cw.isChecked():
                    parts.append(cw.text())
            elif ftype in ("number", "date"):
                continue
            elif isinstance(val, list) and val:
                parts.append(f"{len(val)} items")
            elif isinstance(val, str) and val.strip():
                parts.append(val.strip())
        if parts:
            shown = " · ".join(parts[:3])
            extra = f" (+{len(parts) - 3})" if len(parts) > 3 else ""
            self.more_details.toggle_btn.setText(f"More details · {shown}{extra}")
            self.more_details.toggle_btn.setToolTip(
                "Populated fields: " + " · ".join(parts) + "\nClick to expand."
            )
        else:
            self.more_details.toggle_btn.setText(_MORE_DETAILS_TITLE)
            self.more_details.toggle_btn.setToolTip(
                "Expand Product, Design Type, Production, Approval, and Style Tags"
            )

    def open_manage_tags_dialog(self) -> bool:
        dlg = _ManageTagsDialog(self.store, self)
        changed = dlg.exec()
        if changed:
            if self._current_file_id:
                rec = self.store.get_file_record(self._current_file_id)
                if rec is not None:
                    self.tags_edit.setText(rec.get("style_tags_raw") or "")
            self.refresh_tag_suggestions()
            self.update_more_details_summary()
            self.status_message.emit("Updated tag suggestions.")
        return changed

    def _all_combo_widgets(self) -> list[QComboBox]:
        combos: list[QComboBox] = [
            self.status_combo,
            self.product_combo,
            self.design_type_combo,
            self.prod_type_combo,
            self.approval_combo,
        ]
        for ftype, cw in self._custom_widgets.values():
            if ftype == "dropdown" and isinstance(cw, QComboBox):
                combos.append(cw)
        return combos

    def _all_tag_completers(self) -> list[QCompleter]:
        out: list[QCompleter] = []
        if hasattr(self, "tags_edit") and getattr(self.tags_edit, "_completer", None) is not None:
            out.append(self.tags_edit._completer)
        for ftype, cw in self._custom_widgets.values():
            if ftype == "tags" and isinstance(cw, TagChipsEditor) and getattr(cw, "_completer", None) is not None:
                out.append(cw._completer)
        return out

    def has_open_combo_or_completer_popup(self) -> bool:
        for combo in self._all_combo_widgets():
            v = combo.view()
            if v is not None and v.isVisible():
                return True
            comp = combo.completer()
            if comp is not None and comp.popup() is not None and comp.popup().isVisible():
                return True
        for tcomp in self._all_tag_completers():
            if tcomp.popup() is not None and tcomp.popup().isVisible():
                return True
        return False

    def close_combo_or_completer_popups(self) -> bool:
        closed = False
        for combo in self._all_combo_widgets():
            v = combo.view()
            if v is not None and v.isVisible():
                combo.hidePopup()
                closed = True
            comp = combo.completer()
            if comp is not None and comp.popup() is not None and comp.popup().isVisible():
                comp.popup().hide()
                closed = True
        for tcomp in self._all_tag_completers():
            if tcomp.popup() is not None and tcomp.popup().isVisible():
                tcomp.popup().hide()
                closed = True
        return closed

    def _input_filter_targets(self) -> list[QWidget]:
        targets: list[QWidget] = [
            self.status_combo,
            self.client_edit,
            self.note_edit,
            self.product_combo,
            self.design_type_combo,
            self.prod_type_combo,
            self.approval_combo,
            self.tags_edit.input_edit,
        ]
        for combo in (
            self.product_combo,
            self.design_type_combo,
            self.prod_type_combo,
            self.approval_combo,
        ):
            le = combo.lineEdit()
            if le is not None:
                targets.append(le)
        for m_attr in (
            "m_status_combo",
            "m_product_combo",
            "m_design_combo",
            "m_prod_combo",
            "m_approval_combo",
        ):
            mc = getattr(self, m_attr, None)
            if isinstance(mc, QComboBox):
                targets.append(mc)
                if mc.lineEdit() is not None:
                    targets.append(mc.lineEdit())
        for ftype, cw in self._custom_widgets.values():
            targets.append(cw)
            if isinstance(cw, QComboBox) and cw.lineEdit() is not None:
                targets.append(cw.lineEdit())
            elif ftype == "tags" and isinstance(cw, TagChipsEditor):
                targets.append(cw.input_edit)
            elif ftype == "multi_select" and hasattr(cw, "_line_edit"):
                targets.append(cw._line_edit)  # type: ignore[attr-defined]
        return targets

    def _install_input_filters(self) -> None:
        for w in self._input_filter_targets():
            w.removeEventFilter(self)
            w.installEventFilter(self)

    def _apply_tab_order(self) -> None:
        chain: list[QWidget] = [
            self.open_corel_btn,
            self.open_default_btn,
            self.back_ref_btn,
            self.status_combo,
            self.status_clear_btn,
            self.client_edit,
        ]
        for _fk, (_ftype, widget) in self._custom_widgets.items():
            if self._custom_main_form.indexOf(widget) >= 0:
                if isinstance(widget, TagChipsEditor):
                    chain.append(widget.input_edit)
                else:
                    chain.append(widget)
        chain.extend(
            [
                self.note_edit,
                self.more_details.toggle_btn,
                self.product_combo,
                self.design_type_combo,
                self.prod_type_combo,
                self.approval_combo,
                self.manage_tags_btn,
                self.tags_edit.input_edit,
            ]
        )
        for _fk, (_ftype, widget) in self._custom_widgets.items():
            if self._custom_adv_form.indexOf(widget) >= 0:
                if isinstance(widget, TagChipsEditor):
                    chain.append(widget.input_edit)
                else:
                    chain.append(widget)
        if hasattr(self, "save_prompt_btn"):
            chain.append(self.save_prompt_btn)
        for a, b in zip(chain, chain[1:]):
            if a.window() is b.window():
                QWidget.setTabOrder(a, b)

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
            if key == Qt.Key.Key_Escape and self.has_open_combo_or_completer_popup():
                event.accept()
                return True
        elif etype == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
            if has_ctrl and not has_alt and not has_shift and key == Qt.Key.Key_S:
                if (
                    self._dirty
                    or self._shot_dirty
                    or self._file_save_state == "error"
                    or self._shot_save_state == "error"
                ):
                    self.flush_save()
                else:
                    stamp = datetime.now().strftime("%H:%M:%S")
                    self.save_state_changed.emit("saved", f"Saved {stamp}")
                    self.status_message.emit("All changes saved.")
                return True
            if key == Qt.Key.Key_Escape and self.close_combo_or_completer_popups():
                return True
        return super().eventFilter(obj, event)

    def _clear_form_layout(self, form: QFormLayout) -> None:
        while form.rowCount() > 0:
            form.removeRow(0)

    def _build_custom_input(self, fdef: dict) -> QWidget:
        ftype = fdef["field_type"]
        opts = list(fdef.get("options") or [])
        if ftype == "long_text":
            w = QPlainTextEdit()
            w.setMaximumHeight(72)
            w.textChanged.connect(self._mark_dirty)
            return w
        if ftype == "dropdown":
            w = _make_editable_combo(str(fdef.get("placeholder") or ""))
            w.addItem("")
            w.addItems(opts)
            self._wire_editable_combo(str(fdef.get("field_key") or ""), w)
            return w
        if ftype == "multi_select":
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(2)
            edit = QLineEdit()
            edit.setPlaceholderText("Comma-separated…")
            edit.textChanged.connect(self._mark_dirty)
            pick_btn = QToolButton()
            pick_btn.setObjectName("iconBtn")
            pick_btn.setIcon(lucide_icon("plus", size=13))
            pick_btn.setToolTip("Pick options")

            def _open_picker(_c=False, e=edit, options=opts, b=pick_btn):
                menu = QMenu(b)
                current = {x.strip() for x in e.text().split(",") if x.strip()}
                acts = []
                for opt in options:
                    a = menu.addAction(opt)
                    a.setCheckable(True)
                    a.setChecked(opt in current)
                    acts.append((opt, a))
                if not acts:
                    empty = menu.addAction("(No choices yet — add in Edit Label Panel)")
                    empty.setEnabled(False)
                    menu.exec(b.mapToGlobal(b.rect().bottomLeft()))
                    return
                menu.exec(b.mapToGlobal(b.rect().bottomLeft()))
                chosen = [opt for opt, a in acts if a.isChecked()]
                e.setText(", ".join(chosen))

            pick_btn.clicked.connect(_open_picker)
            hl.addWidget(edit, 1)
            hl.addWidget(pick_btn)
            holder._line_edit = edit  # type: ignore[attr-defined]
            return holder
        if ftype == "checkbox":
            w = QCheckBox(fdef["label"])
            w.toggled.connect(self._mark_dirty)
            return w
        if ftype == "number":
            w = QDoubleSpinBox()
            w.setRange(-1_000_000_000, 1_000_000_000)
            w.setDecimals(2)
            w.valueChanged.connect(self._mark_dirty)
            return w
        if ftype == "date":
            w = QLineEdit()
            w.setPlaceholderText("YYYY-MM-DD")
            w.textChanged.connect(self._mark_dirty)
            return w
        if ftype == "tags":
            w = TagChipsEditor(str(fdef.get("placeholder") or "e.g. tag 1, tag 2"))
            w.set_suggestions(self.store.list_tag_stats(include_hidden=False))
            w.tags_changed.connect(self._on_tags_changed)
            w.suggestion_deleted.connect(self.tag_suggestion_delete_requested.emit)
            w.manage_tags_requested.connect(self.open_manage_tags_dialog)
            return w
        w = QLineEdit()
        w.textChanged.connect(self._mark_dirty)
        return w

    def _read_custom_fields(self) -> dict:
        out: dict = {}
        for key, (ftype, widget) in self._custom_widgets.items():
            if ftype == "long_text" and isinstance(widget, QPlainTextEdit):
                out[key] = widget.toPlainText()
            elif ftype == "dropdown" and isinstance(widget, QComboBox):
                out[key] = widget.currentText().strip()
            elif ftype == "multi_select":
                le: QLineEdit = widget._line_edit  # type: ignore[attr-defined]
                out[key] = [x.strip() for x in le.text().split(",") if x.strip()]
            elif ftype == "checkbox" and isinstance(widget, QCheckBox):
                out[key] = bool(widget.isChecked())
            elif ftype == "number" and isinstance(widget, QDoubleSpinBox):
                out[key] = float(widget.value())
            elif isinstance(widget, (QLineEdit, TagChipsEditor)):
                out[key] = widget.text().strip()
        return out

    def _load_custom_fields(self, values: dict) -> None:
        for key, (ftype, widget) in self._custom_widgets.items():
            val = values.get(key)
            if ftype == "long_text" and isinstance(widget, QPlainTextEdit):
                widget.setPlainText(str(val or ""))
            elif ftype == "dropdown" and isinstance(widget, QComboBox):
                widget.setCurrentText(str(val or ""))
            elif ftype == "multi_select":
                le: QLineEdit = widget._line_edit  # type: ignore[attr-defined]
                if isinstance(val, list):
                    le.setText(", ".join(str(x) for x in val))
                else:
                    le.setText(str(val or ""))
            elif ftype == "checkbox" and isinstance(widget, QCheckBox):
                widget.setChecked(bool(val))
            elif ftype == "number" and isinstance(widget, QDoubleSpinBox):
                try:
                    widget.setValue(float(val or 0.0))
                except (ValueError, TypeError):
                    widget.setValue(0.0)
            elif isinstance(widget, (QLineEdit, TagChipsEditor)):
                if isinstance(val, list):
                    widget.setText(", ".join(str(x) for x in val))
                else:
                    widget.setText(str(val or ""))

    def reload_field_schema(self, *, reload_current: bool = True) -> None:
        """Apply edited labels, dropdown options, statuses & custom fields live."""
        cur_status = str(self.status_combo.currentData() or "unlabeled")
        self.status_combo.blockSignals(True)
        self.status_combo.clear()
        for row in self.store.list_choice_items("status", active_only=True):
            self.status_combo.addItem(row["label"], row["item_key"])
        sidx = self.status_combo.findData(cur_status)
        self.status_combo.setCurrentIndex(max(0, sidx))
        self.status_combo.blockSignals(False)

        self._clear_form_layout(self._custom_main_form)
        self._clear_form_layout(self._custom_adv_form)
        self._custom_widgets.clear()

        for fdef in self.store.list_label_fields(visible_only=False):
            key = fdef["field_key"]
            vis = bool(fdef["visible"])
            if fdef["is_builtin"]:
                lw = self._builtin_label_widgets.get(key)
                fw = self._builtin_field_widgets.get(key)
                ph = str(fdef.get("placeholder") or "")
                ht = str(fdef.get("help_text") or "")
                if lw is not None:
                    lw.setText(
                        f"{fdef['label']} (type @ to link):" if key == "note" else f"{fdef['label']}:"
                    )
                    lw.setToolTip(ht)
                    lw.setVisible(vis)
                if fw is not None:
                    fw.setVisible(vis)
                    if fw is self.tags_edit and hasattr(self, "_tags_wrap"):
                        self._tags_wrap.setVisible(vis)
                    if isinstance(fw, QComboBox):
                        if fdef.get("options") is not None:
                            prev = fw.currentText()
                            fw.blockSignals(True)
                            fw.clear()
                            fw.addItem("")
                            fw.addItems(list(fdef["options"]))
                            fw.setCurrentText(prev)
                            fw.blockSignals(False)
                        if fw.lineEdit() is not None and ph:
                            fw.lineEdit().setPlaceholderText(ph)
                    elif hasattr(fw, "setPlaceholderText") and ph:
                        fw.setPlaceholderText(ph)
                # Keep multi-select apply-all combos in sync
                multi_combo_map = {
                    "product": getattr(self, "m_product_combo", None),
                    "design_type": getattr(self, "m_design_combo", None),
                    "production_type": getattr(self, "m_prod_combo", None),
                    "approval_status": getattr(self, "m_approval_combo", None),
                }
                mc = multi_combo_map.get(key)
                if mc is not None and fdef.get("options") is not None:
                    mprev = mc.currentText()
                    mc.blockSignals(True)
                    mc.clear()
                    mc.addItem("")
                    mc.addItems(list(fdef["options"]))
                    mc.setCurrentText(mprev)
                    mc.blockSignals(False)
                    if mc.lineEdit() is not None and ph:
                        mc.lineEdit().setPlaceholderText(ph)
            elif vis:
                inp = self._build_custom_input(fdef)
                ph = str(fdef.get("placeholder") or "")
                ht = str(fdef.get("help_text") or "")
                if isinstance(inp, QComboBox) and inp.lineEdit() is not None and ph:
                    inp.lineEdit().setPlaceholderText(ph)
                elif hasattr(inp, "setPlaceholderText") and ph:
                    inp.setPlaceholderText(ph)
                target_form = self._custom_adv_form if fdef.get("is_advanced") else self._custom_main_form
                if fdef["field_type"] == "checkbox":
                    if ht:
                        inp.setToolTip(ht)
                    target_form.addRow("", inp)
                else:
                    lbl_w = QLabel(f"{fdef['label']}:")
                    if ht:
                        lbl_w.setToolTip(ht)
                    target_form.addRow(lbl_w, inp)
                self._custom_widgets[key] = (fdef["field_type"], inp)
                inp.setEnabled(bool(self._current_file_id))

        self.refresh_tag_suggestions()
        self._install_input_filters()
        self._apply_tab_order()

        if reload_current and self._current_file_id:
            rec = self.store.get_file_record(self._current_file_id)
            if rec:
                self._loading = True
                try:
                    self._load_custom_fields(rec.get("custom_fields") or {})
                finally:
                    self._loading = False
        self.update_more_details_summary()

    def _set_enabled_fields(self, enabled: bool) -> None:
        for w in (
            self.status_combo,
            self.status_clear_btn,
            self.client_edit,
            self.product_combo,
            self.design_type_combo,
            self.prod_type_combo,
            self.approval_combo,
            self.manage_tags_btn,
            self.tags_edit,
            self.note_edit,
            self.open_corel_btn,
            self.open_default_btn,
        ):
            w.setEnabled(enabled)
        for _ftype, cw in self._custom_widgets.values():
            cw.setEnabled(enabled)

    def refresh_tag_suggestions(self) -> None:
        stats = self.store.list_tag_stats(include_hidden=False)
        self.tags_edit.set_suggestions(stats)
        for ftype, cw in self._custom_widgets.values():
            if ftype == "tags" and isinstance(cw, TagChipsEditor):
                cw.set_suggestions(stats)

    def _rebuild_tag_chips(self, _raw: str) -> None:
        # Chips live directly inside self.tags_edit (TagChipsEditor); kept for compatibility
        self.refresh_tag_suggestions()

    def _rebuild_ref_chips(self, note_canonical: str) -> None:
        while self.refs_layout.count():
            item = self.refs_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        ref_ids = [rid for rid in extract_ref_ids(note_canonical) if rid != self._current_file_id]
        if not ref_ids:
            return
        hdr = QLabel("Referenced in this note:")
        hdr.setObjectName("mutedLabel")
        self.refs_layout.addWidget(hdr)
        for fid in ref_ids:
            rec = self.store.get_file_record(fid)
            if rec is None:
                continue
            row = QHBoxLayout()
            row.setSpacing(4)
            btn = _RefChipButton(f"@{rec['name']}", fid)
            btn.clicked.connect(lambda _c=False, f=fid: self.reference_clicked.emit(f))
            btn.hovered.connect(self._on_ref_chip_hover)
            btn.unhovered.connect(self._chip_hover.hide)
            copy_btn = QPushButton("Copy note")
            copy_btn.setToolTip(f"Copy note text from {rec['name']}")
            copy_btn.clicked.connect(lambda _c=False, f=fid: self._copy_note_for_id(f))
            row.addWidget(btn, 1)
            row.addWidget(copy_btn)
            holder = QWidget()
            holder.setLayout(row)
            self.refs_layout.addWidget(holder)

    def _on_ref_chip_hover(self, file_id: str, gpos: QPoint) -> None:
        if self._chip_hover.populate(self.store, self.thumbnails, file_id):
            self._chip_hover.show_near(gpos)

    def _copy_note_for_id(self, file_id: str) -> None:
        rec = self.store.get_file_record(file_id)
        if not rec:
            return
        raw = rec.get("note") or ""
        lookup = self.store.get_note_name_lookup(extract_ref_ids(raw))
        QApplication.clipboard().setText(note_plain_display(raw, lookup))
        self.status_message.emit(f"Copied note from {rec['name']}")

    def _cancel_multi_size_job(self) -> None:
        self._multi_timeout_timer.stop()
        self._multi_gen += 1
        self._multi_cancel.set()
        self._multi_cancel = threading.Event()

    def _cancel_preview_probe(self) -> None:
        self._preview_timeout_timer.stop()
        self._preview_gen += 1
        self._preview_cancel.set()
        self._preview_cancel = threading.Event()

    def _show_offline_preview(self, target: Path, message: str) -> None:
        self._offline_target = target
        self._preview_is_offline = True
        msg = (message or "Offline / unreachable network path").strip()
        self._preview_status_text = msg
        self.preview_label.clear_full_pixmap(f"Offline / unreachable network path\n{target.name}")
        self._apply_preview_hint_style(offline=True)
        self.preview_hint_label.setText(msg)
        self.preview_hint_label.setToolTip(f"{msg}\n{target}")
        self.preview_hint_label.setVisible(True)
        self.preview_retry_btn.setVisible(True)
        if not self._current_file_id:
            self.meta_label.setText("Offline / unreachable network path")

    def retry_offline_preview(self) -> None:
        target = self._offline_target or self._preview_target or self._current_path
        if target is None:
            return
        self.show_selection([target])

    def _start_multi_size_job(self, paths: list[Path]) -> None:
        self._cancel_multi_size_job()
        gen = self._multi_gen
        cancel_ev = self._multi_cancel
        self._multi_total_count = len(paths)
        self._multi_partial = {"total_bytes": 0, "ok_cnt": 0, "skipped_cnt": 0, "had_offline": False}
        has_net = any(is_network_or_unc_path(str(p), self._net_roots) for p in paths)
        timeout_ms = self._multi_net_timeout_ms if has_net else self._multi_local_timeout_ms
        self.multi_meta.setText("Calculating total size…")
        self.multi_meta.setToolTip(
            f"{len(paths)} selected files — calculating total size in background…"
        )
        self._multi_timeout_timer.start(timeout_ms)
        task = _MultiSizeTask(
            gen,
            list(paths),
            cancel_ev,
            set(self._net_roots),
            self._async_bridge,
            self._multi_partial,
        )
        self._multi_pool.start(task)

    def _on_multi_size_timeout(self) -> None:
        if self._shutting_down:
            return
        partial = dict(self._multi_partial)
        total_bytes = int(partial.get("total_bytes") or 0)
        ok_cnt = int(partial.get("ok_cnt") or 0)
        skipped_cnt = max(0, self._multi_total_count - ok_cnt)
        self._cancel_multi_size_job()
        if ok_cnt > 0:
            self.multi_meta.setText(
                f"Total size: {format_size(total_bytes)} (+{skipped_cnt} offline/skipped)"
            )
            self.multi_meta.setToolTip(
                f"{self._multi_total_count} files selected · {ok_cnt} read ({total_bytes:,} bytes) · "
                f"{skipped_cnt} timed out, offline, or skipped."
            )
        else:
            self.multi_meta.setText(
                f"Total size: unavailable ({skipped_cnt} offline/skipped)"
            )
            self.multi_meta.setToolTip(
                f"{self._multi_total_count} files selected · size check timed out."
            )

    def _on_multi_size_ready(
        self,
        gen: int,
        total_bytes: int,
        ok_cnt: int,
        skipped_cnt: int,
        had_offline: bool,
    ) -> None:
        if self._shutting_down or gen != self._multi_gen:
            return
        self._multi_timeout_timer.stop()
        if skipped_cnt > 0:
            label = "offline/skipped" if had_offline else "missing/skipped"
            self.multi_meta.setText(
                f"Total size: {format_size(total_bytes)} (+{skipped_cnt} {label})"
            )
            self.multi_meta.setToolTip(
                f"{self._multi_total_count} files selected · {ok_cnt} readable ({total_bytes:,} bytes) · "
                f"{skipped_cnt} {label}."
            )
        else:
            self.multi_meta.setText(f"Total size: {format_size(total_bytes)}")
            self.multi_meta.setToolTip(
                f"{self._multi_total_count} files selected · {ok_cnt} readable ({total_bytes:,} bytes)."
            )

    def _start_network_preview_probe(self, target: Path) -> None:
        self._cancel_preview_probe()
        gen = self._preview_gen
        cancel_ev = self._preview_cancel
        self._preview_target = target
        self._offline_target = None
        self._preview_is_offline = False
        self._apply_preview_hint_style(offline=False)
        self.preview_hint_label.setVisible(False)
        self.preview_retry_btn.setVisible(False)
        self.preview_label.clear_full_pixmap(f"Checking network path…\n{target.name}")
        self._preview_timeout_timer.start(self._preview_net_timeout_ms)
        task = _PreviewProbeTask(
            gen,
            target,
            self.thumbnails.cache_dir,
            900,
            cancel_ev,
            self._async_bridge,
        )
        self._preview_pool.start(task)

    def _on_preview_probe_timeout(self) -> None:
        if self._shutting_down or self._preview_target is None:
            return
        target = self._preview_target
        self._cancel_preview_probe()
        self._show_offline_preview(target, "Offline / unreachable network path (timed out)")

    def _on_preview_probe_ready(
        self,
        gen: int,
        path_str: str,
        ok: bool,
        err_msg: str,
        fmt: object,
        png_bytes: object,
    ) -> None:
        if self._shutting_down or gen != self._preview_gen:
            return
        self._preview_timeout_timer.stop()
        target = Path(path_str)
        if not ok:
            self._show_offline_preview(target, err_msg or "Offline / unreachable network path")
            return
        self._offline_target = None
        self._preview_is_offline = False
        self._apply_preview_hint_style(offline=False)
        self.preview_hint_label.setVisible(False)
        self.preview_retry_btn.setVisible(False)

        if self._current_file_id is None:
            existing = self.store.get_file_by_path(target)
            if existing is None:
                matches = self.store.find_moved_matches(target)
                if matches:
                    chosen = self._confirm_relink(target, matches[0])
                    if chosen is not None:
                        rec = self.store.relink_file_path(chosen["id"], target)
                        self._load_record(target, rec, skip_preview=True)
                        self.saved.emit(
                            str(target),
                            rec.get("status") or "unlabeled",
                            datetime.now().strftime("%H:%M:%S"),
                        )
                        self.status_message.emit(
                            f"Reattached label from {chosen['rel_path']} to {target.name}"
                        )
                        existing = rec
            if existing is None:
                existing = self.store.get_or_register_file(target)
            self._load_record(target, existing, skip_preview=True)

        pix = QPixmap()
        if isinstance(png_bytes, (bytes, bytearray)) and png_bytes:
            if pix.loadFromData(bytes(png_bytes), "PNG"):
                pix = pix.scaled(
                    QSize(900, 900),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
        if pix.isNull():
            pix = self.thumbnails.win_icons.file_type_pixmap(target.suffix.lower(), size=256)
        self.preview_label.set_full_pixmap(pix)
        if fmt and self._current_file_id:
            cur_rec = self.store.get_file_record(self._current_file_id)
            if cur_rec is not None and fmt != cur_rec.get("cdr_format"):
                self.store.set_cdr_format(self._current_file_id, str(fmt))
        if self.corel_preview is not None and target.suffix.lower() == ".cdr":
            self.corel_preview.request_preview(target)

    def show_selection(self, paths: list[Path]) -> None:
        self.flush_save()
        self._close_all_popups()
        if not paths:
            self._cancel_multi_size_job()
            self._cancel_preview_probe()
            self._offline_target = None
            self._preview_target = None
            self._preview_is_offline = False
            self._current_file_id = None
            self._current_path = None
            self._multi_paths = []
            self.stack.setCurrentIndex(0)
            self.file_title.setText("Select a file")
            self.meta_label.setText("")
            self.preview_label.clear_full_pixmap("Select a file to preview and label.")
            self._apply_preview_hint_style(offline=False)
            self.preview_hint_label.setVisible(False)
            self.preview_retry_btn.setVisible(False)
            self._preview_status_text = ""
            self._set_file_save_state("idle", "", emit_signal=False)
            self.note_edit.set_current_file_id(None)
            self._update_note_char_count()
            self._rebuild_tag_chips("")
            self._rebuild_ref_chips("")
            self.update_more_details_summary()
            self._set_enabled_fields(False)
            self.file_id_changed.emit("")
            return

        if len(paths) > 1:
            self._cancel_preview_probe()
            self._offline_target = None
            self._preview_target = None
            self._preview_is_offline = False
            self.preview_retry_btn.setVisible(False)
            self._current_file_id = None
            self._current_path = paths[0]
            self._multi_paths = list(paths)
            self.multi_title.setText(f"{len(paths)} files selected")
            self.multi_status_label.setVisible(False)
            self.apply_multi_btn.setText(f"Apply to {len(paths)} Selected Files")
            self.stack.setCurrentIndex(1)
            self.file_id_changed.emit("")
            self._start_multi_size_job(paths)
            return

        self._cancel_multi_size_job()
        self._cancel_preview_probe()
        self._offline_target = None
        self._preview_is_offline = False
        self._apply_preview_hint_style(offline=False)
        self.preview_retry_btn.setVisible(False)
        self.stack.setCurrentIndex(0)
        self._multi_paths = []
        target = paths[0]

        if is_network_or_unc_path(str(target), self._net_roots):
            existing = self.store.get_file_by_path(target)
            if existing is not None:
                self._load_record(target, existing, skip_preview=True)
            else:
                self._current_file_id = None
                self._current_path = target
                self.file_title.setText(target.name)
                self.meta_label.setText("Checking network path…")
                self._set_file_save_state("idle", "", emit_signal=False)
                self._set_enabled_fields(False)
                self.file_id_changed.emit("")
            self._start_network_preview_probe(target)
            return

        existing = self.store.get_file_by_path(target)
        if existing is None:
            matches = self.store.find_moved_matches(target)
            if matches:
                chosen = self._confirm_relink(target, matches[0])
                if chosen is not None:
                    rec = self.store.relink_file_path(chosen["id"], target)
                    self._load_record(target, rec)
                    self.saved.emit(
                        str(target),
                        rec.get("status") or "unlabeled",
                        datetime.now().strftime("%H:%M:%S"),
                    )
                    self.status_message.emit(
                        f"Reattached label from {chosen['rel_path']} to {target.name}"
                    )
                    return
        rec = self.store.get_or_register_file(target)
        self._load_record(target, rec)

    def _confirm_relink(self, new_path: Path, match: dict) -> dict | None:
        note_preview = (match.get("note") or "").strip()
        if len(note_preview) > 120:
            note_preview = note_preview[:120] + "..."
        details = [
            "This file has the exact same content (SHA-256) as a missing labeled file:",
            "",
            f"Old path: {match.get('rel_path')}",
            f"New path: {new_path}",
            f"Status: {match.get('status')}",
        ]
        if match.get("client_brand"):
            details.append(f"Client / Brand: {match['client_brand']}")
        if note_preview:
            details.append(f"Note: {note_preview}")
        details.append("")
        details.append("Move the existing label onto this file?")

        from app.ui.dialog_base import ask_choice

        choice = ask_choice(
            self,
            "Moved or Renamed File Found",
            "\n".join(details),
            [
                ("keep", "Keep Separate", "x", False, False),
                ("move", "Move Label Here", "check", True, False),
            ],
            icon_name="link",
        )
        return match if choice == "move" else None

    def _on_preview_splitter_moved(self, _pos: int, _index: int) -> None:
        h = self.preview_box.height()
        if h >= 90:
            self._saved_preview_height = h
            self.preview_height_changed.emit(h)

    def _open_large_preview(self) -> None:
        pix = self.preview_label.full_pixmap()
        if pix.isNull():
            return
        title = self._current_path.name if self._current_path else self.file_title.text()
        self._large_overlay.show_preview(pix, title=title, status_text=self._preview_status_text)

    def _on_corel_preview_ready(self, cdr_path_str: str, png_path_str: str) -> None:
        if self._current_path is None or os.path.normcase(str(self._current_path)) != os.path.normcase(cdr_path_str):
            return
        pix = QPixmap(png_path_str)
        if not pix.isNull():
            self._preview_status_text = "Sharp CorelDRAW preview (cached)"
            self.preview_hint_label.setText(self._preview_status_text)
            self.preview_hint_label.setVisible(True)
            self.preview_label.set_full_pixmap(pix)
            if self._large_overlay.isVisible():
                self._large_overlay.update_pixmap(pix, self._preview_status_text)

    def _on_corel_preview_status(self, cdr_path_str: str, status: str, message: str) -> None:
        if self._current_path is None or os.path.normcase(str(self._current_path)) != os.path.normcase(cdr_path_str):
            return
        if status == "ok":
            self._preview_status_text = "Sharp CorelDRAW preview (cached)"
        elif status == "rendering":
            self._preview_status_text = message
        elif status == "corel_busy":
            self._preview_status_text = "Embedded thumbnail (CorelDRAW already open)"
        else:
            self._preview_status_text = message
        self.preview_hint_label.setText(self._preview_status_text)
        self.preview_hint_label.setVisible(bool(self._preview_status_text))
        if self._large_overlay.isVisible():
            self._large_overlay.set_status(self._preview_status_text)

    def _load_record(self, target: Path, rec: dict, *, skip_preview: bool = False) -> None:
        self._loading = True
        self._dirty = False
        self._current_file_id = rec["id"]
        self._current_path = target

        self.file_title.setText(target.name)
        self._preview_status_text = ""
        self._preview_is_offline = False
        self._apply_preview_hint_style(offline=False)
        self.preview_hint_label.setVisible(False)
        self.preview_retry_btn.setVisible(False)
        if not skip_preview:
            sharp_png = self.corel_preview.get_cached_preview(target) if (self.corel_preview and target.suffix.lower() == ".cdr") else None
            if sharp_png is not None:
                pix = QPixmap(str(sharp_png))
                self.preview_label.set_full_pixmap(pix)
                self._preview_status_text = "Sharp CorelDRAW preview (cached)"
                self.preview_hint_label.setText(self._preview_status_text)
                self.preview_hint_label.setVisible(True)
            else:
                fmt, pix = self.thumbnails.load_preview_pixmap(target, QSize(900, 900))
                if fmt and fmt != rec.get("cdr_format"):
                    self.store.set_cdr_format(rec["id"], fmt)
                    rec["cdr_format"] = fmt
                self.preview_label.set_full_pixmap(pix)
                if self.corel_preview is not None and target.suffix.lower() == ".cdr":
                    self.corel_preview.request_preview(target)

        kind_txt = "relative" if rec["path_kind"] == "library_relative" else "external"
        fmt_txt = f"  |  {rec['cdr_format']}" if rec.get("cdr_format") else ""
        self.meta_label.setText(
            f"{format_size(rec['size_bytes'])}{fmt_txt}  |  path ({kind_txt}): {rec['rel_path']}"
        )

        status_idx = max(0, self.status_combo.findData(rec.get("status") or "unlabeled"))
        self.status_combo.setCurrentIndex(status_idx)
        self._loaded_status = str(rec.get("status") or "unlabeled")
        if hasattr(self, "status_clear_btn"):
            self.status_clear_btn.setVisible(self._loaded_status != "unlabeled")
        self.client_edit.setText(rec.get("client_brand") or "")
        self.product_combo.setCurrentText(rec.get("product") or "")
        self.design_type_combo.setCurrentText(rec.get("design_type") or "")
        self.prod_type_combo.setCurrentText(rec.get("production_type") or "")
        self.approval_combo.setCurrentText(rec.get("approval_status") or "")
        tags_raw = rec.get("style_tags_raw") or ""
        self.tags_edit.setText(tags_raw)
        self._rebuild_tag_chips(tags_raw)

        self.note_edit.set_current_file_id(rec["id"])
        note_raw = rec.get("note") or ""
        self.note_edit.set_canonical_note(note_raw)
        self._update_note_char_count()
        self._rebuild_ref_chips(note_raw)
        self._load_custom_fields(rec.get("custom_fields") or {})
        self.update_more_details_summary()

        self._set_file_save_state("idle", "Ready (autosave on)", emit_signal=False)
        self._set_enabled_fields(True)
        self._loading = False
        self._last_snapshot = self._capture_snapshot()
        self._undo_stack.clear()
        self.file_id_changed.emit(rec["id"])

    def _capture_snapshot(self) -> dict:
        return {
            "status": str(self.status_combo.currentData() or "unlabeled"),
            "client_brand": self.client_edit.text(),
            "product": self.product_combo.currentText(),
            "design_type": self.design_type_combo.currentText(),
            "production_type": self.prod_type_combo.currentText(),
            "approval_status": self.approval_combo.currentText(),
            "style_tags_raw": self.tags_edit.text(),
            "note": self.note_edit.get_canonical_note(),
            "custom_fields": copy.deepcopy(self._read_custom_fields()),
        }

    def undo_last_change(self) -> bool:
        """Undo the last label/note change for the active file."""
        if not self._current_file_id:
            return False
        if self.note_edit.hasFocus() and self.note_edit.document().isUndoAvailable():
            self.note_edit.undo()
            return True
        if not self._undo_stack:
            return False
        snap = self._undo_stack.pop()
        self._loading = True
        try:
            self.status_combo.setCurrentIndex(max(0, self.status_combo.findData(snap["status"])))
            self.client_edit.setText(snap["client_brand"])
            self.product_combo.setCurrentText(snap["product"])
            self.design_type_combo.setCurrentText(snap["design_type"])
            self.prod_type_combo.setCurrentText(snap["production_type"])
            self.approval_combo.setCurrentText(snap["approval_status"])
            self.tags_edit.setText(snap["style_tags_raw"])
            self._rebuild_tag_chips(snap["style_tags_raw"])
            self.note_edit.set_canonical_note(snap["note"])
            self._update_note_char_count()
            self._load_custom_fields(copy.deepcopy(snap.get("custom_fields") or {}))
            if hasattr(self, "status_clear_btn"):
                self.status_clear_btn.setVisible(
                    str(self.status_combo.currentData() or "unlabeled") != "unlabeled"
                )
            self.update_more_details_summary()
            self._last_snapshot = copy.deepcopy(snap)
            self._dirty = True
        finally:
            self._loading = False
        self.flush_save()
        self.status_message.emit("Undid last label change")
        return True

    def _mark_dirty(self) -> None:
        if self._loading or not self._current_file_id:
            return
        self._dirty = True
        self._set_file_save_state("saving", "Saving…")
        self._autosave_timer.start()

    def flush_save(self) -> bool:
        self._autosave_timer.stop()
        all_ok = True
        if self._shot_dirty and self._current_screenshot_id:
            try:
                self.store.update_workspace_screenshot(
                    self._current_screenshot_id,
                    title=self.shot_title_edit.text(),
                    note=self.shot_note_edit.get_canonical_note(),
                )
            except Exception as exc:
                _log.exception("Failed to save screenshot %s", self._current_screenshot_id)
                all_ok = False
                self._set_shot_save_state("error", "Save failed — Retry", str(exc))
            else:
                self._shot_dirty = False
                stamp = datetime.now().strftime("%H:%M:%S")
                self._set_shot_save_state("saved", f"✓ Saved {stamp}")
                self.screenshot_updated.emit(self._current_screenshot_id)
        if not self._dirty or not self._current_file_id or not self._current_path:
            return all_ok
        status = str(self.status_combo.currentData() or "unlabeled")
        status_changed = status != getattr(self, "_loaded_status", status)
        canonical_note = self.note_edit.get_canonical_note()
        prod_val = self.product_combo.currentText().strip()
        dt_val = self.design_type_combo.currentText().strip()
        pt_val = self.prod_type_combo.currentText().strip()
        ap_val = self.approval_combo.currentText().strip()
        cf_vals = self._read_custom_fields()
        try:
            self.store.save_file_labels(
                self._current_file_id,
                status=status if status_changed else None,
                status_is_manual=True,
                client_brand=self.client_edit.text(),
                product=prod_val,
                design_type=dt_val,
                production_type=pt_val,
                approval_status=ap_val,
                style_tags_raw=self.tags_edit.text(),
                note=canonical_note,
                custom_fields=cf_vals,
            )
        except Exception as exc:
            _log.exception("Failed to save file labels for %s", self._current_file_id)
            self._set_file_save_state("error", "Save failed — Retry", str(exc))
            return False
        if status_changed:
            self._loaded_status = status
        new_snap = self._capture_snapshot()
        if self._last_snapshot is not None and self._last_snapshot != new_snap:
            self._undo_stack.append(copy.deepcopy(self._last_snapshot))
            if len(self._undo_stack) > 30:
                self._undo_stack.pop(0)
        self._last_snapshot = new_snap
        self._dirty = False
        self.refresh_tag_suggestions()
        self._rebuild_ref_chips(canonical_note)
        stamp = datetime.now().strftime("%H:%M:%S")
        self._set_file_save_state("saved", f"✓ Saved {stamp}")
        self.saved.emit(str(self._current_path), status, stamp)
        return all_ok

    def _open_corel(self) -> None:
        if not self._current_path:
            return
        _ok, msg = open_in_coreldraw(self._current_path)
        self.status_message.emit(msg)

    def _open_default(self) -> None:
        if not self._current_path:
            return
        _ok, msg = open_in_default_app(self._current_path)
        self.status_message.emit(msg)
