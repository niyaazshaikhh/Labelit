"""Tests for JobBoardPane Polish — Phase 3.

Covers (using mocked local/SMB probes — never depends on live LAN):
1. Responsive FlowLayout wraps smoothly across narrow (~440px) vs wide (~1000px)
   widths with zero clipping of the responsive Name/Brand/Status metadata grid.
2. Async health + thumbnail loading discards stale results on rapid load_group()
   switching via monotonic _load_gen tokens.
3. Hung/timed-out SMB W: path transitions to "offline" + inline Retry button
   without blocking local C: "ok" cards; clicking Retry recovers cleanly.
4. Distinct "missing" vs "offline" badges and live step-progress summary pill
   updating immediately on step change and probe completion.
5. Clean shutdown() while probes are in flight.
"""

from __future__ import annotations

import io
import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.main_window import MainWindow
from app.ui.widgets import FlowLayout


def _png_bytes(size=(240, 160), color=(55, 110, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _wait_until(app: QApplication, cond, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return bool(cond())


def _make_window(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        auto_backup_on_close=False,
        last_folder=str(lib),
        first_run_guide_shown=True,
    )
    store = DataStore(data_paths["db_path"], lib)
    win = MainWindow(cfg, data_paths, store)
    win.resize(1280, 800)
    win.show()
    app.processEvents()
    return app, win, store, lib


def test_flow_layout_wraps_and_metadata_grid_responsive(tmp_path: Path) -> None:
    app, win, store, lib = _make_window(tmp_path)
    try:
        jb = win.job_board
        assert isinstance(jb.cards_flow, FlowLayout)
        g = store.create_group("Wrap Job", kind="job")
        for idx in range(4):
            p = lib / f"card_{idx}.png"
            p.write_bytes(_png_bytes((220, 140), (40 + idx * 35, 90, 150)))
            r = store.get_or_register_file(p)
            store.add_file_id_to_group(g["id"], r["id"], step_role="design")

        jb.resize(440, 700)
        jb.load_group(g["id"])
        assert _wait_until(app, lambda: all(s["health"] == "ok" for s in jb._card_states.values()))
        app.processEvents()
        # At 440px width, 4x218px cards must wrap onto multiple rows
        assert jb.cards_flow.heightForWidth(420) > jb.cards_flow.heightForWidth(1000)
        assert jb.name_edit.width() >= 120
        assert jb.brand_edit.width() >= 100
    finally:
        win.close()
        app.processEvents()


def test_hung_smb_times_out_offline_without_blocking_local_and_retry_recovers(tmp_path: Path) -> None:
    app, win, store, lib = _make_window(tmp_path)
    try:
        jb = win.job_board
        jb._net_roots = {"W:\\"}
        jb._net_timeout_ms = 120
        jb._local_timeout_ms = 2000

        local_f = lib / "local_ok.png"
        local_f.write_bytes(_png_bytes((200, 140), (60, 150, 90)))
        missing_f = lib / "missing_one.png"
        missing_f.write_bytes(_png_bytes())
        r_ok = store.get_or_register_file(local_f)
        r_miss = store.get_or_register_file(missing_f)
        missing_f.unlink()

        # Synthetic SMB path stored via external record
        r_net = store.get_or_register_file(r_ok["resolved_path"])
        g = store.create_group("Mixed Health Job", kind="job")
        store.add_file_id_to_group(g["id"], r_ok["id"], step_role="design")
        store.add_file_id_to_group(g["id"], r_miss["id"], step_role="dai")
        fake_smb_id = "smb-file-1"

        smb_recovered = {"ok": False}

        def fake_probe(path_str: str, is_net: bool, cancel_event: threading.Event):
            if is_net:
                if not smb_recovered["ok"]:
                    # Simulate hung SMB share until cancelled
                    cancel_event.wait(0.8)
                    return "offline", None
                img = QImage(160, 100, QImage.Format.Format_ARGB32)
                img.fill(0xFF228855)
                return "ok", img
            if "missing_one" in path_str:
                return "missing", None
            img = QImage(160, 100, QImage.Format.Format_ARGB32)
            img.fill(0xFF3366AA)
            return "ok", img

        orig_get_items = store.get_group_items

        def patched_items(gid: str):
            rows = list(orig_get_items(gid))
            if gid == g["id"]:
                rows.append(
                    {
                        "entity_id": fake_smb_id,
                        "name": "lan_sheet.cdr",
                        "rel_path": r"W:\Jobs\lan_sheet.cdr",
                        "resolved_path": r"W:\Jobs\lan_sheet.cdr",
                        "step_role": "sheet",
                    }
                )
            return rows

        jb._probe_fn = fake_probe
        store.get_group_items = patched_items
        try:
            jb.load_group(g["id"])
            # Local OK & Missing resolve immediately even while SMB W:\ is hung
            assert _wait_until(
                app,
                lambda: jb._card_states[r_ok["id"]]["health"] == "ok"
                and jb._card_states[r_miss["id"]]["health"] == "missing",
                timeout=1.5,
            )
            # SMB times out cleanly to "offline" with Retry visible
            assert _wait_until(
                app,
                lambda: jb._card_states[fake_smb_id]["health"] == "offline",
                timeout=1.5,
            )
            assert jb._card_widgets[r_miss["id"]]["badge"].text() == "Missing file"
            assert jb._card_widgets[r_miss["id"]]["retry_btn"].isHidden() is True
            assert jb._card_widgets[fake_smb_id]["badge"].text() == "Offline / unreachable"
            assert jb._card_widgets[fake_smb_id]["retry_btn"].isHidden() is False

            pill_txt = jb.progress_pill.text()
            assert "1 Missing" in pill_txt
            assert "1 Offline" in pill_txt

            # Clicking Retry after share comes back recovers cleanly
            smb_recovered["ok"] = True
            jb._card_widgets[fake_smb_id]["retry_btn"].click()
            assert _wait_until(
                app,
                lambda: jb._card_states[fake_smb_id]["health"] == "ok",
                timeout=1.5,
            )
            assert "Offline" not in jb.progress_pill.text()
        finally:
            store.get_group_items = orig_get_items
    finally:
        win.close()
        app.processEvents()


def test_rapid_load_group_discards_stale_results_and_clean_shutdown(tmp_path: Path) -> None:
    app, win, store, lib = _make_window(tmp_path)
    try:
        jb = win.job_board
        p1 = lib / "job1.png"
        p2 = lib / "job2.png"
        p1.write_bytes(_png_bytes())
        p2.write_bytes(_png_bytes())
        r1 = store.get_or_register_file(p1)
        r2 = store.get_or_register_file(p2)
        g1 = store.create_group("Slow Job 1", kind="job")
        g2 = store.create_group("Fast Job 2", kind="job")
        store.add_file_id_to_group(g1["id"], r1["id"], step_role="design")
        store.add_file_id_to_group(g2["id"], r2["id"], step_role="dai")

        def staged_probe(path_str: str, is_net: bool, cancel_event: threading.Event):
            if "job1" in path_str:
                cancel_event.wait(0.35)
                return "missing", None
            img = QImage(120, 90, QImage.Format.Format_ARGB32)
            img.fill(0xFF4488CC)
            return "ok", img

        jb._probe_fn = staged_probe
        jb.load_group(g1["id"])
        jb.load_group(g2["id"])
        assert _wait_until(app, lambda: r2["id"] in jb._card_states and jb._card_states[r2["id"]]["health"] == "ok")
        time.sleep(0.4)
        app.processEvents()
        # Stale job1 result must NEVER appear inside job2
        assert r1["id"] not in jb._card_states
        assert "1 Dai" in jb.progress_pill.text()

        # Update step role updates progress pill immediately
        jb._on_step_changed(r2["id"], "punch")
        assert "1 Punch" in jb.progress_pill.text()

        # Clean shutdown with an in-flight probe does not hang or raise
        jb.load_group(g1["id"])
        jb.shutdown()
    finally:
        win.close()
        app.processEvents()
