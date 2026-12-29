"""Tests for Workflow Canvas Polish Phase 3:
- Off-UI-thread file health probes on isolated local vs network pools (hung SMB times out to 'offline' without stalling local 'ok')
- Stale generation discard on rapid workflow switch
- Async bounded SHA-256 relocation scan respecting cancel_event & deadline, updating relink_banner live
- Distinct 'missing' vs 'offline' states on _FileNodeItem, relink_banner (Cancel Scan / Retry / Rescan), and WorkflowProgressPill
- Clean shutdown() while probes and relocation scan are in flight
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.workflow_canvas import _FileNodeItem
from app.ui.workflow_details import find_relocated_file_for_record


def _make_window(tmp_path: Path):
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    f_local = lib / "local_ok.png"
    f_local.write_bytes(b"local-png-data-123456")
    f_miss = lib / "will_rename.png"
    f_miss.write_bytes(b"rename-me-unique-content-987654321")

    data_paths = ensure_data_layout(tmp_path / "data")
    store = DataStore(data_paths["db_path"], lib)
    ws = store.list_workspaces()[0]
    store.rename_workspace(ws["id"], "WF Phase 3")
    store.add_workspace_file(f_local, workspace_id=ws["id"])
    store.add_workspace_file(f_miss, workspace_id=ws["id"])

    cfg = AppConfig(
        library_root=str(lib),
        last_folder=str(lib),
        backup_dir=str(tmp_path / "backups"),
        export_dir=str(tmp_path / "output"),
        auto_backup_on_close=False,
        first_run_guide_shown=True,
        theme="dark_modern",
        active_workspace_id=ws["id"],
    )
    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 760)
    win.show()
    QApplication.processEvents()
    win.workspace_inspector.workflow_btn.click()
    QApplication.processEvents()
    wc = win._workflow_canvas
    assert wc is not None
    return win, wc, store, lib, ws, f_local, f_miss


def test_isolated_pools_hung_smb_times_out_offline_without_blocking_local(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, _store, _lib, _ws, f_local, _f_miss = _make_window(tmp_path)
    release_smb = threading.Event()
    try:
        wc.add_files([f_local], scene_pos=QPointF(100, 120))
        local_item = next(it for it in wc._nodes_by_id.values() if isinstance(it, _FileNodeItem))

        # Add a synthetic UNC/SMB node that hangs forever in the probe
        smb_path = r"\\192.0.2.1\shareead_share\missing_cover.cdr"
        rec_smb = _store.add_workflow_file_node(wc.workflow_id(), smb_path, x=400, y=120)[0]
        from app.ui.theme import theme_colors
        smb_item = _FileNodeItem(rec_smb, theme_eff="dark", colors=theme_colors("dark"))
        smb_item._file_path = smb_path
        wc._register_node_item(smb_item)

        def _fake_probe(p_str: str) -> tuple[str, str]:
            if p_str.startswith(r"\\192.0.2.1"):
                release_smb.wait(timeout=3.0)
                return "ok", ""
            return "ok", ""

        wc._net_roots = {"w:\\", "x:\\"}
        wc._net_probe_timeout_ms = 120
        wc._local_probe_timeout_ms = 1000
        wc._probe_fn = _fake_probe

        wc._probe_all_file_nodes()
        assert wc.wait_for_async_checks(1500)

        # Local resolved cleanly to 'ok'; hung SMB timed out to 'offline' (NOT 'missing'!)
        assert local_item.health_state() == "ok"
        assert smb_item.health_state() == "offline"
        assert smb_item.is_offline() is True
        assert smb_item.is_missing() is False

        # Progress pill counts offline distinctly without inflating missing issues
        assert "offline" in wc.progress_pill._lbl.text()
        assert "!" not in wc.progress_pill._lbl.text()

        # Selecting offline node shows muted Offline banner with Retry button (NOT Relink/Missing)
        wc.scene.clearSelection()
        smb_item.setSelected(True)
        app.processEvents()
        assert wc.relink_banner.isVisible()
        assert "Offline" in wc.relink_msg_lbl.text()
        assert wc.relink_retry_btn.isVisible()
        assert not wc.relink_confirm_btn.isVisible()
        assert not wc.relink_rescan_btn.isVisible()

        # Retry unblocks & recovers SMB node cleanly to 'ok'
        release_smb.set()
        wc.relink_retry_btn.click()
        assert wc.wait_for_async_checks(1500)
        assert smb_item.health_state() == "ok"
        assert not wc.relink_banner.isVisible()
    finally:
        release_smb.set()
        win.close()
        app.processEvents()


def test_stale_generation_discarded_on_workflow_switch(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, store, _lib, ws, f_local, _f_miss = _make_window(tmp_path)
    try:
        wc.add_files([f_local], scene_pos=QPointF(100, 120))
        node_a = next(it for it in wc._nodes_by_id.values() if isinstance(it, _FileNodeItem))
        old_h_gen = wc._health_gen
        old_r_gen = wc._reloc_gen

        # Switch to a second workflow (bumps both generations)
        wf_b = store.create_workflow(ws["id"], "Workflow B")
        wc.open_workflow_by_id(wf_b["id"])
        app.processEvents()
        assert wc._health_gen > old_h_gen
        assert wc._reloc_gen > old_r_gen

        # Deliver stale late signals from workflow A — must be ignored silently
        wc._on_probe_done(old_h_gen, 1, node_a.node_id, "missing", "stale")
        wc._on_reloc_done(old_r_gen, node_a.node_id, str(f_local))
        wc._on_reloc_scan_finished(old_r_gen, False)
        assert wc.node_count() == 0
    finally:
        win.close()
        app.processEvents()


def test_find_relocated_respects_cancel_and_deadline(tmp_path: Path):
    root = tmp_path / "big"
    root.mkdir()
    for i in range(40):
        (root / f"dummy_{i}.bin").write_bytes(b"x" * 16)
    target = root / "renamed_match.bin"
    target.write_bytes(b"match-payload-123456")

    import hashlib
    want_hash = hashlib.sha256(b"match-payload-123456").hexdigest()
    rec = {"name": "orig.bin", "size_bytes": len(b"match-payload-123456"), "sha256": want_hash}

    # Pre-cancelled event aborts immediately
    ev = threading.Event()
    ev.set()
    assert find_relocated_file_for_record(rec, root, cancel_event=ev) is None

    # Expired deadline aborts immediately
    assert find_relocated_file_for_record(rec, root, deadline=time.monotonic() - 1.0) is None

    # Valid scan finds relocated file
    found = find_relocated_file_for_record(rec, root, deadline=time.monotonic() + 5.0)
    assert found == target


def test_async_reloc_scan_banner_states_and_clean_shutdown(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    win, wc, _store, lib, _ws, _f_local, f_miss = _make_window(tmp_path)
    try:
        wc.add_files([f_miss], scene_pos=QPointF(100, 120))
        node = next(it for it in wc._nodes_by_id.values() if isinstance(it, _FileNodeItem))

        # Rename file on disk, probe -> missing -> async scan detects match live!
        f_ren = lib / "will_rename_NEW.png"
        f_miss.rename(f_ren)

        wc.scene.clearSelection()
        node.setSelected(True)
        wc._probe_file_node(node, force=True)
        assert wc.wait_for_async_checks(4000)

        assert node.health_state() == "missing"
        assert node.is_missing() is True
        assert Path(node.relocated_path()) == f_ren
        assert wc.relink_banner.isVisible()
        assert wc.relink_confirm_btn.isVisible()
        assert "match found" in wc.relink_msg_lbl.text().lower()

        # Simulate scanning state -> Cancel Scan visible; after cancel -> Rescan visible
        node.set_relocated_path("")
        wc._reloc_scanning = True
        wc._refresh_relink_banner(node)
        assert wc.relink_cancel_scan_btn.isVisible()
        assert "Scanning" in wc.relink_msg_lbl.text()

        wc.relink_cancel_scan_btn.click()
        app.processEvents()
        assert not wc._reloc_scanning
        assert wc.relink_rescan_btn.isVisible()
        assert not wc.relink_cancel_scan_btn.isVisible()

        # Clean shutdown while probes & scan might be in flight
        wc._probe_file_node(node, force=True)
        wc.shutdown()
        assert wc._shutting_down is True
        assert not wc._probe_timers
        assert not wc._reloc_scanning
    finally:
        win.close()
        app.processEvents()
