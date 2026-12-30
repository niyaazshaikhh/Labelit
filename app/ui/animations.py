"""Lightweight, interrupt-safe UI animations (<= 250 ms, respects Windows setting).

Standing rules:
- Quick (100-200 ms), NEVER more than 250 ms.
- Never blocks clicks or typing; a new action cancels the prior animation cleanly.
- No animation while drawing, zooming, typing, or manually dragging dividers/windows.
- No bouncing, flashing, or looping decoration (calm OutCubic easing only).
- Modes: 'system' (follow Windows SPI_GETCLIENTAREAANIMATION), 'on', 'reduced', 'off'.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPropertyAnimation, QVariantAnimation
from PySide6.QtWidgets import QGraphicsOpacityEffect, QSplitter, QWidget

VALID_MODES = ("system", "on", "reduced", "off")
MAX_DURATION_MS = 250

_current_mode: str = "system"
_active_anims: dict[tuple[int, str], QAbstractAnimation] = {}


def windows_animations_enabled() -> bool:
    """Return True if Windows client-area animations are enabled (fallback True elsewhere)."""
    if sys.platform != "win32":
        return True
    try:
        enabled = ctypes.c_int(1)
        SPI_GETCLIENTAREAANIMATION = 0x1042
        ok = ctypes.windll.user32.SystemParametersInfoW(
            SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(enabled), 0
        )
        return bool(enabled.value) if ok else True
    except Exception:
        return True


def set_animation_mode(mode: str) -> None:
    global _current_mode
    cleaned = (mode or "system").strip().lower()
    _current_mode = cleaned if cleaned in VALID_MODES else "system"
    if effective_mode() == "off":
        stop_all_animations()


def get_animation_mode() -> str:
    return _current_mode


def effective_mode() -> str:
    if _current_mode == "system":
        return "on" if windows_animations_enabled() else "off"
    return _current_mode


def anim_duration(base_ms: int, *, allow_in_reduced: bool = True) -> int:
    """Return clamped duration in ms (0 when disabled, strictly <= 250 ms)."""
    eff = effective_mode()
    if eff == "off":
        return 0
    clamped = max(0, min(MAX_DURATION_MS, int(base_ms)))
    if eff == "reduced":
        if not allow_in_reduced:
            return 0
        return max(40, min(90, clamped // 2))
    return clamped


def _register(widget: QWidget, slot: str, anim: QAbstractAnimation) -> None:
    key = (id(widget), slot)
    prev = _active_anims.pop(key, None)
    if prev is not None:
        try:
            prev.stop()
            prev.deleteLater()
        except RuntimeError:
            pass
    _active_anims[key] = anim

    def _cleanup() -> None:
        if _active_anims.get(key) is anim:
            _active_anims.pop(key, None)

    anim.finished.connect(_cleanup)


def cancel_animation(widget: QWidget, slot: str | None = None) -> None:
    """Stop any running animation on `widget` (optionally scoped to one slot)."""
    wid = id(widget)
    keys = [k for k in list(_active_anims.keys()) if k[0] == wid and (slot is None or k[1] == slot)]
    for k in keys:
        anim = _active_anims.pop(k, None)
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass


def stop_all_animations() -> None:
    for anim in list(_active_anims.values()):
        try:
            anim.stop()
            anim.deleteLater()
        except RuntimeError:
            pass
    _active_anims.clear()


def is_animating(widget: QWidget, slot: str | None = None) -> bool:
    wid = id(widget)
    return any(k[0] == wid and (slot is None or k[1] == slot) for k in _active_anims)


def _has_descendant_effect(widget: QWidget) -> bool:
    for child in widget.findChildren(QWidget):
        if child.graphicsEffect() is not None:
            return True
    return False


def animate_opacity(
    widget: QWidget,
    start: float,
    end: float,
    duration_ms: int = 150,
    *,
    clear_effect_on_finish: bool = True,
    on_finished: Callable[[], None] | None = None,
) -> QAbstractAnimation | None:
    """Smooth calm opacity transition; removes QGraphicsOpacityEffect when finished for crisp text."""
    dur = anim_duration(duration_ms, allow_in_reduced=True)
    cancel_animation(widget, "opacity")
    # Never nest a QGraphicsOpacityEffect over a widget whose descendant already owns one
    # (triggers Qt 'QPainter::begin: A paint device can only be painted by one painter at a time').
    if dur <= 0 or _has_descendant_effect(widget):
        if clear_effect_on_finish:
            widget.setGraphicsEffect(None)
        if on_finished is not None:
            on_finished()
        return None

    eff = widget.graphicsEffect()
    if not isinstance(eff, QGraphicsOpacityEffect):
        eff = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(eff)
    eff.setOpacity(max(0.0, min(1.0, float(start))))

    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(dur)
    anim.setStartValue(max(0.0, min(1.0, float(start))))
    anim.setEndValue(max(0.0, min(1.0, float(end))))
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _done() -> None:
        try:
            if clear_effect_on_finish and widget.graphicsEffect() is eff:
                widget.setGraphicsEffect(None)
        except RuntimeError:
            return
        if on_finished is not None:
            on_finished()

    anim.finished.connect(_done)
    _register(widget, "opacity", anim)
    anim.start()
    return anim


def animate_height(
    widget: QWidget,
    start_h: int,
    end_h: int,
    duration_ms: int = 160,
    *,
    unlock_max_on_finish: bool = False,
    on_finished: Callable[[], None] | None = None,
) -> QAbstractAnimation | None:
    """Smoothly animate a widget's maximumHeight (never bounces, never clips once open)."""
    dur = anim_duration(duration_ms, allow_in_reduced=False)
    cancel_animation(widget, "height")
    if dur <= 0:
        widget.setMaximumHeight(16777215 if unlock_max_on_finish else max(0, int(end_h)))
        if on_finished is not None:
            on_finished()
        return None

    anim = QPropertyAnimation(widget, b"maximumHeight", widget)
    anim.setDuration(dur)
    anim.setStartValue(max(0, int(start_h)))
    anim.setEndValue(max(0, int(end_h)))
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _done() -> None:
        try:
            if unlock_max_on_finish:
                widget.setMaximumHeight(16777215)
        except RuntimeError:
            return
        if on_finished is not None:
            on_finished()

    anim.finished.connect(_done)
    _register(widget, "height", anim)
    anim.start()
    return anim


