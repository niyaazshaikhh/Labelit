"""Clear, visual Screenshot Editor controls (no tiny spinbox arrows).

- ThicknessDropdown: 1, 2, 3, 5, 8, 12 px presets with live line previews + Custom…
- ColorSwatchButton: popup grid with common colours, recent colours, optional None, Custom…
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QColorDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

THICKNESS_PRESETS = (1, 2, 3, 5, 8, 12)

COMMON_SWATCHES = (
    "#FF3B30",  # Red
    "#FF9500",  # Orange
    "#FFCC00",  # Yellow
    "#34C759",  # Green
    "#00C7BE",  # Teal
    "#0078D4",  # Blue
    "#AF52DE",  # Purple
    "#FF2D55",  # Pink
    "#FFFFFF",  # White
    "#CCCCCC",  # Light grey
    "#555555",  # Dark grey
    "#000000",  # Black
)


def _line_preview_icon(px: int, color: str = "#CCCCCC") -> QIcon:
    pm = QPixmap(46, 18)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor(color), float(max(1, min(12, px))), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(4, 9, 42, 9)
    p.end()
    return QIcon(pm)


def _swatch_icon(hex_color: str, size: int = 16) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    if not hex_color:
        p.setBrush(QColor("#222222"))
        p.setPen(QPen(QColor("#888888"), 1))
        p.drawRoundedRect(1, 1, size - 2, size - 2, 3, 3)
        p.setPen(QPen(QColor("#E06C75"), 1.6))
        p.drawLine(3, size - 3, size - 3, 3)
    else:
        p.setBrush(QColor(hex_color))
        p.setPen(QPen(QColor("#666666"), 1))
        p.drawRoundedRect(1, 1, size - 2, size - 2, 3, 3)
    p.end()
    return QIcon(pm)


class ThicknessDropdown(QPushButton):
    """Button opening a dropdown of 1, 2, 3, 5, 8, 12 px lines + Custom…"""

    thickness_changed = Signal(int)

    def __init__(self, initial_px: int = 3, parent: QWidget | None = None):
        super().__init__(parent)
        self._value = int(initial_px)
        self.setToolTip("Line / stroke thickness (choose preset or custom)")
        self.setIconSize(QSize(34, 16))
        self.setFixedHeight(26)
        self.setMinimumWidth(86)
        self.clicked.connect(self._open_menu)
        self._refresh_face()

    def value(self) -> int:
        return self._value

    def set_value(self, px: int, *, emit_signal: bool = False) -> None:
        v = max(1, min(40, int(px)))
        if v == self._value and not emit_signal:
            return
        self._value = v
        self._refresh_face()
        if emit_signal:
            self.thickness_changed.emit(v)

    def _refresh_face(self) -> None:
        self.setIcon(_line_preview_icon(self._value))
        self.setText(f"{self._value} px ▾")

    def _open_menu(self) -> None:
        menu = QMenu(self)
        for px in THICKNESS_PRESETS:
            act = menu.addAction(_line_preview_icon(px), f"{px} px")
            act.setCheckable(True)
            act.setChecked(px == self._value)
            act.triggered.connect(lambda _c=False, v=px: self.set_value(v, emit_signal=True))
        menu.addSeparator()
        a_custom = menu.addAction("Custom…")
        a_custom.triggered.connect(self._pick_custom)
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def _pick_custom(self) -> None:
        from app.ui.dialog_base import ask_int

        val, ok = ask_int(
            self, "Custom Thickness", "Thickness", self._value, min_val=1, max_val=40, suffix=" px", icon_name="ruler"
        )
        if ok:
            self.set_value(val, emit_signal=True)


class ColorSwatchButton(QPushButton):
    """Swatch button opening a palette with common, recent, optional None, and Custom…"""

    color_changed = Signal(str)  # "" when None selected, else "#RRGGBB"

    def __init__(
        self,
        initial_color: str = "#FF3B30",
        *,
        allow_none: bool = False,
        label_prefix: str = "",
        recent_colors: list[str] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._color = initial_color
        self._allow_none = allow_none
        self._prefix = label_prefix
        self._recent: list[str] = recent_colors if recent_colors is not None else []
        self.setIconSize(QSize(16, 16))
        self.setFixedHeight(26)
        self.setMinimumWidth(52 if not label_prefix else 72)
        self.clicked.connect(self._open_palette)
        self._refresh_face()

    def color(self) -> str:
        return self._color

    def set_color(self, hex_color: str, *, emit_signal: bool = False, record_recent: bool = False) -> None:
        clean = (hex_color or "").strip().upper()
        if clean and not clean.startswith("#"):
            clean = "#" + clean
        self._color = clean
        if record_recent and clean:
            self._recent[:] = [clean] + [c for c in self._recent if c.upper() != clean]
            del self._recent[8:]
        self._refresh_face()
        if emit_signal:
            self.color_changed.emit(self._color)

    def _refresh_face(self) -> None:
        self.setIcon(_swatch_icon(self._color, 16))
        if self._prefix:
            self.setText(f"{self._prefix} ▾" if self._color else f"{self._prefix}: None ▾")
        else:
            self.setText("▾")

    def _open_palette(self) -> None:
        menu = QMenu(self)
        panel = QWidget()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        lbl = QLabel("Common colours")
        lbl.setStyleSheet("font-size: 8pt; color: #8B8B8B;")
        lay.addWidget(lbl)

        grid = QGridLayout()
        grid.setSpacing(4)
        for idx, col in enumerate(COMMON_SWATCHES):
            b = QPushButton()
            b.setFixedSize(22, 22)
            b.setToolTip(col)
            b.setStyleSheet(
                f"background-color: {col}; border: 1px solid {'#0078D4' if col.upper() == self._color else '#555555'}; border-radius: 3px;"
            )
            b.clicked.connect(lambda _c=False, c=col: (menu.close(), self.set_color(c, emit_signal=True, record_recent=True)))
            grid.addWidget(b, idx // 6, idx % 6)
        lay.addLayout(grid)

        if self._recent:
            rl = QLabel("Recent")
            rl.setStyleSheet("font-size: 8pt; color: #8B8B8B;")
            lay.addWidget(rl)
            rrow = QHBoxLayout()
            rrow.setSpacing(4)
            for col in self._recent[:8]:
                b = QPushButton()
                b.setFixedSize(20, 20)
                b.setToolTip(col)
                b.setStyleSheet(
                    f"background-color: {col}; border: 1px solid #666666; border-radius: 3px;"
                )
                b.clicked.connect(lambda _c=False, c=col: (menu.close(), self.set_color(c, emit_signal=True, record_recent=True)))
                rrow.addWidget(b)
            rrow.addStretch()
            lay.addLayout(rrow)

        if self._allow_none:
            none_btn = QPushButton("No Fill / Transparent")
            none_btn.clicked.connect(lambda: (menu.close(), self.set_color("", emit_signal=True)))
            lay.addWidget(none_btn)

        custom_btn = QPushButton("Custom colour…")
        custom_btn.clicked.connect(lambda: (menu.close(), self._pick_custom()))
        lay.addWidget(custom_btn)

        wa = QWidgetAction(menu)
        wa.setDefaultWidget(panel)
        menu.addAction(wa)
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def _pick_custom(self) -> None:
        from app.ui.dialog_base import pick_color

        start = QColor(self._color) if self._color else QColor("#FF3B30")
        col = pick_color(self, start, "Pick Custom Colour")
        if col is not None and col.isValid():
            self.set_color(col.name(), emit_signal=True, record_recent=True)
