"""Global tooltip timing (~1s hover delay) and disabled-widget tooltip support."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QAbstractButton, QApplication, QProxyStyle, QStyle, QWidget

TOOLTIP_DELAY_MS = 1000


class TooltipDelayStyle(QProxyStyle):
    """Ensure hover tooltips wake up after ~1 second consistently across the app."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):  # noqa: N802
        if hint == QStyle.StyleHint.SH_ToolTip_WakeUpDelay:
            return TOOLTIP_DELAY_MS
        if hint == QStyle.StyleHint.SH_ToolTip_FallAsleepDelay:
            return 2000
        return super().styleHint(hint, option, widget, returnData)


class AlwaysToolTipFilter(QObject):
    """Ensure newly added buttons/icons keep showing tooltips even when greyed out."""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ChildAdded:
            child = getattr(event, "child", lambda: None)()
            if isinstance(child, QAbstractButton):
                child.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
            elif isinstance(child, QWidget):
                child.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        return False


def enable_tooltips_recursively(root: QWidget) -> None:
    """Enable WA_AlwaysShowToolTips on root and every descendant so disabled icons explain themselves."""
    root.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
    for w in root.findChildren(QWidget):
        w.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)


def install_tooltip_policy(app: QApplication) -> AlwaysToolTipFilter:
    """Apply ~1s hover tooltip delay style globally and return an installed child filter."""
    cur_style = app.style()
    if not isinstance(cur_style, TooltipDelayStyle):
        # Preserve underlying Qt style name (e.g. Fusion / windowsvista)
        base_name = cur_style.objectName() if cur_style is not None else ""
        proxy = TooltipDelayStyle(base_name) if base_name else TooltipDelayStyle()
        app.setStyle(proxy)
    flt = AlwaysToolTipFilter(app)
    app.installEventFilter(flt)
    return flt
