"""ONE shared chrome, style, keyboard, animation, and dialog helper module for Labelit.

Standing rules enforced here for every dialog, pop-up, and sub-window:
- Colours, fonts, spacing, borders, scroll bars, and icons come from theme.py only.
- Same header (icon badge + title + subtitle) and footer (hint left, Cancel | Primary right); native OS title bar provides the single close (×) button.
- Esc closes safely; Enter confirms only safe defaults (never Delete/Restore/destructive actions).
- Tab order flows cleanly through fields to buttons.
- Size automatically clamps to the active screen and respects current UI zoom scale.
- Animations use app.ui.animations (<= 160 ms, respects On / Reduced / Off).
- Native Windows file/folder dialogs (QFileDialog) stay untouched.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.ui.animations import animate_opacity
from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import theme_colors


def _effective_colors() -> dict[str, str]:
    app = QApplication.instance()
    if app is not None:
        win = app.palette().window().color()
        eff = "dark" if win.lightness() < 128 else "light"
    else:
        eff = "dark"
    return theme_colors(eff)


def current_ui_scale() -> float:
    app = QApplication.instance()
    if app is not None:
        pt = app.font().pointSizeF()
        if pt > 0:
            return max(0.75, min(1.5, pt / 9.5))
    return 1.0


def fit_dialog_to_screen(widget: QWidget, pref_w: int, pref_h: int | None = None) -> None:
    """Resize a dialog proportionally to UI zoom while clamping strictly to available screen space."""
    s = current_ui_scale()
    screen = widget.screen() or QGuiApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        max_w = max(320, int(avail.width() * 0.90))
        max_h = max(220, int(avail.height() * 0.88))
    else:
        max_w, max_h = 1280, 820
    target_w = min(max_w, int(round(pref_w * min(s, 1.25))))
    if pref_h is not None:
        target_h = min(max_h, int(round(pref_h * min(s, 1.25))))
        widget.resize(target_w, target_h)
    else:
        widget.resize(target_w, min(max_h, widget.sizeHint().height()))
    widget.setMaximumSize(max_w, max_h)


def make_action_button(
    text: str,
    icon_name: str = "",
    *,
    primary: bool = False,
    danger: bool = False,
    tooltip: str = "",
    default: bool = False,
) -> QPushButton:
    btn = QPushButton(text)
    if danger:
        btn.setObjectName("dlgDangerBtn")
        ic_color = "#FFFFFF"
    elif primary:
        btn.setObjectName("dlgPrimaryBtn")
        ic_color = "#FFFFFF"
    else:
        btn.setObjectName("dlgBtn")
        ic_color = _effective_colors()["text"]
    if icon_name:
        btn.setIcon(lucide_icon(icon_name, size=13, color=ic_color))
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setDefault(bool(default and not danger))
    btn.setAutoDefault(bool(default and not danger))
    return btn


def make_section(icon_name: str, title: str, *, tooltip: str = "") -> tuple[QFrame, QVBoxLayout]:
    """Create a grouped section card inside a dialog body."""
    c = _effective_colors()
    box = QFrame()
    box.setObjectName("dlgSection")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(9)
    hdr = QHBoxLayout()
    hdr.setSpacing(6)
    if icon_name:
        ic = QLabel()
        ic.setPixmap(lucide_pixmap(icon_name, color=c["muted"], size=13))
        ic.setFixedSize(15, 15)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.addWidget(ic)
    tl = QLabel(title)
    tl.setObjectName("dlgSectionTitle")
    hdr.addWidget(tl)
    if tooltip:
        tl.setToolTip(tooltip)
    hdr.addStretch(1)
    lay.addLayout(hdr)
    return box, lay


def field_label(icon_name: str, text: str, tooltip: str = "") -> QWidget:
    """Create an icon + field label widget with hover explanation (no trailing colon)."""
    c = _effective_colors()
    wrap = QWidget()
    wrap.setStyleSheet("background: transparent;")
    hl = QHBoxLayout(wrap)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.setSpacing(5)
    if icon_name:
        ic = QLabel()
        ic.setPixmap(lucide_pixmap(icon_name, color=c["muted"], size=12))
        ic.setFixedSize(14, 14)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setToolTip(tooltip)
        hl.addWidget(ic)
    lbl = QLabel(text)
    lbl.setStyleSheet(f"color: {c['text']}; font-size: 8.5pt; background: transparent;")
    hl.addWidget(lbl)
    hl.addStretch(1)
    if tooltip:
        wrap.setToolTip(tooltip)
    return wrap


def make_header_strip(
    title: str,
    subtitle: str = "",
    icon_name: str | QIcon = "info",
    *,
    accent: str | None = None,
    on_close: Callable[[], None] | None = None,
    close_tooltip: str = "Close (Esc)",
) -> QFrame:
    """Reusable header strip (also usable at the top of in-app sub-views like Jobs/Links/Search)."""
    c = _effective_colors()
    acc = accent or c["primary"]
    hdr = QFrame()
    hdr.setObjectName("dlgHeader")
    hl = QHBoxLayout(hdr)
    hl.setContentsMargins(16, 11, 12, 11)
    hl.setSpacing(10)

    ic_wrap = QLabel()
    ic_wrap.setAlignment(Qt.AlignmentFlag.AlignCenter)
    if isinstance(icon_name, QIcon):
        side = round(48 * current_ui_scale())
        ic_wrap.setPixmap(icon_name.pixmap(QSize(side, side), ic_wrap.devicePixelRatioF()))
    else:
        ic_wrap.setFixedSize(30, 30)
        ic_wrap.setStyleSheet(
            f"background-color: {c['dlg_icon_bg']}; border: 1px solid {acc}; border-radius: 6px;"
        )
        ic_wrap.setPixmap(lucide_pixmap(icon_name, color=acc, size=15))
    hl.addWidget(ic_wrap)

    t_col = QVBoxLayout()
    t_col.setContentsMargins(0, 0, 0, 0)
    t_col.setSpacing(1)
    t_lbl = QLabel(title)
    t_lbl.setObjectName("dlgTitle")
    t_col.addWidget(t_lbl)
    if subtitle:
        s_lbl = QLabel(subtitle)
        s_lbl.setObjectName("dlgSubtitle")
        s_lbl.setWordWrap(True)
        t_col.addWidget(s_lbl)
    hl.addLayout(t_col, 1)

    if on_close is not None:
        close_btn = QPushButton()
        close_btn.setObjectName("dlgCloseBtn")
        close_btn.setIcon(lucide_icon("x", size=14, color=c["muted"]))
        close_btn.setToolTip(close_tooltip)
        close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_btn.clicked.connect(on_close)
        hl.addWidget(close_btn)
    return hdr


class StyledDialog(QDialog):
    """Unified dialog base matching the main screen's Dark Modern / Light chrome."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        icon_name: str | QIcon = "info",
        *,
        accent: str | None = None,
        parent: QWidget | None = None,
        scrollable_body: bool = False,
        footer_visible: bool = True,
        animate: bool = True,
    ):
        super().__init__(parent)
        self.setObjectName("sharedDialog")
        self.setWindowTitle(title)
        self._animate_on_show = animate
        self._did_animate = False
        self._pref_size: tuple[int, int | None] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header_frame = make_header_strip(
            title,
            subtitle,
            icon_name,
            accent=accent,
            on_close=None,  # Native OS title bar already provides the single close (×) button
        )
        root.addWidget(self.header_frame)

        body_widget = QWidget()
        self._body_widget = body_widget
        self.body_layout = QVBoxLayout(body_widget)
        self.body_layout.setContentsMargins(18, 16, 18, 16)
        self.body_layout.setSpacing(12)

        if scrollable_body:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(body_widget)
            root.addWidget(scroll, 1)
        else:
            root.addWidget(body_widget, 1)

        self.footer_frame = QFrame()
        self.footer_frame.setObjectName("dlgFooter")
        self.footer_layout = QHBoxLayout(self.footer_frame)
        self.footer_layout.setContentsMargins(18, 11, 18, 11)
        self.footer_layout.setSpacing(8)
        self.footer_frame.setVisible(footer_visible)
        root.addWidget(self.footer_frame)

    def set_preferred_size(self, width: int, height: int | None = None) -> None:
        self._pref_size = (width, height)
        fit_dialog_to_screen(self, width, height)

    def set_footer_hint(self, text: str, icon_name: str = "", icon_color: str = "") -> None:
        c = _effective_colors()
        if icon_name:
            ic = QLabel()
            ic.setPixmap(lucide_pixmap(icon_name, color=icon_color or c["muted"], size=13))
            ic.setFixedSize(15, 15)
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ic.setStyleSheet("background: transparent;")
            self.footer_layout.addWidget(ic)
        lbl = QLabel(text)
        lbl.setObjectName("dlgMuted")
        self.footer_layout.addWidget(lbl)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._pref_size is not None:
            fit_dialog_to_screen(self, self._pref_size[0], self._pref_size[1])
        if self._animate_on_show and not self._did_animate:
            self._did_animate = True
            QTimer.singleShot(
                0,
                lambda: animate_opacity(self._body_widget, 0.0, 1.0, 140, clear_effect_on_finish=True),
            )

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)


