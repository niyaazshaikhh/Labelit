"""Main window chrome widgets, event filters, and export-check worker."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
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
