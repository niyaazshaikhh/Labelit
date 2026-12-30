"""IL Phase 3 tests: InspectorPane non-blocking SMB previews, async size sum, multi-select guard & shutdown."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.config import ensure_data_layout
from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.inspector_pane import InspectorPane


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _tiny_png_bytes() -> bytes:
    img = QImage(16, 16, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0078D4"))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def _wait_until(cond, timeout: float = 3.0) -> bool:
    app = _app()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(cond())


def _make_pane(tmp_path: Path) -> tuple[InspectorPane, DataStore, Path]:
    _app()
    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], tmp_path)
    thumbs = ThumbnailService(data_paths["cache_dir"])
    pane = InspectorPane(store, thumbs, media_dir=data_paths["media_dir"])
    sample = tmp_path / "local.png"
    sample.write_bytes(_tiny_png_bytes())
    return pane, store, sample


def test_multi_select_async_smb_size_and_stale_gen_discard(tmp_path: Path) -> None:
    pane, store, f1 = _make_pane(tmp_path)
    try:
        pane._net_roots = {"w:\\"}
        f2 = tmp_path / "local2.bin"
        f2.write_bytes(b"x" * 2048)
        smb_offline = Path(r"W:\offline\missing.cdr")

        # Mocked network path should not be stat()'d synchronously on the UI thread
        t0 = time.monotonic()
        with patch.object(Path, "stat", side_effect=OSError("should not stat sync")) as mock_stat:
            pane.show_selection([f1, smb_offline])
            elapsed = time.monotonic() - t0
            assert elapsed < 0.25
            assert pane.multi_meta.text() == "Calculating total size…"
            assert mock_stat.call_count == 0
        # Wait for the worker result outside the mock patch so local file stat succeeds normally
        assert _wait_until(lambda: "Total size:" in pane.multi_meta.text())
        assert "offline/skipped" in pane.multi_meta.text().lower()
        assert "1 offline/skipped" in pane.multi_meta.text().lower()
        assert "3 files" not in pane.multi_meta.toolTip()
        assert "2 files selected" in pane.multi_meta.toolTip()

        # Verify stale _multi_gen result is discarded cleanly after rapid selection change
        pane.show_selection([f1, f2])
        assert _wait_until(lambda: pane.multi_meta.text().startswith("Total size:") and "skipped" not in pane.multi_meta.text())
        cur_text = pane.multi_meta.text()
        stale_gen = pane._multi_gen - 1
        pane._on_multi_size_ready(stale_gen, 999999999, 1, 5, True)
        assert pane.multi_meta.text() == cur_text
    finally:
        pane.shutdown()
        pane.thumbnails.shutdown()
        store.close()


def test_offline_and_timeout_smb_single_file_retry_no_sync_relink(tmp_path: Path) -> None:
    pane, store, local_sample = _make_pane(tmp_path)
    try:
        pane._net_roots = {"w:\\"}
        smb_path = Path(r"W:\share\design.png")

        # 1. Unreachable SMB path shows offline state + Retry button without calling find_moved_matches()
        with patch.object(store, "find_moved_matches", side_effect=AssertionError("must not call sync relink")):
            pane.show_selection([smb_path])
            assert pane.preview_retry_btn.isHidden() is True
            assert _wait_until(lambda: pane.preview_retry_btn.isHidden() is False)
            assert "offline / unreachable network path" in pane.preview_label.text().lower()
            assert "offline / unreachable network path" in pane.preview_hint_label.text().lower()

        # 2. Timed-out SMB probe triggers offline state cleanly
        pane._preview_net_timeout_ms = 80
        gate = threading.Event()
        orig_is_file = Path.is_file

        def slow_is_file(self_p: Path) -> bool:
            if str(self_p).lower().startswith("w:\\"):
                gate.wait(2.0)
                return False
            return orig_is_file(self_p)

        with patch.object(Path, "is_file", slow_is_file):
            pane.show_selection([smb_path])
            assert _wait_until(lambda: "timed out" in pane.preview_hint_label.text().lower(), timeout=2.0)
            assert pane.preview_retry_btn.isHidden() is False
        gate.set()

        # 3. Clicking Retry when path recovers loads preview cleanly & hides Retry button
        pane._preview_net_timeout_ms = 4000
        png_data = _tiny_png_bytes()

        def recovered_is_file(self_p: Path) -> bool:
            if str(self_p).lower().startswith("w:\\"):
                return True
            return orig_is_file(self_p)

        with (
            patch.object(Path, "is_file", recovered_is_file),
            patch("app.ui.inspector_pane.load_or_generate_thumbnail", return_value=("PNG", png_data)),
            patch.object(store, "find_moved_matches", return_value=[]),
            patch.object(
                store,
                "get_or_register_file",
                return_value={
                    "id": "net-id-1",
                    "name": "design.png",
                    "rel_path": str(smb_path),
                    "path_kind": "external_abs",
                    "size_bytes": len(png_data),
                    "status": "unlabeled",
                    "cdr_format": "PNG",
                },
            ),
            patch.object(store, "get_file_record", return_value={"id": "net-id-1", "cdr_format": "PNG"}),
        ):
            pane.preview_retry_btn.click()
            assert _wait_until(
                lambda: pane._current_file_id == "net-id-1" and pane.preview_retry_btn.isHidden() is True
            )
            assert not pane.preview_label.full_pixmap().isNull()

        # Sanity: switching back to local file works cleanly too
        pane.show_selection([local_sample])
        assert pane._current_path == local_sample
        assert pane.preview_retry_btn.isHidden() is True
    finally:
        pane.shutdown()
        pane.thumbnails.shutdown()
        store.close()


def test_multi_page_empty_apply_guard(tmp_path: Path) -> None:
    pane, store, f1 = _make_pane(tmp_path)
    msgs: list[str] = []
    pane.status_message.connect(msgs.append)
    try:
        f2 = tmp_path / "local2.png"
        f2.write_bytes(_tiny_png_bytes() + b"x")
        pane.show_selection([f1, f2])
        assert pane.stack.currentIndex() == 1

        # Clicking Apply with zero checkboxes ticked shows inline hint instead of modal popup / silent no-op
        pane.apply_multi_btn.click()
        assert pane.multi_status_label.isHidden() is False
        assert "choose at least one field" in pane.multi_status_label.text().lower()
        assert any("choose at least one field" in m.lower() for m in msgs)

        # Ticking any field hides the warning immediately
        pane.m_brand_chk.setChecked(True)
        assert pane.multi_status_label.isHidden() is True
    finally:
        pane.shutdown()
        pane.thumbnails.shutdown()
        store.close()


def test_shutdown_cancels_inflight_workers_cleanly(tmp_path: Path) -> None:
    pane, store, _f1 = _make_pane(tmp_path)
    release = threading.Event()
    try:
        pane._net_roots = {"w:\\"}
        orig_is_file = Path.is_file

        def blocked_is_file(self_p: Path) -> bool:
            if str(self_p).lower().startswith("w:\\"):
                release.wait(0.25)
                return False
            return orig_is_file(self_p)

        with patch.object(Path, "is_file", blocked_is_file):
            pane.show_selection([Path(r"W:\slow\a.cdr"), Path(r"W:\slow\b.cdr")])
            pane.shutdown()
            assert pane._shutting_down is True
            assert pane._multi_cancel.is_set() is True
            assert pane._preview_cancel.is_set() is True
            assert pane._multi_timeout_timer.isActive() is False
            assert pane._preview_timeout_timer.isActive() is False
            release.set()
            # Late callback after shutdown must be ignored cleanly
            pane._on_multi_size_ready(pane._multi_gen, 1234, 1, 1, True)
            pane._on_preview_probe_ready(pane._preview_gen, r"W:\slow\a.cdr", False, "late", None, None)
    finally:
        release.set()
        pane.thumbnails.shutdown()
        store.close()
