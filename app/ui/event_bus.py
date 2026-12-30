"""Single shared in-process event bus and debounced dirty-view scheduler.

Views publish typed domain events (with an ``origin`` tag to suppress self-echo
feedback loops). Legacy untyped Qt signals are mirrored automatically so every
existing listener continues to work without changes. Hidden views are marked
dirty via ``DirtyViewScheduler`` and refreshed once when shown.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal


# ---------------------------------------------------------------------------
# Typed Domain Events (all frozen, carrying ``origin`` for loop suppression)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EntityChanged:
    """A file/item's labels, tags, links, or export status changed."""

    kind: str  # "labels" | "tags" | "links" | "exports" | "jobs"
    entity_id: str = ""
    origin: str = ""


@dataclass(frozen=True, slots=True)
class WorkspaceChanged:
    """Workspace membership/metadata changed, or active workspace switched."""

    action: str = "updated"  # "updated" | "activated"
    workspace_id: str = ""
    origin: str = ""


@dataclass(frozen=True, slots=True)
class WorkflowChanged:
    """A workflow graph (nodes, edges, groups, or metadata) changed."""

    workflow_id: str = ""
    workspace_id: str = ""
    action: str = "updated"
    origin: str = ""


@dataclass(frozen=True, slots=True)
class SchemaChanged:
    """Dynamic label fields, choice lists, or element types changed."""

    origin: str = ""


@dataclass(frozen=True, slots=True)
class FolderChanged:
    """A watched filesystem folder changed externally or via file operations."""

    folder_path: str = ""
    origin: str = ""


DomainEvent = (
    EntityChanged | WorkspaceChanged | WorkflowChanged | SchemaChanged | FolderChanged
)


def should_ignore(event: object, consumer_origin: str) -> bool:
    """Return True when ``event`` originated from ``consumer_origin``."""
    origin = getattr(event, "origin", "")
    return bool(consumer_origin and origin and origin == consumer_origin)


# ---------------------------------------------------------------------------
# Central AppEventBus
# ---------------------------------------------------------------------------


class AppEventBus(QObject):
    """Lightweight central signal hub owned by MainWindow (one source of truth)."""

    # Typed event channels (preferred for new publishers & subscribers)
    entity_changed = Signal(object)     # EntityChanged
    workspace_changed = Signal(object)  # WorkspaceChanged
    workflow_changed = Signal(object)   # WorkflowChanged
    schema_event = Signal(object)       # SchemaChanged
    folder_changed = Signal(object)     # FolderChanged

    # Legacy signals (mirrored automatically by publish() for backward compat)
    labels_changed = Signal(str)            # file_id ("" for bulk)
    tags_changed = Signal()
    schema_changed = Signal()
    workspaces_changed = Signal()
    active_workspace_changed = Signal(str)  # workspace_id
    jobs_changed = Signal()
    links_changed = Signal(str)             # file_id ("" for any)
    exports_changed = Signal()
    folder_fs_changed = Signal(str)         # watched folder path changed externally

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._dispatching: set[DomainEvent] = set()
        self.dropped_reentrant = 0

    def publish(self, event: DomainEvent) -> bool:
        """Emit ``event`` on its typed signal and mirror to legacy signals.

        Returns False and skips dispatch if an identical event is already being
        dispatched synchronously on the call stack (feedback-loop guard).
        """
        if event in self._dispatching:
            self.dropped_reentrant += 1
            return False
        self._dispatching.add(event)
        try:
            if isinstance(event, EntityChanged):
                self.entity_changed.emit(event)
                if event.kind == "labels":
                    self.labels_changed.emit(event.entity_id)
                elif event.kind == "tags":
                    self.tags_changed.emit()
                elif event.kind == "links":
                    self.links_changed.emit(event.entity_id)
                elif event.kind == "exports":
                    self.exports_changed.emit()
                elif event.kind == "jobs":
                    self.jobs_changed.emit()
            elif isinstance(event, WorkspaceChanged):
                self.workspace_changed.emit(event)
                if event.action == "activated":
                    self.active_workspace_changed.emit(event.workspace_id)
                else:
                    self.workspaces_changed.emit()
            elif isinstance(event, WorkflowChanged):
                self.workflow_changed.emit(event)
            elif isinstance(event, SchemaChanged):
                self.schema_event.emit(event)
                self.schema_changed.emit()
            elif isinstance(event, FolderChanged):
                self.folder_changed.emit(event)
                self.folder_fs_changed.emit(event.folder_path)
            else:
                raise TypeError(f"Unsupported domain event: {type(event).__name__}")
            return True
        finally:
            self._dispatching.discard(event)


# ---------------------------------------------------------------------------
# Debounced Dirty-View Scheduler
# ---------------------------------------------------------------------------


class DirtyViewScheduler(QObject):
    """Coalesces refreshes for hidden/inactive views and flushes once on show.

    Views register a zero-arg refresh callback under a logical key (e.g.
    ``"search"``, ``"links"``, ``"jobs"``, ``"workflow"``). When an event hits
    a hidden view, callers invoke ``mark_dirty(key)`` instead of doing wasted
    work. When that view becomes active, ``flush(key)`` runs its callback once.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._callbacks: dict[str, Callable[[], None]] = {}
        self._dirty: set[str] = set()
        self._timers: dict[str, QTimer] = {}

    def register(self, view_key: str, callback: Callable[[], None]) -> None:
        self._callbacks[view_key] = callback

    def mark_dirty(self, view_key: str) -> None:
        self._dirty.add(view_key)

    def is_dirty(self, view_key: str) -> bool:
        return view_key in self._dirty

    def dirty_keys(self) -> frozenset[str]:
        return frozenset(self._dirty)

    def schedule_flush(self, view_key: str, delay_ms: int = 60) -> None:
        """Mark dirty and debounce-flush ``view_key`` after ``delay_ms``."""
        self._dirty.add(view_key)
        timer = self._timers.get(view_key)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda k=view_key: self.flush(k))
            self._timers[view_key] = timer
        timer.start(max(0, int(delay_ms)))

    def flush(self, view_key: str) -> bool:
        """Run the registered callback once if ``view_key`` is dirty."""
        timer = self._timers.get(view_key)
        if timer is not None and timer.isActive():
            timer.stop()
        if view_key not in self._dirty:
            return False
        self._dirty.discard(view_key)
        cb = self._callbacks.get(view_key)
        if cb is not None:
            cb()
            return True
        return False

    def flush_many(self, view_keys: tuple[str, ...] | list[str]) -> int:
        count = 0
        for key in view_keys:
            if self.flush(key):
                count += 1
        return count

    def clear(self) -> None:
        self._dirty.clear()

    def stop(self) -> None:
        for timer in self._timers.values():
            timer.stop()
        self._dirty.clear()