class StyledProgressDialog(StyledDialog):
    """Consistent VS Code-style progress dialog (blue bar, status text, Cancel)."""

    canceled = Signal()

    def __init__(
        self,
        title: str,
        status_text: str,
        maximum: int = 100,
        parent: QWidget | None = None,
    ):
        super().__init__(
            title,
            "Running offline — originals are never changed",
            "folder-output",
            parent=parent,
            animate=False,
        )
        self._cancelled = False
        self.setModal(True)
        self.setMinimumWidth(420)
        self.status_label = QLabel(status_text)
        self.status_label.setWordWrap(True)
        self.body_layout.addWidget(self.status_label)

        bar_row = QHBoxLayout()
        bar_row.setSpacing(8)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, max(1, int(maximum)))
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.pct_label = QLabel("0%")
        self.pct_label.setObjectName("dlgMuted")
        self.pct_label.setMinimumWidth(34)
        self.pct_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bar_row.addWidget(self.progress_bar, 1)
        bar_row.addWidget(self.pct_label)
        self.body_layout.addLayout(bar_row)

        self.footer_layout.addStretch(1)
        self.cancel_btn = make_action_button("Cancel", "x", tooltip="Cancel (Esc)")
        self.cancel_btn.clicked.connect(self._on_cancel)
        self.footer_layout.addWidget(self.cancel_btn)
        self.set_preferred_size(450, 195)

    def _on_cancel(self) -> None:
        if self._cancelled:
            return
        self._cancelled = True
        self.cancel_btn.setEnabled(False)
        self.status_label.setText("Cancelling safely…")
        self.canceled.emit()

    def wasCanceled(self) -> bool:  # noqa: N802
        return self._cancelled

    def setLabelText(self, text: str) -> None:  # noqa: N802
        self.status_label.setText(text)

    def setMaximum(self, maximum: int) -> None:  # noqa: N802
        self.progress_bar.setMaximum(max(1, int(maximum)))

    def setValue(self, value: int) -> None:  # noqa: N802
        v = max(0, min(self.progress_bar.maximum(), int(value)))
        self.progress_bar.setValue(v)
        pct = int(round((v / max(1, self.progress_bar.maximum())) * 100))
        self.pct_label.setText(f"{pct}%")

    def reject(self) -> None:
        self._on_cancel()


