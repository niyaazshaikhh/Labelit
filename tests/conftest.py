"""Shared pytest teardown hooks for Labelit."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication


def pytest_sessionfinish(session, exitstatus) -> None:  # noqa: ARG001
    """Clear Qt clipboard before shutdown when running under the offscreen QPA plugin.

    Qt6/PySide6's QOffscreenClipboard triggers a C++ access violation (0xC0000005)
    during interpreter teardown if a QMimeData object set via setMimeData() is still
    attached to the clipboard when QApplication is destroyed. The real Windows
    clipboard backend is unaffected and is never cleared here.
    """
    app = QApplication.instance()
    if app is not None and app.platformName() == "offscreen":
        cb = app.clipboard()
        if cb is not None:
            cb.clear()