def animate_splitter_sizes(
    splitter: QSplitter,
    target_sizes: list[int],
    duration_ms: int = 160,
    *,
    on_finished: Callable[[], None] | None = None,
) -> QAbstractAnimation | None:
    """Smoothly interpolate QSplitter sizes; cancels cleanly if user interacts or drags."""
    start_sizes = list(splitter.sizes())
    if len(start_sizes) != len(target_sizes) or start_sizes == target_sizes:
        splitter.setSizes(list(target_sizes))
        if on_finished is not None:
            on_finished()
        return None
    dur = anim_duration(duration_ms, allow_in_reduced=False)
    cancel_animation(splitter, "splitter")
    if dur <= 0:
        splitter.setSizes(list(target_sizes))
        if on_finished is not None:
            on_finished()
        return None

    anim = QVariantAnimation(splitter)
    anim.setDuration(dur)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _step(val) -> None:
        try:
            t = float(val)
            interp = [int(round(s + (e - s) * t)) for s, e in zip(start_sizes, target_sizes)]
            splitter.setSizes(interp)
        except RuntimeError:
            anim.stop()

    def _done() -> None:
        try:
            splitter.setSizes(list(target_sizes))
        except RuntimeError:
            return
        if on_finished is not None:
            on_finished()

    anim.valueChanged.connect(_step)
    anim.finished.connect(_done)
    _register(splitter, "splitter", anim)
    anim.start()
    return anim
