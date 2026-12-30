"""Minimal VS Code Dark Modern main window: no top bar, 3 columns, persistent Workspace."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCursor,
    QFontMetrics,
    QKeySequence,
    QMouseEvent,
    QNativeGestureEvent,
    QPainter,
    QPixmap,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QStackedWidget,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.config import AppConfig
from app.db.store import LINK_TYPE_LABELS, DataStore
from app.services.corel_preview import CorelPreviewService
from app.services.file_adapters import get_adapter, is_editable_image
from app.services.filesystem import format_size, open_in_coreldraw, open_in_default_app
from app.services.win_nav import get_network_drive_roots, is_network_or_unc_path
from app.ui.shortcuts import effective_shortcut, normalize_key_seq
from app.services.thumbnails import ThumbnailService
from app.ui.animations import animate_opacity, cancel_animation, set_animation_mode
from app.ui.event_bus import (
    AppEventBus,
    DirtyViewScheduler,
    EntityChanged,
    FolderChanged,
    SchemaChanged,
    WorkflowChanged,
    WorkspaceChanged,
)
from app.ui.explorer_pane import ExplorerPane
from app.ui.icons import app_window_icon, clear_icon_cache, lucide_icon, lucide_pixmap, set_default_icon_color
from app.ui.inspector_pane import InspectorPane
from app.ui.jobs_pane import GroupsListPane, JobBoardPane
from app.ui.links_pane import LinksPane
from app.ui.nav_pane import ExplorerNavPane
from app.ui.screenshot_editor import ScreenshotEditorPane
from app.ui.search_pane import SearchPane
from app.ui.theme import apply_theme, theme_colors
from app.ui.tooltip_helper import enable_tooltips_recursively, install_tooltip_policy
from app.ui.workspace_inspector import WorkspaceInspectorPane
from app.ui.workspace_pane import WorkspacePane


class _NavEventFilter(QObject):
    """Handles mouse side buttons + guarded two-finger horizontal trackpad swipe.

    - Works automatically without clicking first whenever the pointer is over the
      left, middle (Files & Workspace), or right panel — including text boxes,
      lists, and empty space.
    - Does nothing over the menu bar, dialogs, pop-ups, large preview, or the
      screenshot editor.
    - Yields horizontal swipe when the content under the pointer can scroll
      sideways.
    """

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.win = window
        self._horiz_accum = 0.0
        self._last_swipe_time = 0.0
        self._last_wheel_time = 0.0
        self._last_wheel_ts = 0

    def _resolve_target_widget(self, obj: QObject, event: QEvent) -> QWidget | None:
        gpos_fn = getattr(event, "globalPosition", None)
        if callable(gpos_fn):
            w = QApplication.widgetAt(gpos_fn().toPoint())
            if w is not None:
                return w
        if isinstance(obj, QWidget):
            return obj
        return QApplication.widgetAt(QCursor.pos())

    def _can_scroll_horizontally(self, widget: QWidget | None) -> bool:
        cur = widget
        while cur is not None and cur is not self.win:
            if isinstance(cur, QAbstractScrollArea):
                sb = cur.horizontalScrollBar()
                if sb is not None and sb.isVisible() and sb.maximum() > 0:
                    return True
            elif isinstance(cur, QLineEdit):
                text = cur.text()
                if text and cur.fontMetrics().horizontalAdvance(text) > max(12, cur.width() - 16):
                    return True
            cur = cur.parentWidget()
        return False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            btn = getattr(event, "button", lambda: None)()
            if btn in (Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton):
                target = self._resolve_target_widget(obj, event)
                if not self.win.is_pointer_over_nav_panel(target):
                    return False
                if btn == Qt.MouseButton.BackButton:
                    self.win.nav_back()
                else:
                    self.win.nav_forward()
                return True

        if etype == QEvent.Type.Wheel and getattr(self.win.config, "trackpad_swipe_nav", True):
            target = self._resolve_target_widget(obj, event)
            if not self.win.is_pointer_over_nav_panel(target):
                self._horiz_accum = 0.0
                return False
            # Never hijack when content under pointer can genuinely scroll sideways
            # (checked against deepest hit widget so bubbled parent events cannot bypass it)
            if self._can_scroll_horizontally(target):
                self._horiz_accum = 0.0
                return False

            # Dedupe the same physical OS wheel event as Qt delivers it to QWindow -> widget -> parent
            ev_ts = int(getattr(event, "timestamp", lambda: 0)() or 0)
            if ev_ts != 0 and ev_ts == self._last_wheel_ts:
                return False
            if ev_ts != 0:
                self._last_wheel_ts = ev_ts

            pd = event.pixelDelta()
            ad = event.angleDelta()
            if pd.x() != 0 or pd.y() != 0:
                dx, dy = float(pd.x()), float(pd.y())
            else:
                dx, dy = float(ad.x()), float(ad.y())

            if dx != 0 and abs(dx) > abs(dy) * 1.6:
                now = time.monotonic()
                if now - self._last_swipe_time < 0.65:
                    return True
                # Reset stale deltas or direction reversals
                if (now - self._last_wheel_time > 0.35) or (
                    self._horiz_accum != 0.0 and (dx > 0) != (self._horiz_accum > 0)
                ):
                    self._horiz_accum = 0.0
                self._last_wheel_time = now
                self._horiz_accum += dx
                if self._horiz_accum >= 120.0:
                    self._horiz_accum = 0.0
                    self._last_swipe_time = now
                    self.win.nav_back()
                    return True
                if self._horiz_accum <= -120.0:
                    self._horiz_accum = 0.0
                    self._last_swipe_time = now
                    self.win.nav_forward()
                    return True
            elif abs(dy) > 4:
                self._horiz_accum = 0.0
        return False


class _EditorShortcutFilter(QObject):
    """Handles CorelDRAW 2022 shortcuts scoped strictly to the Screenshot Editor."""

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.win = window

    @staticmethod
    def _is_typing_focus(widget: QObject | None) -> bool:
        from PySide6.QtWidgets import QDoubleSpinBox, QSpinBox

        return isinstance(
            widget, (QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox)
        )

    def _event_to_seq(self, event) -> str:
        key = event.key()
        if key in (Qt.Key.Key_unknown, Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Meta):
            return ""
        mods = event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        )
        # Drop KeypadModifier etc. so Space/H/F5/F6 match cleanly
        seq = QKeySequence(int(mods.value) | int(key))
        return normalize_key_seq(seq.toString(QKeySequence.SequenceFormat.PortableText))

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() != QEvent.Type.KeyPress:
            return False
        if not self.win.isVisible() or not self.win.is_editor_active():
            return False
        if isinstance(obj, QWidget) and obj.window() is not self.win:
            return False
        if QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None:
            return False
        if self._is_typing_focus(QApplication.focusWidget()):
            return False

        # Layered Esc: polygon -> active drag -> clear selection -> close editor
        if event.key() == Qt.Key.Key_Escape:
            self.win.shot_editor.handle_escape()
            return True

        pressed = self._event_to_seq(event)
        if not pressed:
            return False
        ov = self.win.config.shortcut_overrides or {}
        ed = self.win.shot_editor

        bindings = (
            ("ed_tool_select", ed.toggle_select_tool),
            ("ed_tool_pan", lambda: ed.set_tool("pan")),
            ("ed_tool_zoom", lambda: ed.set_tool("zoom")),
            ("ed_zoom_oneshot", ed.activate_zoom_oneshot),
            ("ed_zoom_out", lambda: ed.canvas.set_zoom(ed.canvas._zoom / 1.2)),
            ("ed_zoom_fit", ed.canvas.fit_to_view),
            ("ed_tool_freehand", lambda: ed.set_tool("freehand")),
            ("ed_tool_line", lambda: ed.set_tool("line")),
            ("ed_tool_arrow", lambda: ed.set_tool("arrow")),
            ("ed_tool_rect", lambda: ed.set_tool("rect")),
            ("ed_tool_ellipse", lambda: ed.set_tool("ellipse")),
            ("ed_tool_polygon", lambda: ed.set_tool("polygon")),
            ("ed_tool_highlighter", lambda: ed.set_tool("highlighter")),
            ("ed_tool_pointer", lambda: ed.set_tool("pointer")),
            ("ed_tool_callout", lambda: ed.set_tool("callout")),
            ("ed_tool_text", lambda: ed.set_tool("text")),
            ("ed_tool_measure", lambda: ed.set_tool("measure")),
            ("ed_tool_blur", lambda: ed.set_tool("blur")),
            ("ed_tool_crop", lambda: ed.set_tool("crop")),
            ("ed_redo_alt", ed.redo),
        )
        for aid, fn in bindings:
            sc = effective_shortcut(aid, ov)
            if sc and sc.lower() == pressed.lower():
                fn()
                return True
        return False


class _SelectionDismissFilter(QObject):
    """Clears Workspace / Files selection when clicking outside cards/items or empty space.

    Preserves selection when clicking menus, right-click options, dialogs, zoom controls,
    or the Save Prompt / Files toolbar actions that operate on the selection.
    """

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.win = window

    def _is_in(self, widget: QWidget, container: QWidget | None) -> bool:
        return container is not None and (widget is container or container.isAncestorOf(widget))

    def _is_keep_control(self, widget: QWidget, global_pos: QPoint | None = None) -> bool:
        mb = self.win.menuBar()
        if self._is_in(widget, mb):
            return True
        zb = getattr(self.win, "zoom_badge", None)
        if zb is not None and zb.isVisible():
            if self._is_in(widget, zb):
                return True
            gpos = global_pos if global_pos is not None else QCursor.pos()
            if zb.rect().contains(zb.mapFromGlobal(gpos)):
                return True
        for bname in ("export_refs_btn", "export_res_btn", "save_prompt_btn"):
            btn = getattr(self.win.workspace_inspector, bname, None)
            if self._is_in(widget, btn):
                return True
        cur: QWidget | None = widget
        while cur is not None:
            if isinstance(cur, (QMenu, QDialog)):
                return True
            cur = cur.parentWidget()
        return False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() != QEvent.Type.MouseButtonPress:
            return False
        if not isinstance(event, QMouseEvent) or event.button() != Qt.MouseButton.LeftButton:
            return False
        if self.win.is_editor_active() or self.win.center_stack.currentIndex() != 0:
            return False
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return False
        mods = event.modifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return False

        # Handle only the concrete QWidget receiver (ignore duplicate QWindow wrapper events)
        if not isinstance(obj, QWidget):
            return False
        target = obj
        if target.window() is not self.win:
            return False
        if self._is_keep_control(target, event.globalPosition().toPoint()):
            return False

        on_ws_card = self.win.workspace.is_widget_on_card(target)
        on_explorer_vp = self.win.explorer.is_widget_on_item_or_control(target)
        if not on_ws_card:
            self.win.workspace.clear_selection()
        if not on_explorer_vp:
            self.win.explorer.clear_selection()
        return False


class _ZoomEventFilter(QObject):
    """Global context-aware zoom handler: Ctrl++/-/=/0 (main & numpad), Ctrl+wheel, and trackpad pinch."""

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.win = window
        self._pinch_accum = 0.0

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()

        # 1) Keyboard: Ctrl + (+, =, -, 0) on both main keyboard and numpad
        if etype == QEvent.Type.KeyPress:
            mods = event.modifiers()
            if not (mods & Qt.KeyboardModifier.ControlModifier):
                return False
            if mods & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
                return False
            key = event.key()
            overlay = getattr(self.win.inspector, "_large_overlay", None)
            in_overlay = overlay is not None and overlay.isVisible()
            if not in_overlay and QApplication.activeModalWidget() is not None:
                return False
            focus = QApplication.focusWidget()
            if not in_overlay and isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
                return False
            if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                self.win.dispatch_zoom("in", use_pointer=False)
                return True
            if key == Qt.Key.Key_Minus:
                self.win.dispatch_zoom("out", use_pointer=False)
                return True
            if key == Qt.Key.Key_0:
                self.win.dispatch_zoom("reset", use_pointer=False)
                return True
            if (
                key == Qt.Key.Key_S
                and not (mods & Qt.KeyboardModifier.ShiftModifier)
                and self.win.is_workflow_active()
                and self.win._workflow_canvas is not None
            ):
                self.win._workflow_canvas.flush_save()
                return True
            return False

        # 2) Ctrl + mouse wheel (skip ScreenshotEditorCanvas & LargePreviewOverlay which anchor zoom themselves)
        if etype == QEvent.Type.Wheel and isinstance(event, QWheelEvent):
            if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                return False
            if self.win.is_editor_active() or self.win.is_workflow_active():
                return False
            overlay = getattr(self.win.inspector, "_large_overlay", None)
            if overlay is not None and overlay.isVisible():
                return False
            if QApplication.activeModalWidget() is not None:
                return False
            dy = event.angleDelta().y()
            if dy > 0:
                self.win.dispatch_zoom("in", use_pointer=True)
                return True
            if dy < 0:
                self.win.dispatch_zoom("out", use_pointer=True)
                return True
            return False

        # 3) Trackpad pinch (ZoomNativeGesture)
        if etype == QEvent.Type.NativeGesture and isinstance(event, QNativeGestureEvent):
            if event.gestureType() != Qt.NativeGestureType.ZoomNativeGesture:
                return False
            if self.win.is_editor_active() or self.win.is_workflow_active():
                return False
            overlay = getattr(self.win.inspector, "_large_overlay", None)
            if overlay is not None and overlay.isVisible():
                return False
            self._pinch_accum += float(event.value())
            if abs(self._pinch_accum) >= 0.08:
                action = "in" if self._pinch_accum > 0 else "out"
                self._pinch_accum = 0.0
                self.win.dispatch_zoom(action, use_pointer=True)
                return True
            return False

        return False


def _bundle_location_reachable(bundle_dir: str) -> bool:
    """Return True only when the export's drive or UNC share root is currently reachable."""
    raw = (bundle_dir or "").strip()
    if not raw:
        return False
    try:
        drive, _tail = os.path.splitdrive(raw)
        if raw.startswith("\\\\"):
            root = drive if drive else raw
            return bool(root) and os.path.exists(root)
        if drive:
            return os.path.exists(drive + os.sep)
        anchor = Path(raw).anchor
        return os.path.exists(anchor) if anchor else True
    except OSError:
        return False


class _ExportCheckSignals(QObject):
    finished = Signal(list)  # list[str] confirmed-missing export IDs


class _ExportCheckTask(QRunnable):
    """Verify recorded export folders off the UI thread; never resets unreachable locations."""

    def __init__(self, exports: list[tuple[str, str]]):
        super().__init__()
        self._exports = exports
        self.signals = _ExportCheckSignals()

    def run(self) -> None:
        missing_ids: list[str] = []
        for export_id, bundle_dir in self._exports:
            if not _bundle_location_reachable(bundle_dir):
                continue
            try:
                if not os.path.isdir(bundle_dir):
                    missing_ids.append(export_id)
            except OSError:
                continue
        self.signals.finished.emit(missing_ids)


_EXPLORER_MIN_WIDTH = 180
_EXPLORER_MAX_WIDTH = 480
_EXPLORER_DEFAULT_WIDTH = 188
_EXPLORER_MAX_RATIO = 0.40


class _ExplorerSplitterHandle(QSplitterHandle):
    """Splitter handle with explicit col-resize cursor and double-click reset."""

    def __init__(self, orientation: Qt.Orientation, parent: "_ExplorerSplitter"):
        super().__init__(orientation, parent)
        if orientation == Qt.Orientation.Horizontal:
            self.setCursor(Qt.CursorShape.SplitHCursor)
        else:
            self.setCursor(Qt.CursorShape.SplitVCursor)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        splitter = self.splitter()
        if isinstance(splitter, _ExplorerSplitter):
            idx = splitter.indexOfHandle(self)
            splitter.handle_double_clicked.emit(idx)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _ExplorerSplitter(QSplitter):
    """Horizontal splitter exposing double-click reset on its dividers."""

    handle_double_clicked = Signal(int)

    def __init__(self, orientation: Qt.Orientation, parent: QWidget | None = None):
        super().__init__(orientation, parent)
        self.setHandleWidth(4)

    def createHandle(self) -> QSplitterHandle:  # noqa: N802
        return _ExplorerSplitterHandle(self.orientation(), self)

    def indexOfHandle(self, target: QSplitterHandle) -> int:
        for i in range(1, self.count()):
            if self.handle(i) is target:
                return i
        return -1


