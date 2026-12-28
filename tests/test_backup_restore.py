"""Tests for dated DB + media backup, verification, retention, and full restore."""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path

from app.config import DEFAULT_BACKUP_DIR, AppConfig
from app.db.store import DataStore
from app.services.backup import (
    create_backup,
    list_backups,
    prune_old_backups,
    restore_backup,
    verify_backup_dir,
)
from app.services.filesystem import compute_sha256


def test_default_backup_dir_is_outside_git_project() -> None:
    repo_folder = Path(__file__).resolve().parents[1]
    default_bk = Path(DEFAULT_BACKUP_DIR)
    assert not default_bk.resolve().is_relative_to(repo_folder.resolve())


def test_tiered_retention_latest_10_plus_daily_for_30_days(tmp_path: Path) -> None:
    live_db = tmp_path / "labelit.sqlite"
    live_media = tmp_path / "media"
    live_media.mkdir()
    store = DataStore(live_db, tmp_path)
    store.checkpoint()
    store.close()

    backup_root = tmp_path / "backups"
    base_day = datetime(2026, 12, 28, 20, 0, 0)

    # Create 12 backups on today -> 10 kept by "latest 10" rule
    for i in range(12):
        ts = base_day - timedelta(minutes=i * 10)
        create_backup(live_db, live_media, backup_root, keep=10, keep_daily_days=30, timestamp_override=ts)

    # Day -5: create 2 backups -> only the latest of day -5 should remain
    d5_old = base_day - timedelta(days=5, hours=3)
    d5_new = base_day - timedelta(days=5, hours=1)
    b_d5_old = create_backup(live_db, live_media, backup_root, keep=10, keep_daily_days=30, timestamp_override=d5_old)
    b_d5_new = create_backup(live_db, live_media, backup_root, keep=10, keep_daily_days=30, timestamp_override=d5_new)

    # Day -29: within 30-day window -> kept
    d29 = base_day - timedelta(days=29)
    b_d29 = create_backup(live_db, live_media, backup_root, keep=10, keep_daily_days=30, timestamp_override=d29)

    # Day -35: outside 30-day window and not in latest 10 -> deleted
    d35 = base_day - timedelta(days=35)
    b_d35 = create_backup(live_db, live_media, backup_root, keep=10, keep_daily_days=30, timestamp_override=d35)

    prune_old_backups(backup_root, keep=10, keep_daily_days=30, today=base_day.date())
    names = {r["name"] for r in list_backups(backup_root)}

    # 10 newest from today + 1 from day -5 + 1 from day -29 = 12 total
    assert len(names) == 12
    assert b_d5_new.name in names
    assert b_d5_old.name not in names
    assert b_d29.name in names
    assert b_d35.name not in names


def test_legacy_backup_dir_migrates_to_new_default(tmp_path: Path) -> None:
    for old_dir in (
        r"D:\Labelit-Backups-Legacy",
        r"D:\Labelit-Backups-Legacy-2",
    ):
        cfg = AppConfig(backup_dir=old_dir)
        cfg.save(tmp_path)
        loaded = AppConfig.load(tmp_path)
        assert loaded.backup_dir == DEFAULT_BACKUP_DIR