def _message_dialog(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    subtitle: str = "",
    icon_name: str = "info",
    accent: str | None = None,
    detail: str = "",
    buttons: list[tuple[str, str, str, bool, bool]] | None = None,
) -> str:
    """Internal shared builder for info/warning/error/confirm/result dialogs.

    buttons: list of (key, label, icon_name, is_primary, is_danger)
    """
    c = _effective_colors()
    acc = accent or c["primary"]
    dlg = StyledDialog(title, subtitle, icon_name, accent=acc, parent=parent)
    msg_lbl = QLabel(message)
    msg_lbl.setWordWrap(True)
    msg_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    dlg.body_layout.addWidget(msg_lbl)

    if detail:
        det_box = QPlainTextEdit(detail)
        det_box.setReadOnly(True)
        det_box.setMaximumHeight(130)
        dlg.body_layout.addWidget(det_box)

    chosen = {"key": "cancel"}
    dlg.footer_layout.addStretch(1)
    for key, label, ic, is_primary, is_danger in (buttons or [("ok", "OK", "check", True, False)]):
        btn = make_action_button(
            label,
            ic,
            primary=is_primary,
            danger=is_danger,
            default=bool(is_primary and not is_danger),
        )
        btn.clicked.connect(lambda _c=False, k=key: (chosen.__setitem__("key", k), dlg.accept()))
        dlg.footer_layout.addWidget(btn)

    dlg.set_preferred_size(460, None)
    dlg.exec()
    return chosen["key"]