class _ElidingStatusLabel(QLabel):
    """Status-bar label that elides long text cleanly and preserves full text in tooltip."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("", parent)
        self._full_text = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def fullText(self) -> str:
        return self._full_text

    def setFullText(self, text: str) -> None:
        self._full_text = str(text or "")
        self.setToolTip(self._full_text if self._full_text else "")
        self.update()

    def setText(self, text: str) -> None:  # noqa: N802
        self.setFullText(text)
        super().setText(text)

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._full_text:
            return
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.setFont(self.font())
        fm = QFontMetrics(self.font())
        rect = self.contentsRect().adjusted(2, 0, -4, 0)
        elided = fm.elidedText(self._full_text, Qt.TextElideMode.ElideRight, max(0, rect.width()))
        painter.drawText(
            rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextSingleLine),
            elided,
        )
        painter.end()


class _ExplorerHeader(QWidget):
    """Compact EXPLORER header with hover-revealed quiet action buttons."""

    reveal_requested = Signal()
    collapse_all_requested = Signal()
    refresh_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._hovered = False
        self.setMouseTracking(True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(4)

        self.folder_ico = QLabel()
        self.folder_ico.setPixmap(lucide_pixmap("folder", color="#8B8B8B", size=12))
        self.folder_ico.setFixedSize(14, 14)
        self.folder_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.folder_ico)

        self.title_label = QLabel("EXPLORER")
        self.title_label.setObjectName("sectionHdr")
        lay.addWidget(self.title_label)
        lay.addStretch(1)

        self.actions_wrap = QWidget(self)
        aw_lay = QHBoxLayout(self.actions_wrap)
        aw_lay.setContentsMargins(0, 0, 0, 0)
        aw_lay.setSpacing(1)

        self.reveal_btn = self._make_btn("locate-fixed", "Reveal Active Folder")
        self.reveal_btn.clicked.connect(self.reveal_requested.emit)
        self.collapse_btn = self._make_btn("chevrons-down-up", "Collapse All Folders")
        self.collapse_btn.clicked.connect(self.collapse_all_requested.emit)
        self.refresh_btn = self._make_btn("refresh-cw", "Refresh Explorer")
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)

        for b in (self.reveal_btn, self.collapse_btn, self.refresh_btn):
            aw_lay.addWidget(b)
        self._actions_fx = QGraphicsOpacityEffect(self.actions_wrap)
        self._actions_fx.setOpacity(0.0)
        self.actions_wrap.setGraphicsEffect(self._actions_fx)
        lay.addWidget(self.actions_wrap)
        self.installEventFilter(self)
        for b in (self.reveal_btn, self.collapse_btn, self.refresh_btn):
            b.installEventFilter(self)

    def _make_btn(self, icon_name: str, tooltip: str) -> QPushButton:
        b = QPushButton()
        b.setObjectName("explorerHdrBtn")
        b.setIcon(lucide_icon(icon_name, size=13))
        b.setFixedSize(20, 20)
        b.setToolTip(tooltip)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return b

    def actions_opacity(self) -> float:
        return float(self._actions_fx.opacity())

    def _sync_actions_opacity(self) -> None:
        has_focus = any(
            b.hasFocus() for b in (self.reveal_btn, self.collapse_btn, self.refresh_btn)
        )
        self._actions_fx.setOpacity(1.0 if (self._hovered or has_focus) else 0.0)

    def set_hovered(self, hovered: bool) -> None:
        self._hovered = bool(hovered)
        self._sync_actions_opacity()

    def apply_icons(self, muted_color: str, text_color: str) -> None:
        self.folder_ico.setPixmap(lucide_pixmap("folder", color=muted_color, size=12))
        self.reveal_btn.setIcon(lucide_icon("locate-fixed", color=text_color, size=13))
        self.collapse_btn.setIcon(lucide_icon("chevrons-down-up", color=text_color, size=13))
        self.refresh_btn.setIcon(lucide_icon("refresh-cw", color=text_color, size=13))

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self._sync_actions_opacity()
        return super().eventFilter(obj, event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self._sync_actions_opacity()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._sync_actions_opacity()
        super().leaveEvent(event)


class MainWindow(QMainWindow):
    """Clean 3-column VS Code Dark Modern window with no top toolbar."""

    def __init__(
        self,
        config: AppConfig,
        data_paths: dict[str, Path],
        store: DataStore,
        *,
        recovered_from_crash: bool = False,
    ):
        super().__init__()
        self.config = config
        set_animation_mode(getattr(config, "animation_mode", "system"))
        self.data_paths = data_paths
        self.store = store
        self.thumbnails = ThumbnailService(data_paths["thumb_cache_dir"], parent=self)
        self.corel_preview = CorelPreviewService(
            data_paths["preview_cache_dir"],
            data_paths["root"] / "bin",
            parent=self,
        )
        self._nav_history: list[dict] = []
        self._nav_index: int = -1
        self._in_history_nav: bool = False
        self._active_file_id: str = ""
        self._pre_editor_state: dict | None = None

        self.setWindowTitle("Labelit")
        icon = app_window_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(max(980, config.window_width), max(650, config.window_height))
        if config.window_maximized:
            self.setWindowState(Qt.WindowState.WindowMaximized)

        start_folder = self._resolve_valid_folder(config.last_folder or config.library_root)

        # Core panes
        self.explorer = ExplorerPane(
            self.store,
            self.thumbnails,
            start_folder,
            view_mode=config.view_mode,
            detach_folder_tree=True,
            show_hidden_items=config.show_hidden_items,
            sort_field=getattr(config, "explorer_sort_field", "name"),
            sort_desc=bool(getattr(config, "explorer_sort_desc", False)),
            folders_first=bool(getattr(config, "explorer_folders_first", True)),
        )
        self.workspace = WorkspacePane(
            self.store,
            self.data_paths["media_dir"],
            self.thumbnails,
            get_selected_explorer_paths=self.explorer.selected_file_paths,
            initial_workspace_id=config.active_workspace_id,
            sidebar_visible=config.ws_list_visible,
            sidebar_width=config.ws_list_width,
        )
        self.groups_list = GroupsListPane(self.store)
        self.job_board = JobBoardPane(
            self.store,
            self.thumbnails,
            get_selected_explorer_paths=self.explorer.selected_file_paths,
        )
        self.search_pane = SearchPane(self.store)
        self.links_pane = LinksPane(self.store)
        self.inspector = InspectorPane(
            self.store,
            self.thumbnails,
            media_dir=self.data_paths["media_dir"],
            corel_preview=self.corel_preview,
            preview_height=config.preview_height,
        )
        self.shot_editor = ScreenshotEditorPane(
            self.store,
            recent_colors=config.recent_colors,
            media_dir=data_paths["media_dir"],
        )

        # LEFT COLUMN: Windows File Explorer-style navigation pane
        self.nav_pane = ExplorerNavPane(
            self.thumbnails.win_icons,
            config.library_root,
            show_hidden_items=config.show_hidden_items,
            initial_expanded_keys=config.explorer_expanded_keys,
            initial_qa_order=config.explorer_qa_order,
        )
        self.nav_pane.folder_selected.connect(self._on_nav_folder_selected)
        self.nav_pane.folder_renamed.connect(self._on_nav_folder_renamed)
        self.nav_pane.folder_deleted.connect(self._on_nav_folder_deleted)
        self.nav_pane.fs_mutated.connect(self._on_nav_fs_mutated)
        self.nav_pane.status_message.connect(self._show_temp_message)
        self.nav_pane.back_requested.connect(self.nav_back)
        self.nav_pane.forward_requested.connect(self.nav_forward)
        self.nav_pane.up_requested.connect(self.explorer.go_up)

        self.left_panel = QWidget()
        self.left_panel.setObjectName("sidePanel")
        self.left_panel.setMinimumWidth(_EXPLORER_MIN_WIDTH)
        self.left_panel.setMaximumWidth(_EXPLORER_MAX_WIDTH)
        left_lay = QVBoxLayout(self.left_panel)
        left_lay.setContentsMargins(4, 6, 2, 0)
        left_lay.setSpacing(4)

        self.explorer_header = _ExplorerHeader(self.left_panel)
        self.explorer_header.reveal_requested.connect(self.nav_pane.reveal_active)
        self.explorer_header.collapse_all_requested.connect(self.nav_pane.collapse_all)
        self.explorer_header.refresh_requested.connect(self.nav_pane.refresh_all)
        left_lay.addWidget(self.explorer_header)
        left_lay.addWidget(self.nav_pane, 1)

        # MIDDLE STACK:
        #   0: Files (top) + resizable splitter + persistent Workspace (bottom)
        #   1: Jobs & Groups board (left groups list + right board)
        #   2: Global Search (Ctrl+F)
        #   3: Links & Mentions
        self.explorer.setMinimumHeight(140)
        self.workspace.setMinimumHeight(160)
        self.mid_splitter = QSplitter(Qt.Orientation.Vertical)
        self.mid_splitter.setChildrenCollapsible(False)
        self.mid_splitter.addWidget(self.explorer)
        self.mid_splitter.addWidget(self.workspace)
        self.mid_splitter.setCollapsible(0, False)
        self.mid_splitter.setCollapsible(1, False)
        self.mid_splitter.setStretchFactor(0, 1)
        self.mid_splitter.setStretchFactor(1, 2)
        self.mid_splitter.setSizes(self._sanitize_mid_sizes(config.mid_splitter_sizes))

        # Wrap mid_splitter with a slim bottom restore strip shown whenever Workspace is hidden
        self.ws_restore_strip = QFrame()
        self.ws_restore_strip.setObjectName("sidePanel")
        self.ws_restore_strip.setFixedHeight(26)
        self.ws_restore_strip.setStyleSheet("QFrame#sidePanel { border-top: 1px solid #2B2B2B; }")
        wrs_lay = QHBoxLayout(self.ws_restore_strip)
        wrs_lay.setContentsMargins(6, 1, 6, 1)
        wrs_lay.setSpacing(6)
        self.ws_restore_btn = QPushButton("Workspace")
        self.ws_restore_btn.setObjectName("iconBtn")
        self.ws_restore_btn.setIcon(lucide_icon("panel-bottom", size=14))
        self.ws_restore_btn.setFixedHeight(22)
        self.ws_restore_btn.setToolTip("Show Workspace Panel")
        self.ws_restore_btn.clicked.connect(lambda: self._toggle_workspace_panel(True))
        wrs_lay.addWidget(self.ws_restore_btn)
        wrs_lay.addStretch(1)
        self.ws_restore_strip.setVisible(False)

        home_mid_wrap = QWidget()
        hmw_lay = QVBoxLayout(home_mid_wrap)
        hmw_lay.setContentsMargins(0, 0, 0, 0)
        hmw_lay.setSpacing(0)
        hmw_lay.addWidget(self.mid_splitter, 1)
        hmw_lay.addWidget(self.ws_restore_strip)

        self._tool_nav_buttons: list[tuple[int, QPushButton]] = []

        def _make_tool_nav_bar(active_idx: int) -> QHBoxLayout:
            bar_lay = QHBoxLayout()
            bar_lay.setContentsMargins(0, 0, 0, 2)
            bar_lay.setSpacing(4)
            b_back = QPushButton("Files")
            b_back.setObjectName("iconBtn")
            b_back.setIcon(lucide_icon("arrow-left", size=14))
            b_back.setFixedHeight(26)
            b_back.setCursor(Qt.CursorShape.PointingHandCursor)
            b_back.setToolTip("Back to Files (Esc)")
            b_back.clicked.connect(self.return_to_files)
            bar_lay.addWidget(b_back)

            sep = QFrame()
            sep.setFixedSize(1, 16)
            sep.setStyleSheet("background-color: #3C3C3C; border: none;")
            bar_lay.addWidget(sep)

            b_wf = QPushButton("Workflow")
            b_wf.setObjectName("iconBtn")
            b_wf.setIcon(lucide_icon("workflow", size=14))
            b_wf.setFixedHeight(26)
            b_wf.setCursor(Qt.CursorShape.PointingHandCursor)
            b_wf.setToolTip("Open visual Workflow Canvas")
            b_wf.clicked.connect(self._open_workflow_canvas)
            bar_lay.addWidget(b_wf)

            for idx, label, icon_name, tip, handler in (
                (1, "Jobs", "briefcase", "Group files into projects or jobs", lambda: self._switch_center_view(1)),
                (2, "Search", "search", "Search across all labeled files (Ctrl+F)", self._open_search),
                (3, "Links", "link", "View links and @mentions", lambda: (self.links_pane.refresh(), self._switch_center_view(3))),
            ):
                btn = QPushButton(label)
                btn.setObjectName("iconBtn")
                btn.setCheckable(True)
                btn.setChecked(idx == active_idx)
                btn.setIcon(lucide_icon(icon_name, size=14))
                btn.setFixedHeight(26)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setToolTip(tip)
                btn.clicked.connect(handler)
                bar_lay.addWidget(btn)
                self._tool_nav_buttons.append((idx, btn))
            bar_lay.addStretch(1)
            return bar_lay

        jobs_view = QWidget()
        jv_lay = QVBoxLayout(jobs_view)
        jv_lay.setContentsMargins(6, 6, 6, 6)
        jv_lay.addLayout(_make_tool_nav_bar(1))
        jv_split = QSplitter(Qt.Orientation.Horizontal)
        jv_split.setChildrenCollapsible(False)
        jv_split.addWidget(self.groups_list)
        jv_split.addWidget(self.job_board)
        jv_split.setSizes([230, 560])
        jv_lay.addWidget(jv_split, 1)

        search_view = QWidget()
        sv_lay = QVBoxLayout(search_view)
        sv_lay.setContentsMargins(6, 6, 6, 6)
        sv_lay.addLayout(_make_tool_nav_bar(2))
        sv_lay.addWidget(self.search_pane, 1)

        links_view = QWidget()
        lv_lay = QVBoxLayout(links_view)
        lv_lay.setContentsMargins(6, 6, 6, 6)
        lv_lay.addLayout(_make_tool_nav_bar(3))
        lv_lay.addWidget(self.links_pane, 1)
        self._style_tool_nav_buttons()

        self.center_stack = QStackedWidget()
        self.center_stack.addWidget(home_mid_wrap)       # 0: Files + Workspace
        self.center_stack.addWidget(jobs_view)           # 1: Jobs & Groups
        self.center_stack.addWidget(search_view)         # 2: Search
        self.center_stack.addWidget(links_view)          # 3: Links
        self.center_stack.addWidget(self.shot_editor)    # 4: Screenshot / Image Editor
        self._workflow_canvas = None  # Lazy-loaded at index 5 on first open

        # RIGHT COLUMN: Workspace-owned panel (title, @-note, labels, Export buttons)
        self.workspace_inspector = WorkspaceInspectorPane(self.store, self.thumbnails)
        self._closing = False
        self._export_check_in_flight = False
        self._export_check_pending = False
        self._active_export_task: _ExportCheckTask | None = None
        self._last_export_check_ts = 0.0
        self.bus = AppEventBus(self)
        self.dirty_views = DirtyViewScheduler(self)
        self.bus.labels_changed.connect(self._bus_on_labels_changed)
        self.bus.tags_changed.connect(self._bus_on_tags_changed)
        self.bus.schema_changed.connect(self._bus_on_schema_changed)
        self.bus.workspaces_changed.connect(self._bus_on_workspaces_changed)
        self.bus.active_workspace_changed.connect(self._bus_on_active_workspace_changed)
        self.bus.jobs_changed.connect(self._bus_on_jobs_changed)
        self.bus.links_changed.connect(self._bus_on_links_changed)
        self.bus.exports_changed.connect(self._bus_on_exports_changed)
        self.bus.folder_fs_changed.connect(self._bus_on_folder_fs_changed)
        self.bus.workflow_changed.connect(self._bus_on_workflow_event)
        self.workspace_inspector.save_prompt_requested.connect(self._save_prompt_bundle)
        self.workspace_inspector.export_requested.connect(self._save_prompt_bundle)
        self.workspace_inspector.workflow_requested.connect(self._open_workflow_canvas)
        self.workspace_inspector.customize_fields_requested.connect(self._open_label_panel_editor)
        self.workspace_inspector.domain_pack_selected.connect(self._on_workspace_domain_selected)
        self.workspace_inspector.reference_clicked.connect(self._jump_to_reference)
        self.workspace_inspector.workspace_saved.connect(self._on_workspace_labels_saved)
        self.workspace_inspector.save_state_changed.connect(self._on_inspector_save_state_changed)
        self.workspace_inspector.tag_suggestion_delete_requested.connect(self._on_delete_tag_suggestion)
        self.workspace_inspector.status_message.connect(self._show_temp_message)
        self.workspace_inspector.load_workspace(self.workspace.active_workspace_id())
        self._register_dirty_views()

        self.right_panel = QWidget()
        self.right_panel.setObjectName("rightPanel")
        self.right_panel.setMinimumWidth(320)
        right_lay = QVBoxLayout(self.right_panel)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.addWidget(self.workspace_inspector, 1)

        self.center_stack.setMinimumWidth(420)
        self._clamping_splitter = False
        self.splitter = _ExplorerSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.left_panel)
        self.splitter.addWidget(self.center_stack)
        self.splitter.addWidget(self.right_panel)
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, False)
        self.splitter.setCollapsible(2, False)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setStretchFactor(2, 1)
        self.splitter.setSizes(self._sanitize_splitter_sizes(config.splitter_sizes))
        QTimer.singleShot(
            0,
            lambda: (
                self.splitter.setSizes(self._sanitize_splitter_sizes(self.config.splitter_sizes)),
                self.mid_splitter.setSizes(self._sanitize_mid_sizes(self.config.mid_splitter_sizes)),
            )
            if self.center_stack.currentIndex() == 0
            and not self.left_panel.isHidden()
            and not self.right_panel.isHidden()
            and not self.workspace.isHidden()
            else None,
        )
        self.splitter.splitterMoved.connect(self._on_main_splitter_moved)
        self.splitter.handle_double_clicked.connect(self._on_splitter_handle_double_clicked)
        self.mid_splitter.splitterMoved.connect(lambda _p, _i: cancel_animation(self.mid_splitter, "splitter"))

        # Slim vertical restore strips shown ONLY when left or right panel is hidden
        self.left_restore_strip = QFrame()
        self.left_restore_strip.setObjectName("sidePanel")
        self.left_restore_strip.setFixedWidth(28)
        self.left_restore_strip.setStyleSheet("QFrame#sidePanel { border-right: 1px solid #2B2B2B; }")
        lrs_lay = QVBoxLayout(self.left_restore_strip)
        lrs_lay.setContentsMargins(2, 6, 2, 6)
        self.left_restore_btn = QPushButton()
        self.left_restore_btn.setObjectName("iconBtn")
        self.left_restore_btn.setIcon(lucide_icon("panel-left", size=14))
        self.left_restore_btn.setFixedSize(24, 24)
        self.left_restore_btn.setToolTip("Show Folders Panel (Ctrl+B)")
        self.left_restore_btn.clicked.connect(lambda: self._toggle_folders_panel(True))
        lrs_lay.addWidget(self.left_restore_btn)
        lrs_lay.addStretch(1)
        self.left_restore_strip.setVisible(False)

        self.right_restore_strip = QFrame()
        self.right_restore_strip.setObjectName("sidePanel")
        self.right_restore_strip.setFixedWidth(28)
        self.right_restore_strip.setStyleSheet("QFrame#sidePanel { border-left: 1px solid #2B2B2B; }")
        rrs_lay = QVBoxLayout(self.right_restore_strip)
        rrs_lay.setContentsMargins(2, 6, 2, 6)
        self.right_restore_btn = QPushButton()
        self.right_restore_btn.setObjectName("iconBtn")
        self.right_restore_btn.setIcon(lucide_icon("panel-right", size=14))
        self.right_restore_btn.setFixedSize(24, 24)
        self.right_restore_btn.setToolTip("Show Labels Panel")
        self.right_restore_btn.clicked.connect(lambda: self._toggle_labels_panel(True))
        rrs_lay.addWidget(self.right_restore_btn)
        rrs_lay.addStretch(1)
        self.right_restore_strip.setVisible(False)

        # Startup banner shown if the app reopens with any main panel hidden
        self.restore_layout_banner = QFrame()
        self.restore_layout_banner.setObjectName("wsUndoBanner")
        self.restore_layout_banner.setFixedHeight(32)
        self.restore_layout_banner.setVisible(False)
        rlb_lay = QHBoxLayout(self.restore_layout_banner)
        rlb_lay.setContentsMargins(10, 2, 8, 2)
        rlb_lay.setSpacing(8)
        rlb_ico = QLabel()
        rlb_ico.setPixmap(lucide_pixmap("info", color="#4FC1FF", size=14))
        rlb_lay.addWidget(rlb_ico)
        self.restore_layout_label = QLabel("Some panels are hidden.")
        rlb_lay.addWidget(self.restore_layout_label, 1)
        self.restore_layout_btn = QPushButton("Restore layout")
        self.restore_layout_btn.setObjectName("primaryBtn")
        self.restore_layout_btn.setFixedHeight(23)
        self.restore_layout_btn.setStyleSheet("padding: 1px 10px; font-size: 8pt;")
        self.restore_layout_btn.setToolTip("Show all main panels without changing folder or workspace (Alt+Home)")
        self.restore_layout_btn.clicked.connect(self.go_home_layout)
        rlb_lay.addWidget(self.restore_layout_btn)
        rlb_close = QPushButton()
        rlb_close.setObjectName("iconBtn")
        rlb_close.setIcon(lucide_icon("x", size=12))
        rlb_close.setFixedSize(22, 22)
        rlb_close.setToolTip("Dismiss")
        rlb_close.clicked.connect(lambda: self.restore_layout_banner.setVisible(False))
        rlb_lay.addWidget(rlb_close)

        shell_row = QHBoxLayout()
        shell_row.setContentsMargins(0, 0, 0, 0)
        shell_row.setSpacing(0)
        shell_row.addWidget(self.left_restore_strip)
        shell_row.addWidget(self.splitter, 1)
        shell_row.addWidget(self.right_restore_strip)

        central = QWidget()
        c_lay = QVBoxLayout(central)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(0)
        c_lay.addWidget(self.restore_layout_banner)
        c_lay.addLayout(shell_row, 1)
        self.setCentralWidget(central)

        # Apply saved panel visibility & show Restore layout banner if any main panel starts hidden
        self._apply_panel_visibility(
            left=bool(config.left_panel_visible),
            workspace=bool(config.workspace_panel_visible),
            right=bool(config.right_panel_visible),
            persist=False,
        )
        hidden_on_start = [
            name
            for name, vis in (
                ("Folders", bool(config.left_panel_visible)),
                ("Workspace", bool(config.workspace_panel_visible)),
                ("Labels", bool(config.right_panel_visible)),
            )
            if not vis
        ]
        if hidden_on_start:
            self.restore_layout_label.setText(
                f"Hidden panel(s): {', '.join(hidden_on_start)}. Click Restore layout to show all panels."
            )
            self.restore_layout_banner.setVisible(True)

        self.inspector.more_details.set_expanded(config.more_details_expanded)
        self.workspace_inspector.more_details.set_expanded(
            bool(getattr(config, "inspector_more_expanded", False) or config.ws_more_details_expanded)
        )
        self.workspace_inspector.more_details.toggled.connect(self._on_ws_more_details_toggled)
        self.search_pane.more_filters.set_expanded(config.more_filters_expanded)

        self._build_status_bar()
        self._build_menu_bar()
        self._build_shortcuts()
        self._apply_current_theme()

        # Install ~1s hover tooltip delay + disabled-widget tooltip support
        app = QApplication.instance()
        if isinstance(app, QApplication):
            self._tooltip_filter = install_tooltip_policy(app)
        enable_tooltips_recursively(self)

        # Apply remembered thumbnail scales
        self.explorer.set_thumb_scale(getattr(config, "explorer_thumb_scale", 1.0))
        self.workspace.set_thumb_scale(getattr(config, "workspace_thumb_scale", 1.0))

        # Install event filters for mouse side buttons, zoom, and outside-click selection clearing
        self._nav_filter = _NavEventFilter(self)
        self._zoom_filter = _ZoomEventFilter(self)
        self._sel_dismiss_filter = _SelectionDismissFilter(self)
        if app is not None:
            app.installEventFilter(self._nav_filter)
            app.installEventFilter(self._zoom_filter)
            app.installEventFilter(self._sel_dismiss_filter)

        # Brief auto-hiding zoom pill in status bar
        self._zoom_hide_timer = QTimer(self)
        self._zoom_hide_timer.setSingleShot(True)
        self._zoom_hide_timer.setInterval(1600)
        self._zoom_hide_timer.timeout.connect(lambda: self.zoom_badge.setVisible(False))

        # Signal wiring
        self.explorer.selection_changed.connect(self._on_selection_changed)
        self.explorer.folder_changed.connect(self._on_folder_changed)
        self.explorer.sort_changed.connect(self._on_explorer_sort_changed)
        self.explorer.view_mode_changed.connect(self._on_explorer_view_mode_changed)
        self.explorer.quick_preview_requested.connect(self._open_quick_preview)
        self._qp_active = False
        self._quick_preview_source: str = ""  # "" | "browser" | "workspace"
        self._quick_preview_ws_row_id: str = ""
        self.inspector._large_overlay.step_requested.connect(self._step_quick_preview)
        self.inspector._large_overlay.jump_requested.connect(self._jump_quick_preview)
        self.inspector._large_overlay.closed.connect(self._on_quick_preview_closed)
        self.explorer.file_activated.connect(self._on_file_activated)
        self.explorer.workspace_add_requested.connect(self._on_explorer_ws_add)
        self.explorer.workspace_remove_requested.connect(self._on_explorer_ws_remove)
        self.explorer.fs_changed.connect(self.bus.folder_fs_changed.emit)
        self.explorer.set_workspace_membership_fn(self._explorer_ws_member_paths)
        self.explorer.add_to_job_requested.connect(self._add_paths_to_job_dialog)
        self.explorer.link_files_requested.connect(self._link_selected_files_dialog)
        self.explorer.back_requested.connect(self.nav_back)
        self.explorer.forward_requested.connect(self.nav_forward)
        self.explorer.refresh_requested.connect(lambda: self._check_exports_in_background(force=True))
        self.explorer.external_fs_changed.connect(self.bus.folder_fs_changed.emit)
        self.explorer.status_message.connect(self._show_temp_message)

        self.workspace.item_selected.connect(self._on_workspace_item_selected)
        self.workspace.item_edit_requested.connect(self._open_image_editor)
        self.workspace.item_note_requested.connect(self._open_item_note_dialog)
        self.workspace.quick_preview_requested.connect(self._open_workspace_quick_preview)
        self.workspace.reveal_in_browser_requested.connect(self._reveal_file_in_browser)
        self.workspace.workspace_changed.connect(self._on_workspace_changed)
        self.workspace.active_workspace_changed.connect(self._on_active_workspace_changed)
        self.workspace.sidebar_state_changed.connect(self._on_ws_sidebar_state_changed)
        self.workspace.workflow_requested.connect(self._open_workflow_canvas)
        self.workspace.status_message.connect(self._show_temp_message)

        self.shot_editor.closed.connect(self.return_to_files)
        self.shot_editor.state_saved.connect(self._on_editor_state_saved)
        self.shot_editor.side_panel_state_changed.connect(self._on_editor_side_state_changed)
        self.shot_editor.status_hint.connect(self._on_editor_status_hint)
        self.shot_editor.item_title_edit.textChanged.connect(lambda _t: self._sync_window_title())
        self.workspace_inspector.title_edit.textChanged.connect(lambda _t: self._sync_window_title())
        self.center_stack.currentChanged.connect(lambda _i: self._sync_window_title())
        if hasattr(self.inspector, "_large_overlay"):
            self.inspector._large_overlay.opened.connect(lambda _t: self._sync_window_title())
            self.inspector._large_overlay.closed.connect(self._sync_window_title)
        self.shot_editor.set_side_panel_width(config.editor_side_width)
        self.shot_editor.set_side_panel_visible(config.editor_side_visible)
        self._editor_sc_filter = _EditorShortcutFilter(self)
        if app is not None:
            app.installEventFilter(self._editor_sc_filter)

        self.inspector.saved.connect(self._on_label_saved)
        self.inspector.status_message.connect(self._show_temp_message)
        self.inspector.file_id_changed.connect(self._on_active_file_id_changed)
        self.inspector.reference_clicked.connect(self._jump_to_reference)
        self.inspector.back_requested.connect(self._jump_back)
        self.inspector.bulk_add_to_job_requested.connect(self._add_paths_to_job_dialog)
        self.inspector.bulk_updated.connect(self._on_bulk_updated)
        self.inspector.save_prompt_requested.connect(self._save_prompt_bundle)
        self.inspector.screenshot_updated.connect(lambda _sid: self.workspace.refresh())
        self.inspector.preview_height_changed.connect(self._on_preview_height_changed)
        self.inspector.tag_suggestion_delete_requested.connect(self._on_delete_tag_suggestion)

        self.links_pane.open_file_requested.connect(self._jump_to_reference)
        self.links_pane.open_group_requested.connect(self._open_group_board)
        self.links_pane.groups_changed.connect(self._refresh_groups_everywhere)
        self.links_pane.status_message.connect(self._show_temp_message)

        self.groups_list.group_selected.connect(self._open_group_board)
        self.groups_list.open_in_workspace_requested.connect(self.open_job_in_workspace)
        self.groups_list.open_workflow_requested.connect(self.open_workflow_for_job)
        self.groups_list.groups_changed.connect(self._refresh_groups_everywhere)

        self.job_board.open_file_requested.connect(self._jump_to_reference)
        self.job_board.open_in_workspace_requested.connect(self.open_job_in_workspace)
        self.job_board.open_workflow_requested.connect(self.open_workflow_for_job)
        self.job_board.groups_changed.connect(self._refresh_groups_everywhere)
        self.job_board.status_message.connect(self._show_temp_message)

        self.search_pane.set_workspace_name_getter(self.workspace.active_workspace_name)
        self.search_pane.open_file_requested.connect(self._jump_to_reference)
        self.search_pane.reveal_in_browser_requested.connect(self._reveal_file_in_browser)
        self.search_pane.add_to_workspace_requested.connect(
            lambda ps: self.workspace.add_files([Path(ps)]) if ps and Path(ps).exists() else None
        )
        self.search_pane.status_message.connect(self._show_temp_message)

        self._update_counts(0)
        if self.explorer.current_folder:
            self._push_history({"kind": "folder", "path": self.explorer.current_folder})
        if recovered_from_crash:
            self._show_temp_message(
                "Previous session did not close cleanly — database recovered automatically.",
                8000,
            )
        if not config.first_run_guide_shown:
            config.first_run_guide_shown = True
            config.save(data_paths["root"])
            QTimer.singleShot(250, self._show_quick_guide)
        self.store.reconcile_workspace_statuses()
        self.explorer.update_file_statuses()
        self.workspace.refresh()
        self._sync_window_title()
        QTimer.singleShot(800, lambda: self._check_exports_in_background(force=True))

    def _build_menu_bar(self) -> None:
        """Native QMainWindow menu bar with Home icon as its first action (never uses setMenuWidget)."""
        mb = self.menuBar()
        mb.clear()

        # Always-visible Home icon directly inside the native QMenuBar (safe with C++ QMainWindow::menuBar())
        self.home_layout_action = mb.addAction(lucide_icon("house", size=14), "")
        self.home_layout_action.setToolTip(
            "Home Layout (Alt+Home) — Return to main screen with all panels (keeps current folder & workspace)"
        )
        self.home_layout_action.triggered.connect(self.go_home_layout)

        # ---------------- FILE ----------------
        self.menu_file = mb.addMenu("&File")
        self.menu_file.setToolTipsVisible(True)
        self.act_add_files = self.menu_file.addAction("Add Files to Workspace…")
        self.act_add_files.setToolTip("Pick files to reference in the active workspace")
        self.act_add_files.triggered.connect(self._browse_add_files_to_workspace)
        self.act_open_corel = self.menu_file.addAction("Open in CorelDRAW")
        self.act_open_corel.setToolTip("Open the selected .cdr file in CorelDRAW")
        self.act_open_corel.setVisible(False)
        self.act_open_corel.triggered.connect(self._menu_open_corel)
        self.act_open_default = self.menu_file.addAction("Open in Default App")
        self.act_open_default.setToolTip("Open the selected file")
        self.act_open_default.triggered.connect(self._menu_open_default)
        self.menu_file.addSeparator()
        self.menu_workspace = self.menu_file.addMenu("Workspace")
        self.menu_workspace.setToolTipsVisible(True)
        self.act_ws_new = self.menu_workspace.addAction("New Workspace…")
        self.act_ws_new.setToolTip("Create a new named workspace")
        self.act_ws_new.triggered.connect(lambda: self.workspace.create_workspace_dialog(is_temp=False))
        self.act_ws_temp = self.menu_workspace.addAction("New Temporary Workspace")
        self.act_ws_temp.setToolTip("Create a quick scratch workspace")
        self.act_ws_temp.triggered.connect(self.workspace.create_temporary_workspace)
        self.act_ws_rename = self.menu_workspace.addAction("Rename Workspace…")
        self.act_ws_rename.setToolTip("Rename the active workspace")
        self.act_ws_rename.triggered.connect(lambda: self.workspace.rename_workspace_dialog())
        self.act_ws_duplicate = self.menu_workspace.addAction("Duplicate Workspace")
        self.act_ws_duplicate.setToolTip("Copy the active workspace and its references")
        self.act_ws_duplicate.triggered.connect(lambda: self.workspace.duplicate_workspace())
        self.menu_workspace.addSeparator()
        self.act_ws_add_selected = self.menu_workspace.addAction("Add Selected Files")
        self.act_ws_add_selected.setToolTip("Add selected browser files to the active workspace")
        self.act_ws_add_selected.triggered.connect(self.workspace.add_current_selection)
        self.act_ws_paste_shot = self.menu_workspace.addAction("Paste Files or Screenshot")
        self.act_ws_paste_shot.setToolTip("Paste clipboard image or file paths into this workspace")
        self.act_ws_paste_shot.triggered.connect(self.workspace.paste_from_clipboard)
        self.act_ws_open_workflow = self.menu_workspace.addAction("Open Workflow Canvas")
        self.act_ws_open_workflow.setToolTip("Map steps, files, and connections for this workspace")
        self.act_ws_open_workflow.triggered.connect(self._open_workflow_canvas)
        self.menu_workspace.addSeparator()
        self.act_ws_clear = self.menu_workspace.addAction("Clear References…")
        self.act_ws_clear.setToolTip("Remove all references from this workspace (originals stay safe)")
        self.act_ws_clear.triggered.connect(self.workspace.clear_with_confirm)
        self.menu_workspace.addSeparator()
        self.act_ws_delete = self.menu_workspace.addAction("Delete Workspace…")
        self.act_ws_delete.setToolTip("Delete the active workspace (originals stay safe)")
        self.act_ws_delete.triggered.connect(lambda: self.workspace.delete_workspace_with_confirm())
        self.act_ws_undo_delete = self.menu_workspace.addAction("Undo Remove / Delete")
        self.act_ws_undo_delete.setToolTip("Restore the last removed reference or deleted workspace")
        self.act_ws_undo_delete.triggered.connect(self.workspace.undo_last_removal)
        self.menu_workspace.addSeparator()
        self.act_ws_toggle_list = self.menu_workspace.addAction("Expand Workspace Rail")
        self.act_ws_toggle_list.setToolTip("Show or collapse the workspace switcher rail")
        self.act_ws_toggle_list.setCheckable(True)
        self.act_ws_toggle_list.setChecked(self.workspace.is_sidebar_expanded())
        self.act_ws_toggle_list.triggered.connect(self.workspace.set_sidebar_visible)
        self.menu_file.addSeparator()
        self.act_export_refs = self.menu_file.addAction("Export with References…")
        self.act_export_refs.setToolTip("Export structured prompt referencing original file paths")
        self.act_export_refs.triggered.connect(lambda: self._save_prompt_bundle("references"))
        self.act_export_res = self.menu_file.addAction("Export with Resources…")
        self.act_export_res.setToolTip("Export structured prompt bundled with copied resource files")
        self.act_export_res.triggered.connect(lambda: self._save_prompt_bundle("resources"))
        self.act_save_prompt = self.menu_file.addAction("Repeat Last Export")
        self.act_save_prompt.setToolTip("Save current view or repeat the last export (Ctrl+S)")
        self.act_save_prompt.setShortcut(QKeySequence("Ctrl+S"))
        self.act_save_prompt.triggered.connect(self._on_ctrl_s)
        self.act_open_output = self.menu_file.addAction("Open Output Folder")
        self.act_open_output.setToolTip("Open the folder where exported prompts are saved")
        self.act_open_output.triggered.connect(self._open_output_folder)
        self.menu_file.addSeparator()
        self.act_backup_now = self.menu_file.addAction("Backup Now")
        self.act_backup_now.setToolTip("Create a local backup of your database and captures")
        self.act_backup_now.triggered.connect(self._backup_now)
        self.act_restore_backup = self.menu_file.addAction("Restore Backup…")
        self.act_restore_backup.setToolTip("Inspect or restore a saved local backup")
        self.act_restore_backup.triggered.connect(self._open_settings_backups)
        self.menu_file.addSeparator()
        self.act_exit = self.menu_file.addAction("Exit")
        self.act_exit.setToolTip("Close Labelit (Ctrl+Q)")
        self.act_exit.setShortcut(QKeySequence("Ctrl+Q"))
        self.act_exit.triggered.connect(self.close)
        self.menu_file.aboutToShow.connect(self._update_file_menu_state)

        # ---------------- EDIT ----------------
        self.menu_edit = mb.addMenu("&Edit")
        self.menu_edit.setToolTipsVisible(True)
        self.act_undo = self.menu_edit.addAction("Undo")
        self.act_undo.setToolTip("Undo the last action in the active panel (Ctrl+Z)")
        self.act_undo.setShortcut(QKeySequence("Ctrl+Z"))
        self.act_undo.triggered.connect(self._undo_last_edit)
        self.act_redo = self.menu_edit.addAction("Redo")
        self.act_redo.setToolTip("Redo the last undone action (Ctrl+Y)")
        self.act_redo.setShortcut(QKeySequence("Ctrl+Y"))
        self.act_redo.triggered.connect(self._redo_last_edit)
        self.menu_edit.addSeparator()
        self.act_cut = self.menu_edit.addAction("Cut")
        self.act_cut.setToolTip("Cut selected text or files to the clipboard (Ctrl+X)")
        self.act_cut.setShortcut(QKeySequence("Ctrl+X"))
        self.act_cut.triggered.connect(self._on_cut_action)
        self.act_copy = self.menu_edit.addAction("Copy")
        self.act_copy.setToolTip("Copy selected text, marks, nodes, or files (Ctrl+C)")
        self.act_copy.setShortcut(QKeySequence("Ctrl+C"))
        self.act_copy.triggered.connect(self._on_copy_shortcut)
        self.act_paste = self.menu_edit.addAction("Paste")
        self.act_paste.setToolTip("Paste from the clipboard into the active view (Ctrl+V)")
        self.act_paste.setShortcut(QKeySequence("Ctrl+V"))
        self.act_paste.triggered.connect(self._on_paste_shortcut)
        self.act_duplicate = self.menu_edit.addAction("Duplicate")
        self.act_duplicate.setToolTip("Duplicate the selected mark or workflow item (Ctrl+D)")
        self.act_duplicate.setShortcut(QKeySequence("Ctrl+D"))
        self.act_duplicate.triggered.connect(self._on_duplicate_action)
        self.act_delete = self.menu_edit.addAction("Delete")
        self.act_delete.setToolTip("Delete the selected mark or workflow item (Delete)")
        self.act_delete.setShortcut(QKeySequence("Delete"))
        self.act_delete.triggered.connect(self._on_delete_action)
        self.menu_edit.addSeparator()
        self.act_select_all = self.menu_edit.addAction("Select All")
        self.act_select_all.setToolTip("Select everything in the active view (Ctrl+A)")
        self.act_select_all.setShortcut(QKeySequence("Ctrl+A"))
        self.act_select_all.triggered.connect(self._on_select_all_action)
        self.act_find = self.menu_edit.addAction("Find All Files")
        self.act_find.setToolTip("Search or filter the active view (Ctrl+F)")
        self.act_find.setShortcut(QKeySequence("Ctrl+F"))
        self.act_find.triggered.connect(self._open_search)
        self.menu_edit.addSeparator()
        self.act_edit_label_panel = self.menu_edit.addAction("Customize Fields…")
        self.act_edit_label_panel.setToolTip("Add, rename, reorder, or pick presets for label fields")
        self.act_edit_label_panel.triggered.connect(self._open_label_panel_editor)
        self.menu_edit.aboutToShow.connect(self._update_edit_menu_state)

        # ---------------- VIEW ----------------
        self.menu_view = mb.addMenu("&View")
        self.menu_view.setToolTipsVisible(True)
        self.act_view_list = self.menu_view.addAction("List")
        self.act_view_list.setToolTip("Show files in a compact detail table")
        self.act_view_list.setCheckable(True)
        self.act_view_list.triggered.connect(lambda: (self.return_to_files(), self.explorer.set_view_mode("list")))
        self.act_view_thumbs = self.menu_view.addAction("Thumbnails")
        self.act_view_thumbs.setToolTip("Show files as a visual thumbnail grid")
        self.act_view_thumbs.setCheckable(True)
        self.act_view_thumbs.triggered.connect(lambda: (self.return_to_files(), self.explorer.set_view_mode("grid")))
        self.menu_sort = self.menu_view.addMenu("Sort")
        self.menu_sort.setToolTipsVisible(True)
        self.explorer.populate_sort_menu(self.menu_sort)
        self.menu_sort.aboutToShow.connect(lambda: self.explorer.populate_sort_menu(self.menu_sort))
        self.act_refresh = self.menu_view.addAction("Refresh")
        self.act_refresh.setToolTip("Reload the current view from disk (F5)")
        self.act_refresh.setShortcut(QKeySequence("F5"))
        self.act_refresh.triggered.connect(self.explorer.refresh)
        self.act_show_hidden = self.menu_view.addAction("Show Hidden Items")
        self.act_show_hidden.setToolTip("Show or hide hidden system files in the browser")
        self.act_show_hidden.setCheckable(True)
        self.act_show_hidden.setChecked(self.config.show_hidden_items)
        self.act_show_hidden.toggled.connect(self._toggle_show_hidden_items)
        self.menu_view.addSeparator()
        self.act_zoom_in = self.menu_view.addAction("Zoom In")
        self.act_zoom_in.setToolTip("Zoom in on the active view (Ctrl++)")
        self.act_zoom_in.setShortcut(QKeySequence("Ctrl++"))
        self.act_zoom_in.triggered.connect(lambda: self.dispatch_zoom("in", use_pointer=False))
        self.act_zoom_out = self.menu_view.addAction("Zoom Out")
        self.act_zoom_out.setToolTip("Zoom out on the active view (Ctrl+-)")
        self.act_zoom_out.setShortcut(QKeySequence("Ctrl+-"))
        self.act_zoom_out.triggered.connect(lambda: self.dispatch_zoom("out", use_pointer=False))
        self.act_zoom_fit = self.menu_view.addAction("Zoom Reset / Fit")
        self.act_zoom_fit.setToolTip("Reset zoom to default or fit content (Ctrl+0)")
        self.act_zoom_fit.setShortcut(QKeySequence("Ctrl+0"))
        self.act_zoom_fit.triggered.connect(lambda: self.dispatch_zoom("reset", use_pointer=False))
        self.menu_view.addSeparator()
        self.act_toggle_folders = self.menu_view.addAction("Show Folders Panel")
        self.act_toggle_folders.setToolTip("Show or hide the left folders sidebar (Ctrl+B)")
        self.act_toggle_folders.setCheckable(True)
        self.act_toggle_folders.setChecked(True)
        self.act_toggle_folders.setShortcut(QKeySequence("Ctrl+B"))
        self.act_toggle_folders.toggled.connect(self._toggle_folders_panel)
        self.act_toggle_workspace = self.menu_view.addAction("Show Workspace Panel")
        self.act_toggle_workspace.setToolTip("Show or hide the bottom workspace tray")
        self.act_toggle_workspace.setCheckable(True)
        self.act_toggle_workspace.setChecked(True)
        self.act_toggle_workspace.toggled.connect(self._toggle_workspace_panel)
        self.act_toggle_labels = self.menu_view.addAction("Show Labels Panel")
        self.act_toggle_labels.setToolTip("Show or hide the right inspector panel")
        self.act_toggle_labels.setCheckable(True)
        self.act_toggle_labels.setChecked(True)
        self.act_toggle_labels.toggled.connect(self._toggle_labels_panel)
        self.act_home_layout = self.menu_view.addAction("Home Layout (Show All Panels)")
        self.act_home_layout.setToolTip("Return to Files and show every panel (Alt+Home)")
        self.act_home_layout.setShortcut(QKeySequence("Alt+Home"))
        self.act_home_layout.triggered.connect(self.go_home_layout)
        self.act_reset_layout = self.menu_view.addAction("Reset Layout")
        self.act_reset_layout.setToolTip("Restore default panel sizes and visibility")
        self.act_reset_layout.triggered.connect(self.reset_layout)
        self.menu_view.addSeparator()
        self.menu_theme = self.menu_view.addMenu("Theme")
        self.menu_theme.setToolTipsVisible(True)
        self.theme_actions: dict[str, QAction] = {}
        for mode, lbl in (("dark_modern", "Dark Modern (default)"), ("system", "Follow System"), ("light", "Light")):
            a = self.menu_theme.addAction(lbl)
            a.setCheckable(True)
            a.triggered.connect(lambda _c=False, m=mode: self._set_theme(m))
            self.theme_actions[mode] = a
        self.act_fullscreen = self.menu_view.addAction("Full Screen")
        self.act_fullscreen.setToolTip("Toggle full screen window (F11)")
        self.act_fullscreen.setCheckable(True)
        self.act_fullscreen.setShortcut(QKeySequence("F11"))
        self.act_fullscreen.triggered.connect(self._toggle_fullscreen)
        self.menu_view.aboutToShow.connect(self._update_view_menu_state)

        # ---------------- GO ----------------
        self.menu_go = mb.addMenu("&Go")
        self.menu_go.setToolTipsVisible(True)
        self.act_go_back = self.menu_go.addAction("Back")
        self.act_go_back.setToolTip("Return to the previous view or folder (Alt+Left)")
        self.act_go_back.setShortcut(QKeySequence("Alt+Left"))
        self.act_go_back.triggered.connect(self.nav_back)
        self.act_go_fwd = self.menu_go.addAction("Forward")
        self.act_go_fwd.setToolTip("Go forward in folder history (Alt+Right)")
        self.act_go_fwd.setShortcut(QKeySequence("Alt+Right"))
        self.act_go_fwd.triggered.connect(self.nav_forward)
        self.act_go_up = self.menu_go.addAction("Up One Folder")
        self.act_go_up.setToolTip("Open the parent folder (Alt+Up)")
        self.act_go_up.setShortcut(QKeySequence("Alt+Up"))
        self.act_go_up.triggered.connect(self.explorer.go_up)
        self.menu_go.addSeparator()
        self.act_go_home = self.menu_go.addAction("Library Home")
        self.act_go_home.setToolTip("Jump to your configured library root folder")
        self.act_go_home.triggered.connect(self._go_library_root)
        self.act_go_folder = self.menu_go.addAction("Go to Folder…")
        self.act_go_folder.setToolTip("Focus the address bar to type or paste a folder path (Ctrl+L)")
        self.act_go_folder.setShortcut(QKeySequence("Ctrl+L"))
        self.act_go_folder.triggered.connect(self._go_to_folder_prompt)
        self.menu_go.addSeparator()
        self.menu_go_workspaces = self.menu_go.addMenu("Switch Workspace")
        self.menu_go_workspaces.setToolTipsVisible(True)
        self.menu_go_workspaces.aboutToShow.connect(self._populate_go_workspaces_menu)
        self.menu_go.aboutToShow.connect(self._update_go_menu_state)

        # ---------------- ANNOTATE ----------------
        self.menu_annotate = mb.addMenu("&Annotate")
        self.menu_annotate.setToolTipsVisible(True)
        from app.ui.screenshot_editor import TOOLS

        self.annotate_tool_actions: dict[str, QAction] = {}
        self._annotate_tool_labels: dict[str, str] = {}
        for key, label in TOOLS:
            a = self.menu_annotate.addAction(label)
            a.setCheckable(True)
            a.setToolTip(f"Switch to the {label} tool")
            a.triggered.connect(lambda _c=False, k=key: self.shot_editor.set_tool(k))
            self.annotate_tool_actions[key] = a
            self._annotate_tool_labels[key] = label
        self.menu_annotate.addSeparator()
        self.act_clear_crop = self.menu_annotate.addAction("Clear Crop")
        self.act_clear_crop.setToolTip("Remove the active crop region")
        self.act_clear_crop.triggered.connect(self.shot_editor.clear_crop)
        self.menu_annotate.aboutToShow.connect(self._update_annotate_menu_state)
        # Show the Annotate menu ONLY while the Screenshot Editor is open
        self.menu_annotate.menuAction().setVisible(False)

        # ---------------- TOOLS ----------------
        self.menu_tools = mb.addMenu("&Tools")
        self.menu_tools.setToolTipsVisible(True)
        self.act_tools_workflow = self.menu_tools.addAction("Workflow Canvas")
        self.act_tools_workflow.setToolTip("Map steps, files, and connections visually")
        self.act_tools_workflow.triggered.connect(self._open_workflow_canvas)
        self.act_jobs = self.menu_tools.addAction("Jobs && Groups")
        self.act_jobs.setToolTip("Organize related files into projects or jobs")
        self.act_jobs.triggered.connect(lambda: self._switch_center_view(1))
        self.act_links = self.menu_tools.addAction("Links && Mentions")
        self.act_links.setToolTip("See every connection and @mention across files")
        self.act_links.triggered.connect(lambda: (self.links_pane.refresh(), self._switch_center_view(3)))
        self.act_tools_search = self.menu_tools.addAction("Search All Files")
        self.act_tools_search.setToolTip("Search by name, labels, tags, or notes")
        self.act_tools_search.triggered.connect(self._open_search)
        self.menu_tools.addSeparator()
        self.act_elem_types = self.menu_tools.addAction("Annotation Tags…")
        self.act_elem_types.setToolTip("Customize label categories used on image marks")
        self.act_elem_types.triggered.connect(self._open_element_types)
        self.act_quick_open = self.menu_tools.addAction("Quick Open…")
        self.act_quick_open.setToolTip("Jump straight to any file or workspace (Ctrl+P)")
        self.act_quick_open.setShortcut(QKeySequence("Ctrl+P"))
        self.act_quick_open.triggered.connect(self._open_quick_open)
        self.act_commands = self.menu_tools.addAction("Command Palette…")
        self.act_commands.setToolTip("Run any action by typing its name (Ctrl+Shift+P)")
        self.act_commands.setShortcut(QKeySequence("Ctrl+Shift+P"))
        self.act_commands.triggered.connect(self._open_command_palette)
        self.menu_tools.addSeparator()
        self.act_settings = self.menu_tools.addAction("Settings && Backups…")
        self.act_settings.setToolTip("Change theme, folders, and manage local backups (Ctrl+,)")
        self.act_settings.setShortcut(QKeySequence("Ctrl+,"))
        self.act_settings.triggered.connect(self._open_settings_backups)
        self.menu_tools.aboutToShow.connect(self._update_tools_menu_state)

        # ---------------- HELP ----------------
        self.menu_help = mb.addMenu("&Help")
        self.menu_help.setToolTipsVisible(True)
        self.act_guide = self.menu_help.addAction("Quick Guide")
        self.act_guide.setToolTip("Open the step-by-step getting started guide")
        self.act_guide.triggered.connect(self._show_quick_guide)
        self.act_shortcuts = self.menu_help.addAction("Keyboard Shortcuts")
        self.act_shortcuts.setToolTip("View and customize keyboard shortcuts")
        self.act_shortcuts.triggered.connect(self._show_shortcuts_dialog)
        self.menu_help.addSeparator()
        self.act_about = self.menu_help.addAction("About")
        self.act_about.setToolTip("Version and offline privacy details")
        self.act_about.triggered.connect(self._show_about)

        self._build_menu_corner_strip(mb)

    def _build_menu_corner_strip(self, mb) -> None:
        """Compact VS Code-style power-user strip in the right corner of the native QMenuBar."""
        wrap = QWidget(mb)
        wrap.setObjectName("menuCornerStrip")
        wrap.setStyleSheet("QWidget#menuCornerStrip { background: transparent; border: none; }")
        wrap.setFixedHeight(24)
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(4, 0, 6, 0)
        lay.setSpacing(3)

        self.cmd_center_btn = QPushButton("Quick Open")
        self.cmd_center_btn.setObjectName("cmdCenterBtn")
        self.cmd_center_btn.setFixedHeight(20)
        self.cmd_center_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cmd_center_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cmd_center_btn.setToolTip("Jump to any file or workspace (Ctrl+P)")
        self.cmd_center_btn.clicked.connect(self._open_quick_open)
        lay.addWidget(self.cmd_center_btn)

        self.top_cmd_btn = QPushButton()
        self.top_cmd_btn.setObjectName("iconBtn")
        self.top_cmd_btn.setFixedSize(22, 20)
        self.top_cmd_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.top_cmd_btn.setToolTip("Command Palette (Ctrl+Shift+P)")
        self.top_cmd_btn.clicked.connect(self._open_command_palette)
        lay.addWidget(self.top_cmd_btn)

        self.top_wf_btn = QPushButton()
        self.top_wf_btn.setObjectName("iconBtn")
        self.top_wf_btn.setFixedSize(22, 20)
        self.top_wf_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.top_wf_btn.setToolTip("Workflow Canvas")
        self.top_wf_btn.clicked.connect(self._open_workflow_canvas)
        lay.addWidget(self.top_wf_btn)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFixedHeight(14)
        self._top_corner_sep = sep
        lay.addWidget(sep)

        self.top_toggle_left_btn = QPushButton()
        self.top_toggle_left_btn.setObjectName("iconBtn")
        self.top_toggle_left_btn.setFixedSize(22, 20)
        self.top_toggle_left_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.top_toggle_left_btn.setToolTip("Toggle Folders panel (Ctrl+B)")
        self.top_toggle_left_btn.clicked.connect(lambda: self._toggle_folders_panel(self.left_panel.isHidden()))
        lay.addWidget(self.top_toggle_left_btn)

        self.top_toggle_ws_btn = QPushButton()
        self.top_toggle_ws_btn.setObjectName("iconBtn")
        self.top_toggle_ws_btn.setFixedSize(22, 20)
        self.top_toggle_ws_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.top_toggle_ws_btn.setToolTip("Toggle Workspace panel")
        self.top_toggle_ws_btn.clicked.connect(lambda: self._toggle_workspace_panel(self.workspace.isHidden()))
        lay.addWidget(self.top_toggle_ws_btn)

        self.top_toggle_right_btn = QPushButton()
        self.top_toggle_right_btn.setObjectName("iconBtn")
        self.top_toggle_right_btn.setFixedSize(22, 20)
        self.top_toggle_right_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.top_toggle_right_btn.setToolTip("Toggle Labels panel")
        self.top_toggle_right_btn.clicked.connect(lambda: self._toggle_labels_panel(self.right_panel.isHidden()))
        lay.addWidget(self.top_toggle_right_btn)

        self.top_theme_btn = QPushButton()
        self.top_theme_btn.setObjectName("iconBtn")
        self.top_theme_btn.setFixedSize(22, 20)
        self.top_theme_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.top_theme_btn.setToolTip("Switch Light / Dark Modern theme")
        self.top_theme_btn.clicked.connect(self._cycle_light_dark_theme)
        lay.addWidget(self.top_theme_btn)

        self._menu_corner_wrap = wrap
        mb.setCornerWidget(wrap, Qt.Corner.TopRightCorner)
        self._sync_chrome_power_controls()

    def _cycle_light_dark_theme(self) -> None:
        from app.ui.theme import resolve_theme

        eff = resolve_theme(self.config.theme)
        self._set_theme("light" if eff == "dark" else "dark_modern")
        self._sync_chrome_power_controls()

    def _sync_chrome_power_controls(self) -> None:
        from app.ui.theme import resolve_theme, theme_colors

        eff = resolve_theme(self.config.theme)
        c = theme_colors(eff)
        accent = c["link_fg"]
        muted = c["muted"]
        if hasattr(self, "cmd_center_btn"):
            self.cmd_center_btn.setIcon(lucide_icon("search", color=muted, size=12))
            self.cmd_center_btn.setStyleSheet(
                f"QPushButton#cmdCenterBtn {{ background: {c['bg']}; color: {muted}; "
                f"border: 1px solid {c['border']}; border-radius: 4px; padding: 0 8px; font-size: 7.8pt; }}"
                f"QPushButton#cmdCenterBtn:hover {{ border-color: {accent}; color: {c['text_strong']}; background: {c['hover_bg']}; }}"
            )
            self.top_cmd_btn.setIcon(lucide_icon("terminal", color=muted, size=13))
            wf_act = self.is_workflow_active()
            self.top_wf_btn.setIcon(lucide_icon("workflow", color=accent if wf_act else muted, size=13))
            if hasattr(self, "_top_corner_sep"):
                self._top_corner_sep.setStyleSheet(f"color: {c['border']};")
            f_vis = not self.left_panel.isHidden() if hasattr(self, "left_panel") else True
            w_vis = not self.workspace.isHidden() if hasattr(self, "workspace") else True
            l_vis = not self.right_panel.isHidden() if hasattr(self, "right_panel") else True
            editing = self.is_editor_active() or wf_act
            self.top_toggle_left_btn.setEnabled(not editing)
            self.top_toggle_ws_btn.setEnabled(not editing)
            self.top_toggle_right_btn.setEnabled(not editing)
            self.top_toggle_left_btn.setIcon(lucide_icon("panel-left", color=accent if (f_vis and not editing) else muted, size=13))
            self.top_toggle_ws_btn.setIcon(lucide_icon("panel-bottom", color=accent if (w_vis and not editing) else muted, size=13))
            self.top_toggle_right_btn.setIcon(lucide_icon("panel-right", color=accent if (l_vis and not editing) else muted, size=13))
            self.top_theme_btn.setIcon(lucide_icon("sun-moon", color=muted, size=13))
            self.top_theme_btn.setToolTip(
                "Switch to Light theme" if eff == "dark" else "Switch to Dark Modern theme"
            )
        if hasattr(self, "status_view_btn") and hasattr(self, "explorer"):
            is_list = self.explorer.view_mode == "list"
            self.status_view_btn.setIcon(lucide_icon("list" if is_list else "layout-grid", color=muted, size=12))
            self.status_view_btn.setToolTip(
                "View: List — click to switch to Thumbnails"
                if is_list
                else "View: Thumbnails — click to switch to List"
            )
        if hasattr(self, "status_shortcuts_btn"):
            self.status_shortcuts_btn.setIcon(lucide_icon("keyboard", color=muted, size=12))
            self.status_settings_btn.setIcon(lucide_icon("settings", color=muted, size=12))
        if hasattr(self, "status_wf_btn"):
            self.status_wf_btn.setIcon(lucide_icon("workflow", color=accent, size=12))
            self.status_wf_btn.setStyleSheet(
                f"QPushButton {{ background: transparent; border: none; color: {accent}; "
                f"padding: 0 5px; font-size: 7.8pt; font-weight: 600; border-radius: 3px; }}"
                f"QPushButton:hover {{ background: {c['hover_bg']}; }}"
            )

    def _selected_file_for_menu(self) -> Path | None:
        sel = self.explorer.selected_file_paths()
        if sel:
            return sel[0]
        return self.workspace.selected_file_path()

    @staticmethod
    def _short_nav_label(raw: str, limit: int = 28) -> str:
        s = str(raw or "").strip()
        if len(s) <= limit:
            return s
        return s[: limit - 1].rstrip() + "…"

    def _history_entry_label(self, entry: dict | None) -> str:
        if not entry:
            return ""
        kind = entry.get("kind")
        if kind == "folder":
            raw = str(entry.get("path", "") or "")
            p = Path(raw)
            return self._short_nav_label(p.name or raw)
        if kind == "file":
            raw = str(entry.get("path", "") or "")
            if raw:
                return self._short_nav_label(Path(raw).name)
            return "File"
        if kind == "screenshot":
            return "Screenshot"
        if kind in ("home", "gallery"):
            return "Library Home"
        return ""

    @staticmethod
    def _text_widget_undo_redo_state(focus: QWidget | None) -> tuple[bool, bool, bool]:
        """Return (is_editable_text, can_undo, can_redo)."""
        if isinstance(focus, QLineEdit):
            if focus.isReadOnly():
                return (False, False, False)
            return (True, bool(focus.isUndoAvailable()), bool(focus.isRedoAvailable()))
        if isinstance(focus, (QTextEdit, QPlainTextEdit)):
            if focus.isReadOnly():
                return (False, False, False)
            doc = focus.document()
            return (True, bool(doc.isUndoAvailable()), bool(doc.isRedoAvailable()))
        return (False, False, False)

    def _clipboard_can_paste(self, editing_img: bool, wf_active: bool, in_text_rw: bool) -> bool:
        cb = QApplication.clipboard()
        mime = cb.mimeData() if cb is not None else None
        if in_text_rw:
            return bool(mime is not None and mime.hasText())
        if editing_img:
            return self.shot_editor.can_paste_anything()
        if wf_active:
            has_wf_clip = bool(getattr(self._workflow_canvas, "_canvas_clipboard", None))
            return has_wf_clip or bool(mime is not None and mime.hasUrls())
        if mime is None:
            return False
        return bool(mime.hasUrls() or mime.hasImage() or mime.hasText())

    def _update_file_menu_state(self) -> None:
        sel = self.explorer.selected_file_paths()
        target_file = self._selected_file_for_menu()
        has_file = target_file is not None
        is_cdr = bool(target_file is not None and target_file.suffix.lower() == ".cdr")
        is_img = bool(target_file is not None and is_editable_image(target_file))
        ws_id = self.workspace.active_workspace_id()
        editing_img = self.is_editor_active()
        wf_active = self.is_workflow_active()
        on_jobs = not editing_img and not wf_active and self.center_stack.currentIndex() == 1

        # Only show CorelDRAW action when a .cdr file is actually selected (domain-agnostic!)
        self.act_open_corel.setVisible(is_cdr)
        self.act_open_corel.setEnabled(is_cdr)
        self.act_open_default.setText("Open in Image Editor" if is_img else "Open in Default App")
        self.act_open_default.setToolTip(
            "Select a file to open"
            if not has_file
            else (
                f"Open {target_file.name} in the built-in image editor"
                if is_img
                else f"Open {target_file.name} in its default system app"
            )
        )
        self.act_open_default.setEnabled(has_file)

        self.act_ws_add_selected.setEnabled(len(sel) >= 1)
        self.act_ws_add_selected.setText(
            f"Add Selected ({len(sel)})" if len(sel) >= 2 else "Add Selected File"
        )
        has_ws_items = len(self.store.list_workspace_items(ws_id)) > 0
        has_wf_content = self.store.get_workspace_workflow_summary(ws_id, include_details=False)["has_content"]
        can_export = has_ws_items or has_wf_content

        self.act_ws_open_workflow.setText("Workflow Canvas (active)" if wf_active else "Open Workflow Canvas")
        self.act_ws_open_workflow.setToolTip(
            "Already viewing this workspace's workflow canvas"
            if wf_active
            else (
                "Open this workspace's workflow canvas (has content)"
                if has_wf_content
                else "Map steps, files, and connections for this workspace"
            )
        )
        self.act_ws_clear.setEnabled(has_ws_items)
        self.act_ws_clear.setToolTip(
            "Remove all references from this workspace (originals stay safe)"
            if has_ws_items
            else "Workspace is already empty"
        )

        # Ctrl+S saves the active editor/workflow/job, or repeats the last export on Files
        if editing_img:
            self.act_save_prompt.setText("Save Image Marks")
            self.act_save_prompt.setToolTip("Save annotations and edits to this image (Ctrl+S)")
            self.act_save_prompt.setEnabled(True)
        elif wf_active:
            self.act_save_prompt.setText("Save Workflow")
            self.act_save_prompt.setToolTip("Save workflow canvas changes (Ctrl+S)")
            self.act_save_prompt.setEnabled(True)
        elif on_jobs:
            self.act_save_prompt.setText("Save Job")
            self.act_save_prompt.setToolTip("Save changes to the open job (Ctrl+S)")
            self.act_save_prompt.setEnabled(True)
        else:
            last_mode = "Resources" if self.config.last_export_mode == "resources" else "References"
            self.act_save_prompt.setText("Repeat Last Export")
            self.act_save_prompt.setToolTip(
                f"Export active workspace with {last_mode} (Ctrl+S)"
                if can_export
                else "Add files to workspace first"
            )
            self.act_save_prompt.setEnabled(can_export)

        if hasattr(self, "act_export_refs"):
            self.act_export_refs.setEnabled(can_export)
            self.act_export_res.setEnabled(can_export)
            refs_tip = (
                "Export structured prompt referencing original file paths"
                if can_export
                else "Add files to workspace first"
            )
            res_tip = (
                "Export structured prompt bundled with copied resource files"
                if can_export
                else "Add files to workspace first"
            )
            self.act_export_refs.setToolTip(refs_tip)
            self.act_export_res.setToolTip(res_tip)

        can_undo_ws = self.workspace.can_undo_delete()
        self.act_ws_undo_delete.setEnabled(can_undo_ws)
        self.act_ws_undo_delete.setToolTip(
            "Restore the last removed reference or deleted workspace"
            if can_undo_ws
            else "No removed reference or deleted workspace to restore"
        )
        rail_vis = self.workspace.is_sidebar_visible()
        self.act_ws_toggle_list.blockSignals(True)
        self.act_ws_toggle_list.setChecked(rail_vis)
        self.act_ws_toggle_list.setText("Collapse Workspace Rail" if rail_vis else "Expand Workspace Rail")
        self.act_ws_toggle_list.blockSignals(False)

    def _update_edit_menu_state(self) -> None:
        editing_img = self.is_editor_active()
        wf_active = self.is_workflow_active()
        center_idx = self.center_stack.currentIndex()
        focus = QApplication.focusWidget()
        in_text = isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit))
        in_text_rw, text_can_undo, text_can_redo = self._text_widget_undo_redo_state(focus)
        has_mark = editing_img and bool(self.shot_editor.canvas._selected_id)
        has_wf_sel = wf_active and self._workflow_canvas.has_selection()
        has_wf_undo = wf_active and self._workflow_canvas.can_undo()
        has_wf_redo = wf_active and self._workflow_canvas.can_redo()
        has_explorer_undo = bool(
            not editing_img
            and not wf_active
            and (self.explorer.grid.hasFocus() or self.explorer.table.hasFocus())
            and getattr(self.explorer, "_undo_stack", None)
        )
        has_insp_undo = bool(not editing_img and not wf_active and self.inspector._undo_stack)
        has_ws_undo = bool(not editing_img and not wf_active and self.workspace.can_undo_delete())
        has_files = bool(self.explorer.selected_file_paths()) or (self.workspace.selected_file_path() is not None)
        in_ws_tray = self.workspace.tray_has_focus()
        in_browser = bool(
            not editing_img
            and not wf_active
            and center_idx == 0
            and (focus is self.explorer or (focus is not None and self.explorer.isAncestorOf(focus)))
        )
        in_nav = bool(
            hasattr(self, "nav_pane")
            and focus is not None
            and (focus is self.nav_pane or self.nav_pane.isAncestorOf(focus))
        )

        # Undo
        if in_text_rw:
            self.act_undo.setText("Undo Text")
            self.act_undo.setEnabled(text_can_undo)
        elif editing_img:
            self.act_undo.setText("Undo Mark")
            self.act_undo.setEnabled(bool(self.shot_editor._undo_stack))
        elif wf_active:
            self.act_undo.setText("Undo Workflow")
            self.act_undo.setEnabled(has_wf_undo)
        elif has_explorer_undo:
            self.act_undo.setText("Undo File Action")
            self.act_undo.setEnabled(True)
        elif in_ws_tray or (getattr(self, "_last_undo_source", "") == "workspace" and has_ws_undo):
            self.act_undo.setText("Undo Workspace Remove")
            self.act_undo.setEnabled(has_ws_undo)
        elif has_insp_undo:
            self.act_undo.setText("Undo Label Edit")
            self.act_undo.setEnabled(True)
        elif has_ws_undo:
            self.act_undo.setText("Undo Workspace Remove")
            self.act_undo.setEnabled(True)
        else:
            self.act_undo.setText("Undo")
            self.act_undo.setEnabled(False)

        # Redo
        if in_text_rw:
            self.act_redo.setText("Redo Text")
            self.act_redo.setEnabled(text_can_redo)
        elif editing_img:
            self.act_redo.setText("Redo Mark")
            self.act_redo.setEnabled(bool(self.shot_editor._redo_stack))
        elif wf_active:
            self.act_redo.setText("Redo Workflow")
            self.act_redo.setEnabled(has_wf_redo)
        else:
            self.act_redo.setText("Redo")
            self.act_redo.setEnabled(False)

        # Cut
        if in_text_rw:
            self.act_cut.setText("Cut Text")
            self.act_cut.setEnabled(True)
        elif not editing_img and not wf_active and has_files:
            self.act_cut.setText("Cut File(s)")
            self.act_cut.setEnabled(True)
        else:
            self.act_cut.setText("Cut")
            self.act_cut.setEnabled(False)

        # Copy
        if in_text:
            self.act_copy.setText("Copy Text")
            self.act_copy.setEnabled(True)
        elif has_mark:
            self.act_copy.setText("Copy Mark")
            self.act_copy.setEnabled(True)
        elif has_wf_sel:
            self.act_copy.setText("Copy Node(s)")
            self.act_copy.setEnabled(True)
        elif not editing_img and not wf_active and has_files:
            self.act_copy.setText("Copy File(s)")
            self.act_copy.setEnabled(True)
        else:
            self.act_copy.setText("Copy")
            self.act_copy.setEnabled(False)

        # Paste (genuinely checks clipboard / mark / workflow clipboard)
        can_paste = self._clipboard_can_paste(editing_img, wf_active, in_text_rw)
        if in_text_rw:
            self.act_paste.setText("Paste Text")
        elif editing_img:
            self.act_paste.setText("Paste Mark")
        elif wf_active:
            self.act_paste.setText("Paste Node(s)")
        elif in_browser and (self.explorer.grid.hasFocus() or self.explorer.table.hasFocus()):
            self.act_paste.setText("Paste to Folder")
        else:
            self.act_paste.setText("Paste to Workspace")
        self.act_paste.setEnabled(can_paste)
        self.act_paste.setToolTip(
            "Paste from the clipboard into the active view (Ctrl+V)"
            if can_paste
            else "Clipboard is empty for this view"
        )

        # Duplicate & Delete
        if has_mark:
            self.act_duplicate.setText("Duplicate Mark")
            self.act_delete.setText("Delete Mark")
            self.act_duplicate.setEnabled(True)
            self.act_delete.setEnabled(True)
        elif has_wf_sel:
            self.act_duplicate.setText("Duplicate Node(s)")
            self.act_delete.setText("Delete Node(s)")
            self.act_duplicate.setEnabled(True)
            self.act_delete.setEnabled(True)
        else:
            self.act_duplicate.setText("Duplicate")
            self.act_delete.setText("Delete")
            self.act_duplicate.setEnabled(False)
            self.act_delete.setEnabled(False)

        # Select All
        if in_text:
            self.act_select_all.setText("Select All Text")
            self.act_select_all.setEnabled(True)
        elif editing_img:
            self.act_select_all.setText("Select All Marks")
            self.act_select_all.setEnabled(True)
        elif wf_active:
            self.act_select_all.setText("Select All Nodes")
            self.act_select_all.setEnabled(True)
        elif center_idx == 0 and in_ws_tray:
            self.act_select_all.setText("Select All Cards")
            self.act_select_all.setEnabled(True)
        elif center_idx == 0:
            self.act_select_all.setText("Select All Files")
            self.act_select_all.setEnabled(True)
        else:
            self.act_select_all.setText("Select All")
            self.act_select_all.setEnabled(False)

        # Find (matches _open_search routing dynamically)
        if wf_active:
            self.act_find.setText("Find in Canvas")
            self.act_find.setToolTip("Search nodes and labels on this workflow canvas (Ctrl+F)")
        elif in_nav:
            self.act_find.setText("Filter Folders")
            self.act_find.setToolTip("Filter the left folders tree (Ctrl+F)")
        elif in_browser:
            self.act_find.setText("Filter This Folder")
            self.act_find.setToolTip("Filter items in the current folder (Ctrl+F)")
        elif center_idx == 0 and in_ws_tray:
            self.act_find.setText("Filter Workspace")
            self.act_find.setToolTip("Filter cards in the active workspace (Ctrl+F)")
        else:
            self.act_find.setText("Find All Files")
            self.act_find.setToolTip("Search by name, labels, tags, or notes (Ctrl+F)")

    def _update_view_menu_state(self) -> None:
        from app.ui.theme import resolve_theme, theme_colors

        eff = resolve_theme(self.config.theme)
        c = theme_colors(eff)
        accent = c["link_fg"]
        muted = c["muted"]

        wf_active = self.is_workflow_active()
        img_active = self.is_editor_active()
        editing = wf_active or img_active
        on_files = not editing and self.center_stack.currentIndex() == 0

        # View mode (List / Thumbnails) + active accent icon
        is_list = self.explorer.view_mode == "list"
        self.act_view_list.setChecked(is_list)
        self.act_view_thumbs.setChecked(not is_list)
        self.act_view_list.setText("✓ List" if (on_files and is_list) else "List")
        self.act_view_thumbs.setText("✓ Thumbnails" if (on_files and not is_list) else "Thumbnails")
        self.act_view_list.setIcon(lucide_icon("list", color=accent if (on_files and is_list) else muted, size=15))
        self.act_view_thumbs.setIcon(lucide_icon("layout-grid", color=accent if (on_files and not is_list) else muted, size=15))
        self.act_view_list.setEnabled(not editing)
        self.act_view_thumbs.setEnabled(not editing)
        self.menu_sort.setEnabled(on_files)
        self.act_refresh.setEnabled(not img_active)

        # Hidden files toggle (verb updates dynamically so state is clear even with icon)
        show_hid = self.explorer.show_hidden_items()
        self.act_show_hidden.blockSignals(True)
        self.act_show_hidden.setChecked(show_hid)
        self.act_show_hidden.setText("Hide Hidden Items" if show_hid else "Show Hidden Items")
        self.act_show_hidden.setEnabled(on_files)
        self.act_show_hidden.blockSignals(False)

        # Context-aware Zoom labels (reflect exact active target & live scale)
        self.act_zoom_in.setEnabled(True)
        self.act_zoom_out.setEnabled(True)
        self.act_zoom_fit.setEnabled(True)
        if wf_active:
            self.act_zoom_in.setText("Zoom In (Canvas)")
            self.act_zoom_out.setText("Zoom Out (Canvas)")
            self.act_zoom_fit.setText("Fit Workflow")
        elif img_active:
            self.act_zoom_in.setText("Zoom In (Image)")
            self.act_zoom_out.setText("Zoom Out (Image)")
            self.act_zoom_fit.setText("Fit Image")
        else:
            self.act_zoom_in.setText("Zoom In")
            self.act_zoom_out.setText("Zoom Out")
            scale = float(getattr(self.explorer, "thumb_scale", lambda: 1.0)())
            pct = int(round(scale * 100))
            self.act_zoom_fit.setText(f"Zoom Reset ({pct}%)" if pct != 100 else "Zoom Reset / Fit")

        # Panel toggles (dynamic Show / Hide labels + active accent icon)
        f_vis = not self.left_panel.isHidden()
        w_vis = not self.workspace.isHidden()
        l_vis = not self.right_panel.isHidden()
        for act, vis, icon_name, label in (
            (self.act_toggle_folders, f_vis, "panel-left", "Folders Panel"),
            (self.act_toggle_workspace, w_vis, "panel-bottom", "Workspace Panel"),
            (self.act_toggle_labels, l_vis, "panel-right", "Labels Panel"),
        ):
            act.blockSignals(True)
            act.setChecked(vis)
            act.setText(f"Hide {label}" if vis else f"Show {label}")
            act.setIcon(lucide_icon(icon_name, color=accent if (vis and not editing) else muted, size=15))
            act.setEnabled(not editing)
            act.blockSignals(False)

        # Home Layout only needed when something is hidden or away from Files view
        all_vis = f_vis and w_vis and l_vis
        self.act_home_layout.setEnabled(editing or not on_files or not all_vis)

        # Theme submenu reflects active choice right on its label
        cur_theme = self.config.theme or "dark_modern"
        theme_names = {"dark_modern": "Dark Modern", "system": "System", "light": "Light"}
        self.menu_theme.setTitle(f"Theme ({theme_names.get(cur_theme, 'Dark Modern')})")
        for mode, act in self.theme_actions.items():
            act.setChecked(mode == cur_theme)

        is_fs = self.isFullScreen()
        self.act_fullscreen.setChecked(is_fs)
        self.act_fullscreen.setText("Exit Full Screen" if is_fs else "Full Screen")
        self.act_fullscreen.setIcon(
            lucide_icon("minimize-2" if is_fs else "maximize-2", color=accent if is_fs else muted, size=15)
        )

    def _populate_go_workspaces_menu(self) -> None:
        from app.ui.theme import resolve_theme, theme_colors

        c = theme_colors(resolve_theme(self.config.theme))
        accent = c["link_fg"]
        muted = c["muted"]
        self.menu_go_workspaces.clear()
        workspaces = self.store.list_workspaces()
        active_id = self.workspace.active_workspace_id()
        for idx, ws in enumerate(workspaces):
            wid = str(ws.get("id") or "")
            wname = str(ws.get("name") or "Workspace")
            count = int(ws.get("item_count") or 0)
            is_active = wid == active_id
            prefix = "✓ " if is_active else ""
            suffix = f"  ({count})" if count else ""
            act = self.menu_go_workspaces.addAction(f"{prefix}{wname}{suffix}")
            act.setIcon(lucide_icon("layers", color=accent if is_active else muted, size=14))
            if idx < 9:
                act.setToolTip(f"Switch to {wname} (Alt+{idx + 1})")
            else:
                act.setToolTip(f"Switch to {wname}")
            act.triggered.connect(
                lambda _c=False, target=wid: (self.return_to_files(), self.workspace.switch_workspace(target))
            )

    def _update_go_menu_state(self) -> None:
        wf_active = self.is_workflow_active()
        img_active = self.is_editor_active()
        editing = wf_active or img_active
        center_idx = self.center_stack.currentIndex()
        on_files = not editing and center_idx == 0

        # Back
        if img_active:
            self.act_go_back.setText("Back")
            self.act_go_back.setEnabled(False)
            self.act_go_back.setToolTip("Close the image editor first to navigate back")
        elif center_idx != 0:
            self.act_go_back.setText("Back to Files")
            self.act_go_back.setEnabled(True)
            self.act_go_back.setToolTip("Return to the file browser (Alt+Left)")
        elif self._nav_index > 0:
            prev_lbl = self._history_entry_label(self._nav_history[self._nav_index - 1])
            self.act_go_back.setText(f"Back to {prev_lbl}" if prev_lbl else "Back")
            self.act_go_back.setEnabled(True)
            self.act_go_back.setToolTip("Return to the previous folder or file (Alt+Left)")
        else:
            self.act_go_back.setText("Back")
            self.act_go_back.setEnabled(False)
            self.act_go_back.setToolTip("No earlier history")

        # Forward
        can_fwd = on_files and (self._nav_index + 1 < len(self._nav_history))
        if can_fwd:
            nxt_lbl = self._history_entry_label(self._nav_history[self._nav_index + 1])
            self.act_go_fwd.setText(f"Forward to {nxt_lbl}" if nxt_lbl else "Forward")
            self.act_go_fwd.setToolTip("Go forward in history (Alt+Right)")
        else:
            self.act_go_fwd.setText("Forward")
            self.act_go_fwd.setToolTip("No forward history")
        self.act_go_fwd.setEnabled(can_fwd)

        # Up One Folder
        cur = self.explorer.current_folder
        parent = Path(cur).parent if cur else None
        has_parent = bool(on_files and cur and parent is not None and str(parent) != cur)
        if has_parent and parent is not None:
            p_lbl = self._short_nav_label(parent.name or str(parent))
            self.act_go_up.setText(f"Up to {p_lbl}")
            self.act_go_up.setToolTip(f"Open parent folder: {parent} (Alt+Up)")
        else:
            self.act_go_up.setText("Up One Folder")
            self.act_go_up.setToolTip(
                "Switch to Files view to browse up" if not on_files else "Already at top level"
            )
        self.act_go_up.setEnabled(has_parent)

        # Library Home
        lib_raw = (self.config.library_root or "").strip()
        at_home = False
        if on_files and cur and lib_raw:
            at_home = os.path.normcase(os.path.normpath(cur)) == os.path.normcase(os.path.normpath(lib_raw))
        self.act_go_home.setEnabled(not at_home)
        if at_home:
            self.act_go_home.setToolTip("Already at your Library Home folder")
        elif lib_raw:
            self.act_go_home.setToolTip(f"Jump to Library Home: {lib_raw}")
        else:
            self.act_go_home.setToolTip("Jump to your configured library root folder")

    def _update_annotate_menu_state(self) -> None:
        from app.ui.screenshot_editor import TOOL_ICON_MAP
        from app.ui.theme import resolve_theme, theme_colors

        c = theme_colors(resolve_theme(self.config.theme))
        accent = c["link_fg"]
        muted = c["muted"]
        editing = self.is_editor_active()
        active_tool = self.shot_editor.canvas._active_tool
        for key, act in self.annotate_tool_actions.items():
            base_lbl = self._annotate_tool_labels.get(key, act.text().lstrip("✓ "))
            is_act = editing and key == active_tool
            act.setEnabled(editing)
            act.setChecked(is_act)
            act.setText(f"✓ {base_lbl}" if is_act else base_lbl)
            act.setIcon(lucide_icon(TOOL_ICON_MAP.get(key, "square"), color=accent if is_act else muted, size=15))
        has_crop = editing and self.shot_editor._crop is not None
        self.act_clear_crop.setEnabled(has_crop)
        self.act_clear_crop.setToolTip(
            "Remove the active crop region" if has_crop else "No active crop region"
        )

    def _update_tools_menu_state(self) -> None:
        from app.ui.theme import resolve_theme, theme_colors

        c = theme_colors(resolve_theme(self.config.theme))
        accent = c["link_fg"]
        muted = c["muted"]
        wf_active = self.is_workflow_active()
        img_active = self.is_editor_active()
        editing = wf_active or img_active
        center_idx = self.center_stack.currentIndex()

        items = (
            (self.act_tools_workflow, wf_active, "workflow", "Workflow Canvas"),
            (self.act_jobs, not editing and center_idx == 1, "briefcase", "Jobs && Groups"),
            (self.act_links, not editing and center_idx == 3, "link", "Links && Mentions"),
            (self.act_tools_search, not editing and center_idx == 2, "search", "Search All Files"),
        )
        for act, is_act, icon_name, label in items:
            act.setText(f"✓ {label}" if is_act else label)
            act.setIcon(lucide_icon(icon_name, color=accent if is_act else muted, size=15))

    def _browse_add_files_to_workspace(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Add Files to Workspace (Paths Only)")
        if files:
            self.workspace.add_files([Path(f) for f in files])

    def _menu_open_corel(self) -> None:
        target = self._selected_file_for_menu()
        if target is not None:
            _ok, msg = open_in_coreldraw(target)
            self._show_temp_message(msg)

    def _menu_open_default(self) -> None:
        target = self._selected_file_for_menu()
        if target is None:
            return
        if is_editable_image(target):
            rec = self.store.get_or_register_file(target)
            self._open_image_editor("file", str(rec["id"]))
            return
        _ok, msg = get_adapter(target).open_external(target)
        self._show_temp_message(msg)

    def _open_output_folder(self) -> None:
        out = Path(self.config.export_dir)
        out.mkdir(parents=True, exist_ok=True)
        _ok, msg = open_in_default_app(out)
        self._show_temp_message(msg)

    def _backup_now(self) -> None:
        try:
            from app.services.backup import create_backup

            self.inspector.flush_save()
            self.job_board.flush_save()
            self.store.checkpoint()
            dest = create_backup(
                self.data_paths["db_path"],
                self.data_paths["media_dir"],
                Path(self.config.backup_dir),
                keep=self.config.backup_retention,
                keep_daily_days=self.config.backup_daily_days,
                label_suffix="manual",
            )
            self._show_temp_message(f"Backup saved: {dest}", 6000)
        except Exception as exc:
            from app.ui.dialog_base import show_warning

            show_warning(self, "Backup Failed", str(exc))

    def _redo_last_edit(self) -> None:
        if self.is_editor_active():
            focus = QApplication.focusWidget()
            if _EditorShortcutFilter._is_typing_focus(focus):
                if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)) and not focus.isReadOnly():
                    focus.redo()
                return
            self.shot_editor.redo()
            return
        if self.is_workflow_active():
            focus = QApplication.focusWidget()
            if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
                if not focus.isReadOnly():
                    focus.redo()
                return
            self._workflow_canvas.redo()
            return
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)) and not focus.isReadOnly():
            focus.redo()

    def _focus_in_workspace(self, focus: QWidget | None) -> bool:
        return focus is not None and (focus is self.workspace or self.workspace.isAncestorOf(focus))

    def _on_cut_action(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            if not focus.isReadOnly():
                focus.cut()
            return
        if self.is_editor_active():
            return
        if self._focus_in_workspace(focus) and self.workspace.copy_selected_file_to_clipboard(is_cut=True):
            return
        if self.explorer.selected_file_paths():
            self.explorer.copy_selected_to_clipboard(is_cut=True)
            return
        self.workspace.copy_selected_file_to_clipboard(is_cut=True)

    def _on_duplicate_action(self) -> None:
        if self.is_editor_active():
            if _EditorShortcutFilter._is_typing_focus(QApplication.focusWidget()):
                return
            self.shot_editor.duplicate_selected_mark()
            return
        if self.is_workflow_active():
            focus = QApplication.focusWidget()
            if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
                return
            self._workflow_canvas.duplicate_selected()

    def _on_delete_action(self) -> None:
        if self.is_editor_active():
            if _EditorShortcutFilter._is_typing_focus(QApplication.focusWidget()):
                return
            self.shot_editor.delete_selected_mark()
            return
        if self.is_workflow_active():
            focus = QApplication.focusWidget()
            if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
                return
            self._workflow_canvas.delete_selected_nodes()

    def _on_select_all_action(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            focus.selectAll()
            return
        if self.is_editor_active():
            if _EditorShortcutFilter._is_typing_focus(focus):
                return
            self.shot_editor.select_all_marks()
            return
        if self.is_workflow_active():
            self._workflow_canvas.select_all()
            return
        if self.center_stack.currentIndex() == 0:
            if self.workspace.tray_has_focus():
                self.workspace.select_all_cards()
                return
            if self.explorer.view_mode == "list":
                self.explorer.table.selectAll()
            else:
                self.explorer.grid.selectAll()

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _go_to_folder_prompt(self) -> None:
        self.return_to_files()
        self.explorer._show_path_editor()

    def _show_shortcuts_dialog(self) -> None:
        from app.ui.shortcuts_dialog import KeyboardShortcutsDialog

        dlg = KeyboardShortcutsDialog(self.config.shortcut_overrides, parent=self)
        if dlg.exec():
            self.config.shortcut_overrides = dlg.get_overrides()
            self.config.save(self.data_paths["root"])
            self.apply_shortcuts()
            self._show_temp_message("Keyboard shortcuts saved.")

    def apply_shortcuts(self) -> None:
        """Apply default + user-overridden shortcuts live to menus and screenshot editor."""
        ov = self.config.shortcut_overrides or {}
        action_map = (
            ("command_palette", self.act_commands),
            ("quick_open", self.act_quick_open),
            ("toggle_left_panel", self.act_toggle_folders),
            ("open_settings", self.act_settings),
            ("save_prompt", self.act_save_prompt),
            ("find_search", self.act_find),
            ("go_folder", self.act_go_folder),
            ("refresh_folder", self.act_refresh),
            ("go_back", self.act_go_back),
            ("go_forward", self.act_go_fwd),
            ("go_up", self.act_go_up),
            ("fullscreen", self.act_fullscreen),
            ("exit_app", self.act_exit),
            ("undo", self.act_undo),
            ("redo", self.act_redo),
            ("duplicate", self.act_duplicate),
            ("delete", self.act_delete),
            ("zoom_in", self.act_zoom_in),
            ("zoom_out", self.act_zoom_out),
            ("zoom_fit", self.act_zoom_fit),
        )
        for aid, act in action_map:
            sc = effective_shortcut(aid, ov)
            act.setShortcut(QKeySequence(sc) if sc else QKeySequence())
        self.shot_editor.set_shortcut_labels(ov)
        if self._workflow_canvas is not None:
            self._workflow_canvas.apply_shortcuts()

    def _show_about(self) -> None:
        from app.ui.dialog_base import StyledDialog, make_action_button, make_section

        dlg = StyledDialog(
            "About Labelit",
            f"Version {__version__} · Offline Windows Workspace",
            "tag",
            parent=self,
        )
        sec, sl = make_section("info", "Overview")
        lbl = QLabel(
            "Personal, fully offline Windows workspace for organizing files, "
            "annotating screenshots, mapping workflows, and exporting structured prompts — "
            "without ever modifying your original files."
        )
        lbl.setWordWrap(True)
        sl.addWidget(lbl)
        dlg.body_layout.addWidget(sec)
        dlg.set_footer_hint("All data stays locally on this PC", "lock")
        dlg.footer_layout.addStretch(1)
        ok_btn = make_action_button("Close", "check", primary=True, default=True)
        ok_btn.clicked.connect(dlg.accept)
        dlg.footer_layout.addWidget(ok_btn)
        dlg.set_preferred_size(500, None)
        dlg.exec()

    def _build_shortcuts(self) -> None:
        # Shortcuts already on QMenu actions avoid Qt "ambiguous shortcut" conflicts;
        # keep only non-menu shortcuts here.
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape)
        QShortcut(QKeySequence("Alt+D"), self, activated=self._on_alt_d_shortcut)
        for _ws_idx in range(9):
            QShortcut(
                QKeySequence(f"Alt+{_ws_idx + 1}"),
                self,
                activated=lambda idx=_ws_idx: self._on_alt_workspace_shortcut(idx),
            )
        self.review_mode_enabled: bool = False
        for _preset_slot in range(1, 10):
            QShortcut(
                QKeySequence(f"Ctrl+{_preset_slot}"),
                self,
                activated=lambda slot=_preset_slot: self._on_ctrl_preset_shortcut(slot),
            )
        self.apply_shortcuts()

    def _build_status_bar(self) -> None:
        bar = QStatusBar()
        bar.setMinimumHeight(26)
        bar.setMaximumHeight(36)
        bar.setSizeGripEnabled(False)
        bar.setStyleSheet(
            "QStatusBar { font-size: 8pt; padding: 0 6px; } "
            "QStatusBar::item { border: none; }"
        )
        self.setStatusBar(bar)
        self.count_label = _ElidingStatusLabel(bar)
        self.status_msg_label = _ElidingStatusLabel(bar)
        self.status_msg_label.setVisible(False)
        self._status_msg_timer = QTimer(self)
        self._status_msg_timer.setSingleShot(True)
        self._status_msg_timer.timeout.connect(self._clear_temp_message)
        bar.messageChanged.connect(self._on_statusbar_raw_message_changed)
        self.zoom_badge = QLabel("")
        self.zoom_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.zoom_badge.setToolTip("Click to reset zoom (Ctrl+0)")
        self.zoom_badge.mousePressEvent = lambda _e: self.dispatch_zoom("reset", use_pointer=False)  # type: ignore[method-assign]
        self.zoom_badge.setStyleSheet(
            "color: #4FC1FF; background-color: #04395E; border: 1px solid #0078D4; "
            "border-radius: 3px; padding: 0px 6px; font-size: 7.5pt; font-weight: 600;"
        )
        self.zoom_badge.setVisible(False)
        bar.addPermanentWidget(self.zoom_badge)

        self.status_wf_btn = QPushButton("")
        self.status_wf_btn.setFlat(True)
        self.status_wf_btn.setFixedHeight(22)
        self.status_wf_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.status_wf_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.status_wf_btn.setToolTip("Open this workspace's workflow canvas")
        self.status_wf_btn.clicked.connect(self._open_workflow_canvas)
        self.status_wf_btn.setVisible(False)
        bar.addPermanentWidget(self.status_wf_btn)

        self.status_view_btn = QPushButton()
        self.status_view_btn.setObjectName("iconBtn")
        self.status_view_btn.setFixedSize(24, 22)
        self.status_view_btn.setStyleSheet("padding: 0px;")
        self.status_view_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.status_view_btn.setToolTip("Toggle List / Thumbnails view")
        self.status_view_btn.clicked.connect(
            lambda: (
                self.return_to_files(),
                self.explorer.set_view_mode("grid" if self.explorer.view_mode == "list" else "list"),
                self._sync_chrome_power_controls(),
            )
        )
        bar.addPermanentWidget(self.status_view_btn)

        self.status_shortcuts_btn = QPushButton()
        self.status_shortcuts_btn.setObjectName("iconBtn")
        self.status_shortcuts_btn.setFixedSize(24, 22)
        self.status_shortcuts_btn.setStyleSheet("padding: 0px;")
        self.status_shortcuts_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.status_shortcuts_btn.setToolTip("Keyboard Shortcuts")
        self.status_shortcuts_btn.clicked.connect(self._show_shortcuts_dialog)
        bar.addPermanentWidget(self.status_shortcuts_btn)

        self.status_settings_btn = QPushButton()
        self.status_settings_btn.setObjectName("iconBtn")
        self.status_settings_btn.setFixedSize(24, 22)
        self.status_settings_btn.setStyleSheet("padding: 0px;")
        self.status_settings_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.status_settings_btn.setToolTip("Settings & Backups (Ctrl+,)")
        self.status_settings_btn.clicked.connect(self._open_settings_backups)
        bar.addPermanentWidget(self.status_settings_btn)
        self.autosave_label = QPushButton("✓ Saved")
        self.autosave_label.setFlat(True)
        self.autosave_label.setCursor(Qt.CursorShape.ArrowCursor)
        self.autosave_label.setStyleSheet(
            "QPushButton { color: #73C991; background: transparent; border: none; padding: 0 6px; font-size: 8pt; }"
        )
        self.autosave_label.setToolTip("Changes save automatically")
        self.autosave_label.setVisible(False)
        self.autosave_label.clicked.connect(self._on_autosave_label_clicked)
        self.offline_badge = QLabel()
        self.offline_badge.setObjectName("offlineBadge")
        from app.ui.icons import lucide_pixmap
        from app.ui.visuals import ICON_OFFLINE

        off_row = QWidget()
        off_row.setObjectName("offlineBadge")
        ol = QHBoxLayout(off_row)
        ol.setContentsMargins(7, 1, 8, 1)
        ol.setSpacing(4)
        off_ico = QLabel()
        off_ico.setPixmap(lucide_pixmap(ICON_OFFLINE, color="#73C991", size=11))
        off_txt = QLabel("Offline")
        off_txt.setStyleSheet("color: #73C991; font-size: 7.5pt; font-weight: 700;")
        ol.addWidget(off_ico)
        ol.addWidget(off_txt)
        off_row.setToolTip("Fully offline — no cloud or telemetry. Original files are never modified.")
        off_row.setVisible(False)
        self.offline_row = off_row
        bar.addWidget(self.status_msg_label, 1)
        bar.addWidget(self.count_label, 1)
        bar.addPermanentWidget(self.autosave_label)
        bar.addPermanentWidget(self.offline_row)

    def _apply_menu_icons(self) -> None:
        from app.ui.screenshot_editor import TOOL_ICON_MAP

        # (menu icons mapped below)
        mapping = [
            (self.act_add_files, "folder-plus"),
            (self.act_quick_open, "search"),
            (self.act_open_corel, "external-link"),
            (self.act_open_default, "file"),
            (self.act_ws_new, "plus"),
            (self.act_ws_temp, "clock"),
            (self.act_ws_rename, "pencil"),
            (self.act_ws_duplicate, "copy-plus"),
            (self.act_ws_add_selected, "plus"),
            (self.act_ws_paste_shot, "clipboard-paste"),
            (self.act_ws_open_workflow, "workflow"),
            (self.act_ws_clear, "list-x"),
            (self.act_ws_delete, "trash"),
            (self.act_ws_undo_delete, "undo-2"),
            (self.act_ws_toggle_list, "panel-left"),
            (self.act_save_prompt, "save"),
            (self.act_export_refs, "file-text"),
            (self.act_export_res, "folder-output"),
            (self.act_open_output, "folder-output"),
            (self.act_backup_now, "database-backup"),
            (self.act_restore_backup, "rotate-ccw"),
            (self.act_exit, "log-out"),
            (self.act_undo, "undo-2"),
            (self.act_redo, "redo-2"),
            (self.act_cut, "scissors"),
            (self.act_copy, "copy"),
            (self.act_paste, "clipboard-paste"),
            (self.act_duplicate, "copy-plus"),
            (self.act_delete, "trash"),
            (self.act_select_all, "square-check"),
            (self.act_find, "search"),
            (self.act_edit_label_panel, "sliders-horizontal"),
            (self.act_view_list, "list"),
            (self.act_view_thumbs, "layout-grid"),
            (self.act_refresh, "refresh-cw"),
            (self.act_zoom_in, "zoom-in"),
            (self.act_zoom_out, "zoom-out"),
            (self.act_zoom_fit, "maximize-2"),
            (self.act_toggle_folders, "panel-left"),
            (self.act_toggle_workspace, "panel-bottom"),
            (self.act_toggle_labels, "panel-right"),
            (self.act_reset_layout, "rotate-ccw"),
            (self.act_fullscreen, "maximize-2"),
            (self.act_go_back, "arrow-left"),
            (self.act_go_fwd, "arrow-right"),
            (self.act_go_up, "arrow-up"),
            (self.act_go_home, "house"),
            (self.act_go_folder, "folder-open"),
            (self.menu_go_workspaces.menuAction(), "layers"),
            (self.act_clear_crop, "x"),
            (self.act_tools_workflow, "workflow"),
            (self.act_jobs, "briefcase"),
            (self.act_links, "link"),
            (self.act_tools_search, "search"),
            (self.act_elem_types, "tag"),
            (self.act_commands, "terminal"),
            (self.act_settings, "settings"),
            (self.act_guide, "book-open"),
            (self.act_shortcuts, "keyboard"),
            (self.act_about, "info"),
        ]
        for act, icon_name in mapping:
            act.setIcon(lucide_icon(icon_name, size=15))
        for key, act in self.annotate_tool_actions.items():
            act.setIcon(lucide_icon(TOOL_ICON_MAP.get(key, "square"), size=15))

    def _apply_current_theme(self) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            ui_scale = max(0.75, min(1.5, float(getattr(self.config, "ui_zoom", 1.0) or 1.0)))
            eff = apply_theme(app, self.config.theme or "dark_modern", ui_scale=ui_scale)
            colors = theme_colors(eff)
            set_default_icon_color(colors["text"])
            clear_icon_cache()
            self.inspector.apply_theme(eff)
            if hasattr(self, "workspace_inspector"):
                self.workspace_inspector.apply_theme(eff)
                if hasattr(self.workspace_inspector, "workflow_btn"):
                    self.workspace_inspector.workflow_btn.setIcon(
                        lucide_icon("workflow", color=colors["link_fg"], size=15)
                    )
                self._apply_menu_icons()
            if getattr(self, "_workflow_canvas", None) is not None:
                self._workflow_canvas.apply_theme()
            if hasattr(self, "shot_editor"):
                self.shot_editor.apply_theme(eff)
            if hasattr(self.inspector, "_large_overlay"):
                self.inspector._large_overlay.apply_theme(eff)
            if hasattr(self, "nav_pane"):
                self.nav_pane.apply_theme(eff)
            if hasattr(self, "explorer"):
                self.explorer.apply_theme(eff)
            if hasattr(self, "workspace"):
                self.workspace.apply_theme(eff)
            self._style_tool_nav_buttons()
            if hasattr(self, "explorer_header"):
                self.explorer_header.apply_icons(colors["muted"], colors["text"])
            if hasattr(self, "search_pane"):
                self.search_pane.apply_theme(eff)
            if hasattr(self, "groups_list"):
                self.groups_list.apply_theme(eff)
            if hasattr(self, "job_board"):
                self.job_board.apply_theme(eff)
            if hasattr(self, "links_pane"):
                self.links_pane.apply_theme(eff)
            if hasattr(self, "home_layout_action"):
                ic_sz = max(12, int(round(14 * ui_scale)))
                self.home_layout_action.setIcon(lucide_icon("house", size=ic_sz))
            self._sync_chrome_power_controls()

    def _show_zoom_badge(self, text: str) -> None:
        if hasattr(self, "zoom_badge"):
            self.zoom_badge.setText(text)
            self.zoom_badge.setVisible(True)
            self._zoom_hide_timer.start()

    def _zoom_target_at_pointer(self, *, use_pointer: bool = True) -> str:
        """Return 'overlay', 'editor', 'files', 'workspace', or 'ui' based on active view & pointer."""
        overlay = getattr(self.inspector, "_large_overlay", None)
        if overlay is not None and overlay.isVisible():
            return "overlay"
        if self.is_editor_active():
            return "editor"
        if self.is_workflow_active():
            return "workflow"
        if not use_pointer and self.center_stack.currentIndex() == 0 and self.explorer.grid.hasFocus():
            return "files"
        w = QApplication.widgetAt(QCursor.pos())
        if w is not None and self.center_stack.currentIndex() == 0:
            if w is self.explorer or self.explorer.isAncestorOf(w):
                return "files"
            if w is self.workspace.cards_scroll or self.workspace.cards_scroll.isAncestorOf(w):
                return "workspace"
        return "ui"

    def dispatch_zoom(self, action: str, *, use_pointer: bool = False) -> str:
        """Context-aware zoom: overlay -> editor -> focused grid / Files/Workspace hover -> whole UI."""
        target = self._zoom_target_at_pointer(use_pointer=use_pointer)
        if target == "overlay":
            ov = self.inspector._large_overlay
            z = ov.zoom_in() if action == "in" else (ov.zoom_out() if action == "out" else ov.zoom_reset())
            self._show_zoom_badge(f"Preview {int(round(z * 100))}%")
            return target
        if target == "editor":
            c = self.shot_editor.canvas
            if action == "in":
                c.set_zoom(c._zoom * 1.2)
            elif action == "out":
                c.set_zoom(c._zoom / 1.2)
            else:
                c.fit_to_view()
            self._show_zoom_badge(f"Image {int(round(c._zoom * 100))}%")
            return target
        if target == "workflow" and self._workflow_canvas is not None:
            wc = self._workflow_canvas
            if action == "in":
                z = wc.zoom_in()
            elif action == "out":
                z = wc.zoom_out()
            else:
                z = wc.reset_zoom()
            self._show_zoom_badge(f"Canvas {int(round(z * 100))}%")
            return target
        if target == "files":
            cur = self.explorer.thumb_scale()
            nxt = 1.0 if action == "reset" else (cur + 0.15 if action == "in" else cur - 0.15)
            applied = self.explorer.set_thumb_scale(nxt)
            self.config.explorer_thumb_scale = applied
            self.config.save(self.data_paths["root"])
            self._show_zoom_badge(f"Files {int(round(applied * 100))}%")
            return target
        if target == "workspace":
            cur = self.workspace.thumb_scale()
            nxt = 1.0 if action == "reset" else (cur + 0.15 if action == "in" else cur - 0.15)
            applied = self.workspace.set_thumb_scale(nxt)
            self.config.workspace_thumb_scale = applied
            self.config.save(self.data_paths["root"])
            self._show_zoom_badge(f"Workspace {int(round(applied * 100))}%")
            return target
        cur = float(getattr(self.config, "ui_zoom", 1.0) or 1.0)
        nxt = 1.0 if action == "reset" else round(cur + (0.1 if action == "in" else -0.1), 2)
        applied = self.apply_ui_zoom(nxt)
        self._show_zoom_badge(f"UI {int(round(applied * 100))}%")
        return "ui"

    def apply_ui_zoom(self, scale: float) -> float:
        s = max(0.75, min(1.5, round(float(scale), 2)))
        self.config.ui_zoom = s
        self._apply_current_theme()
        self.config.save(self.data_paths["root"])
        return s

    def _set_theme(self, mode: str) -> None:
        self.config.theme = mode
        self.config.save(self.data_paths["root"])
        self._apply_current_theme()
        self._show_temp_message(f"Theme: {mode}")

    def _explorer_max_width(self) -> int:
        viewport_w = self.splitter.width() if hasattr(self, "splitter") and self.splitter.width() > 0 else self.width()
        return max(_EXPLORER_MIN_WIDTH, min(_EXPLORER_MAX_WIDTH, int(viewport_w * _EXPLORER_MAX_RATIO)))

    def _clamp_explorer_width(self) -> None:
        if not hasattr(self, "left_panel") or not hasattr(self, "splitter"):
            return
        max_left = self._explorer_max_width()
        self.left_panel.setMinimumWidth(_EXPLORER_MIN_WIDTH)
        self.left_panel.setMaximumWidth(max_left)
        if self._clamping_splitter or not self.left_panel.isVisible():
            return
        sizes = self.splitter.sizes()
        if len(sizes) != 3:
            return
        left, mid, right = sizes
        clamped_left = max(_EXPLORER_MIN_WIDTH, min(max_left, left))
        if clamped_left != left:
            delta = left - clamped_left
            self._clamping_splitter = True
            try:
                self.splitter.setSizes([clamped_left, max(360, mid + delta), right])
            finally:
                self._clamping_splitter = False

    def _on_main_splitter_moved(self, _pos: int, _index: int) -> None:
        cancel_animation(self.splitter, "splitter")
        self._clamp_explorer_width()

    def _on_splitter_handle_double_clicked(self, index: int) -> None:
        if index != 1 or not self.left_panel.isVisible():
            return
        sizes = self.splitter.sizes()
        if len(sizes) != 3:
            return
        max_left = self._explorer_max_width()
        target_left = max(_EXPLORER_MIN_WIDTH, min(max_left, _EXPLORER_DEFAULT_WIDTH))
        delta = sizes[0] - target_left
        new_sizes = [target_left, max(360, sizes[1] + delta), sizes[2]]
        self._clamping_splitter = True
        try:
            self.splitter.setSizes(new_sizes)
        finally:
            self._clamping_splitter = False
        self.config.splitter_sizes = self.splitter.sizes()
        self.config.save(self.data_paths["root"])
        self._show_temp_message(f"Explorer width reset to {target_left}px.", 2200)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._clamp_explorer_width()

    @staticmethod
    def _sanitize_splitter_sizes(sizes: list[int] | None) -> list[int]:
        default = [_EXPLORER_DEFAULT_WIDTH, 861, 391]
        if not sizes or len(sizes) != 3:
            return default
        left, mid, right = int(sizes[0]), int(sizes[1]), int(sizes[2])
        if left < _EXPLORER_MIN_WIDTH or mid < 360 or right < 300:
            return default
        if left > _EXPLORER_MAX_WIDTH:
            excess = left - _EXPLORER_MAX_WIDTH
            left = _EXPLORER_MAX_WIDTH
            mid += excess
        return [left, mid, right]

    @staticmethod
    def _sanitize_mid_sizes(sizes: list[int] | None) -> list[int]:
        default = [486, 314]
        if not sizes or len(sizes) != 2:
            return default
        top, bot = int(sizes[0]), int(sizes[1])
        if top < 140 or bot < 160:
            return default
        return [top, bot]

    def _ensure_panel_width(self, index: int, min_width: int) -> None:
        sizes = self.splitter.sizes()
        if len(sizes) != 3:
            return
        if sizes[index] < min_width:
            needed = min_width - sizes[index]
            sizes[index] = min_width
            sizes[1] = max(360, sizes[1] - needed)
            self.splitter.setSizes(sizes)

    def _on_nav_folder_selected(self, folder: str) -> None:
        self.return_to_files()
        self.explorer.navigate_to(folder)

    def _on_nav_folder_renamed(self, old_path: str, new_path: str) -> None:
        cur = str(self.explorer.current_folder or "")
        if cur:
            remapped = self.nav_pane._remap_path_prefix(cur, old_path, new_path)
            if remapped != cur:
                self.explorer.navigate_to(remapped)
            elif os.path.normcase(os.path.normpath(cur)) == os.path.normcase(os.path.normpath(str(Path(old_path).parent))):
                self.explorer.refresh()
        self.bus.folder_fs_changed.emit(str(Path(new_path).parent))

    def _on_nav_folder_deleted(self, deleted_path: str, fallback_parent: str) -> None:
        if fallback_parent:
            self.explorer.navigate_to(fallback_parent)
        else:
            cur = str(self.explorer.current_folder or "")
            if cur and os.path.normcase(os.path.normpath(cur)) == os.path.normcase(
                os.path.normpath(str(Path(deleted_path).parent))
            ):
                self.explorer.refresh()
        self.bus.folder_fs_changed.emit(str(Path(deleted_path).parent))

    def _on_nav_fs_mutated(self, parent_dir: str) -> None:
        cur = str(self.explorer.current_folder or "")
        if cur and os.path.normcase(os.path.normpath(cur)) == os.path.normcase(os.path.normpath(parent_dir)):
            self.explorer.refresh()
        self.bus.folder_fs_changed.emit(parent_dir)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            if hasattr(self, "nav_pane"):
                self.nav_pane.refresh_windows_lists()
            if hasattr(self, "store") and not getattr(self, "_closing", False):
                self._check_exports_in_background(force=False)
        super().changeEvent(event)

    def _check_exports_in_background(self, *, force: bool = False) -> None:
        if getattr(self, "_closing", False):
            return
        if getattr(self, "_export_check_in_flight", False):
            if force:
                self._export_check_pending = True
            return
        now = time.monotonic()
        if not force and (now - getattr(self, "_last_export_check_ts", 0.0)) < 3.0:
            return
        try:
            rows = self.store.list_exports()
        except Exception:
            return
        if not rows:
            self._last_export_check_ts = now
            return
        pairs = [(str(r["id"]), str(r["bundle_dir"])) for r in rows]
        self._export_check_in_flight = True
        self._last_export_check_ts = now
        task = _ExportCheckTask(pairs)
        self._active_export_task = task
        task.signals.finished.connect(self._on_exports_checked)
        QThreadPool.globalInstance().start(task)

    def _on_exports_checked(self, missing_ids: list[str]) -> None:
        self._export_check_in_flight = False
        self._active_export_task = None
        if getattr(self, "_closing", False):
            self._export_check_pending = False
            return
        if missing_ids:
            try:
                changed = self.store.reconcile_missing_exports(missing_ids)
            except Exception as exc:
                import logging

                logging.getLogger(__name__).warning("Export reconciliation failed: %s", exc)
                changed = {}
            total = len(changed.get("files") or []) + len(changed.get("screenshots") or [])
            if total > 0:
                self.bus.exports_changed.emit()
                self._show_temp_message(
                    f"Removed Done status from {total} item(s) whose export folder was deleted.",
                    6000,
                )
        if getattr(self, "_export_check_pending", False):
            self._export_check_pending = False
            self._check_exports_in_background(force=True)

    def _on_delete_tag_suggestion(self, tag: str) -> None:
        cleaned = " ".join((tag or "").split()).strip()
        if not cleaned:
            return
        # Non-destructive hide: permanently prunes suggestion without wiping applied tags on workspaces!
        self.store.hide_tag_suggestion(cleaned)
        self.workspace_inspector.refresh_tag_suggestions()
        self.inspector.refresh_tag_suggestions()
        self.bus.tags_changed.emit()
        self._show_temp_message(
            f"Hid suggestion '{cleaned}' (applied tags kept intact).",
            4000,
        )

    def _toggle_show_hidden_items(self, checked: bool) -> None:
        self.config.show_hidden_items = bool(checked)
        self.explorer.set_show_hidden_items(bool(checked))
        self.nav_pane.set_show_hidden_items(bool(checked))
        self.config.save(self.data_paths["root"])
        self._update_counts(len(self.explorer.selected_file_paths()))
        self._show_temp_message(
            "Showing hidden and system items" if checked else "Hiding hidden and system items"
        )

    def _sync_restore_strips(self) -> None:
        """Keep a clickable restore strip visible for any hidden main panel (except inside Editor)."""
        editing = self.is_editor_active() or self.is_workflow_active()
        if editing:
            self.left_restore_strip.setVisible(False)
            self.ws_restore_strip.setVisible(False)
            self.right_restore_strip.setVisible(False)
            return
        # Use isHidden() (explicitly hidden), NOT isVisible() (false before window.show() or on inactive stack page)
        l_vis = not self.left_panel.isHidden()
        w_vis = not self.workspace.isHidden()
        r_vis = not self.right_panel.isHidden()
        self.left_restore_strip.setVisible(not l_vis)
        self.ws_restore_strip.setVisible(not w_vis)
        self.right_restore_strip.setVisible(not r_vis)
        if l_vis and w_vis and r_vis:
            self.restore_layout_banner.setVisible(False)

    def _apply_panel_visibility(
        self,
        *,
        left: bool | None = None,
        workspace: bool | None = None,
        right: bool | None = None,
        persist: bool = True,
    ) -> None:
        can_anim = self.isVisible() and not self.is_editor_active()
        if left is not None:
            was_hidden = self.left_panel.isHidden()
            self.left_panel.setVisible(bool(left))
            self.config.left_panel_visible = bool(left)
            if left:
                self._ensure_panel_width(0, 200)
                if can_anim and was_hidden:
                    animate_opacity(self.left_panel, 0.2, 1.0, 140)
        if workspace is not None:
            was_hidden = self.workspace.isHidden()
            self.workspace.setVisible(bool(workspace))
            self.config.workspace_panel_visible = bool(workspace)
            if workspace:
                ms = self.mid_splitter.sizes()
                if len(ms) == 2 and ms[1] < 160:
                    self.mid_splitter.setSizes([max(140, ms[0]), 320])
                if can_anim and was_hidden:
                    animate_opacity(self.workspace, 0.2, 1.0, 140)
        if right is not None:
            was_hidden = self.right_panel.isHidden()
            self.right_panel.setVisible(bool(right))
            self.config.right_panel_visible = bool(right)
            if right:
                self._ensure_panel_width(2, 340)
                self.right_panel.updateGeometry()
                if can_anim and was_hidden:
                    animate_opacity(self.right_panel, 0.2, 1.0, 140)
        self._sync_restore_strips()
        if persist:
            self.config.save(self.data_paths["root"])

    def _toggle_folders_panel(self, visible: bool) -> None:
        if self.is_editor_active() or self.is_workflow_active():
            return
        self._apply_panel_visibility(left=bool(visible))
        self._sync_chrome_power_controls()

    def _toggle_workspace_panel(self, visible: bool) -> None:
        if self.is_editor_active() or self.is_workflow_active():
            return
        self._apply_panel_visibility(workspace=bool(visible))
        self._sync_chrome_power_controls()

    def _toggle_labels_panel(self, visible: bool) -> None:
        if self.is_editor_active() or self.is_workflow_active():
            return
        self._apply_panel_visibility(right=bool(visible))
        self._sync_chrome_power_controls()

    def _safe_title_part(self, raw: str, *, strip_path: bool = False) -> str:
        """Clean newlines/whitespace and optionally strip full directory paths (never expose paths on taskbar)."""
        text = " ".join((raw or "").split()).strip()
        if not text:
            return ""
        if strip_path and ("\\" in text or "/" in text):
            name = Path(text).name
            if name:
                return name
        return text

    def _sync_window_title(self) -> None:
        """CorelDRAW-style dynamic title bar ('Labelit - <context>'), no version number."""
        overlay = getattr(self.inspector, "_large_overlay", None)
        if overlay is not None and overlay.isVisible():
            part = self._safe_title_part(overlay.title_label.text(), strip_path=True) or "Preview"
            self.setWindowTitle(f"Labelit - {part}")
            return
        idx = self.center_stack.currentIndex()
        if idx == 4:
            part = (
                self._safe_title_part(self.shot_editor.item_title_edit.text(), strip_path=True)
                or self._safe_title_part(self.shot_editor.title_label.text(), strip_path=True)
                or "Screenshot"
            )
            self.setWindowTitle(f"Labelit - {part}")
            return
        if self.is_workflow_active():
            wf_name = (
                self._safe_title_part(self._workflow_canvas.workflow_name(), strip_path=True)
                or self._safe_title_part(self.workspace_inspector.title_edit.text(), strip_path=True)
                or "Workflow"
            )
            n_nodes = len(getattr(self._workflow_canvas, "_nodes_by_id", {}))
            suffix = f" ({n_nodes})" if n_nodes else ""
            self.setWindowTitle(f"Labelit - Workflow: {wf_name}{suffix}")
            self._sync_chrome_power_controls()
            return
        view_names = {1: "Jobs", 2: "Search", 3: "Links"}
        if idx in view_names:
            self.setWindowTitle(f"Labelit - {view_names[idx]}")
            self._sync_chrome_power_controls()
            return
        ws_live = self._safe_title_part(self.workspace_inspector.title_edit.text(), strip_path=False)
        ws_name = ws_live or self._safe_title_part(self.workspace.active_workspace_name(), strip_path=False) or "Workspace"
        cur_dir = (self.explorer.current_folder or "").strip() if hasattr(self, "explorer") else ""
        dir_name = self._safe_title_part(Path(cur_dir).name or cur_dir, strip_path=True) if cur_dir else ""
        self.setWindowTitle(f"Labelit - {ws_name}" + (f" · {dir_name}" if dir_name else ""))
        self._sync_chrome_power_controls()

    def _style_tool_nav_buttons(self) -> None:
        if not hasattr(self, "_tool_nav_buttons"):
            return
        from app.ui.theme import resolve_theme, theme_colors

        c = theme_colors(resolve_theme(self.config.theme))
        for _idx, btn in self._tool_nav_buttons:
            if btn.isChecked():
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {c['insp_chip_bg']}; color: {c['insp_chip_fg']}; "
                    f"border: 1px solid {c['insp_chip_border']}; border-radius: 4px; "
                    f"padding: 0 8px; font-weight: 600; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ padding: 0 8px; color: {c['muted']}; }}"
                    f"QPushButton:hover {{ color: {c['text']}; }}"
                )

    def _switch_center_view(self, index: int) -> None:
        """Safely transition between middle views; always restores panels when leaving Editor/Workflow."""
        cur = self.center_stack.currentIndex()
        if self.is_workflow_active() and index != cur:
            self._workflow_canvas.flush_save()
            self.center_stack.setCurrentIndex(index)
            self._restore_pre_editor_state()
            self._flush_dirty_for_view(index)
            self._update_counts(len(self.explorer.selected_file_paths()))
            self._sync_window_title()
            return
        if cur == 4 and index != 4:
            self.shot_editor.flush_meta()
            self.shot_editor.release_images()
            self.act_refresh.setEnabled(True)
            self.menu_annotate.menuAction().setVisible(False)
            self.center_stack.setCurrentIndex(index)
            self._restore_pre_editor_state()
            self._flush_dirty_for_view(index)
            self.workspace.refresh()
            self._update_counts(len(self.explorer.selected_file_paths()))
            self._sync_window_title()
            return
        self.center_stack.setCurrentIndex(index)
        self._flush_dirty_for_view(index)
        if index == 0 and self._pre_editor_state is not None:
            self._restore_pre_editor_state()
        self._sync_restore_strips()
        self._sync_window_title()

    def go_home_layout(self) -> None:
        """Return to main screen with all 3 panels visible — never changes folder or workspace."""
        overlay = getattr(self.inspector, "_large_overlay", None)
        if overlay is not None and overlay.isVisible():
            overlay.close_overlay()
        if self.center_stack.currentIndex() == 4:
            self.shot_editor.flush_meta()
            self.shot_editor.release_images()
            self.act_refresh.setEnabled(True)
            self.menu_annotate.menuAction().setVisible(False)
        if self.is_workflow_active():
            self._workflow_canvas.flush_save()
        self._pre_editor_state = None
        self.center_stack.setCurrentIndex(0)
        self._apply_panel_visibility(left=True, workspace=True, right=True, persist=True)
        # Ensure healthy proportions if any splitter was squished
        sizes = self.splitter.sizes()
        if len(sizes) == 3 and (sizes[0] < 160 or sizes[1] < 360 or sizes[2] < 300):
            self.splitter.setSizes(self._sanitize_splitter_sizes(None))
        ms = self.mid_splitter.sizes()
        if len(ms) == 2 and (ms[0] < 140 or ms[1] < 160):
            self.mid_splitter.setSizes(self._sanitize_mid_sizes(None))
        self.restore_layout_banner.setVisible(False)
        self._update_counts(len(self.explorer.selected_file_paths()))
        self._sync_window_title()
        self._show_temp_message("Main layout restored (folder and workspace unchanged).")

    def reset_layout(self) -> None:
        """Restore all 3 panels and healthy splitter proportions immediately."""
        if self.isFullScreen():
            self.showNormal()
        self.return_to_files()
        self._pre_editor_state = None
        self.left_panel.setVisible(True)
        self.workspace.setVisible(True)
        self.workspace.set_sidebar_visible(True)
        self.workspace.set_sidebar_width(200)
        self.right_panel.setVisible(True)
        self.splitter.setSizes([188, 861, 391])
        self.mid_splitter.setSizes([486, 314])
        self.resize(1440, 860)
        self.config.window_width = 1440
        self.config.window_height = 860
        self.config.window_maximized = False
        self.config.splitter_sizes = [188, 861, 391]
        self.config.mid_splitter_sizes = [486, 314]
        self.config.left_panel_visible = True
        self.config.workspace_panel_visible = True
        self.config.right_panel_visible = True
        self.config.ws_list_visible = True
        self.config.ws_list_width = 200
        self.config.editor_side_visible = True
        self.config.editor_side_width = 256
        self.config.ui_zoom = 1.0
        self.config.explorer_thumb_scale = 1.0
        self.config.workspace_thumb_scale = 1.0
        self.explorer.set_thumb_scale(1.0)
        self.workspace.set_thumb_scale(1.0)
        self._apply_current_theme()
        self.shot_editor.set_side_panel_visible(True)
        self.shot_editor.set_side_panel_width(256)
        self.restore_layout_banner.setVisible(False)
        self._sync_restore_strips()
        self.config.save(self.data_paths["root"])
        self._show_temp_message("Layout reset to default.")

    def _restore_pre_editor_state(self) -> None:
        state = self._pre_editor_state
        self._pre_editor_state = None
        if state is None:
            self._sync_restore_strips()
            return
        # Editor opens inside the existing app window without changing window size/state;
        # restore only the home column visibility & splitter proportions!
        lv = bool(state.get("left_visible", True))
        wv = bool(state.get("workspace_visible", True))
        rv = bool(state.get("right_visible", True))
        # Guard against a corrupt pre-editor state hiding all three panels at once
        if not (lv or wv or rv):
            lv = wv = rv = True
        self.left_panel.setVisible(lv)
        self.workspace.setVisible(wv)
        self.right_panel.setVisible(rv)
        self.config.left_panel_visible = lv
        self.config.workspace_panel_visible = wv
        self.config.right_panel_visible = rv
        if state.get("splitter_sizes"):
            self.splitter.setSizes(list(state["splitter_sizes"]))
        if state.get("mid_splitter_sizes"):
            self.mid_splitter.setSizes(list(state["mid_splitter_sizes"]))
        self._sync_restore_strips()

    def return_to_files(self) -> None:
        if self.is_workflow_active():
            self._workflow_canvas.flush_save()
            self.act_refresh.setEnabled(True)
            self.menu_annotate.menuAction().setVisible(False)
            self.center_stack.setCurrentIndex(0)
            self._restore_pre_editor_state()
            if hasattr(self, "workspace_inspector"):
                self.workspace_inspector.set_workflow_active(False)
                self.workspace_inspector.update_workflow_badge()
            if hasattr(self, "workspace"):
                self.workspace.set_workflow_active(False)
                self.workspace.refresh_workflow_card()
            self._update_counts(len(self.explorer.selected_file_paths()))
            self.explorer.update_file_statuses()
            self._sync_window_title()
            return
        was_editor = self.center_stack.currentIndex() == 4
        if was_editor:
            self.shot_editor.flush_meta()
            owner_kind = self.shot_editor._owner_kind
            owner_id = self.shot_editor._owner_id
            self.shot_editor.release_images()
            self.act_refresh.setEnabled(True)
            self.menu_annotate.menuAction().setVisible(False)
            self.center_stack.setCurrentIndex(0)
            self._restore_pre_editor_state()
            self.workspace.refresh()
            self.explorer.update_file_statuses()
            self._update_counts(len(self.explorer.selected_file_paths()))
            self._sync_window_title()
            if owner_kind == "screenshot" and owner_id:
                self.inspector.show_workspace_screenshot(owner_id)
                self.bus.labels_changed.emit("")
            elif owner_kind == "file" and owner_id:
                rec = self.store.get_file_record(owner_id)
                if rec:
                    self.inspector.show_selection([Path(rec["resolved_path"])])
                    self.bus.labels_changed.emit(owner_id)
            return
        self.act_refresh.setEnabled(True)
        self.center_stack.setCurrentIndex(0)
        self.menu_annotate.menuAction().setVisible(False)
        if self._pre_editor_state is not None:
            self._restore_pre_editor_state()
        else:
            # Ensure returning to files restores panels if all three somehow got hidden
            if self.left_panel.isHidden() and self.workspace.isHidden() and self.right_panel.isHidden():
                self._apply_panel_visibility(left=True, workspace=True, right=True, persist=True)
            else:
                self._sync_restore_strips()
        self._update_counts(len(self.explorer.selected_file_paths()))
        if self.right_panel.isVisible():
            self._ensure_panel_width(2, 340)

    def is_editor_active(self) -> bool:
        return self.center_stack.currentIndex() == 4

    def is_workflow_active(self) -> bool:
        wc = getattr(self, "_workflow_canvas", None)
        return wc is not None and self.center_stack.currentWidget() is wc

    def _ensure_workflow_canvas(self):
        if self._workflow_canvas is None:
            from app.ui.workflow_canvas import WorkflowCanvasPane

            wc = WorkflowCanvasPane(
                self.store,
                thumbnails=self.thumbnails,
                get_current_folder=lambda: self.explorer.current_folder,
                get_shortcut_overrides=lambda: self.config.shortcut_overrides,
                on_open_shortcuts=self._show_shortcuts_dialog,
                get_export_dir=lambda: self.config.export_dir,
                on_export_dir_used=self._on_workflow_export_dir_used,
                open_file_preview=lambda p: self._open_quick_preview(str(p)),
                minimap_visible=self.config.wf_minimap_visible,
                media_dir=self.data_paths["media_dir"],
                parent=self,
            )
            wc.closed.connect(self.return_to_files)
            wc.status_hint.connect(self._on_workflow_status_hint)
            wc.minimap_toggled.connect(self._on_workflow_minimap_toggled)
            wc.file_data_changed.connect(lambda fid: self.bus.labels_changed.emit(fid))
            wc.workflow_changed.connect(self._on_workflow_canvas_changed)
            wc.open_job_requested.connect(self._open_job_from_workflow)
            self._workflow_canvas = wc
            self.center_stack.addWidget(wc)  # index 5
        return self._workflow_canvas

    def _on_workflow_minimap_toggled(self, visible: bool) -> None:
        self.config.wf_minimap_visible = bool(visible)
        self.config.save(self.data_paths["root"])

    def _on_workflow_export_dir_used(self, folder: str) -> None:
        if folder:
            self.config.export_dir = folder
            self.config.save(self.data_paths["root"])

    def _on_workflow_status_hint(self, text: str) -> None:
        if self.is_workflow_active():
            self.count_label.setText(text)

    def _open_workflow_canvas(self) -> None:
        """Open the n8n-inspired Workflow Canvas inside the main window (mapping only)."""
        self.workspace_inspector.flush_save()
        self.inspector.flush_save()
        if self.center_stack.currentIndex() == 4:
            self.shot_editor.flush_meta()
            self.shot_editor.release_images()
            self.menu_annotate.menuAction().setVisible(False)
        if self._pre_editor_state is None:
            self._pre_editor_state = {
                "left_visible": not self.left_panel.isHidden(),
                "workspace_visible": not self.workspace.isHidden(),
                "right_visible": not self.right_panel.isHidden(),
                "splitter_sizes": self.splitter.sizes(),
                "mid_splitter_sizes": self.mid_splitter.sizes(),
            }
        self.left_panel.setVisible(False)
        self.workspace.setVisible(False)
        self.right_panel.setVisible(False)
        self.left_restore_strip.setVisible(False)
        self.ws_restore_strip.setVisible(False)
        self.right_restore_strip.setVisible(False)
        self.act_refresh.setEnabled(True)
        self.menu_annotate.menuAction().setVisible(False)

        wc = self._ensure_workflow_canvas()
        ws_id = self.workspace.active_workspace_id()
        ws_name = (
            self.workspace_inspector.title_edit.text().strip()
            or self.workspace.active_workspace_name()
            or "Main Workflow"
        )
        wc.open_for_workspace(ws_id, ws_name)
        self.center_stack.setCurrentWidget(wc)
        self._flush_dirty_for_view(5)
        if hasattr(self, "workspace"):
            self.workspace.set_workflow_active(True)
        if hasattr(self, "workspace_inspector"):
            self.workspace_inspector.set_workflow_active(True)
        wc.mark_clean_if_no_edits()
        QTimer.singleShot(0, wc.mark_clean_if_no_edits)
        wc._emit_status_hint()
        self._sync_window_title()

    def open_workflow_for_job(self, job_id: str) -> None:
        """Open the workflow linked to a Job (or create & link a new one if none exists yet)."""
        job = self.store.get_group(job_id)
        if job is None:
            return
        linked = self.store.list_workflows_for_job(job_id)
        if linked:
            wf = linked[0]
            self._open_workflow_canvas_record(wf)
            return
        ws_id = self.workspace.active_workspace_id()
        wf = self.store.create_workflow(ws_id, str(job["name"]), job_id=job_id)
        self._open_workflow_canvas_record(wf)
        self._show_temp_message(f"Created and linked workflow '{wf['name']}' to Job '{job['name']}'.")

    def _open_workflow_canvas_record(self, wf: dict) -> None:
        self._open_workflow_canvas()
        if self._workflow_canvas is not None:
            self._workflow_canvas.open_workflow_by_id(str(wf["id"]))
            self._sync_window_title()
        if hasattr(self, "workspace_inspector"):
            self.workspace_inspector.set_workflow_active(True)
            self.workspace_inspector.update_workflow_badge()
        if hasattr(self, "workspace"):
            self.workspace.set_workflow_active(True)

    def _open_job_from_workflow(self, job_id: str) -> None:
        self._switch_center_view(1)
        self.groups_list.refresh()
        self.job_board.load_group(job_id)
        self._sync_window_title()

    def _on_editor_side_state_changed(self, visible: bool, width: int) -> None:
        self.config.editor_side_visible = bool(visible)
        if width >= 200:
            self.config.editor_side_width = int(width)

    def _on_editor_status_hint(self, text: str) -> None:
        if self.is_editor_active():
            self.count_label.setText(text)

    def is_pointer_over_nav_panel(self, widget: QWidget | None) -> bool:
        """True only when pointer is over Left, Middle (Files/Workspace), or Right panel."""
        if widget is None:
            return False
        if self.is_editor_active() or self.is_workflow_active():
            return False
        overlay = getattr(self.inspector, "_large_overlay", None)
        if overlay is not None and overlay.isVisible():
            return False
        if QApplication.activePopupWidget() is not None:
            return False
        if QApplication.activeModalWidget() is not None:
            return False
        mb = self.menuBar()
        chip_hover = getattr(self.inspector, "_chip_hover", None)
        cur: QWidget | None = widget
        while cur is not None:
            if cur is mb or isinstance(cur, (QMenu, QDialog)):
                return False
            if cur is self.shot_editor:
                return False
            if getattr(self, "_workflow_canvas", None) is not None and cur is self._workflow_canvas:
                return False
            if overlay is not None and cur is overlay:
                return False
            if chip_hover is not None and cur is chip_hover:
                return False
            if cur.isWindow() and cur is not self:
                return False
            cur = cur.parentWidget()
        if widget.window() is not self:
            return False
        if widget is self.left_panel or self.left_panel.isAncestorOf(widget):
            return True
        if widget is self.right_panel or self.right_panel.isAncestorOf(widget):
            return True
        if self.center_stack.currentIndex() == 0 and (
            widget is self.mid_splitter or self.mid_splitter.isAncestorOf(widget)
        ):
            return True
        return False

    def _enter_fullscreen_editor(self) -> None:
        """Open editor inside the existing app window (three-column home area) — never resizes/fullscreens."""
        if self._pre_editor_state is None:
            self._pre_editor_state = {
                "left_visible": not self.left_panel.isHidden(),
                "workspace_visible": not self.workspace.isHidden(),
                "right_visible": not self.right_panel.isHidden(),
                "splitter_sizes": self.splitter.sizes(),
                "mid_splitter_sizes": self.mid_splitter.sizes(),
            }
        self.inspector.flush_save()
        # Hide home side columns so editor fills the 3-column home area inside the SAME window
        # (keeps title bar, menu bar, status bar, and Windows taskbar visible!)
        self.left_panel.setVisible(False)
        self.workspace.setVisible(False)
        self.right_panel.setVisible(False)
        self.left_restore_strip.setVisible(False)
        self.ws_restore_strip.setVisible(False)
        self.right_restore_strip.setVisible(False)
        self.act_refresh.setEnabled(False)  # allows CorelDRAW F5 Freehand inside editor
        self.menu_annotate.menuAction().setVisible(True)
        self.center_stack.setCurrentIndex(4)
        self.shot_editor._refresh_active_tool_badge()

    def _open_image_editor(self, item_type: str, item_id: str) -> None:
        if item_type == "screenshot":
            srec = self.store.get_workspace_screenshot(item_id)
            if not srec:
                return
            img_path = self.data_paths["media_dir"] / Path(*srec["image_relpath"].split("/"))
            if not img_path.is_file():
                from app.ui.dialog_base import show_warning

                show_warning(self, "Image Missing", f"Could not find:\n{img_path}")
                return
            self.shot_editor.open_item("screenshot", item_id, img_path, srec.get("title") or "Screenshot")
            self.config.editor_side_visible = True
            self.shot_editor.set_side_panel_visible(True)
            self._enter_fullscreen_editor()
            return
        # File item: allow editing any raster image file non-destructively
        rec = self.store.get_file_record(item_id)
        if not rec:
            return
        fpath = Path(rec["resolved_path"])
        if not is_editable_image(fpath):
            self._show_temp_message("Double-click a screenshot or image file (PNG/JPG/BMP/TIFF/WEBP) to edit.")
            return
        if not fpath.is_file():
            from app.ui.dialog_base import show_warning

            show_warning(self, "Image Missing", f"Could not find:\n{fpath}")
            return
        self.shot_editor.open_item("file", item_id, fpath, rec["name"])
        self.config.editor_side_visible = True
        self.shot_editor.set_side_panel_visible(True)
        self._enter_fullscreen_editor()

    def _on_alt_workspace_shortcut(self, index: int) -> None:
        if self.is_editor_active() or self.is_workflow_active():
            return
        if QApplication.activeModalWidget() is not None:
            return
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return
        self.workspace.switch_workspace_by_index(index)

    def _on_alt_d_shortcut(self) -> None:
        if self.is_editor_active() or self.is_workflow_active():
            return
        if QApplication.activeModalWidget() is not None:
            return
        self._go_to_folder_prompt()

    def _on_explorer_sort_changed(self, field: str, desc: bool, folders_first: bool) -> None:
        self.config.explorer_sort_field = field
        self.config.explorer_sort_desc = bool(desc)
        self.config.explorer_folders_first = bool(folders_first)
        self.config.save(self.data_paths["root"])

    def _on_editor_state_saved(self, owner_kind: str, owner_id: str) -> None:
        if not self.is_editor_active():
            self.workspace.refresh()
        self.bus.labels_changed.emit(owner_id if owner_kind == "file" else "")
        self._sync_window_title()

    def _on_workflow_canvas_changed(self, workflow_id: str) -> None:
        self.bus.publish(
            WorkflowChanged(
                workflow_id=str(workflow_id or ""),
                workspace_id=str(self.workspace.active_workspace_id() if hasattr(self, "workspace") else ""),
                origin="workflow_canvas",
            )
        )

    def _bus_on_workflow_event(self, _event: WorkflowChanged) -> None:
        if hasattr(self, "workspace_inspector"):
            self.workspace_inspector.update_workflow_badge()
        if hasattr(self, "workspace"):
            self.workspace.refresh_workflow_card()
        self._sync_status_workflow_badge()
        self._sync_window_title()

    def _on_explorer_view_mode_changed(self, mode: str) -> None:
        self.config.view_mode = mode
        self.config.save(self.data_paths["root"])
        self._sync_chrome_power_controls()

    def _build_quick_preview_meta(self, path: Path, pm: QPixmap, idx: int, total: int) -> str:
        from app.services.filesystem import format_size

        parts: list[str] = [path.name]
        if path.is_dir():
            parts.append("Folder")
        else:
            if not pm.isNull():
                dim_w, dim_h = pm.width(), pm.height()
                try:
                    from PySide6.QtGui import QImageReader

                    sz = QImageReader(str(path)).size()
                    if sz.isValid() and sz.width() > 0 and sz.height() > 0:
                        dim_w, dim_h = sz.width(), sz.height()
                except Exception:
                    pass
                parts.append(f"{dim_w}×{dim_h} px")
            try:
                parts.append(format_size(path.stat().st_size))
            except OSError:
                pass
        if total > 0:
            parts.append(f"{idx + 1} / {total}")
        return "  ·  ".join(parts)

    def _reveal_file_in_browser(self, path_str: str) -> None:
        p = Path(path_str)
        if not p.exists():
            self._show_temp_message(f"File not found: {p.name}")
            return
        self.return_to_files()
        self.explorer.select_file_path(p)
        if hasattr(self, "nav_pane"):
            self.nav_pane.sync_to_path(str(p.parent))
        self._show_temp_message(f"Revealed '{p.name}' in {p.parent}")

    def _open_quick_preview(self, path_str: str) -> None:
        p = Path(path_str)
        paths = self.explorer.visible_paths()
        idx = next((i for i, x in enumerate(paths) if str(x) == path_str), 0)
        total = len(paths)
        ov = self.inspector._large_overlay
        self._qp_active = True
        self._quick_preview_source = "browser"
        self._quick_preview_ws_row_id = ""
        if p.is_dir():
            meta = self._build_quick_preview_meta(p, QPixmap(), idx, total)
            ov.show_preview(
                QPixmap(),
                title=p.name,
                status_text=meta,
                fallback_text="Folder — press ←/→ to browse or Space/Esc to close",
            )
            return
        pm = QPixmap()
        if p.is_file():
            try:
                _fmt, pm = self.thumbnails.load_preview_pixmap(p, QSize(1600, 1200))
            except OSError:
                pm = QPixmap()
        meta = self._build_quick_preview_meta(p, pm, idx, total)
        ov.show_preview(
            pm,
            title=p.name,
            status_text=meta,
            fallback_text="No preview available for this file type",
        )

    def _open_workspace_quick_preview(self, row_id: str) -> None:
        from app.services.filesystem import format_size
        from PySide6.QtGui import QImageReader

        items = self.store.list_workspace_items(self.workspace.active_workspace_id())
        if not items:
            return
        idx = next((i for i, it in enumerate(items) if it["workspace_id"] == row_id), 0)
        item = items[idx]
        total = len(items)
        itype = item["item_type"]
        rec = item.get("record") or {}
        ov = self.inspector._large_overlay
        self._qp_active = True
        self._quick_preview_source = "workspace"
        self._quick_preview_ws_row_id = item["workspace_id"]

        if itype == "file":
            p = Path(str(rec.get("resolved_path") or ""))
            pm = QPixmap()
            if p.is_file():
                try:
                    _fmt, pm = self.thumbnails.load_preview_pixmap(p, QSize(1600, 1200))
                except OSError:
                    pm = QPixmap()
            meta = self._build_quick_preview_meta(p, pm, idx, total)
            ov.show_preview(
                pm,
                title=rec.get("name") or p.name,
                status_text=meta,
                fallback_text="No preview available for this file" if p.is_file() else "File missing on disk",
            )
            return

        # Unlinked workspace screenshot
        title = str(rec.get("title") or "Screenshot")
        img_rel = str(rec.get("image_relpath") or "")
        img_path = self.workspace.media_dir / Path(*img_rel.split("/")) if img_rel else None
        pm = QPixmap()
        parts: list[str] = [title]
        if img_path is not None and img_path.is_file():
            pm = QPixmap(str(img_path))
            dim_w, dim_h = pm.width(), pm.height()
            try:
                sz = QImageReader(str(img_path)).size()
                if sz.isValid() and sz.width() > 0 and sz.height() > 0:
                    dim_w, dim_h = sz.width(), sz.height()
            except OSError:
                pass
            if dim_w > 0 and dim_h > 0:
                parts.append(f"{dim_w}×{dim_h} px")
            try:
                parts.append(format_size(img_path.stat().st_size))
            except OSError:
                pass
        else:
            parts.append("Image missing")
        if total > 0:
            parts.append(f"{idx + 1} / {total}")
        ov.show_preview(
            pm,
            title=title,
            status_text="  ·  ".join(parts),
            fallback_text="Screenshot image missing",
        )

    def _step_quick_preview(self, delta: int) -> None:
        if not getattr(self, "_qp_active", False):
            return
        if getattr(self, "_quick_preview_source", "") == "workspace":
            order = list(self.workspace._selection_order)
            if not order:
                return
            cur_id = getattr(self, "_quick_preview_ws_row_id", "") or self.workspace.focused_row_id()
            cur = order.index(cur_id) if cur_id in order else 0
            nxt = max(0, min(len(order) - 1, cur + int(delta)))
            nxt_id = order[nxt]
            self.workspace._selected_row_ids = {nxt_id}
            self.workspace._selection_anchor_id = nxt_id
            self.workspace._focused_row_id = nxt_id
            self.workspace._sync_card_selection_visuals()
            self.workspace._ensure_card_visible(nxt_id)
            self._open_workspace_quick_preview(nxt_id)
            return
        paths = self.explorer.visible_paths()
        if not paths:
            return
        cur = self.explorer._current_index_row()
        if cur < 0:
            cur = 0
        nxt = max(0, min(len(paths) - 1, cur + int(delta)))
        self.explorer._sel_anchor = nxt
        self.explorer._select_row_set({nxt}, current=nxt)
        self._open_quick_preview(str(paths[nxt]))

    def _jump_quick_preview(self, target: str) -> None:
        if not getattr(self, "_qp_active", False):
            return
        want_last = target == "last"
        if getattr(self, "_quick_preview_source", "") == "workspace":
            order = list(self.workspace._selection_order)
            if not order:
                return
            nxt_id = order[-1] if want_last else order[0]
            self.workspace._selected_row_ids = {nxt_id}
            self.workspace._selection_anchor_id = nxt_id
            self.workspace._focused_row_id = nxt_id
            self.workspace._sync_card_selection_visuals()
            self.workspace._ensure_card_visible(nxt_id)
            self._open_workspace_quick_preview(nxt_id)
            return
        paths = self.explorer.visible_paths()
        if not paths:
            return
        nxt = len(paths) - 1 if want_last else 0
        self.explorer._sel_anchor = nxt
        self.explorer._select_row_set({nxt}, current=nxt)
        self._open_quick_preview(str(paths[nxt]))

    def _on_quick_preview_closed(self) -> None:
        if getattr(self, "_qp_active", False):
            src = getattr(self, "_quick_preview_source", "")
            self._qp_active = False
            self._quick_preview_source = ""
            self._quick_preview_ws_row_id = ""
            if self.center_stack.currentIndex() == 0:
                self.activateWindow()
                if src == "workspace":
                    self.workspace.focus_tray(Qt.FocusReason.ShortcutFocusReason)
                else:
                    self.explorer.active_view().setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _on_escape(self) -> None:
        if self.center_stack.currentIndex() == 4:
            self.shot_editor.handle_escape()
            return
        if self.is_workflow_active():
            overlay = getattr(self.inspector, "_large_overlay", None)
            if overlay is not None and overlay.isVisible():
                overlay.close_overlay()
                return
            self._workflow_canvas.handle_escape()
            return
        if self.center_stack.currentIndex() != 0:
            self.return_to_files()
            return
        overlay = getattr(self.inspector, "_large_overlay", None)
        if overlay is not None and overlay.isVisible():
            overlay.close_overlay()
            return
        if self.workspace.is_renaming_workspace():
            self.workspace.cancel_ws_inline_rename()
            return
        if self.explorer.is_renaming():
            self.explorer.cancel_inline_rename()
            return
        if self.explorer.addr_stack.currentIndex() == 1:
            self.explorer.cancel_path_edit()
            return
        if hasattr(self, "nav_pane") and self.nav_pane.is_renaming():
            self.nav_pane.cancel_inline_rename()
            return
        if hasattr(self, "nav_pane") and self.nav_pane.is_filter_open():
            self.nav_pane.close_inline_filter()
            return
        if self.explorer.search_edit.text() or self.explorer._search_active:
            self.explorer._clear_search()
            return
        if self.explorer.clear_typeahead():
            return
        if self.explorer.clear_cut_state():
            return
        if self.workspace.is_filter_open():
            self.workspace.close_inline_filter()
            return
        if (
            hasattr(self, "workspace_inspector")
            and self.workspace_inspector.close_combo_or_completer_popups()
        ):
            return
        if (
            hasattr(self, "inspector")
            and self.inspector.close_combo_or_completer_popups()
        ):
            return
        if (
            hasattr(self, "workspace_inspector")
            and self.workspace_inspector.note_edit._popup.isVisible()
        ):
            self.workspace_inspector.note_edit.close_popups()
            return
        if (
            hasattr(self, "workspace_inspector")
            and self.workspace_inspector.title_edit.hasFocus()
            and self.workspace_inspector.revert_title_edit()
        ):
            return
        self.workspace.clear_drag_visuals()
        self.workspace.clear_selection()
        self.explorer.clear_selection()

    def _on_paste_shortcut(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            if not focus.isReadOnly():
                focus.paste()
            return
        if self.is_editor_active():
            self.shot_editor.paste_mark()
            return
        if self.is_workflow_active():
            self._workflow_canvas.paste_from_clipboard()
            return
        if self.explorer.grid.hasFocus() or self.explorer.table.hasFocus():
            self.explorer.paste_from_clipboard()
            return
        self.workspace.paste_from_clipboard()

    def _undo_last_edit(self) -> None:
        if self.is_editor_active():
            focus = QApplication.focusWidget()
            if _EditorShortcutFilter._is_typing_focus(focus):
                if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)) and not focus.isReadOnly():
                    focus.undo()
                return
            self.shot_editor.undo()
            return
        if self.is_workflow_active():
            focus = QApplication.focusWidget()
            if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
                if not focus.isReadOnly():
                    focus.undo()
                return
            self._workflow_canvas.undo()
            return
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            if not focus.isReadOnly():
                focus.undo()
            return
        if self.explorer.grid.hasFocus() or self.explorer.table.hasFocus():
            if self.explorer.undo_last_action():
                return
        if self.center_stack.currentIndex() == 1 and (
            focus is self.job_board or (focus is not None and self.job_board.isAncestorOf(focus))
        ):
            if self.job_board.undo_last_removal():
                return
        if self.center_stack.currentIndex() == 3 and (
            focus is self.links_pane or (focus is not None and self.links_pane.isAncestorOf(focus))
        ):
            if self.links_pane.undo_last_removal():
                return
        if self.workspace.tray_has_focus():
            if self.workspace.undo_last_removal():
                return
            self._show_temp_message("Nothing to undo.")
            return
        last_src = getattr(self, "_last_undo_source", "")
        if last_src == "workspace" and self.workspace.can_undo_delete():
            self.workspace.undo_last_removal()
            return
        if self.inspector.undo_last_change():
            return
        if self.workspace.can_undo_delete():
            self.workspace.undo_last_removal()
            return
        self._show_temp_message("Nothing to undo.")

    @staticmethod
    def _history_entry_key(entry: dict) -> tuple:
        kind = entry.get("kind")
        if kind == "folder":
            return ("folder", str(Path(entry.get("path", ""))).rstrip("\\/").lower())
        if kind == "file":
            return ("file", str(entry.get("file_id", "")))
        return (str(kind), str(entry.get("item_id", "")))

    def _push_history(self, entry: dict) -> None:
        if self._in_history_nav:
            return
        key = self._history_entry_key(entry)
        if 0 <= self._nav_index < len(self._nav_history):
            if self._history_entry_key(self._nav_history[self._nav_index]) == key:
                return
        self._nav_history = self._nav_history[: self._nav_index + 1]
        if 0 <= self._nav_index < len(self._nav_history):
            if self._nav_history[self._nav_index].get("kind") == "folder":
                self._nav_history[self._nav_index]["scroll"] = int(getattr(self.explorer, "_last_folder_scroll", 0))
        self._nav_history.append(dict(entry))
        self._nav_index = len(self._nav_history) - 1
        self.inspector.set_back_enabled(self._nav_index > 0)
        self.explorer.set_nav_state(self._nav_index > 0, False)

    def _resolve_valid_folder(self, raw: str) -> str:
        """Resolve a saved or historical folder path, replacing removed Home/Gallery refs cleanly."""
        text = str(raw or "").strip()
        low = text.lower()
        is_virtual = low in ("home", "gallery") or low.startswith(("shell:::", "virtual:"))
        if text and not is_virtual and Path(text).is_dir():
            return text
        if self.config.library_root and Path(self.config.library_root).is_dir():
            return self.config.library_root
        return str(Path.home())

    def _apply_history_entry(self, entry: dict) -> None:
        self._in_history_nav = True
        try:
            self.inspector.flush_save()
            self.return_to_files()
            kind = entry.get("kind")
            if kind in ("home", "gallery"):
                self.explorer.navigate_to(self._resolve_valid_folder(""), push_history=False)
            elif kind == "folder":
                raw_path = str(entry.get("path", "") or "")
                saved_scroll = entry.get("scroll", 0)
                low = raw_path.strip().lower()
                if low in ("home", "gallery") or low.startswith(("shell:::", "virtual:")):
                    self.explorer.navigate_to(self._resolve_valid_folder(raw_path), push_history=False, restore_scroll=saved_scroll)
                else:
                    target = Path(raw_path)
                    if target.is_dir():
                        self.explorer.navigate_to(target, push_history=False, restore_scroll=saved_scroll)
                    else:
                        self.explorer.navigate_to(self._resolve_valid_folder(""), push_history=False, restore_scroll=0)
            elif kind == "file":
                fid = entry.get("file_id", "")
                rec = self.store.get_file_record(fid) if fid else None
                target = Path(rec["resolved_path"]) if rec else Path(entry.get("path", ""))
                if target.is_file():
                    self.explorer.select_file_path(target)
                    self.inspector.show_selection([target])
                elif target.parent.is_dir():
                    self.explorer.navigate_to(target.parent, push_history=False)
            elif kind == "screenshot":
                sid = entry.get("item_id", "")
                if sid and self.store.get_workspace_screenshot(sid) is not None:
                    self.inspector.show_workspace_screenshot(sid)
        finally:
            self._in_history_nav = False
        self.inspector.set_back_enabled(self._nav_index > 0)
        self.explorer.set_nav_state(
            self._nav_index > 0, self._nav_index + 1 < len(self._nav_history)
        )

    def nav_back(self) -> None:
        if self.is_editor_active():
            return
        if self.center_stack.currentIndex() != 0:
            self.return_to_files()
            return
        if self._nav_index > 0:
            if 0 <= self._nav_index < len(self._nav_history) and self._nav_history[self._nav_index].get("kind") == "folder":
                self._nav_history[self._nav_index]["scroll"] = self.explorer.current_scroll_value()
            self._nav_index -= 1
            self._apply_history_entry(self._nav_history[self._nav_index])

    def nav_forward(self) -> None:
        if self.is_editor_active():
            return
        if self.center_stack.currentIndex() == 0 and (self._nav_index + 1 < len(self._nav_history)):
            if 0 <= self._nav_index < len(self._nav_history) and self._nav_history[self._nav_index].get("kind") == "folder":
                self._nav_history[self._nav_index]["scroll"] = self.explorer.current_scroll_value()
            self._nav_index += 1
            self._apply_history_entry(self._nav_history[self._nav_index])

    def _open_search(self) -> None:
        if self.is_workflow_active():
            self._workflow_canvas.open_search()
            return
        focus = QApplication.focusWidget()
        if focus is not None:
            if hasattr(self, "nav_pane") and (focus is self.nav_pane or self.nav_pane.isAncestorOf(focus)):
                self.nav_pane.open_inline_filter()
                return
            if self.center_stack.currentIndex() == 0 and (
                focus is self.explorer or self.explorer.isAncestorOf(focus)
            ):
                self.explorer.focus_search()
                return
            if self.center_stack.currentIndex() == 0 and (
                focus is self.workspace or self.workspace.isAncestorOf(focus)
            ):
                self.workspace.open_inline_filter()
                return
            if self.center_stack.currentIndex() == 2 and (
                focus is self.search_pane or self.search_pane.isAncestorOf(focus)
            ):
                self.search_pane.focus_query()
                return
        self._switch_center_view(2)
        self.search_pane.refresh_filter_choices()
        self.search_pane.run_search()
        self.search_pane.query_edit.setFocus()
        self.search_pane.query_edit.selectAll()

    def _go_library_root(self) -> None:
        target = Path(self.config.library_root)
        if target.is_dir():
            self.return_to_files()
            self.explorer.navigate_to(target)
        else:
            from app.ui.dialog_base import show_info

            show_info(
                self,
                "Library Root Unavailable",
                f"Configured library root was not found:\n{target}\n\n"
                "Update it in Settings.",
            )

    def _on_selection_changed(self, paths: list[Path]) -> None:
        self.inspector.show_selection(paths)
        sel_cnt = self.explorer.selected_item_count() if hasattr(self, "explorer") else len(paths)
        self._update_counts(sel_cnt)

    def _on_workspace_item_selected(self, item_type: str, item_id: str) -> None:
        if item_type == "screenshot":
            self.inspector.show_workspace_screenshot(item_id)
        else:
            rec = self.store.get_file_record(item_id)
            if rec:
                self.inspector.show_selection([Path(rec["resolved_path"])])

    def _on_autosave_label_clicked(self) -> None:
        if hasattr(self, "workspace_inspector") and self.workspace_inspector.save_state() == "error":
            self.workspace_inspector.flush_save()

    def _on_inspector_save_state_changed(self, state: str, message: str) -> None:
        if state == "saving":
            self.autosave_label.setText("Saving…")
            self.autosave_label.setCursor(Qt.CursorShape.ArrowCursor)
            self.autosave_label.setStyleSheet(
                "QPushButton { color: #CCA700; background: transparent; border: none; padding: 0 6px; font-size: 8pt; }"
            )
            self.autosave_label.setToolTip("Saving changes…")
            self.autosave_label.setVisible(False)
        elif state == "error":
            self.autosave_label.setText(message or "Save failed — Retry")
            self.autosave_label.setCursor(Qt.CursorShape.PointingHandCursor)
            self.autosave_label.setStyleSheet(
                "QPushButton { color: #FFFFFF; background-color: #9E2B25; border: 1px solid #F14C4C; "
                "border-radius: 3px; padding: 0 7px; font-size: 7.5pt; font-weight: 600; }"
                "QPushButton:hover { background-color: #C83E37; }"
            )
            self.autosave_label.setToolTip("Click to retry saving changes")
            self.autosave_label.setVisible(True)
        else:
            self.autosave_label.setText("✓ Saved")
            self.autosave_label.setCursor(Qt.CursorShape.ArrowCursor)
            self.autosave_label.setStyleSheet(
                "QPushButton { color: #73C991; background: transparent; border: none; padding: 0 6px; font-size: 8pt; }"
            )
            self.autosave_label.setToolTip(f"{message or 'Saved automatically'}")
            self.autosave_label.setVisible(False)

    def _on_workspace_labels_saved(self, _ws_id: str, stamp: str) -> None:
        self.workspace.refresh()
        ws_name = self.workspace.active_workspace_name()
        if hasattr(self, "explorer"):
            self.explorer.set_active_workspace_name(ws_name)
        self.autosave_label.setText("✓ Saved")
        self.autosave_label.setToolTip(f"Saved automatically at {stamp}")
        self.autosave_label.setVisible(False)
        self.bus.tags_changed.emit()
        self._update_counts(len(self.explorer.selected_file_paths()))
        self._sync_window_title()

    def _open_item_note_dialog(self, item_type: str, item_id: str) -> None:
        """Open optional per-item note & labels dialog from a Workspace card's right-click menu."""
        from app.ui.dialog_base import StyledDialog, make_action_button

        if item_type == "screenshot":
            srec = self.store.get_workspace_screenshot(item_id)
            dlg_title = f"Screenshot Note — {(srec or {}).get('title') or 'Screenshot'}"
            dlg_icon = "file-image"
        else:
            rec = self.store.get_file_record(item_id)
            if rec is None:
                return
            dlg_title = f"Item Note — {rec['name']}"
            dlg_icon = "file-text"

        dlg = StyledDialog(dlg_title, "Optional per-item note & labels · Autosaves", dlg_icon, parent=self)
        item_pane = InspectorPane(
            self.store,
            self.thumbnails,
            media_dir=self.data_paths["media_dir"],
            corel_preview=self.corel_preview,
            preview_height=180,
            parent=dlg,
        )
        # Keep ONLY ONE Export bar in the app (in the right Workspace panel)
        item_pane.save_prompt_btn.setVisible(False)
        item_pane.reference_clicked.connect(lambda tid: (dlg.accept(), self._jump_to_reference(tid)))
        item_pane.saved.connect(self._on_label_saved)
        item_pane.screenshot_updated.connect(lambda _sid: self.workspace.refresh())
        if item_type == "screenshot":
            item_pane.show_workspace_screenshot(item_id)
        else:
            item_pane.show_selection([Path(rec["resolved_path"])])
        dlg.body_layout.setContentsMargins(0, 0, 0, 0)
        dlg.body_layout.addWidget(item_pane, 1)

        dlg.footer_layout.addStretch(1)
        done_btn = make_action_button("Done", "check", primary=True, default=True)
        done_btn.clicked.connect(dlg.accept)
        dlg.footer_layout.addWidget(done_btn)
        dlg.set_preferred_size(460, 650)

        dlg.exec()
        item_pane.flush_save()
        self.workspace.refresh()
        # Keep workspace right panel strictly synced to active workspace (never replaced!)
        self.workspace_inspector.load_workspace(self.workspace.active_workspace_id())
        self._register_dirty_views()

    def _explorer_ws_member_paths(self) -> list[str]:
        ws_id = self.workspace.active_workspace_id()
        out: list[str] = []
        for it in self.store.list_workspace_items(ws_id):
            if it.get("item_type") != "file":
                continue
            rp = it.get("resolved_path") or ""
            if not rp and it.get("item_id"):
                rec = self.store.get_file_record(str(it["item_id"]))
                rp = (rec or {}).get("resolved_path") or ""
            if rp:
                out.append(str(rp))
        return out

    def _on_explorer_ws_add(self, paths: list[Path]) -> None:
        if paths:
            self.workspace.add_files(paths)
            self.bus.workspaces_changed.emit()

    def _on_explorer_ws_remove(self, paths: list[Path]) -> None:
        ws_id = self.workspace.active_workspace_id()
        norm_targets = {os.path.normcase(os.path.normpath(str(p))) for p in paths}
        removed = 0
        for it in list(self.store.list_workspace_items(ws_id)):
            if it.get("item_type") != "file":
                continue
            rp = str(it.get("resolved_path") or "")
            if not rp and it.get("item_id"):
                rec = self.store.get_file_record(str(it["item_id"]))
                rp = str((rec or {}).get("resolved_path") or "")
            if rp and os.path.normcase(os.path.normpath(rp)) in norm_targets:
                wid = it.get("workspace_id") or it.get("id")
                if wid:
                    self.store.remove_workspace_item(str(wid))
                    removed += 1
        if removed:
            self.workspace.refresh()
            self.bus.workspaces_changed.emit()
            self._show_temp_message(f"Removed {removed} reference{'s' if removed != 1 else ''} from {self.workspace.active_workspace_name()}")

    def _on_workspace_changed(self) -> None:
        if self.workspace.can_undo_delete():
            self._last_undo_source = "workspace"
        if hasattr(self, "explorer"):
            self.explorer.update_file_statuses()
        self._update_counts(self.explorer.selected_item_count() if hasattr(self, "explorer") else 0)
        ws_id = self.workspace.active_workspace_id()
        ws = self.store.get_workspace(ws_id)
        if ws is not None:
            ws_name = str(ws.get("name") or "")
            count = int(ws.get("item_count") or 0)
            kind_txt = "Temporary workspace" if ws.get("is_temp") else "Saved workspace"
            if hasattr(self.workspace_inspector, "title_edit") and not self.workspace_inspector.title_edit.hasFocus():
                if self.workspace_inspector.title_edit.text() != ws_name:
                    self.workspace_inspector.title_edit.blockSignals(True)
                    self.workspace_inspector.title_edit.setText(ws_name)
                    self.workspace_inspector.title_edit.blockSignals(False)
            self.workspace_inspector.update_item_count(
                count, ws_name, is_temp=bool(ws.get("is_temp"))
            )
            self.workspace_inspector.update_workflow_badge()
            if self._workflow_canvas is not None:
                self._workflow_canvas.sync_workspace_name(ws_name)
            if hasattr(self, "explorer"):
                self.explorer.set_active_workspace_name(ws_name)
        self._sync_window_title()

    def _on_ctrl_preset_shortcut(self, slot: int) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return
        if self.is_editor_active() or self.is_workflow_active():
            return
        self.apply_label_preset(slot)

    def toggle_review_mode(self, enabled: bool | None = None) -> bool:
        """Toggle Keyboard-First Review Mode (auto-advances to next item after stamping)."""
        self.review_mode_enabled = (not self.review_mode_enabled) if enabled is None else bool(enabled)
        state = "ON" if self.review_mode_enabled else "OFF"
        self._show_temp_message(f"Review Mode: {state}")
        return self.review_mode_enabled

    def apply_label_preset(self, slot: int) -> bool:
        """Apply LabelPreset ``slot`` (1..9) non-destructively to selected files (or active workspace)."""
        from app.services.labeling_workbench import load_label_presets

        ws_id = self.workspace.active_workspace_id()
        domain_id = self.store.get_workspace_domain(ws_id) if ws_id else "graphic_packaging"
        presets_path = self.data_paths["root"] / "label_presets.json"
        preset = load_label_presets(presets_path, domain_id=domain_id).get(int(slot))
        if preset is None:
            return False

        sel = self.explorer.selected_file_paths()
        if sel:
            for p in sel:
                rec = self.store.get_or_register_file(p)
                cur_tags = self.store.parse_tags(rec.get("style_tags_raw") or "")
                low = {t.lower() for t in cur_tags}
                for t in preset.tags:
                    if t.lower() not in low:
                        cur_tags.append(t)
                        low.add(t.lower())
                kwargs: dict[str, object] = {}
                if preset.status:
                    kwargs["status"] = preset.status
                if preset.tags:
                    kwargs["style_tags_raw"] = ", ".join(cur_tags)
                for fk, fv in preset.fields.items():
                    if fk in ("client_brand", "product", "design_type", "production_type", "approval_status", "note"):
                        kwargs[fk] = str(fv)
                if kwargs:
                    self.store.save_file_labels(rec["id"], **kwargs)
                    self.explorer.update_file_status_badge(str(p), preset.status or rec.get("status", "unlabeled"))
            self.bus.publish(EntityChanged(kind="labels", entity_id="", origin="preset"))
            if preset.tags:
                self.bus.publish(EntityChanged(kind="tags", entity_id="", origin="preset"))
            self._show_temp_message(f"Preset {preset.slot}: {preset.name} ({len(sel)} item(s))")
            if self.review_mode_enabled:
                nxt = self.explorer.select_next_file()
                if nxt is not None:
                    self.inspector.show_selection([nxt])
            return True

        # No file selected: apply to active workspace metadata cleanly
        if ws_id:
            ws = self.store.get_workspace(ws_id) or {}
            cur_tags = self.store.parse_tags(ws.get("style_tags_raw") or "")
            low = {t.lower() for t in cur_tags}
            for t in preset.tags:
                if t.lower() not in low:
                    cur_tags.append(t)
                    low.add(t.lower())
            ws_kwargs: dict[str, object] = {}
            if preset.status:
                ws_kwargs["status"] = preset.status
            if preset.tags:
                ws_kwargs["style_tags_raw"] = ", ".join(cur_tags)
            for fk, fv in preset.fields.items():
                if fk in ("client_brand", "product", "design_type", "production_type", "approval_status", "note"):
                    ws_kwargs[fk] = str(fv)
            if ws_kwargs:
                self.store.save_workspace_labels(ws_id, **ws_kwargs)
                self.workspace_inspector.load_workspace(ws_id)
                self.bus.publish(WorkspaceChanged(action="updated", workspace_id=ws_id, origin="preset"))
                self._show_temp_message(f"Preset {preset.slot}: {preset.name} (workspace)")
                return True
        return False

    def _on_workspace_domain_selected(self, domain_id: str) -> None:
        from app.services.domain_packs import get_domain_pack

        ws_id = self.workspace.active_workspace_id()
        if not ws_id:
            return
        user_dir = self.data_paths["root"] / "domains" if "root" in self.data_paths else None
        pack = get_domain_pack(domain_id, user_dir=user_dir)
        self.store.set_workspace_domain(ws_id, pack.id)
        self.store.apply_domain_pack(pack.to_dict(), merge_only=True)
        self.bus.publish(WorkspaceChanged(action="updated", workspace_id=ws_id, origin="domain_pack"))
        self.bus.publish(SchemaChanged(origin="domain_pack"))
        self._show_temp_message(f"Domain: {pack.name} (all saved data kept)")

    def _on_active_workspace_changed(self, workspace_id: str) -> None:
        self.config.active_workspace_id = workspace_id
        self.config.save(self.data_paths["root"])
        self.workspace_inspector.load_workspace(workspace_id)
        if hasattr(self, "explorer"):
            self.explorer.set_active_workspace_name(self.workspace.active_workspace_name())
            self.explorer.update_file_statuses()
        self._update_counts(self.explorer.selected_item_count() if hasattr(self, "explorer") else 0)
        self._sync_window_title()

    def _on_preview_height_changed(self, height: int) -> None:
        self.config.preview_height = max(110, min(520, int(height)))

    def _on_ws_sidebar_state_changed(self, visible: bool, width: int) -> None:
        self.config.ws_list_visible = bool(visible)
        if width >= 150:
            self.config.ws_list_width = int(width)
        self.config.save(self.data_paths["root"])

    def _on_active_file_id_changed(self, file_id: str) -> None:
        self._active_file_id = file_id
        self.links_pane.set_file(file_id or None)

    def _on_folder_changed(self, folder: str) -> None:
        self.config.last_folder = folder
        if hasattr(self, "nav_pane"):
            self.nav_pane.sync_to_path(folder)
        if not self._in_history_nav:
            self._push_history({"kind": "folder", "path": folder})
        if self._workflow_canvas is not None and self.is_workflow_active():
            self._workflow_canvas.refresh_sources()
        self._update_counts(0)
        self._sync_window_title()

    def _on_file_activated(self, path_str: str) -> None:
        p = Path(path_str)
        if p.suffix.lower() == ".cdr":
            _ok, msg = open_in_coreldraw(p)
        else:
            _ok, msg = open_in_default_app(p)
        self._show_temp_message(msg)

    def _on_label_saved(self, path_str: str, status: str, stamp: str) -> None:
        self._last_undo_source = "inspector"
        self.explorer.update_file_status_badge(path_str, status)
        self.bus.labels_changed.emit(path_str)
        self.bus.tags_changed.emit()
        self.autosave_label.setText("✓ Saved")
        self.autosave_label.setToolTip(f"Saved automatically at {stamp}")
        self.autosave_label.setVisible(False)

    def _on_bulk_updated(self, updated_recs: list[dict]) -> None:
        for rec in updated_recs:
            self.explorer.update_file_status_badge(rec["resolved_path"], rec["status"])
        self.bus.labels_changed.emit("")
        self.bus.tags_changed.emit()

    # ---- Central AppEventBus listeners (one source of truth; dirty-scheduled on hidden views) ----

    def _register_dirty_views(self) -> None:
        self.dirty_views.register("search_filters", self.search_pane.refresh_filter_choices)
        self.dirty_views.register("search", self.search_pane.run_search)
        self.dirty_views.register("links", self.links_pane.refresh)
        self.dirty_views.register("jobs", self.groups_list.refresh)
        self.dirty_views.register(
            "workflow_sources",
            lambda: self._workflow_canvas.refresh_sources() if self._workflow_canvas is not None else None,
        )
        self.dirty_views.register(
            "workflow",
            lambda: self._workflow_canvas.sync_all_nodes() if self._workflow_canvas is not None else None,
        )

    def _flush_dirty_for_view(self, index: int) -> None:
        if index == 1:
            self.dirty_views.flush("jobs")
        elif index == 2:
            self.dirty_views.flush_many(("search_filters", "search"))
        elif index == 3:
            self.dirty_views.flush("links")
        elif index == 5:
            self.dirty_views.flush_many(("workflow_sources", "workflow"))

    def _bus_on_labels_changed(self, _file_id: str) -> None:
        if not self.is_editor_active():
            self.workspace.refresh()
        if self.links_pane.isVisible():
            self.links_pane.refresh()
        else:
            self.dirty_views.mark_dirty("links")
        if self._workflow_canvas is not None:
            if self.is_workflow_active():
                self._workflow_canvas.sync_all_nodes()
            else:
                self.dirty_views.mark_dirty("workflow")
        if self.search_pane.isVisible():
            self.search_pane.refresh_if_visible()
        else:
            self.dirty_views.mark_dirty("search")
        self._update_counts(len(self.explorer.selected_file_paths()))

    def _bus_on_tags_changed(self) -> None:
        self.workspace_inspector.refresh_tag_suggestions()
        self.inspector.refresh_tag_suggestions()
        if self.search_pane.isVisible():
            self.search_pane.refresh_filter_choices()
        else:
            self.dirty_views.mark_dirty("search_filters")

    def _bus_on_schema_changed(self) -> None:
        self.inspector.reload_field_schema(reload_current=True)
        self.workspace_inspector.reload_field_schema(reload_current=True)
        if self.search_pane.isVisible():
            self.search_pane.refresh_if_visible()
        else:
            self.dirty_views.mark_dirty("search_filters")
            self.dirty_views.mark_dirty("search")

    def _bus_on_workspaces_changed(self) -> None:
        self.explorer.update_file_statuses()
        if hasattr(self, "workspace"):
            self.workspace.refresh_workflow_card()
        if hasattr(self, "workspace_inspector"):
            self.workspace_inspector.update_workflow_badge()
        if self._workflow_canvas is not None:
            if self.is_workflow_active():
                self._workflow_canvas.refresh_sources()
                self._workflow_canvas.sync_all_nodes()
            else:
                self.dirty_views.mark_dirty("workflow_sources")
                self.dirty_views.mark_dirty("workflow")
        if self.search_pane.isVisible():
            self.search_pane.refresh_if_visible()
        else:
            self.dirty_views.mark_dirty("search")
        self._sync_window_title()
        self._update_counts(len(self.explorer.selected_file_paths()))

    def _bus_on_active_workspace_changed(self, _workspace_id: str) -> None:
        self.explorer.update_file_statuses()
        if hasattr(self, "workspace_inspector"):
            self.workspace_inspector.update_workflow_badge()
        self._update_counts(len(self.explorer.selected_file_paths()))
        self._sync_window_title()

    def _bus_on_jobs_changed(self) -> None:
        if self.center_stack.currentIndex() == 1 or not self.isVisible():
            self.groups_list.refresh()
        else:
            self.dirty_views.mark_dirty("jobs")
        if self.links_pane.isVisible():
            self.links_pane.refresh()
        else:
            self.dirty_views.mark_dirty("links")
        if self.search_pane.isVisible():
            self.search_pane.refresh_filter_choices()
            self.search_pane.run_search()
        else:
            self.dirty_views.mark_dirty("search_filters")
            self.dirty_views.mark_dirty("search")

    def _bus_on_links_changed(self, _file_id: str) -> None:
        if self.links_pane.isVisible():
            self.links_pane.refresh()
        else:
            self.dirty_views.mark_dirty("links")

    def _bus_on_exports_changed(self) -> None:
        if not self.is_editor_active():
            self.workspace.refresh()
        self.explorer.update_file_statuses()
        if self._workflow_canvas is not None:
            if self.is_workflow_active():
                self._workflow_canvas.sync_all_nodes()
            else:
                self.dirty_views.mark_dirty("workflow")
        if self.search_pane.isVisible():
            self.search_pane.refresh_if_visible()
        else:
            self.dirty_views.mark_dirty("search")
        self._update_counts(len(self.explorer.selected_file_paths()))

    def _bus_on_folder_fs_changed(self, _folder: str) -> None:
        if getattr(self, "_closing", False):
            return
        if not self.is_editor_active():
            self.workspace.refresh()
        if self._workflow_canvas is not None:
            if self.is_workflow_active():
                self._workflow_canvas.refresh_sources()
                self._workflow_canvas.sync_all_nodes()
            else:
                self.dirty_views.mark_dirty("workflow_sources")
                self.dirty_views.mark_dirty("workflow")
        self._update_counts(len(self.explorer.selected_file_paths()))

    def _record_current_source_before_jump(self) -> None:
        """Upgrade current folder entry to the active file (or push active file/shot) so Back returns to it."""
        if self._active_file_id:
            srec = self.store.get_file_record(self._active_file_id)
            if srec:
                src_path = Path(srec["resolved_path"])
                src_entry = {
                    "kind": "file",
                    "file_id": self._active_file_id,
                    "path": str(src_path),
                }
                if 0 <= self._nav_index < len(self._nav_history):
                    cur = self._nav_history[self._nav_index]
                    if cur.get("kind") == "folder":
                        cur_key = str(Path(cur.get("path", ""))).rstrip("\\/").lower()
                        parent_key = str(src_path.parent).rstrip("\\/").lower()
                        if cur_key == parent_key:
                            self._nav_history[self._nav_index] = src_entry
                            return
                self._push_history(src_entry)
                return
        cur_shot = getattr(self.inspector, "_current_screenshot_id", None)
        if cur_shot:
            self._push_history({"kind": "screenshot", "item_id": cur_shot})

    def _jump_to_reference(self, target_id: str) -> None:
        if str(target_id).startswith("wf:"):
            ws_id = str(target_id)[3:]
            ws = self.store.get_workspace(ws_id)
            if ws is None:
                self._show_temp_message("Referenced workspace no longer exists.")
                return
            if self.workspace.active_workspace_id() != ws_id:
                self.workspace.switch_workspace(ws_id)
            self._open_workflow_canvas()
            return
        # Handle cross-workspace link (`ws:<workspace_id>`)
        if str(target_id).startswith("ws:"):
            ws_id = str(target_id)[3:]
            ws = self.store.get_workspace(ws_id)
            if ws is None:
                self._show_temp_message("Referenced workspace no longer exists.")
                return
            self.workspace.switch_workspace(ws_id)
            self._show_temp_message(f"Switched to workspace: {ws.get('name') or 'Workspace'}")
            return
        # Handle Workspace screenshot reference directly
        srec = self.store.get_workspace_screenshot(target_id)
        if srec is not None:
            if not self._in_history_nav:
                self._record_current_source_before_jump()
            self.inspector.flush_save()
            self._in_history_nav = True
            try:
                self.return_to_files()
                self.inspector.show_workspace_screenshot(target_id)
            finally:
                self._in_history_nav = False
            self._push_history({"kind": "screenshot", "item_id": target_id})
            self._show_temp_message(f"Opened {srec.get('title') or 'Screenshot'}")
            return
        rec = self.store.get_file_record(target_id)
        if rec is None:
            self._show_temp_message("Referenced item is no longer in the database.")
            return
        # If target is already a card in the active workspace tray, select & focus it directly
        ws_items = self.store.list_workspace_items(self.workspace.active_workspace_id())
        for it in ws_items:
            if it["item_type"] == "file" and it["item_id"] == target_id:
                rid = it["workspace_id"]
                self.workspace._selected_row_ids = {rid}
                self.workspace._selection_anchor_id = rid
                self.workspace._focused_row_id = rid
                self.workspace._sync_card_selection_visuals()
                self.workspace._ensure_card_visible(rid)
                break
        resolved = Path(rec["resolved_path"])
        if not resolved.is_file():
            self._show_temp_message(
                f"Missing on disk: {resolved.name} — locate or relink from its folder."
            )
            return
        if not self._in_history_nav and self._active_file_id != target_id:
            self._record_current_source_before_jump()
        self.inspector.flush_save()
        self._in_history_nav = True
        try:
            self.return_to_files()
            self.explorer.select_file_path(resolved)
            self.inspector.show_selection([resolved])
        finally:
            self._in_history_nav = False
        self._push_history({"kind": "file", "file_id": target_id, "path": str(resolved)})
        self._show_temp_message(f"Opened {rec['name']}")

    def _jump_back(self) -> None:
        self.nav_back()

    def _on_ctrl_s(self) -> None:
        if self.is_editor_active():
            self.shot_editor.flush_all()
            return
        if self.is_workflow_active() and self._workflow_canvas is not None:
            self._workflow_canvas.flush_save()
            return
        if self.center_stack.currentIndex() == 1:
            self.job_board.flush_save()
            return
        self._save_prompt_bundle(None)

    def _save_prompt_bundle(self, mode: str | None = None) -> None:
        if mode is None and self.is_workflow_active() and self._workflow_canvas is not None:
            self._workflow_canvas.flush_save()
            return
        from app.services.prompt_export import collect_workspace_prompt_plan, format_bytes
        from app.ui.save_prompt_dialog import SavePromptDialog, run_prompt_export_with_progress

        self.workspace_inspector.flush_save()
        self.shot_editor.flush_meta()
        self.inspector.flush_save()
        self.job_board.flush_save()
        effective_mode = (
            mode
            if mode in ("references", "resources")
            else (
                self.config.last_export_mode
                if self.config.last_export_mode in ("references", "resources")
                else "references"
            )
        )
        ws_id = self.workspace.active_workspace_id()
        ws_name = self.workspace.active_workspace_name()
        ws_items = self.store.list_workspace_items(ws_id)
        if not ws_items:
            from app.ui.dialog_base import show_info

            show_info(
                self,
                "Workspace Is Empty",
                f"Workspace '{ws_name}' is empty.\n\n"
                "Drop files into it (or press Ctrl+V to paste a screenshot) first, "
                "then click Export with References or Export with Resources.",
            )
            return

        try:
            plan = collect_workspace_prompt_plan(
                self.store, self.data_paths["media_dir"], workspace_id=ws_id
            )
        except Exception as exc:
            from app.ui.dialog_base import show_error

            show_error(self, "Could Not Prepare Export", str(exc))
            return

        initial_dir = (self.config.last_prompt_export_dir or "").strip() or self.config.export_dir
        dlg = SavePromptDialog(plan, ws_name, initial_dir, parent=self, fixed_mode=effective_mode)
        if not dlg.exec():
            return

        chosen_dir = dlg.save_dir()
        chosen_name = dlg.bundle_name()
        include_res = dlg.include_resources()
        include_pdf = dlg.include_report_pdf()
        include_jsonl = dlg.include_labels_jsonl()

        # Remember last save location AND last export mode across restarts
        self.config.last_prompt_export_dir = str(chosen_dir)
        self.config.last_export_mode = "resources" if include_res else "references"
        self.config.save(self.data_paths["root"])

        status, payload = run_prompt_export_with_progress(
            self,
            plan,
            chosen_dir,
            chosen_name,
            include_res,
            include_report_pdf=include_pdf,
            include_labels_jsonl=include_jsonl,
        )
        if status == "cancelled":
            self._show_temp_message("Save Prompt cancelled — no incomplete folder was left behind.", 6000)
            return
        if status == "error" or payload is None:
            from app.ui.dialog_base import show_error

            show_error(self, "Could Not Save Prompt", str(payload or "Unknown error"))
            return

        res = payload
        ver = res.verification or {}
        # Mark ONLY successfully exported, verified, non-missing, non-failed items as Done
        if ver.get("ok"):
            bad_file_ids = {f.get("id") for f in (res.failed_files or []) if f.get("id")}
            bad_file_names = {m.get("name") for m in (res.missing_files or []) if m.get("name")}
            ok_file_ids = [
                frec["id"]
                for frec in (plan.get("file_recs") or [])
                if frec.get("id")
                and frec["id"] not in bad_file_ids
                and frec.get("name") not in bad_file_names
                and plan.get("resource_map", {}).get(frec["id"], {}).get("exists", True)
            ]
            missing_shot_names = set(res.missing_screenshots or [])
            ok_shot_ids = [
                sh["record"]["id"]
                for sh in (plan.get("shot_items") or [])
                if sh.get("exists")
                and sh.get("record", {}).get("id")
                and sh["record"].get("title") not in missing_shot_names
            ]
            if ok_file_ids or ok_shot_ids:
                self.store.mark_exported_items_done(ok_file_ids, ok_shot_ids)
                self.store.record_export(str(res.bundle_dir), res.mode, ok_file_ids, ok_shot_ids)
                self.bus.exports_changed.emit()
        self._show_temp_message(f"Saved prompt folder: {res.bundle_dir}", 8000)
        n_miss = sum(1 for m in (res.missing_files or []) if m.get("kind") != "offline")
        n_off = sum(1 for m in (res.missing_files or []) if m.get("kind") == "offline")
        n_ok = len(res.copied_files) if res.mode == "resources" else len(ok_file_ids) if ver.get("ok") else 0
        summary_parts = [f"Exported {n_ok + int(res.screenshot_count)}"]
        skipped_parts = []
        if n_miss:
            skipped_parts.append(f"{n_miss} missing")
        if n_off:
            skipped_parts.append(f"{n_off} offline")
        if res.failed_files:
            skipped_parts.append(f"{len(res.failed_files)} failed")
        if skipped_parts:
            summary_parts.append("Skipped " + " / ".join(skipped_parts))
        self.workspace_inspector.show_export_result(
            " · ".join(summary_parts),
            str(res.bundle_dir),
            has_warning=bool(skipped_parts or (ver and not ver.get("ok"))),
        )

        included_outputs = ["prompt.md"]
        if res.report_path is not None:
            included_outputs.append("report.pdf")
        if res.jsonl_path is not None:
            included_outputs.append("labels.jsonl")
        lines = [f"Saved to:\n{res.bundle_dir}", f"Files written: {', '.join(included_outputs)}"]
        if res.mode == "resources":
            lines.append(
                f"\nMode: Save with Resources (portable, relative paths only)\n"
                f"Copied & verified: {len(res.copied_files)} file(s), "
                f"{res.screenshot_count} screenshot(s) ({format_bytes(res.total_bytes_copied)})"
            )
            if res.duplicate_names:
                lines.append(
                    f"Duplicate filenames kept separate: {', '.join(res.duplicate_names[:5])}"
                    + (f" (+{len(res.duplicate_names) - 5} more)" if len(res.duplicate_names) > 5 else "")
                )
        else:
            lines.append(
                f"\nMode: Save with References (original paths, no design files copied)\n"
                f"Screenshots saved: {res.screenshot_count}"
            )

        ver = res.verification or {}
        if ver:
            if ver.get("ok"):
                lines.append(f"\nVerification: OK ({ver.get('checked_count', 0)} output file(s) checked)")
            else:
                issues = list(ver.get("missing") or []) + list(ver.get("errors") or [])
                lines.append(f"\nVerification issues ({len(issues)}): " + "; ".join(issues[:5]))

        if res.missing_files:
            names = ", ".join(m["name"] for m in res.missing_files[:6])
            extra = f" (+{len(res.missing_files) - 6} more)" if len(res.missing_files) > 6 else ""
            lines.append(f"\nMissing file(s) ({len(res.missing_files)}): {names}{extra}")
        if res.missing_screenshots:
            lines.append(f"\nMissing screenshot(s): {len(res.missing_screenshots)}")
        if res.failed_files:
            errs = ", ".join(f"{f['name']} ({f['error']})" for f in res.failed_files[:3])
            lines.append(f"\nFailed to copy ({len(res.failed_files)}): {errs}")

        has_warn = bool(
            res.missing_files or res.failed_files or res.missing_screenshots or (ver and not ver.get("ok"))
        )
        from app.ui.dialog_base import show_result_dialog

        action = show_result_dialog(
            self,
            "Export Completed with Warnings" if has_warn else "Export Complete",
            "\n".join(lines),
            has_warning=has_warn,
            extra_button=("open", "Open Folder", "folder-open"),
        )
        if action == "open":
            open_in_default_app(res.bundle_dir)

    def _open_group_board(self, group_id: str) -> None:
        self.groups_list.refresh()
        self.job_board.load_group(group_id)
        self._switch_center_view(1)

    def _refresh_groups_everywhere(self) -> None:
        self.bus.jobs_changed.emit()

    def _add_paths_to_job_dialog(self, paths: list[Path]) -> None:
        if not paths:
            return
        groups = self.store.list_groups()
        choices = ["+ Create New Job…", "+ Create New Group…"] + [
            f"[{'Job' if g['kind']=='job' else 'Group'}] {g['name']}" for g in groups
        ]
        from app.ui.dialog_base import ask_item, ask_text

        choice, ok = ask_item(
            self,
            "Add to Job / Group",
            f"Add {len(paths)} file(s) to",
            choices,
            current=0,
            icon_name="briefcase",
            confirm_text="Next",
        )
        if not ok:
            return
        if choice == choices[0]:
            name, ok2 = ask_text(self, "New Job", "Job name", icon_name="briefcase", confirm_text="Create")
            if not ok2 or not name.strip():
                return
            target = self.store.create_group(name.strip(), kind="job")
        elif choice == choices[1]:
            name, ok2 = ask_text(self, "New Group", "Group name", icon_name="layers", confirm_text="Create")
            if not ok2 or not name.strip():
                return
            target = self.store.create_group(name.strip(), kind="group")
        else:
            target = groups[choices.index(choice) - 2]

        added = self.store.add_files_to_group(target["id"], paths)
        self._refresh_groups_everywhere()
        self._open_group_board(target["id"])
        self._show_temp_message(f"Added {added} file(s) to {target['name']}")

    def _link_selected_files_dialog(self, paths: list[Path]) -> None:
        if len(paths) < 2:
            return
        labels = list(LINK_TYPE_LABELS.values())
        keys = list(LINK_TYPE_LABELS.keys())
        from app.ui.dialog_base import ask_item

        choice, ok = ask_item(
            self,
            "Link Selected Files",
            f"Link {len(paths)} files as",
            labels,
            current=0,
            icon_name="link",
            confirm_text="Link",
        )
        if not ok:
            return
        ltype = keys[labels.index(choice)]
        recs = [self.store.get_or_register_file(p) for p in paths]
        anchor = recs[0]
        for other in recs[1:]:
            self.store.add_link("file", anchor["id"], "file", other["id"], ltype)
        self.bus.publish(EntityChanged(kind="links", entity_id=anchor["id"], origin="main_window"))
        self._show_temp_message(f"Linked {len(paths)} files ({choice})")

    def _on_copy_shortcut(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            focus.copy()
            return
        if self.is_editor_active():
            self.shot_editor.copy_selected_mark()
            return
        if self.is_workflow_active():
            self._workflow_canvas.copy_selected()
            return
        if self._focus_in_workspace(focus) and self.workspace.copy_selected_file_to_clipboard(is_cut=False):
            return
        if self.explorer.selected_file_paths():
            self.explorer.copy_selected_to_clipboard(is_cut=False)
            return
        self.workspace.copy_selected_file_to_clipboard(is_cut=False)

    def _show_quick_guide(self) -> None:
        from app.ui.guide_dialog import QuickGuideDialog

        QuickGuideDialog(parent=self).exec()

    def _open_quick_open(self) -> None:
        from app.ui.quick_open_dialog import QuickOpenDialog

        dlg = QuickOpenDialog(self.store, self.explorer.current_folder, parent=self)
        if not dlg.exec():
            return
        if getattr(dlg, "switch_to_commands", False):
            self._open_command_palette()
            return
        if dlg.selected_kind == "workspace" and dlg.selected_value:
            self.return_to_files()
            self.workspace.switch_workspace(dlg.selected_value)
            self._show_temp_message("Switched workspace.")
        elif dlg.selected_kind == "file_path" and dlg.selected_value:
            target = Path(dlg.selected_value)
            if target.is_file():
                self.return_to_files()
                self.explorer.select_file_path(target)
                self.inspector.show_selection([target])
            else:
                self._show_temp_message(f"File not found: {target.name}")

    def open_job_in_workspace(self, group_id: str) -> None:
        group = self.store.get_group(group_id)
        if group is None:
            return
        items = self.store.get_group_items(group_id)
        paths: list[Path] = []
        for it in items:
            if it.get("entity_type") != "file":
                continue
            rec = self.store.get_file_record(it["entity_id"])
            if rec and rec.get("resolved_path"):
                paths.append(Path(rec["resolved_path"]))
        if not paths:
            self._show_temp_message("This job has no files to open in a Workspace.")
            return
        ws = self.store.create_workspace(f"Job: {group['name']}", is_temp=False)
        for p in paths:
            if p.is_file():
                self.store.add_workspace_file(p, workspace_id=ws["id"])
        self.workspace.switch_workspace(ws["id"])
        self.return_to_files()
        self._show_temp_message(f"Opened Job '{group['name']}' in new Workspace ({len(paths)} file(s)).")

    def _build_commands(self) -> list:
        from app.ui.command_palette import CommandEntry

        ov = self.config.shortcut_overrides or {}
        return [
            CommandEntry("Save Prompt (current Workspace)", "Export", effective_shortcut("save_prompt", ov), self._save_prompt_bundle),
            CommandEntry("Open Workflow Canvas", "Workspace", "", self._open_workflow_canvas),
            CommandEntry("Quick Open (Files & Workspaces)", "Browse", effective_shortcut("quick_open", ov), self._open_quick_open),
            CommandEntry("Toggle Left Panel", "View", effective_shortcut("toggle_left_panel", ov), lambda: self.act_toggle_folders.trigger()),
            CommandEntry("Keyboard Shortcuts", "Help", "", self._show_shortcuts_dialog),
            CommandEntry("Home Layout (Show All Panels)", "View", "Alt+Home", self.go_home_layout),
            CommandEntry("Reset Layout", "View", "", self.reset_layout),
            CommandEntry("New Workspace", "Workspace", "", lambda: self.workspace.create_workspace_dialog(is_temp=False)),
            CommandEntry("New Temporary Workspace", "Workspace", "", self.workspace.create_temporary_workspace),
            CommandEntry("Rename Workspace", "Workspace", "", lambda: self.workspace.rename_workspace_dialog()),
            CommandEntry("Duplicate Workspace", "Workspace", "", lambda: self.workspace.duplicate_workspace()),
            CommandEntry("Delete Workspace", "Workspace", "", lambda: self.workspace.delete_workspace_with_confirm()),
            CommandEntry("Undo Delete Workspace", "Workspace", "", self.workspace.undo_delete_workspace),
            CommandEntry("Show/Hide Workspace List", "Workspace", "", lambda: self.workspace.set_sidebar_visible(not self.workspace.is_sidebar_visible())),
            CommandEntry("Paste Screenshot to Workspace", "Workspace", "Ctrl+V", self.workspace.paste_screenshot_from_clipboard),
            CommandEntry("Add Selected Files to Workspace", "Workspace", "", self.workspace.add_current_selection),
            CommandEntry("Clear Current Workspace", "Workspace", "", self.workspace.clear_with_confirm),
            CommandEntry("Back to Files", "Browse", "Esc", self.return_to_files),
            CommandEntry("Folder Back", "Browse", "Alt+Left", self.nav_back),
            CommandEntry("Folder Forward", "Browse", "Alt+Right", self.nav_forward),
            CommandEntry("Library Home", "Browse", "", self._go_library_root),
            CommandEntry("Refresh Folder", "Browse", "F5", self.explorer.refresh),
            CommandEntry("Search All Files", "Browse", "Ctrl+F", self._open_search),
            CommandEntry("Jobs & Groups", "More", "", lambda: self._switch_center_view(1)),
            CommandEntry("Links & Mentions", "More", "", lambda: (self.links_pane.refresh(), self._switch_center_view(3))),
            CommandEntry("Undo Last Label Change", "Label", "Ctrl+Z", self._undo_last_edit),
            CommandEntry("Theme: Dark Modern (default)", "Settings", "", lambda: self._set_theme("dark_modern")),
            CommandEntry("Theme: Follow System", "Settings", "", lambda: self._set_theme("system")),
            CommandEntry("Theme: Light", "Settings", "", lambda: self._set_theme("light")),
            CommandEntry("Element Types", "Settings", "", self._open_element_types),
            CommandEntry("Settings & Backups", "Settings", "", self._open_settings_backups),
            CommandEntry("Quick Guide", "Help", "", self._show_quick_guide),
        ]

    def _open_command_palette(self) -> None:
        from app.ui.command_palette import CommandPaletteDialog

        CommandPaletteDialog(self._build_commands(), parent=self).exec()

    def _open_element_types(self) -> None:
        from app.ui.dialogs import ElementTypesDialog

        ElementTypesDialog(self.store, parent=self).exec()

    def _open_label_panel_editor(self) -> None:
        from app.ui.label_editor_dialog import LabelEditorDialog

        self.workspace_inspector.flush_save()
        self.inspector.flush_save()
        LabelEditorDialog(self.store, parent=self).exec()
        self.bus.schema_changed.emit()
        self._show_temp_message("Label panel updated.")

    def _open_settings_backups(self) -> None:
        from app.ui.dialogs import SettingsBackupDialog

        old_root = self.config.library_root
        old_theme = self.config.theme
        dlg = SettingsBackupDialog(
            self.config,
            self.data_paths,
            on_restore_callback=self._perform_restore,
            parent=self,
        )
        if dlg.exec():
            set_animation_mode(getattr(self.config, "animation_mode", "system"))
            self.config.save(self.data_paths["root"])
            if self.config.theme != old_theme:
                self._apply_current_theme()
            if self.config.library_root != old_root:
                self.store.set_library_root(self.config.library_root)
                self.nav_pane.set_library_root(self.config.library_root)
                self.explorer.refresh()
                self._show_temp_message(f"Library root updated to {self.config.library_root}")

    def _perform_restore(self, backup_folder: Path) -> None:
        from app.services.backup import restore_backup

        self.inspector.flush_save()
        self.job_board.flush_save()
        self.store.close()
        restore_backup(
            backup_folder,
            self.data_paths["db_path"],
            self.data_paths["media_dir"],
        )
        self.store = DataStore(self.data_paths["db_path"], self.config.library_root)
        self.explorer.store = self.store
        self.workspace.set_store(self.store)
        self.workspace_inspector.set_store(self.store)
        self.inspector.set_store(self.store)
        self.links_pane.set_store(self.store)
        self.groups_list.set_store(self.store)
        self.job_board.set_store(self.store)
        self.search_pane.set_store(self.store)
        self.shot_editor.set_store(self.store)
        if self._workflow_canvas is not None:
            self._workflow_canvas.set_store(self.store)
        self.explorer.refresh()
        self.inspector.show_selection([])
        self.workspace_inspector.load_workspace(self.workspace.active_workspace_id())
        self._register_dirty_views()
        self._update_counts(0)

    def _on_ws_more_details_toggled(self, expanded: bool) -> None:
        self.config.ws_more_details_expanded = bool(expanded)
        self.config.inspector_more_expanded = bool(expanded)
        self.config.save(self.data_paths["root"])

    def _sync_status_workflow_badge(self) -> None:
        if not hasattr(self, "status_wf_btn"):
            return
        try:
            ws_id = self.workspace.active_workspace_id()
            wf_sum = self.store.get_workspace_workflow_summary(ws_id, include_details=False)
            n_cnt = int(wf_sum.get("node_count") or 0)
            has_wf = bool(wf_sum.get("has_content"))
            self.status_wf_btn.setVisible(has_wf)
            if has_wf:
                self.status_wf_btn.setText(str(n_cnt) if n_cnt else "")
                self.status_wf_btn.setToolTip(
                    f"Workflow canvas ({n_cnt} item{'s' if n_cnt != 1 else ''}) — click to open"
                )
        except Exception:
            self.status_wf_btn.setVisible(False)

    def _update_counts(self, selected: int) -> None:
        total = self.explorer.visible_count()
        ws_id = self.workspace.active_workspace_id()
        ws_name = self.workspace.active_workspace_name()
        ws_count = self.store.count_workspace_items(ws_id)
        size_txt = ""
        if selected > 0 and self.center_stack.currentIndex() == 0:
            sel_paths = self.explorer.selected_file_paths()
            if sel_paths and len(sel_paths) <= 40:
                net_roots = getattr(self, "_net_roots", None)
                if net_roots is None:
                    net_roots = get_network_drive_roots()
                    self._net_roots = net_roots
                total_b = 0
                ok_any = False
                for p in sel_paths:
                    if is_network_or_unc_path(str(p), net_roots):
                        ok_any = False
                        break
                    try:
                        st = os.stat(p)
                        if stat.S_ISREG(st.st_mode):
                            total_b += st.st_size
                            ok_any = True
                    except OSError:
                        pass
                if ok_any and total_b > 0:
                    size_txt = f" ({format_size(total_b)})"
        self.count_label.setText(
            f"{total}  ·  {selected} sel{size_txt}" + (f"  ·  {ws_name}: {ws_count}" if ws_name else "")
        )
        self._sync_status_workflow_badge()
        self._sync_chrome_power_controls()

    def _on_statusbar_raw_message_changed(self, msg: str) -> None:
        if msg:
            self.statusBar().clearMessage()
            self._show_temp_message(msg)

    def _clear_temp_message(self) -> None:
        if hasattr(self, "status_msg_label"):
            self.status_msg_label.setFullText("")
            self.status_msg_label.setVisible(False)
        if hasattr(self, "count_label"):
            self.count_label.setVisible(True)

    def _show_temp_message(self, msg: str, ms: int = 4000) -> None:
        text = str(msg or "").strip()
        if not text:
            self._clear_temp_message()
            return
        if hasattr(self, "status_msg_label"):
            self.status_msg_label.setFullText(text)
            self.status_msg_label.setVisible(True)
            if hasattr(self, "count_label"):
                self.count_label.setVisible(False)
            self._status_msg_timer.start(max(500, int(ms)))
        else:
            self.statusBar().showMessage(text, ms)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        if hasattr(self, "dirty_views"):
            self.dirty_views.stop()
        if self._pre_editor_state is not None:
            if self.is_workflow_active():
                self._workflow_canvas.flush_save()
            else:
                self.shot_editor.flush_meta()
            self.center_stack.setCurrentIndex(0)
            self._restore_pre_editor_state()
        if self._workflow_canvas is not None:
            self._workflow_canvas.flush_save()
            self._workflow_canvas.shutdown()
        self.workspace_inspector.flush_save()
        self.inspector.flush_save()
        self.job_board.flush_save()
        self.config.view_mode = self.explorer.view_mode
        self.config.last_folder = self.explorer.current_folder
        self.config.window_maximized = self.isMaximized()
        if not self.isMaximized():
            self.config.window_width = self.width()
            self.config.window_height = self.height()
        cur_sizes = self.splitter.sizes()
        if (
            self.left_panel.isVisible()
            and self.right_panel.isVisible()
            and len(cur_sizes) == 3
            and cur_sizes[0] >= 160
            and cur_sizes[1] >= 360
            and cur_sizes[2] >= 300
        ):
            self.config.splitter_sizes = cur_sizes
        else:
            self.config.splitter_sizes = self._sanitize_splitter_sizes(self.config.splitter_sizes)

        cur_mid = self.mid_splitter.sizes()
        if self.workspace.isVisible() and len(cur_mid) == 2 and cur_mid[0] >= 140 and cur_mid[1] >= 160:
            self.config.mid_splitter_sizes = cur_mid
        else:
            self.config.mid_splitter_sizes = self._sanitize_mid_sizes(self.config.mid_splitter_sizes)
        self.config.more_details_expanded = self.inspector.more_details.is_expanded()
        self.config.ws_more_details_expanded = self.workspace_inspector.more_details.is_expanded()
        self.config.inspector_more_expanded = self.workspace_inspector.more_details.is_expanded()
        self.config.more_filters_expanded = self.search_pane.more_filters.is_expanded()
        self.config.left_panel_visible = self.left_panel.isVisible()
        self.config.explorer_expanded_keys = self.nav_pane.get_expanded_keys()
        self.config.explorer_qa_order = self.nav_pane.get_qa_order()
        self.config.workspace_panel_visible = self.workspace.isVisible()
        self.config.right_panel_visible = self.right_panel.isVisible()
        self.config.active_workspace_id = self.workspace.active_workspace_id()
        self.config.ws_list_visible = self.workspace.is_sidebar_visible()
        self.config.ws_list_width = self.workspace.get_sidebar_width()
        self.config.show_hidden_items = self.explorer.show_hidden_items()
        self.config.preview_height = self.inspector.get_preview_height()
        self.config.save(self.data_paths["root"])
        if hasattr(self, "workspace_inspector"):
            self.workspace_inspector.shutdown()
        if hasattr(self, "workspace"):
            self.workspace.shutdown()
        if hasattr(self, "corel_preview"):
            self.corel_preview.cancel_active()
        # Stop background timers & wait briefly for owned thread pools before closing DB
        if hasattr(self, "nav_pane"):
            self.nav_pane.shutdown()
        if hasattr(self, "explorer"):
            self.explorer.shutdown()
        if hasattr(self, "job_board"):
            self.job_board.shutdown()
        if hasattr(self, "thumbnails"):
            self.thumbnails.shutdown()
        QThreadPool.globalInstance().waitForDone(500)
        if hasattr(self, "inspector") and self.inspector is not None:
            self.inspector.shutdown()
            self.inspector.close()
        self.store.checkpoint()

        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self._nav_filter)
            if hasattr(self, "_zoom_filter"):
                app.removeEventFilter(self._zoom_filter)
            if hasattr(self, "_sel_dismiss_filter"):
                app.removeEventFilter(self._sel_dismiss_filter)
            if hasattr(self, "_editor_sc_filter"):
                app.removeEventFilter(self._editor_sc_filter)
            if hasattr(self, "_tooltip_filter"):
                app.removeEventFilter(self._tooltip_filter)

        if self.config.auto_backup_on_close:
            try:
                from app.services.backup import create_backup

                dest = create_backup(
                    self.data_paths["db_path"],
                    self.data_paths["media_dir"],
                    Path(self.config.backup_dir),
                    keep=self.config.backup_retention,
                    keep_daily_days=self.config.backup_daily_days,
                    label_suffix="auto",
                )
                self.store.set_meta("last_backup_path", str(dest))
            except Exception as exc:
                from app.ui.dialog_base import show_warning

                show_warning(
                    self,
                    "Auto-Backup Failed",
                    f"Could not back up DB and media to:\n{self.config.backup_dir}\n\n{exc}\n\n"
                    "Your live local database is intact.",
                )

        self.store.close()
        event.accept()
