"""Tests for Phase 3 typed AppEventBus events, loop guards, and DirtyViewScheduler."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.event_bus import (
    AppEventBus,
    DirtyViewScheduler,
    EntityChanged,
    FolderChanged,
    SchemaChanged,
    WorkflowChanged,
    WorkspaceChanged,
    should_ignore,
)
from app.ui.main_window import MainWindow


def test_typed_events_mirror_legacy_signals_and_guard_reentry() -> None:
    bus = AppEventBus()
    typed: list[object] = []
    legacy: list[tuple[str, str]] = []

    bus.entity_changed.connect(typed.append)
    bus.workspace_changed.connect(typed.append)
    bus.workflow_changed.connect(typed.append)
    bus.schema_event.connect(typed.append)
    bus.folder_changed.connect(typed.append)

    bus.labels_changed.connect(lambda fid: legacy.append(("labels", fid)))
    bus.tags_changed.connect(lambda: legacy.append(("tags", "")))
    bus.links_changed.connect(lambda fid: legacy.append(("links", fid)))
    bus.exports_changed.connect(lambda: legacy.append(("exports", "")))
    bus.jobs_changed.connect(lambda: legacy.append(("jobs", "")))
    bus.workspaces_changed.connect(lambda: legacy.append(("ws", "")))
    bus.active_workspace_changed.connect(lambda wid: legacy.append(("ws_active", wid)))
    bus.schema_changed.connect(lambda: legacy.append(("schema", "")))
    bus.folder_fs_changed.connect(lambda p: legacy.append(("folder", p)))

    assert bus.publish(EntityChanged("labels", "f1", origin="inspector"))
    assert bus.publish(EntityChanged("tags", origin="inspector"))
    assert bus.publish(EntityChanged("links", "f1", origin="links"))
    assert bus.publish(EntityChanged("exports", origin="export"))
    assert bus.publish(EntityChanged("jobs", origin="jobs"))
    assert bus.publish(WorkspaceChanged("updated", "w1", origin="ws"))
    assert bus.publish(WorkspaceChanged("activated", "w2", origin="ws"))
    assert bus.publish(WorkflowChanged("wf1", "w2", origin="workflow"))
    assert bus.publish(SchemaChanged(origin="label_editor"))
    assert bus.publish(FolderChanged("C:/demo", origin="explorer"))

    assert len(typed) == 10
    assert legacy == [
        ("labels", "f1"),
        ("tags", ""),
        ("links", "f1"),
        ("exports", ""),
        ("jobs", ""),
        ("ws", ""),
        ("ws_active", "w2"),
        ("schema", ""),
        ("folder", "C:/demo"),
    ]

    # Origin suppression helper
    ev = EntityChanged("labels", "f1", origin="inspector")
    assert should_ignore(ev, "inspector") is True
    assert should_ignore(ev, "explorer") is False
    assert should_ignore(ev, "") is False

    # Re-entry guard stops synchronous self-echo loops
    loop_ev = EntityChanged("labels", "loop-id", origin="loop")
    results: list[bool] = []

    def _echo(e: EntityChanged) -> None:
        if e.entity_id == "loop-id":
            results.append(bus.publish(loop_ev))

    bus.entity_changed.connect(_echo)
    assert bus.publish(loop_ev) is True
    assert results == [False]
    assert bus.dropped_reentrant == 1


def test_dirty_view_scheduler_coalesces_and_flushes_once() -> None:
    app = QApplication.instance() or QApplication([])
    sched = DirtyViewScheduler()
    calls = {"a": 0, "b": 0}
    sched.register("a", lambda: calls.__setitem__("a", calls["a"] + 1))
    sched.register("b", lambda: calls.__setitem__("b", calls["b"] + 1))

    sched.mark_dirty("a")
    sched.mark_dirty("a")
    sched.mark_dirty("a")
    assert sched.is_dirty("a") is True
    assert sched.is_dirty("b") is False
    assert calls["a"] == 0

    assert sched.flush("a") is True
    assert calls["a"] == 1
    assert sched.is_dirty("a") is False
    assert sched.flush("a") is False
    assert calls["a"] == 1

    # Debounced schedule_flush coalesces bursts into a single run
    sched.schedule_flush("b", delay_ms=10)
    sched.schedule_flush("b", delay_ms=10)
    sched.schedule_flush("b", delay_ms=10)
    assert calls["b"] == 0
    sched.stop()
    app.processEvents()
    assert sched.is_dirty("b") is False


def test_main_window_hidden_views_stay_lazy_and_flush_once_on_switch(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "lib"
    lib.mkdir()
    f1 = lib / "sample.cdr"
    f1.write_bytes(b"RIFF")

    paths = ensure_data_layout(tmp_path / "data")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "bk"),
        export_dir=str(tmp_path / "out"),
        last_folder=str(lib),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    rec = store.get_or_register_file(f1)
    win = MainWindow(cfg, paths, store)
    try:
        win.resize(1280, 760)
        win.show()
        app.processEvents()

        # Spy on dirty-view callbacks (re-register spies cleanly)
        hits = {"jobs": 0, "search": 0, "search_filters": 0, "links": 0}
        for key in list(hits):
            win.dirty_views.register(key, lambda k=key: hits.__setitem__(k, hits[k] + 1))

        # Burst events while sitting on Home view (index 0)
        win.bus.publish(EntityChanged("labels", rec["id"], origin="inspector"))
        win.bus.publish(EntityChanged("labels", rec["id"], origin="inspector"))
        win.bus.publish(EntityChanged("tags", origin="inspector"))
        win.bus.publish(EntityChanged("links", rec["id"], origin="links"))
        win.bus.publish(EntityChanged("jobs", origin="jobs"))
        win.bus.publish(WorkspaceChanged("updated", origin="ws"))

        # Hidden views did zero wasted work, yet are accurately marked dirty
        assert hits == {"jobs": 0, "search": 0, "search_filters": 0, "links": 0}
        assert win.dirty_views.is_dirty("jobs")
        assert win.dirty_views.is_dirty("search")
        assert win.dirty_views.is_dirty("search_filters")
        assert win.dirty_views.is_dirty("links")

        # Switching to each view flushes strictly ONCE
        win._switch_center_view(1)  # Jobs
        assert hits["jobs"] == 1
        win._switch_center_view(2)  # Search
        assert hits["search"] == 1
        assert hits["search_filters"] == 1
        win._switch_center_view(3)  # Links
        assert hits["links"] == 1

        # Re-visiting clean views triggers zero extra refreshes
        win._switch_center_view(0)
        win._switch_center_view(1)
        win._switch_center_view(2)
        win._switch_center_view(3)
        assert hits == {"jobs": 1, "search": 1, "search_filters": 1, "links": 1}

        # WorkflowChanged updates badge cleanly without throwing
        win.bus.publish(WorkflowChanged("wf-demo", win.workspace.active_workspace_id(), origin="workflow_canvas"))
    finally:
        win.close()