def show_info(parent: QWidget | None, title: str, message: str, *, detail: str = "") -> None:
    _message_dialog(
        parent,
        title,
        message,
        icon_name="info",
        detail=detail,
        buttons=[("ok", "OK", "check", True, False)],
    )


def show_warning(parent: QWidget | None, title: str, message: str, *, detail: str = "") -> None:
    c = _effective_colors()
    _message_dialog(
        parent,
        title,
        message,
        icon_name="wifi-off" if "offline" in message.lower() or "reach" in message.lower() else "info",
        accent=c["unsaved_fg"],
        detail=detail,
        buttons=[("ok", "OK", "check", True, False)],
    )


def show_error(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    detail: str = "",
    on_go_home: Callable[[], None] | None = None,
) -> str:
    c = _effective_colors()
    btns: list[tuple[str, str, str, bool, bool]] = []
    if detail:
        btns.append(("copy", "Copy Details", "copy", False, False))
    btns.append(("close", "Close", "x", on_go_home is None, False))
    if on_go_home is not None:
        btns.append(("home", "Go Home", "house", True, False))
    key = _message_dialog(
        parent,
        title,
        message,
        subtitle="Details logged locally on this PC",
        icon_name="x",
        accent=c["dlg_danger"],
        detail=detail,
        buttons=btns,
    )
    if key == "copy" and detail and QApplication.instance() is not None:
        QApplication.clipboard().setText(detail)
    elif key == "home" and on_go_home is not None:
        on_go_home()
    return key


def show_result_dialog(
    parent: QWidget | None,
    title: str,
    summary: str,
    *,
    has_warning: bool = False,
    extra_button: tuple[str, str, str] | None = None,
) -> str:
    """Result dialog after Export / Backup (e.g., extra_button=('open', 'Open Folder', 'folder-open'))."""
    c = _effective_colors()
    btns: list[tuple[str, str, str, bool, bool]] = []
    if extra_button is not None:
        btns.append((extra_button[0], extra_button[1], extra_button[2], False, False))
    btns.append(("ok", "Done", "check", True, False))
    return _message_dialog(
        parent,
        title,
        summary,
        icon_name="info" if has_warning else "circle-check",
        accent=c["unsaved_fg"] if has_warning else c["saved_fg"],
        buttons=btns,
    )


def ask_confirm(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    confirm_text: str = "Confirm",
    cancel_text: str = "Cancel",
    danger: bool = False,
    subtitle: str = "",
) -> bool:
    """Safe confirmation dialog. When danger=True, Enter focuses Cancel and NEVER confirms."""
    c = _effective_colors()
    acc = c["dlg_danger"] if danger else c["primary"]
    dlg = StyledDialog(title, subtitle, "trash" if danger else "info", accent=acc, parent=parent)
    msg_lbl = QLabel(message)
    msg_lbl.setWordWrap(True)
    dlg.body_layout.addWidget(msg_lbl)

    result = {"ok": False}
    dlg.footer_layout.addStretch(1)
    cancel_btn = make_action_button(cancel_text, "x", primary=False, default=danger)
    confirm_btn = make_action_button(
        confirm_text,
        "trash" if danger else "check",
        primary=not danger,
        danger=danger,
        default=not danger,
    )
    cancel_btn.clicked.connect(dlg.reject)
    confirm_btn.clicked.connect(lambda: (result.__setitem__("ok", True), dlg.accept()))
    dlg.footer_layout.addWidget(cancel_btn)
    dlg.footer_layout.addWidget(confirm_btn)
    dlg.set_preferred_size(450, None)
    if danger:
        cancel_btn.setFocus()
    dlg.exec()
    return result["ok"]