def test_backup_verify_prune_and_full_restore(tmp_path: Path) -> None:
    lib_root = tmp_path / "Library"
    lib_root.mkdir()
    sample_cdr = lib_root / "demo.cdr"
    sample_cdr.write_bytes(b"demo-cdr-data")

    live_db = tmp_path / "local" / "db" / "labelit.sqlite"
    live_media = tmp_path / "local" / "media"
    (live_media / "2026").mkdir(parents=True)
    img1 = live_media / "2026" / "shot1.png"
    img1.write_bytes(b"\x89PNG\r\n\x1a\nsynthetic-image-1")
    img1_hash = compute_sha256(img1)

    store = DataStore(live_db, lib_root)
    rec = store.get_or_register_file(sample_cdr)
    store.save_file_labels(
        rec["id"],
        status="in_progress",
        client_brand="Backup Test Brand",
        note="Must survive full restore.",
    )
    store.add_element_type("binding margin")
    store.checkpoint()

    backup_root = tmp_path / "x_drive_backups"
    b1 = create_backup(live_db, live_media, backup_root, keep=2, label_suffix="test")
    b2 = create_backup(live_db, live_media, backup_root, keep=2, label_suffix="test")
    b3 = create_backup(live_db, live_media, backup_root, keep=2, label_suffix="test")

    # Retention keeps only 2 newest backups
    remaining = list_backups(backup_root)
    assert len(remaining) == 2
    assert {r["path"] for r in remaining} == {b2, b3}
    assert not b1.exists()

    ok, msg = verify_backup_dir(b3)
    assert ok, msg

    # Tamper detection on a copy of the backup (now stored in shared media_pool/)
    tampered_root = tmp_path / "tampered_backups"
    shutil.copytree(backup_root, tampered_root)
    tampered_b3 = tampered_root / b3.name
    pool_files = list((tampered_root / "media_pool").rglob("*.png"))
    assert len(pool_files) == 1  # deduplicated: stored ONLY ONCE across b1/b2/b3!
    pool_files[0].write_bytes(b"corrupted")
    bad_ok, bad_msg = verify_backup_dir(tampered_b3)
    assert not bad_ok
    assert "checksum" in bad_msg.lower() or "size" in bad_msg.lower()

    # Destroy live DB & media, then restore from b3
    store.close()
    live_db.unlink()
    shutil.rmtree(live_media)
    assert not live_db.exists()
    assert not live_media.exists()

    restore_backup(b3, live_db, live_media)

    assert live_db.is_file()
    restored_img = live_media / "2026" / "shot1.png"
    assert restored_img.is_file()
    assert compute_sha256(restored_img) == img1_hash

    restored_store = DataStore(live_db, lib_root)
    loaded = restored_store.get_file_by_path(sample_cdr)
    assert loaded is not None
    assert loaded["status"] == "in_progress"
    assert loaded["client_brand"] == "Backup Test Brand"
    assert loaded["note"] == "Must survive full restore."
    assert "binding margin" in [r["name"] for r in restored_store.list_element_types()]
    restored_store.close()


def test_pasted_workspace_screenshot_backed_up_once_and_gc_safe(tmp_path: Path) -> None:
    live_db = tmp_path / "local" / "db" / "labelit.sqlite"
    live_media = tmp_path / "local" / "media"
    backup_root = tmp_path / "backups"

    store = DataStore(live_db, tmp_path)
    ws_shot = store.add_workspace_screenshot(
        live_media, b"\x89PNG\r\n\x1a\nshot-payload-unique", title="Shot 1", note="Check corners"
    )
    store.checkpoint()

    # Take 3 dated backups on the same day (keep_daily_days=0 tests pruning b1 + GC)
    b1 = create_backup(live_db, live_media, backup_root, keep=2, keep_daily_days=0, timestamp_override=datetime(2026, 12, 22, 10, 0, 0))
    b2 = create_backup(live_db, live_media, backup_root, keep=2, keep_daily_days=0, timestamp_override=datetime(2026, 12, 22, 11, 0, 0))
    b3 = create_backup(live_db, live_media, backup_root, keep=2, keep_daily_days=0, timestamp_override=datetime(2026, 12, 22, 12, 0, 0))

    assert not b1.exists()
    assert b2.exists() and b3.exists()
    pool_pngs = list((backup_root / "media_pool").rglob("*.png"))
    assert len(pool_pngs) == 1  # shared across b2 and b3, NOT copied per backup!

    # Delete live DB + media and restore from b3 -> screenshot comes back intact!
    store.close()
    live_db.unlink()
    shutil.rmtree(live_media)
    restore_backup(b3, live_db, live_media)

    restored = DataStore(live_db, tmp_path)
    rec = restored.get_workspace_screenshot(ws_shot["item_id"])
    assert rec is not None and rec["note"] == "Check corners"
    restored_png = live_media / Path(*rec["image_relpath"].split("/"))
    assert restored_png.is_file()
    assert restored_png.read_bytes() == b"\x89PNG\r\n\x1a\nshot-payload-unique"
    restored.close()
