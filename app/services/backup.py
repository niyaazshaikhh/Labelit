"""Dated backup and verified restore with deduplicated content-addressed media pool.

Each image/screenshot is stored ONLY ONCE under `<backup_root>/media_pool/<h2/>/<sha256><ext>`.
Each dated backup folder holds `labelit.sqlite` + `manifest.json` referencing pooled hashes.
Legacy backups that stored files directly in `<backup>/media/` remain readable and restorable.

Retention policy: keep the latest `keep` backups (default 10), PLUS one backup
per calendar day (the latest from that day) for `keep_daily_days` (default 30).
After pruning, unreferenced files in `media_pool/` are garbage-collected safely.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.services.filesystem import compute_sha256

BACKUP_PREFIX = "backup_"
MANIFEST_NAME = "manifest.json"
DB_BACKUP_NAME = "labelit.sqlite"
MEDIA_BACKUP_NAME = "media"
MEDIA_POOL_NAME = "media_pool"
_BACKUP_DATE_RE = re.compile(r"^backup_(\d{4}-\d{2}-\d{2})")


def _copy_sqlite_snapshot(source_db: Path, target_db: Path) -> None:
    target_db.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source_db.as_posix()}?mode=ro", uri=True, timeout=15.0)
    dst = sqlite3.connect(str(target_db))
    try:
        src.backup(dst)
        dst.execute("PRAGMA integrity_check;")
    finally:
        dst.close()
        src.close()


def _verify_sqlite_file(db_path: Path) -> bool:
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check;").fetchone()
            return bool(row and row[0] == "ok")
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _pool_media_dir(media_dir: Path, backup_root: Path) -> list[dict[str, Any]]:
    """Copy each unique media file into `<backup_root>/media_pool/` at most once."""
    entries: list[dict[str, Any]] = []
    pool_root = backup_root / MEDIA_POOL_NAME
    if not media_dir.is_dir():
        return entries
    for src_file in sorted(media_dir.rglob("*")):
        if not src_file.is_file():
            continue
        rel = src_file.relative_to(media_dir).as_posix()
        size = src_file.stat().st_size
        sha = compute_sha256(src_file)
        ext = src_file.suffix.lower()
        pool_rel = f"{MEDIA_POOL_NAME}/{sha[:2]}/{sha}{ext}"
        pool_dst = backup_root / Path(*pool_rel.split("/"))
        if not (pool_dst.is_file() and pool_dst.stat().st_size == size):
            pool_dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = pool_dst.with_name(pool_dst.name + ".partial")
            shutil.copy2(src_file, tmp)
            tmp.replace(pool_dst)
        entries.append(
            {
                "rel_path": rel,
                "pool_relpath": pool_rel,
                "size_bytes": size,
                "sha256": sha,
            }
        )
    return entries


def _resolve_media_source(backup_folder: Path, item: dict[str, Any]) -> Path:
    """Resolve media source from either deduplicated pool or legacy per-backup folder."""
    pool_rel = item.get("pool_relpath")
    if pool_rel:
        # Handle staging folders whose parent is backup_root
        return backup_folder.parent / Path(*pool_rel.split("/"))
    return backup_folder / MEDIA_BACKUP_NAME / Path(*item["rel_path"].split("/"))


def _parse_backup_date(info: dict[str, Any]) -> date | None:
    m = _BACKUP_DATE_RE.match(info["name"])
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            pass
    created = info.get("created_at") or ""
    if len(created) >= 10:
        try:
            return date.fromisoformat(created[:10])
        except ValueError:
            pass
    return None


def verify_backup_dir(backup_folder: Path) -> tuple[bool, str]:
    """Verify a backup directory's manifest, DB integrity, and media hashes."""
    manifest_path = backup_folder / MANIFEST_NAME
    if not manifest_path.is_file():
        return False, "Missing manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"Invalid manifest.json: {exc}"

    db_file = backup_folder / DB_BACKUP_NAME
    if not db_file.is_file():
        return False, "Missing SQLite database snapshot"
    if compute_sha256(db_file) != manifest.get("db_sha256"):
        return False, "Database checksum mismatch"
    if not _verify_sqlite_file(db_file):
        return False, "Database integrity check failed"

    for item in manifest.get("media_files", []):
        target = _resolve_media_source(backup_folder, item)
        if not target.is_file():
            return False, f"Missing media file: {item['rel_path']}"
        if target.stat().st_size != item["size_bytes"]:
            return False, f"Media size mismatch: {item['rel_path']}"
        if compute_sha256(target) != item["sha256"]:
            return False, f"Media checksum mismatch: {item['rel_path']}"
    return True, "Backup verified"