def ask_choice(
    parent: QWidget | None,
    title: str,
    message: str,
    choices: list[tuple[str, str, str, bool, bool]],
    *,
    subtitle: str = "",
    icon_name: str = "info",
) -> str:
    """Custom multi-button choice dialog returning chosen key (or 'cancel' on Esc)."""
    return _message_dialog(
        parent,
        title,
        message,
        subtitle=subtitle,
        icon_name=icon_name,
        buttons=choices,
    )


def ask_text(
    parent: QWidget | None,
    title: str,
    label: str,
    *,
    text: str = "",
    placeholder: str = "",
    icon_name: str = "pencil",
    confirm_text: str = "OK",
) -> tuple[str, bool]:
    dlg = StyledDialog(title, "", icon_name, parent=parent)
    dlg.body_layout.addWidget(field_label(icon_name, label))
    edit = QLineEdit(text)
    if placeholder:
        edit.setPlaceholderText(placeholder)
    edit.selectAll()
    dlg.body_layout.addWidget(edit)

    dlg.footer_layout.addStretch(1)
    cancel_btn = make_action_button("Cancel", "x")
    ok_btn = make_action_button(confirm_text, "check", primary=True, default=True)
    cancel_btn.clicked.connect(dlg.reject)
    ok_btn.clicked.connect(dlg.accept)
    dlg.footer_layout.addWidget(cancel_btn)
    dlg.footer_layout.addWidget(ok_btn)
    dlg.set_preferred_size(420, None)
    edit.setFocus()
    ok = bool(dlg.exec())
    return edit.text(), ok


def ask_item(
    parent: QWidget | None,
    title: str,
    label: str,
    items: list[str],
    *,
    current: int = 0,
    icon_name: str = "list",
    confirm_text: str = "OK",
) -> tuple[str, bool]:
    dlg = StyledDialog(title, "", icon_name, parent=parent)
    dlg.body_layout.addWidget(field_label(icon_name, label))
    combo = QComboBox()
    combo.addItems(items)
    if 0 <= current < len(items):
        combo.setCurrentIndex(current)
    dlg.body_layout.addWidget(combo)

    dlg.footer_layout.addStretch(1)
    cancel_btn = make_action_button("Cancel", "x")
    ok_btn = make_action_button(confirm_text, "check", primary=True, default=True)
    cancel_btn.clicked.connect(dlg.reject)
    ok_btn.clicked.connect(dlg.accept)
    dlg.footer_layout.addWidget(cancel_btn)
    dlg.footer_layout.addWidget(ok_btn)
    dlg.set_preferred_size(420, None)
    combo.setFocus()
    ok = bool(dlg.exec())
    return combo.currentText(), ok


def ask_int(
    parent: QWidget | None,
    title: str,
    label: str,
    value: int,
    *,
    min_val: int = 1,
    max_val: int = 100,
    suffix: str = "",
    icon_name: str = "hash",
    confirm_text: str = "OK",
) -> tuple[int, bool]:
    dlg = StyledDialog(title, "", icon_name, parent=parent)
    dlg.body_layout.addWidget(field_label(icon_name, label))
    spin = QSpinBox()
    spin.setRange(int(min_val), int(max_val))
    spin.setValue(int(value))
    if suffix:
        spin.setSuffix(suffix)
    dlg.body_layout.addWidget(spin)

    dlg.footer_layout.addStretch(1)
    cancel_btn = make_action_button("Cancel", "x")
    ok_btn = make_action_button(confirm_text, "check", primary=True, default=True)
    cancel_btn.clicked.connect(dlg.reject)
    ok_btn.clicked.connect(dlg.accept)
    dlg.footer_layout.addWidget(cancel_btn)
    dlg.footer_layout.addWidget(ok_btn)
    dlg.set_preferred_size(380, None)
    spin.setFocus()
    spin.selectAll()
    ok = bool(dlg.exec())
    return int(spin.value()), ok


def pick_color(parent: QWidget | None, initial: QColor, title: str = "Pick Custom Colour") -> QColor | None:
    """Theme-matched colour picker using Qt's QColorDialog widget inside our shared chrome."""
    dlg = QColorDialog(initial, parent)
    dlg.setWindowTitle(title)
    dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
    fit_dialog_to_screen(dlg, 560, 400)
    if dlg.exec():
        col = dlg.currentColor()
        return col if col.isValid() else None
    return None
