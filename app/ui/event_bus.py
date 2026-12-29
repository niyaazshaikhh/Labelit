"""Single shared in-process event bus keeping every Labelit view in sync without polling.

Views emit domain changes onto the bus; listeners refresh only what is visible (or
cheap in-place caches), keeping typing and large folders fast.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class AppEventBus(QObject):
    """Lightweight central signal hub owned by MainWindow (one source of truth)."""

    labels_changed = Signal(str)  # file_id ("" for bulk)
    tags_changed = Signal()
    schema_changed = Signal()
    workspaces_changed = Signal()
    active_workspace_changed = Signal(str)  # workspace_id
    jobs_changed = Signal()
    links_changed = Signal(str)  # file_id ("" for any)
    exports_changed = Signal()
    folder_fs_changed = Signal(str)  # watched folder path changed externally in Explorer
