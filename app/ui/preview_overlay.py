"""Large preview overlay (double-click sticky view & press-and-hold peek)."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent, QMouseEvent, QNativeGestureEvent, QPixmap, QWheelEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from app.ui.icons import lucide_icon
from app.ui.theme import theme_colors


class LargePreviewOverlay(QWidget):
    """Centered large image viewer over a dimmed backdrop.

    - Double-click mode: stays open until user clicks outside the image or presses Esc.
    - Hold mode: closes automatically on mouse release.
    """

    opened = Signal(str)  # safe title (basename only)
    closed = Signal()
    step_requested = Signal(int)  # -1 prev, +1 next
    jump_requested = Signal(str)  # "first" | "last"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._pixmap = QPixmap()
        self._status_text = ""
        self._fallback_text = "No preview available"
        self._zoom = 1.0
        self._pinch_accum = 0.0
        self._panning = False
        self._pan_moved = False
        self._pan_start_pos = QPoint()
        self._pan_start_h = 0
        self._pan_start_v = 0
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(8)

        # Top row with title centered and an always-clear Close (Esc) button at top-right
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.addStretch(1)
        self.title_label = QLabel("")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignCenter)
        top_row.addStretch(1)
        self.close_btn = QPushButton("Close")
        self.close_btn.setToolTip("Close preview (Esc)")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.close_overlay)
        top_row.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        lay.addLayout(top_row)

        lay.addStretch(1)
        self.img_scroll = QScrollArea()
        self.img_scroll.setWidgetResizable(True)
        self.img_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.img_scroll.setStyleSheet("background: transparent;")
        self.img_scroll.viewport().setStyleSheet("background: transparent;")
        self.img_label = QLabel()
        self.img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_label.installEventFilter(self)
        self.img_scroll.viewport().installEventFilter(self)
        self.img_scroll.setWidget(self.img_label)
        lay.addWidget(self.img_scroll, 8)
        lay.addStretch(1)

        self.status_label = QLabel("")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.apply_theme("dark")

    def apply_theme(self, eff: str, colors: dict[str, str] | None = None) -> None:
        self._eff_theme = "light" if eff == "light" else "dark"
        self._colors = colors or theme_colors(self._eff_theme)
        c = self._colors
        self.title_label.setStyleSheet(
            f"color: {c['ed_preview_pill_fg']}; font-size: 11pt; font-weight: 700; "
            f"background-color: {c['ed_preview_pill_bg']}; border-radius: 6px; padding: 4px 12px;"
        )
        self.close_btn.setIcon(lucide_icon("x", color=c["ed_preview_pill_fg"], size=14))
        self.close_btn.setStyleSheet(
            f"QPushButton {{ color: {c['ed_preview_pill_fg']}; background-color: {c['ed_preview_btn_bg']}; "
            f"border: 1px solid {c['ed_preview_btn_border']}; border-radius: 6px; padding: 5px 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {c['ed_preview_btn_hover_bg']}; border-color: {c['ed_preview_btn_hover_bg']}; color: #FFFFFF; }}"
        )
        self.img_label.setStyleSheet(
            f"background-color: {c['ed_preview_card_bg']}; border: 1px solid {c['ed_preview_card_border']}; "
            f"border-radius: 8px; padding: 8px;"
        )
        self.status_label.setStyleSheet(
            f"color: {c['ed_preview_status_fg']}; font-size: 8.5pt; "
            f"background-color: {c['ed_preview_pill_bg']}; border-radius: 5px; padding: 3px 10px;"
        )
        self.update()

    def show_preview(
        self,
        pixmap: QPixmap,
        title: str = "",
        status_text: str = "",
        *,
        fallback_text: str = "",
    ) -> None:
        from pathlib import Path

        self._pixmap = pixmap
        self._fallback_text = fallback_text or "No preview available"
        self._zoom = 1.0
        self._reset_pan_state()
        self._reset_scrollbars()
        safe_title = Path(title).name if title and ("\\" in title or "/" in title) else (title or "").strip()
        self.title_label.setText(safe_title)
        self.title_label.setVisible(bool(safe_title))
        self.setWindowTitle(f"Labelit - {safe_title or 'Preview'}")
        self.set_status(status_text)

        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else self.geometry()
        self.setGeometry(geo)
        self._render_scaled()
        self.show()
        self.raise_()
        self.activateWindow()
        self.opened.emit(safe_title)

    def _can_pan(self) -> bool:
        hb = self.img_scroll.horizontalScrollBar()
        vb = self.img_scroll.verticalScrollBar()
        return self._zoom > 1.001 or hb.maximum() > 0 or vb.maximum() > 0

    def _update_pan_cursor(self) -> None:
        if self._panning:
            self.img_label.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif self._can_pan():
            self.img_label.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.img_label.setCursor(Qt.CursorShape.ArrowCursor)

    def _reset_pan_state(self) -> None:
        self._panning = False
        self._pan_moved = False
        self._update_pan_cursor()

    def _reset_scrollbars(self) -> None:
        self.img_scroll.horizontalScrollBar().setValue(0)
        self.img_scroll.verticalScrollBar().setValue(0)

    def zoom_level(self) -> float:
        return self._zoom

    def set_zoom(self, factor: float) -> float:
        self._zoom = max(0.25, min(8.0, float(factor)))
        self._render_scaled()
        self._update_pan_cursor()
        pct = f"{int(round(self._zoom * 100))}%"
        txt = f"{self._status_text}  ·  {pct}" if self._status_text else pct
        self.status_label.setText(txt)
        self.status_label.setVisible(True)
        return self._zoom

    def zoom_in(self) -> float:
        return self.set_zoom(self._zoom * 1.2)

    def zoom_out(self) -> float:
        return self.set_zoom(self._zoom / 1.2)

    def zoom_reset(self) -> float:
        self._zoom = 1.0
        self._reset_pan_state()
        self._render_scaled()
        self._reset_scrollbars()
        self.set_status(self._status_text)
        return self._zoom

    def toggle_fit_zoom(self) -> float:
        if self._zoom > 1.001:
            return self.zoom_reset()
        return self.set_zoom(2.0)

    def update_pixmap(self, pixmap: QPixmap, status_text: str = "", *, keep_zoom: bool = False) -> None:
        self._pixmap = pixmap
        if not keep_zoom:
            self._zoom = 1.0
            self._reset_pan_state()
            self._reset_scrollbars()
        if status_text:
            self._status_text = status_text
        if keep_zoom and self._zoom > 1.001:
            pct = f"{int(round(self._zoom * 100))}%"
            txt = f"{self._status_text}  ·  {pct}" if self._status_text else pct
            self.status_label.setText(txt)
            self.status_label.setVisible(True)
        else:
            self.set_status(self._status_text)
        self._render_scaled()
        self._update_pan_cursor()

    def set_status(self, text: str) -> None:
        self._status_text = text
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    def _render_scaled(self) -> None:
        if self._pixmap.isNull():
            self.img_label.setPixmap(QPixmap())
            self.img_label.setText(self._fallback_text or "No preview available")
            self.img_label.setMinimumSize(QSize(340, 180))
            return
        self.img_label.setMinimumSize(QSize(0, 0))
        max_w = max(240, int(self.width() * 0.84 * self._zoom))
        max_h = max(200, int(self.height() * 0.78 * self._zoom))
        scaled = self._pixmap.scaled(
            QSize(max_w, max_h),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.img_label.setPixmap(scaled)
        self.img_label.resize(scaled.size() + QSize(18, 18))
        self._update_pan_cursor()

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802
        if obj in (self.img_label, self.img_scroll.viewport()):
            et = event.type()
            if et == QEvent.Type.MouseButtonDblClick and obj is self.img_label:
                if isinstance(event, QMouseEvent) and event.button() == Qt.MouseButton.LeftButton:
                    self.toggle_fit_zoom()
                    return True
            if et == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton and self._can_pan():
                    hb = self.img_scroll.horizontalScrollBar()
                    vb = self.img_scroll.verticalScrollBar()
                    self._panning = True
                    self._pan_moved = False
                    self._pan_start_pos = event.globalPosition().toPoint()
                    self._pan_start_h = hb.value()
                    self._pan_start_v = vb.value()
                    self._update_pan_cursor()
                    return True
            if et == QEvent.Type.MouseMove and self._panning and isinstance(event, QMouseEvent):
                delta = event.globalPosition().toPoint() - self._pan_start_pos
                if delta.manhattanLength() >= 3:
                    self._pan_moved = True
                self.img_scroll.horizontalScrollBar().setValue(self._pan_start_h - delta.x())
                self.img_scroll.verticalScrollBar().setValue(self._pan_start_v - delta.y())
                return True
            if et == QEvent.Type.MouseButtonRelease and self._panning:
                self._reset_pan_state()
                return True
        return super().eventFilter(obj, event)

    def paintEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtGui import QColor, QPainter

        p = QPainter(self)
        bd = QColor(self._colors["ed_preview_backdrop"])
        bd.setAlpha(185 if self._eff_theme == "dark" else 160)
        p.fillRect(self.rect(), bd)
        p.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        # Clicking anywhere outside the image card (or on Close) closes the overlay
        pt = event.position().toPoint()
        if not self._panning and not self.img_scroll.geometry().contains(pt) and not self.close_btn.geometry().contains(pt):
            self.close_overlay()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._panning:
            self._reset_pan_state()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._reset_pan_state()
        super().focusOutEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._reset_pan_state()
        super().hideEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            dy = event.angleDelta().y()
            if dy > 0:
                self.zoom_in()
            elif dy < 0:
                self.zoom_out()
            event.accept()
            return
        super().wheelEvent(event)

    def event(self, ev: QEvent) -> bool:  # noqa: N802
        if ev.type() == QEvent.Type.NativeGesture and isinstance(ev, QNativeGestureEvent):
            if ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                self.set_zoom(self._zoom * (1.0 + float(ev.value())))
                ev.accept()
                return True
        return super().event(ev)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Space):
            self.close_overlay()
            event.accept()
            return
        if key == Qt.Key.Key_Left and not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            self.step_requested.emit(-1)
            event.accept()
            return
        if key == Qt.Key.Key_Right and not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            self.step_requested.emit(1)
            event.accept()
            return
        if key == Qt.Key.Key_Home and not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            self.jump_requested.emit("first")
            event.accept()
            return
        if key == Qt.Key.Key_End and not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
            self.jump_requested.emit("last")
            event.accept()
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                self.zoom_in()
                event.accept()
                return
            if event.key() == Qt.Key.Key_Minus:
                self.zoom_out()
                event.accept()
                return
            if event.key() == Qt.Key.Key_0:
                self.zoom_reset()
                event.accept()
                return
        super().keyPressEvent(event)

    def close_overlay(self) -> None:
        self._reset_pan_state()
        self._reset_scrollbars()
        self._zoom = 1.0
        self.hide()
        # Release full-resolution pixmap immediately so heavy images don't linger in RAM
        self._pixmap = QPixmap()
        self.img_label.setPixmap(QPixmap())
        self.img_label.clear()
        self.closed.emit()


class InteractivePreviewLabel(QLabel):
    """Preview box supporting double-click large view and press-and-hold peek."""

    open_large_requested = Signal()
    hold_started = Signal()
    hold_ended = Signal()

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._full_pixmap = QPixmap()
        self._hold_active = False
        self._press_pos = QPoint()
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(230)
        self._hold_timer.timeout.connect(self._on_hold_timeout)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Double-click for large view · Press & hold to peek")

    def set_full_pixmap(self, pixmap: QPixmap) -> None:
        self._full_pixmap = pixmap
        self._update_scaled_pixmap()

    def full_pixmap(self) -> QPixmap:
        return self._full_pixmap

    def clear_full_pixmap(self, message: str = "") -> None:
        self._full_pixmap = QPixmap()
        self.clear()
        if message:
            self.setText(message)

    def _update_scaled_pixmap(self) -> None:
        if self._full_pixmap.isNull():
            return
        avail_w = max(80, self.width() - 10)
        avail_h = max(60, self.height() - 10)
        self.setPixmap(
            self._full_pixmap.scaled(
                QSize(avail_w, avail_h),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if not self._full_pixmap.isNull():
            self._update_scaled_pixmap()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not self._full_pixmap.isNull():
            self._press_pos = event.position().toPoint()
            self._hold_timer.start()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._hold_timer.stop()
        if self._hold_active:
            self._hold_active = False
            self.hold_ended.emit()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._hold_timer.stop()
        if self._hold_active:
            self._hold_active = False
            self.hold_ended.emit()
        if event.button() == Qt.MouseButton.LeftButton and not self._full_pixmap.isNull():
            self.open_large_requested.emit()
        super().mouseDoubleClickEvent(event)

    def _on_hold_timeout(self) -> None:
        if not self._full_pixmap.isNull():
            self._hold_active = True
            self.hold_started.emit()