def list_backups(backup_root: Path) -> list[dict[str, Any]]:
    if not backup_root.is_dir():
        return []
    results: list[dict[str, Any]] = []
    for child in backup_root.iterdir():
        if not child.is_dir() or not child.name.startswith(BACKUP_PREFIX):
            continue
        manifest_path = child / MANIFEST_NAME
        info: dict[str, Any] = {
            "name": child.name,
            "path": child,
            "created_at": "",
            "db_size_bytes": 0,
            "media_count": 0,
            "valid": False,
        }
        if manifest_path.is_file():
            try:
                m = json.loads(manifest_path.read_text(encoding="utf-8"))
                info["created_at"] = m.get("created_at", "")
                info["db_size_bytes"] = m.get("db_size_bytes", 0)
                info["media_count"] = len(m.get("media_files", []))
                info["valid"] = True
            except (OSError, json.JSONDecodeError):
                pass
        results.append(info)
    results.sort(key=lambda r: r["name"], reverse=True)
    return results


def gc_unreferenced_media(backup_root: Path) -> int:
    """Remove files in `media_pool/` no longer referenced by any remaining backup manifest."""
    pool_root = backup_root / MEDIA_POOL_NAME
    if not pool_root.is_dir():
        return 0
    referenced: set[str] = set()
    for info in list_backups(backup_root):
        manifest_path = info["path"] / MANIFEST_NAME
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            # Be conservative: if any manifest is unreadable, skip GC
            return 0
        for item in manifest.get("media_files", []):
            pool_rel = item.get("pool_relpath")
            if pool_rel:
                referenced.add(pool_rel.replace("\\", "/"))

    removed = 0
    for f in list(pool_root.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(backup_root).as_posix()
        if rel not in referenced:
            try:
                f.unlink()
                removed += 1
            except OSError:
                continue
    # Clean empty bucket dirs
    for d in sorted(pool_root.rglob("*"), reverse=True):
        if d.is_dir():
            try:
                d.rmdir()
            except OSError:
                pass
    return removed


def prune_old_backups(
    backup_root: Path,
    keep: int = 10,
    keep_daily_days: int = 30,
    *,
    today: date | None = None,
) -> list[Path]:
    """Apply tiered retention: keep latest `keep` backups, plus 1 per day for `keep_daily_days`."""
    keep = max(1, int(keep))
    keep_daily_days = max(0, int(keep_daily_days))
    existing = list_backups(backup_root)
    if not existing:
        return []

    keep_names: set[str] = {item["name"] for item in existing[:keep]}

    if keep_daily_days > 0:
        ref_date = today or _parse_backup_date(existing[0]) or date.today()
        cutoff = ref_date - timedelta(days=keep_daily_days - 1)
        kept_days: set[date] = set()
        for item in existing:
            bdate = _parse_backup_date(item)
            if bdate is None or bdate < cutoff or bdate > ref_date:
                continue
            if bdate not in kept_days:
                kept_days.add(bdate)
                keep_names.add(item["name"])

    removed: list[Path] = []
    for item in existing:
        if item["name"] in keep_names:
            continue
        path: Path = item["path"]
        try:
            shutil.rmtree(path)
            removed.append(path)
        except OSError:
            continue

    if removed:
        gc_unreferenced_media(backup_root)
    return removed


def create_backup(
    source_db: Path,
    media_dir: Path,
    backup_root: Path,
    *,
    keep: int = 10,
    keep_daily_days: int = 30,
    label_suffix: str = "",
    timestamp_override: datetime | None = None,
) -> Path:
    """Create a dated, verified backup using deduplicated `media_pool/` storage."""
    if not source_db.is_file():
        raise FileNotFoundError(f"Live database not found: {source_db}")
    backup_root.mkdir(parents=True, exist_ok=True)
    now_dt = timestamp_override or datetime.now()
    timestamp = now_dt.strftime("%Y-%m-%d_%H%M%S")
    suffix = f"_{label_suffix}" if label_suffix else ""
    base_name = f"{BACKUP_PREFIX}{timestamp}{suffix}"
    target_dir = backup_root / base_name
    counter = 1
    while target_dir.exists() or target_dir.with_suffix(".partial").exists():
        target_dir = backup_root / f"{base_name}_{counter:02d}"
        counter += 1

    staging = target_dir.with_name(target_dir.name + ".partial")
    staging.mkdir(parents=True, exist_ok=False)
    try:
        db_target = staging / DB_BACKUP_NAME
        _copy_sqlite_snapshot(source_db, db_target)
        media_entries = _pool_media_dir(media_dir, backup_root)
        manifest = {
            "schema": 2,
            "dedup_media": True,
            "created_at": now_dt.isoformat(timespec="seconds"),
            "db_file": DB_BACKUP_NAME,
            "db_size_bytes": db_target.stat().st_size,
            "db_sha256": compute_sha256(db_target),
            "media_files": media_entries,
        }
        (staging / MANIFEST_NAME).write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        ok, msg = verify_backup_dir(staging)
        if not ok:
            raise RuntimeError(f"Backup verification failed: {msg}")
        staging.replace(target_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    prune_old_backups(backup_root, keep=keep, keep_daily_days=keep_daily_days)
    return target_dir


def restore_backup(backup_folder: Path, live_db: Path, live_media_dir: Path) -> None:
    """Verify backup (deduped pool OR legacy) and restore DB + media folder atomically."""
    ok, msg = verify_backup_dir(backup_folder)
    if not ok:
        raise RuntimeError(f"Cannot restore invalid backup: {msg}")

    manifest = json.loads((backup_folder / MANIFEST_NAME).read_text(encoding="utf-8"))

    live_db.parent.mkdir(parents=True, exist_ok=True)
    for sidecar in (live_db.with_name(live_db.name + "-wal"), live_db.with_name(live_db.name + "-shm")):
        if sidecar.exists():
            sidecar.unlink()

    tmp_db = live_db.with_suffix(".sqlite.restore_tmp")
    shutil.copy2(backup_folder / DB_BACKUP_NAME, tmp_db)
    if not _verify_sqlite_file(tmp_db):
        tmp_db.unlink(missing_ok=True)
        raise RuntimeError("Restored database failed integrity check")
    tmp_db.replace(live_db)

    staging_media = live_media_dir.with_name(live_media_dir.name + "_restore_tmp")
    if staging_media.exists():
        shutil.rmtree(staging_media)
    staging_media.mkdir(parents=True, exist_ok=True)

    for item in manifest.get("media_files", []):
        src = _resolve_media_source(backup_folder, item)
        dst = staging_media / Path(*item["rel_path"].split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    if live_media_dir.exists():
        old_media = live_media_dir.with_name(live_media_dir.name + "_old_tmp")
        if old_media.exists():
            shutil.rmtree(old_media)
        live_media_dir.replace(old_media)
        staging_media.replace(live_media_dir)
        shutil.rmtree(old_media, ignore_errors=True)
    else:
        staging_media.replace(live_media_dir)
