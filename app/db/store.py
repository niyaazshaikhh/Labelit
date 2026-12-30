"""SQLite data store with portable relative paths, autosave, and element types."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.db.mentions import extract_ref_ids, note_plain_display
from app.services.filesystem import compute_sha256, resolve_stored_path, to_stored_path

SCHEMA_VERSION = "2"

DEFAULT_ELEMENT_TYPES = (
    "logo",
    "brand name",
    "price",
    "size",
    "barcode",
    "body text",
    "safe margin",
    "emboss area",
    "foil area",
)

VALID_STATUSES = ("unlabeled", "in_progress", "done")
VALID_LINK_TYPES = (
    "same_job",
    "same_brand_set",
    "revision_of",
    "dai_punch_sheet_of",
    "approved_version_of",
    "inspired_by",
    "custom",
)
LINK_TYPE_LABELS = {
    "same_job": "Same job",
    "same_brand_set": "Same brand / set",
    "revision_of": "Revision of",
    "dai_punch_sheet_of": "Dai / Punch / Sheet of",
    "approved_version_of": "Approved version of",
    "inspired_by": "Inspired by",
    "custom": "Custom",
}
JOB_STEP_ROLES = (
    ("", "Unassigned"),
    ("design", "Design"),
    ("dai", "Dai"),
    ("punch", "Punch"),
    ("sheet", "Sheet"),
    ("confirmed", "Confirmed"),
)
JOB_STEP_LABEL_MAP = dict(JOB_STEP_ROLES)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DataStore:
    """Single-connection local SQLite store (WAL mode, foreign keys ON)."""

    def __init__(self, db_path: Path, library_root: str | Path):
        self.db_path = Path(db_path)
        self.library_root = str(library_root)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode = WAL;")
            self.conn.execute("PRAGMA synchronous = NORMAL;")
            self.conn.execute("PRAGMA foreign_keys = ON;")
            self._init_schema()
        except Exception:
            try:
                self.conn.close()
            except Exception:
                pass
            raise

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        cols = {row[1] for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _init_schema(self) -> None:
        schema_sql = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        self.conn.executescript(schema_sql)
        # Idempotent migrations for Phase 1 databases
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_files_size ON files(size_bytes)")
        self._ensure_column("groups", "kind", "TEXT NOT NULL DEFAULT 'group'")
        self._ensure_column("groups", "client_brand", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("groups", "note", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("groups", "status", "TEXT NOT NULL DEFAULT 'in_progress'")
        self._ensure_column("files", "status_manual", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("group_items", "step_role", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("group_items", "sort_order", "INTEGER NOT NULL DEFAULT 0")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS note_mentions ("
            "source_file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE, "
            "target_file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE, "
            "created_at TEXT NOT NULL, "
            "PRIMARY KEY (source_file_id, target_file_id))"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_note_mentions_target ON note_mentions(target_file_id)"
        )
        self._ensure_workspaces_schema()
        self._ensure_workspace_screenshots_table()
        self._ensure_image_marks_tables()
        self._ensure_label_schema_tables()
        self._ensure_exports_tables()
        self._ensure_workflows_tables()
        # FTS5 full-text index (gracefully skipped if SQLite lacks FTS5)
        self._fts_enabled = False
        need_fts_rebuild = False
        try:
            fts_cols = {
                row[1] for row in self.conn.execute("PRAGMA table_info(search_fts)").fetchall()
            }
            if fts_cols and "custom_text" not in fts_cols:
                self.conn.execute("DROP TABLE search_fts")
                need_fts_rebuild = True
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5("
                "file_id UNINDEXED, name, rel_path, client_brand, product, "
                "design_type, production_type, approval_status, tags, note, groups_text, custom_text)"
            )
            self._fts_enabled = True
        except sqlite3.OperationalError:
            self._fts_enabled = False

        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO app_meta(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("schema_version", SCHEMA_VERSION, now),
        )
        self.conn.execute(
            "INSERT INTO app_meta(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("library_root", self.library_root, now),
        )
        # Seed default element_types only when the table is empty
        count = self.conn.execute("SELECT COUNT(*) FROM element_types").fetchone()[0]
        if count == 0:
            for idx, name in enumerate(DEFAULT_ELEMENT_TYPES):
                self.conn.execute(
                    "INSERT OR IGNORE INTO element_types(name, sort_order, is_active, created_at) "
                    "VALUES (?, ?, 1, ?)",
                    (name, idx, now),
                )
        self.conn.commit()
        if self._fts_enabled:
            fts_count = self.conn.execute("SELECT COUNT(*) FROM search_fts").fetchone()[0]
            file_count = self.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            if need_fts_rebuild or (fts_count == 0 and file_count > 0):
                self.rebuild_search_index()

    def set_library_root(self, library_root: str | Path) -> None:
        self.library_root = str(library_root)
        self.set_meta("library_root", self.library_root)

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO app_meta(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, utc_now_iso()),
        )
        self.conn.commit()

    def checkpoint(self) -> None:
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except sqlite3.Error:
            pass

    def close(self) -> None:
        self.checkpoint()
        self.conn.close()

    # ------------------------------------------------------------------
    # Files & Labels
    # ------------------------------------------------------------------

    def get_or_register_file(
        self,
        file_path: str | Path,
        *,
        compute_hash: bool = False,
        cdr_format: str | None = None,
    ) -> dict[str, Any]:
        """Return DB record for file_path, registering it read-only if new."""
        abs_path = Path(file_path)
        path_kind, stored_path = to_stored_path(abs_path, self.library_root)
        row = self.conn.execute(
            "SELECT * FROM files WHERE path_kind = ? AND rel_path = ?",
            (path_kind, stored_path),
        ).fetchone()

        now = utc_now_iso()
        stat_ok = abs_path.is_file()
        size_bytes = abs_path.stat().st_size if stat_ok else 0
        mtime_ns = abs_path.stat().st_mtime_ns if stat_ok else 0

        if row is None:
            file_id = str(uuid.uuid4())
            sha = None
            if compute_hash and stat_ok:
                try:
                    sha = compute_sha256(abs_path)
                except OSError as exc:
                    import logging

                    logging.getLogger(__name__).warning("Deferred hash for locked/unreadable file %s: %s", abs_path, exc)
            self.conn.execute(
                "INSERT INTO files("
                "id, path_kind, rel_path, name, ext, size_bytes, mtime_ns, sha256, "
                "cdr_format, status, missing, last_seen_at, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unlabeled', ?, ?, ?, ?)",
                (
                    file_id,
                    path_kind,
                    stored_path,
                    abs_path.name,
                    abs_path.suffix.lower(),
                    size_bytes,
                    mtime_ns,
                    sha,
                    cdr_format,
                    0 if stat_ok else 1,
                    now,
                    now,
                    now,
                ),
            )
            self.conn.execute(
                "INSERT INTO file_labels(file_id, updated_at) VALUES (?, ?)",
                (file_id, now),
            )
            self.conn.commit()
        else:
            file_id = row["id"]
            updates: dict[str, Any] = {"last_seen_at": now}
            if stat_ok:
                updates["size_bytes"] = size_bytes
                updates["mtime_ns"] = mtime_ns
                updates["missing"] = 0
                if compute_hash and (not row["sha256"] or row["mtime_ns"] != mtime_ns or row["size_bytes"] != size_bytes):
                    try:
                        updates["sha256"] = compute_sha256(abs_path)
                    except OSError as exc:
                        import logging

                        logging.getLogger(__name__).warning(
                            "Deferred re-hash for locked/unreadable file %s: %s", abs_path, exc
                        )
            if cdr_format and cdr_format != row["cdr_format"]:
                updates["cdr_format"] = cdr_format
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            self.conn.execute(
                f"UPDATE files SET {set_clause} WHERE id = ?",
                (*updates.values(), file_id),
            )
            self.conn.commit()

        return self.get_file_record(file_id)  # type: ignore[return-value]

    def get_file_record(self, file_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT f.*, l.client_brand, l.product, l.design_type, l.production_type, "
            "l.approval_status, l.style_tags_raw, l.note, l.custom_fields_json, "
            "l.updated_at AS label_updated_at "
            "FROM files f LEFT JOIN file_labels l ON l.file_id = f.id "
            "WHERE f.id = ?",
            (file_id,),
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["resolved_path"] = str(
            resolve_stored_path(data["path_kind"], data["rel_path"], self.library_root)
        )
        try:
            data["custom_fields"] = json.loads(data.get("custom_fields_json") or "{}")
        except json.JSONDecodeError:
            data["custom_fields"] = {}
        return data

    def get_file_by_path(self, file_path: str | Path) -> dict[str, Any] | None:
        path_kind, stored_path = to_stored_path(file_path, self.library_root)
        row = self.conn.execute(
            "SELECT id FROM files WHERE path_kind = ? AND rel_path = ?",
            (path_kind, stored_path),
        ).fetchone()
        return self.get_file_record(row["id"]) if row else None

    def get_statuses_for_paths(self, file_paths: list[Path]) -> dict[str, str]:
        """Batch lookup of status ('unlabeled'|'in_progress'|'done') keyed by abs path string.

        Queries in chunks so folders with >999 files never hit SQLite parameter limits.
        """
        if not file_paths:
            return {}
        rel_map: dict[str, str] = {}
        stored_values: list[str] = []
        for p in file_paths:
            kind, stored = to_stored_path(p, self.library_root)
            rel_map[f"{kind}:{stored}"] = str(p)
            stored_values.append(stored)

        out: dict[str, str] = {}
        chunk_size = 450
        for i in range(0, len(stored_values), chunk_size):
            batch = stored_values[i : i + chunk_size]
            placeholders = ",".join("?" for _ in batch)
            rows = self.conn.execute(
                f"SELECT path_kind, rel_path, status FROM files WHERE rel_path IN ({placeholders})",
                batch,
            ).fetchall()
            for row in rows:
                key = f"{row['path_kind']}:{row['rel_path']}"
                if key in rel_map:
                    out[rel_map[key]] = row["status"]
        return out

    def save_file_labels(
        self,
        file_id: str,
        *,
        status: str | None = None,
        status_is_manual: bool = True,
        client_brand: str = "",
        product: str = "",
        design_type: str = "",
        production_type: str = "",
        approval_status: str = "",
        style_tags_raw: str = "",
        note: str = "",
        custom_fields: dict[str, Any] | None = None,
    ) -> str:
        """Persist file label fields and optional status. Returns saved timestamp."""
        now = utc_now_iso()
        if status is not None:
            if status not in VALID_STATUSES:
                raise ValueError(f"Invalid status: {status}")
            self.conn.execute(
                "UPDATE files SET status = ?, status_manual = ?, updated_at = ? WHERE id = ?",
                (status, 1 if status_is_manual else 0, now, file_id),
            )
        custom_json = json.dumps(custom_fields or {}, ensure_ascii=False)
        self.conn.execute(
            "INSERT INTO file_labels("
            "file_id, client_brand, product, design_type, production_type, "
            "approval_status, style_tags_raw, note, custom_fields_json, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(file_id) DO UPDATE SET "
            "client_brand=excluded.client_brand, "
            "product=excluded.product, "
            "design_type=excluded.design_type, "
            "production_type=excluded.production_type, "
            "approval_status=excluded.approval_status, "
            "style_tags_raw=excluded.style_tags_raw, "
            "note=excluded.note, "
            "custom_fields_json=excluded.custom_fields_json, "
            "updated_at=excluded.updated_at",
            (
                file_id,
                client_brand.strip(),
                product.strip(),
                design_type.strip(),
                production_type.strip(),
                approval_status.strip(),
                style_tags_raw.strip(),
                note,
                custom_json,
                now,
            ),
        )
        self._sync_file_tags_internal(file_id, style_tags_raw)
        self._sync_note_mentions_internal(file_id, note)
        self.conn.commit()
        # Ensure labeled files have a SHA-256 recorded for rename/move recovery
        row = self.conn.execute(
            "SELECT path_kind, rel_path, size_bytes, mtime_ns, sha256 FROM files WHERE id = ?",
            (file_id,),
        ).fetchone()
        if row is not None:
            resolved = resolve_stored_path(row["path_kind"], row["rel_path"], self.library_root)
            if resolved.is_file():
                st = resolved.stat()
                if st.st_size <= 250 * 1024 * 1024 and (
                    not row["sha256"] or row["size_bytes"] != st.st_size or row["mtime_ns"] != st.st_mtime_ns
                ):
                    try:
                        sha = compute_sha256(resolved)
                        self.conn.execute(
                            "UPDATE files SET sha256 = ?, size_bytes = ?, mtime_ns = ?, missing = 0 WHERE id = ?",
                            (sha, st.st_size, st.st_mtime_ns, file_id),
                        )
                        self.conn.commit()
                    except OSError:
                        pass
        self._update_fts_for_file(file_id)
        return now

    def find_moved_matches(
        self, file_path: str | Path, *, max_hash_bytes: int = 250 * 1024 * 1024
    ) -> list[dict[str, Any]]:
        """Look for missing tracked files with the same size and SHA-256 hash.

        Fast path: only hashes `file_path` if at least one missing DB record
        shares the exact byte size and already has a stored SHA-256.
        """
        target = Path(file_path)
        if not target.is_file():
            return []
        try:
            st = target.stat()
        except OSError:
            return []
        if st.st_size <= 0 or st.st_size > max_hash_bytes:
            return []

        rows = self.conn.execute(
            "SELECT f.id, f.path_kind, f.rel_path, f.sha256 "
            "FROM files f WHERE f.size_bytes = ? AND f.sha256 IS NOT NULL",
            (st.st_size,),
        ).fetchall()
        if not rows:
            return []

        candidates = []
        for r in rows:
            old_path = resolve_stored_path(r["path_kind"], r["rel_path"], self.library_root)
            if not old_path.exists():
                candidates.append(r)
        if not candidates:
            return []

        try:
            target_hash = compute_sha256(target)
        except OSError:
            return []

        matches: list[dict[str, Any]] = []
        for r in candidates:
            if r["sha256"] == target_hash:
                rec = self.get_file_record(r["id"])
                if rec is not None:
                    matches.append(rec)
        # Prefer records that actually have user labels/status first
        matches.sort(
            key=lambda m: (
                m.get("status") == "unlabeled"
                and not (m.get("client_brand") or m.get("note") or m.get("style_tags_raw")),
                m.get("updated_at") or "",
            )
        )
        return matches

    def relink_file_path(self, file_id: str, new_path: str | Path) -> dict[str, Any]:
        """Update an existing tracked record to point at a moved/renamed file."""
        target = Path(new_path)
        path_kind, stored_path = to_stored_path(target, self.library_root)
        st = target.stat()
        now = utc_now_iso()
        self.conn.execute(
            "UPDATE files SET path_kind = ?, rel_path = ?, name = ?, ext = ?, "
            "size_bytes = ?, mtime_ns = ?, missing = 0, last_seen_at = ?, updated_at = ? "
            "WHERE id = ?",
            (
                path_kind,
                stored_path,
                target.name,
                target.suffix.lower(),
                st.st_size,
                st.st_mtime_ns,
                now,
                now,
                file_id,
            ),
        )
        self.conn.commit()
        self._update_fts_for_file(file_id)
        return self.get_file_record(file_id)  # type: ignore[return-value]

    def set_cdr_format(self, file_id: str, cdr_format: str) -> None:
        self.conn.execute(
            "UPDATE files SET cdr_format = ?, updated_at = ? WHERE id = ?",
            (cdr_format, utc_now_iso(), file_id),
        )
        self.conn.commit()

    def count_files(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])

    # ------------------------------------------------------------------
    # Editable element_types list
    # ------------------------------------------------------------------

    def list_element_types(self, active_only: bool = True) -> list[dict[str, Any]]:
        if active_only:
            rows = self.conn.execute(
                "SELECT * FROM element_types WHERE is_active = 1 ORDER BY sort_order, name COLLATE NOCASE"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM element_types ORDER BY sort_order, name COLLATE NOCASE"
            ).fetchall()
        return [dict(r) for r in rows]

    def add_element_type(self, name: str) -> dict[str, Any]:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Element type name cannot be empty.")
        existing = self.conn.execute(
            "SELECT * FROM element_types WHERE name = ? COLLATE NOCASE", (cleaned,)
        ).fetchone()
        if existing:
            self.conn.execute(
                "UPDATE element_types SET is_active = 1 WHERE id = ?", (existing["id"],)
            )
            self.conn.commit()
            return dict(
                self.conn.execute("SELECT * FROM element_types WHERE id = ?", (existing["id"],)).fetchone()
            )
        max_order = self.conn.execute("SELECT COALESCE(MAX(sort_order), -1) FROM element_types").fetchone()[0]
        cur = self.conn.execute(
            "INSERT INTO element_types(name, sort_order, is_active, created_at) VALUES (?, ?, 1, ?)",
            (cleaned, max_order + 1, utc_now_iso()),
        )
        self.conn.commit()
        return dict(
            self.conn.execute("SELECT * FROM element_types WHERE id = ?", (cur.lastrowid,)).fetchone()
        )

    def rename_element_type(self, type_id: int, new_name: str) -> None:
        cleaned = new_name.strip()
        if not cleaned:
            raise ValueError("Element type name cannot be empty.")
        old = self.conn.execute("SELECT name FROM element_types WHERE id = ?", (type_id,)).fetchone()
        if old is None:
            raise KeyError(type_id)
        old_name = old["name"]
        self.conn.execute("UPDATE element_types SET name = ? WHERE id = ?", (cleaned, type_id))
        # Keep existing object/annotation references aligned on rename
        self.conn.execute("UPDATE cdr_objects SET element_type = ? WHERE element_type = ?", (cleaned, old_name))
        self.conn.execute("UPDATE annotations SET element_type = ? WHERE element_type = ?", (cleaned, old_name))
        self.conn.commit()

    def delete_element_type(self, type_id: int) -> None:
        self.conn.execute("DELETE FROM element_types WHERE id = ?", (type_id,))
        self.conn.commit()

    # ------------------------------------------------------------------
    # Phase 2: Reusable tags & multi-select apply-to-all
    # ------------------------------------------------------------------

    @staticmethod
    def parse_tags(raw: str) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for part in (raw or "").split(","):
            t = " ".join(part.split()).strip()
            if not t:
                continue
            key = t.lower()
            if key not in seen:
                seen.add(key)
                out.append(t)
        return out

    def _sync_file_tags_internal(self, file_id: str, raw_tags: str) -> None:
        tags = self.parse_tags(raw_tags)
        self.conn.execute("DELETE FROM file_tags WHERE file_id = ?", (file_id,))
        now = utc_now_iso()
        for t in tags:
            self.conn.execute(
                "INSERT OR IGNORE INTO tags(name, created_at) VALUES (?, ?)", (t, now)
            )
            tag_id = self.conn.execute(
                "SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (t,)
            ).fetchone()[0]
            self.conn.execute(
                "INSERT OR IGNORE INTO file_tags(file_id, tag_id) VALUES (?, ?)",
                (file_id, tag_id),
            )

    def _ensure_hidden_tags_table(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS hidden_tag_suggestions ("
            "tag_key TEXT PRIMARY KEY, "
            "tag_name TEXT NOT NULL, "
            "hidden_at TEXT NOT NULL"
            ")"
        )

    def _hidden_tag_keys(self) -> set[str]:
        self._ensure_hidden_tags_table()
        rows = self.conn.execute("SELECT tag_key FROM hidden_tag_suggestions").fetchall()
        return {str(r["tag_key"]) for r in rows}

    def list_tag_stats(self, *, include_hidden: bool = False) -> list[dict[str, Any]]:
        """Return deduplicated tag stats ranked by usage count desc, then alphabetical."""
        hidden_keys = self._hidden_tag_keys()
        stats: dict[str, dict[str, Any]] = {}
        rows = self.conn.execute(
            "SELECT t.name, COUNT(ft.file_id) AS cnt "
            "FROM tags t LEFT JOIN file_tags ft ON ft.tag_id = t.id "
            "GROUP BY t.id"
        ).fetchall()
        for r in rows:
            name = " ".join(str(r["name"] or "").split()).strip()
            if not name:
                continue
            k = name.lower()
            fc = int(r["cnt"] or 0)
            if k in stats:
                stats[k]["file_count"] += fc
                stats[k]["count"] += fc
            else:
                stats[k] = {
                    "name": name,
                    "file_count": fc,
                    "workspace_count": 0,
                    "count": fc,
                    "hidden": k in hidden_keys,
                }
        ws_rows = self.conn.execute(
            "SELECT style_tags_raw FROM workspaces WHERE TRIM(COALESCE(style_tags_raw, '')) != ''"
        ).fetchall()
        for r in ws_rows:
            for t in self.parse_tags(str(r["style_tags_raw"] or "")):
                k = t.lower()
                if k in stats:
                    stats[k]["workspace_count"] += 1
                    stats[k]["count"] += 1
                else:
                    stats[k] = {
                        "name": t,
                        "file_count": 0,
                        "workspace_count": 1,
                        "count": 1,
                        "hidden": k in hidden_keys,
                    }
        out = [d for d in stats.values() if include_hidden or not d["hidden"]]
        out.sort(key=lambda d: (-int(d["count"]), d["name"].lower()))
        return out

    def list_all_tags(self, *, include_hidden: bool = False) -> list[str]:
        return [d["name"] for d in self.list_tag_stats(include_hidden=include_hidden)]

    def hide_tag_suggestion(self, tag_name: str) -> bool:
        """Hide a tag from suggestions permanently WITHOUT wiping applied tags on files/workspaces."""
        target = " ".join((tag_name or "").split()).strip()
        if not target:
            return False
        self._ensure_hidden_tags_table()
        self.conn.execute(
            "INSERT OR REPLACE INTO hidden_tag_suggestions(tag_key, tag_name, hidden_at) VALUES (?, ?, ?)",
            (target.lower(), target, utc_now_iso()),
        )
        self.conn.commit()
        return True

    def unhide_tag_suggestion(self, tag_name: str) -> bool:
        target = " ".join((tag_name or "").split()).strip()
        if not target:
            return False
        self._ensure_hidden_tags_table()
        cur = self.conn.execute(
            "DELETE FROM hidden_tag_suggestions WHERE tag_key = ?", (target.lower(),)
        )
        self.conn.commit()
        return int(cur.rowcount or 0) > 0

    def delete_tag_suggestion(self, tag_name: str, *, strip_applied: bool = True) -> dict[str, int]:
        """Delete a tag from suggestions. When strip_applied=False, applied tags stay intact."""
        target = " ".join((tag_name or "").split()).strip()
        if not target:
            return {"tags_removed": 0, "files_updated": 0, "workspaces_updated": 0}
        low = target.lower()
        now = utc_now_iso()

        if not strip_applied:
            self.hide_tag_suggestion(target)
            cur = self.conn.execute("DELETE FROM tags WHERE name = ? COLLATE NOCASE", (target,))
            self.conn.commit()
            return {
                "tags_removed": int(cur.rowcount or 0),
                "files_updated": 0,
                "workspaces_updated": 0,
            }

        cur = self.conn.execute("DELETE FROM tags WHERE name = ? COLLATE NOCASE", (target,))
        tags_removed = int(cur.rowcount or 0)
        self._ensure_hidden_tags_table()
        self.conn.execute("DELETE FROM hidden_tag_suggestions WHERE tag_key = ?", (low,))

        files_updated = 0
        f_rows = self.conn.execute(
            "SELECT file_id, style_tags_raw FROM file_labels WHERE TRIM(COALESCE(style_tags_raw, '')) != ''"
        ).fetchall()
        for r in f_rows:
            cur_tags = self.parse_tags(str(r["style_tags_raw"] or ""))
            new_tags = [t for t in cur_tags if t.lower() != low]
            if len(new_tags) != len(cur_tags):
                self.conn.execute(
                    "UPDATE file_labels SET style_tags_raw = ?, updated_at = ? WHERE file_id = ?",
                    (", ".join(new_tags), now, r["file_id"]),
                )
                self._sync_file_tags_internal(r["file_id"], ", ".join(new_tags))
                self._update_fts_for_file(r["file_id"])
                files_updated += 1

        ws_updated = 0
        w_rows = self.conn.execute(
            "SELECT id, style_tags_raw FROM workspaces WHERE TRIM(COALESCE(style_tags_raw, '')) != ''"
        ).fetchall()
        for r in w_rows:
            cur_tags = self.parse_tags(str(r["style_tags_raw"] or ""))
            new_tags = [t for t in cur_tags if t.lower() != low]
            if len(new_tags) != len(cur_tags):
                self.conn.execute(
                    "UPDATE workspaces SET style_tags_raw = ?, updated_at = ? WHERE id = ?",
                    (", ".join(new_tags), now, r["id"]),
                )
                ws_updated += 1

        self.conn.commit()
        return {
            "tags_removed": tags_removed,
            "files_updated": files_updated,
            "workspaces_updated": ws_updated,
        }

    def apply_labels_to_many(
        self,
        file_paths: list[Path],
        *,
        status: str | None = None,
        client_brand: str | None = None,
        product: str | None = None,
        design_type: str | None = None,
        production_type: str | None = None,
        approval_status: str | None = None,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        append_note: str | None = None,
    ) -> list[dict[str, Any]]:
        """Update selected files in bulk, modifying only fields explicitly provided."""
        updated: list[dict[str, Any]] = []
        add_list = [t.strip() for t in (add_tags or []) if t.strip()]
        rem_lower = {t.strip().lower() for t in (remove_tags or []) if t.strip()}
        for path in file_paths:
            rec = self.get_or_register_file(path, compute_hash=True)
            cur_tags = self.parse_tags(rec.get("style_tags_raw") or "")
            if rem_lower:
                cur_tags = [t for t in cur_tags if t.lower() not in rem_lower]
            existing_lower = {t.lower() for t in cur_tags}
            for t in add_list:
                if t.lower() not in existing_lower:
                    cur_tags.append(t)
                    existing_lower.add(t.lower())

            note = rec.get("note") or ""
            if append_note and append_note.strip():
                note = f"{note.rstrip()}\n{append_note.strip()}" if note.strip() else append_note.strip()

            self.save_file_labels(
                rec["id"],
                status=status if status is not None else rec.get("status"),
                client_brand=client_brand if client_brand is not None else (rec.get("client_brand") or ""),
                product=product if product is not None else (rec.get("product") or ""),
                design_type=design_type if design_type is not None else (rec.get("design_type") or ""),
                production_type=(
                    production_type if production_type is not None else (rec.get("production_type") or "")
                ),
                approval_status=(
                    approval_status if approval_status is not None else (rec.get("approval_status") or "")
                ),
                style_tags_raw=", ".join(cur_tags),
                note=note,
                custom_fields=rec.get("custom_fields") or {},
            )
            updated.append(self.get_file_record(rec["id"]))  # type: ignore[arg-type]
        return updated

    # ------------------------------------------------------------------
    # Phase 2: Jobs & Named Groups
    # ------------------------------------------------------------------

    def create_group(
        self,
        name: str,
        *,
        kind: str = "job",
        client_brand: str = "",
        description: str = "",
        note: str = "",
        status: str = "in_progress",
    ) -> dict[str, Any]:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Name cannot be empty.")
        if kind not in ("job", "group"):
            raise ValueError(f"Invalid group kind: {kind}")
        if status not in VALID_STATUSES:
            status = "in_progress"
        now = utc_now_iso()
        gid = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO groups(id, name, description, kind, client_brand, note, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (gid, cleaned, description.strip(), kind, client_brand.strip(), note, status, now, now),
        )
        self.conn.commit()
        return self.get_group(gid)  # type: ignore[return-value]

    def get_group(self, group_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["member_count"] = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM group_items WHERE group_id = ?", (group_id,)
            ).fetchone()[0]
        )
        return data

    def list_groups(self, kind: str | None = None) -> list[dict[str, Any]]:
        if kind in ("job", "group"):
            rows = self.conn.execute(
                "SELECT g.*, (SELECT COUNT(*) FROM group_items gi WHERE gi.group_id = g.id) AS member_count "
                "FROM groups g WHERE g.kind = ? ORDER BY g.updated_at DESC, g.name COLLATE NOCASE",
                (kind,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT g.*, (SELECT COUNT(*) FROM group_items gi WHERE gi.group_id = g.id) AS member_count "
                "FROM groups g ORDER BY g.kind DESC, g.updated_at DESC, g.name COLLATE NOCASE"
            ).fetchall()
        return [dict(r) for r in rows]

    def update_group(
        self,
        group_id: str,
        *,
        name: str | None = None,
        client_brand: str | None = None,
        description: str | None = None,
        note: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        cur = self.get_group(group_id)
        if cur is None:
            raise KeyError(group_id)
        now = utc_now_iso()
        new_name = name.strip() if name is not None else cur["name"]
        if not new_name:
            raise ValueError("Name cannot be empty.")
        new_status = status if (status in VALID_STATUSES) else cur["status"]
        self.conn.execute(
            "UPDATE groups SET name = ?, client_brand = ?, description = ?, note = ?, "
            "status = ?, updated_at = ? WHERE id = ?",
            (
                new_name,
                client_brand.strip() if client_brand is not None else cur["client_brand"],
                description.strip() if description is not None else cur["description"],
                note if note is not None else cur["note"],
                new_status,
                now,
                group_id,
            ),
        )
        self.conn.commit()
        # Keep FTS groups_text in sync for member files
        if name is not None:
            for item in self.get_group_items(group_id):
                self._update_fts_for_file(item["entity_id"])
        return self.get_group(group_id)  # type: ignore[return-value]

    def delete_group(self, group_id: str) -> None:
        members = [i["entity_id"] for i in self.get_group_items(group_id) if i["entity_type"] == "file"]
        self.conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        self.conn.commit()
        for fid in members:
            self._update_fts_for_file(fid)

    def add_files_to_group(
        self, group_id: str, file_paths: list[Path], *, step_role: str = ""
    ) -> int:
        added = 0
        now = utc_now_iso()
        max_order = int(
            self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) FROM group_items WHERE group_id = ?",
                (group_id,),
            ).fetchone()[0]
        )
        for p in file_paths:
            rec = self.get_or_register_file(p, compute_hash=True)
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO group_items(group_id, entity_type, entity_id, step_role, sort_order, added_at) "
                "VALUES (?, 'file', ?, ?, ?, ?)",
                (group_id, rec["id"], step_role, max_order + 1, now),
            )
            if cur.rowcount > 0:
                added += 1
                max_order += 1
            self._update_fts_for_file(rec["id"])
        self.conn.execute("UPDATE groups SET updated_at = ? WHERE id = ?", (now, group_id))
        self.conn.commit()
        return added

    def add_file_id_to_group(self, group_id: str, file_id: str, *, step_role: str = "") -> None:
        now = utc_now_iso()
        max_order = int(
            self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) FROM group_items WHERE group_id = ?",
                (group_id,),
            ).fetchone()[0]
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO group_items(group_id, entity_type, entity_id, step_role, sort_order, added_at) "
            "VALUES (?, 'file', ?, ?, ?, ?)",
            (group_id, file_id, step_role, max_order + 1, now),
        )
        self.conn.execute("UPDATE groups SET updated_at = ? WHERE id = ?", (now, group_id))
        self.conn.commit()
        self._update_fts_for_file(file_id)

    def set_group_item_step(self, group_id: str, file_id: str, step_role: str) -> None:
        self.conn.execute(
            "UPDATE group_items SET step_role = ? "
            "WHERE group_id = ? AND entity_type = 'file' AND entity_id = ?",
            (step_role, group_id, file_id),
        )
        self.conn.execute("UPDATE groups SET updated_at = ? WHERE id = ?", (utc_now_iso(), group_id))
        self.conn.commit()

    def remove_from_group(self, group_id: str, entity_type: str, entity_id: str) -> None:
        self.conn.execute(
            "DELETE FROM group_items WHERE group_id = ? AND entity_type = ? AND entity_id = ?",
            (group_id, entity_type, entity_id),
        )
        self.conn.execute("UPDATE groups SET updated_at = ? WHERE id = ?", (utc_now_iso(), group_id))
        self.conn.commit()
        if entity_type == "file":
            self._update_fts_for_file(entity_id)

    def get_group_items(self, group_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT gi.group_id, gi.entity_type, gi.entity_id, gi.step_role, gi.sort_order, gi.added_at, "
            "f.path_kind, f.rel_path, f.name, f.ext, f.status, f.missing, "
            "l.client_brand, l.note "
            "FROM group_items gi "
            "LEFT JOIN files f ON gi.entity_type = 'file' AND f.id = gi.entity_id "
            "LEFT JOIN file_labels l ON l.file_id = f.id "
            "WHERE gi.group_id = ? ORDER BY gi.sort_order, gi.added_at",
            (group_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if d["entity_type"] == "file" and d.get("rel_path"):
                d["resolved_path"] = str(
                    resolve_stored_path(d["path_kind"], d["rel_path"], self.library_root)
                )
            else:
                d["resolved_path"] = ""
            out.append(d)
        return out

    def get_groups_for_file(self, file_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT g.id, g.name, g.kind, g.status, g.client_brand, gi.step_role "
            "FROM group_items gi JOIN groups g ON g.id = gi.group_id "
            "WHERE gi.entity_type = 'file' AND gi.entity_id = ? "
            "ORDER BY g.kind DESC, g.name COLLATE NOCASE",
            (file_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Phase 2: Typed Links
    # ------------------------------------------------------------------

    def add_link(
        self,
        source_type: str,
        source_id: str,
        target_type: str,
        target_id: str,
        link_type: str,
        *,
        custom_label: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        if link_type not in VALID_LINK_TYPES:
            raise ValueError(f"Invalid link type: {link_type}")
        if source_type == target_type and source_id == target_id:
            raise ValueError("Cannot link an item to itself.")
        existing = self.conn.execute(
            "SELECT id FROM links WHERE source_type=? AND source_id=? AND target_type=? "
            "AND target_id=? AND link_type=? AND COALESCE(custom_label,'')=COALESCE(?,'')",
            (source_type, source_id, target_type, target_id, link_type, custom_label),
        ).fetchone()
        if existing:
            return dict(self.conn.execute("SELECT * FROM links WHERE id=?", (existing["id"],)).fetchone())
        lid = str(uuid.uuid4())
        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO links(id, source_type, source_id, target_type, target_id, link_type, custom_label, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (lid, source_type, source_id, target_type, target_id, link_type, custom_label, note.strip(), now),
        )
        self.conn.commit()
        return dict(self.conn.execute("SELECT * FROM links WHERE id=?", (lid,)).fetchone())

    def delete_link(self, link_id: str) -> None:
        self.conn.execute("DELETE FROM links WHERE id = ?", (link_id,))
        self.conn.commit()

    def get_links_for_entity(self, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM links WHERE (source_type=? AND source_id=?) OR (target_type=? AND target_id=?) "
            "ORDER BY created_at DESC",
            (entity_type, entity_id, entity_type, entity_id),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            outgoing = d["source_type"] == entity_type and d["source_id"] == entity_id
            other_type = d["target_type"] if outgoing else d["source_type"]
            other_id = d["target_id"] if outgoing else d["source_id"]
            d["direction"] = "outgoing" if outgoing else "incoming"
            d["other_type"] = other_type
            d["other_id"] = other_id
            d["display_type"] = (
                d["custom_label"] or "Custom"
                if d["link_type"] == "custom"
                else LINK_TYPE_LABELS.get(d["link_type"], d["link_type"])
            )
            if other_type == "file":
                rec = self.get_file_record(other_id)
                d["other_name"] = rec["name"] if rec else "(missing file)"
                d["other_rel_path"] = rec["rel_path"] if rec else ""
                d["other_resolved_path"] = rec["resolved_path"] if rec else ""
                d["other_status"] = rec["status"] if rec else "unlabeled"
            else:
                d["other_name"] = f"{other_type}:{other_id[:8]}"
                d["other_rel_path"] = ""
                d["other_resolved_path"] = ""
                d["other_status"] = ""
            out.append(d)
        return out

    # ------------------------------------------------------------------
    # Phase 2: @-References / Note Mentions
    # ------------------------------------------------------------------

    def _sync_note_mentions_internal(self, source_file_id: str, note: str) -> None:
        target_ids = extract_ref_ids(note)
        self.conn.execute("DELETE FROM note_mentions WHERE source_file_id = ?", (source_file_id,))
        now = utc_now_iso()
        for tid in target_ids:
            if tid == source_file_id:
                continue
            exists = self.conn.execute("SELECT 1 FROM files WHERE id = ?", (tid,)).fetchone()
            if exists:
                self.conn.execute(
                    "INSERT OR IGNORE INTO note_mentions(source_file_id, target_file_id, created_at) "
                    "VALUES (?, ?, ?)",
                    (source_file_id, tid, now),
                )

    def _ensure_workspaces_schema(self) -> None:
        """Create `workspaces` table and losslessly migrate legacy single-workspace items."""
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS workspaces ("
            "id TEXT PRIMARY KEY, "
            "name TEXT NOT NULL, "
            "is_temp INTEGER NOT NULL DEFAULT 0, "
            "sort_order INTEGER NOT NULL DEFAULT 0, "
            "created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL)"
        )
        # Additive lossless migration: workspace-level note & label fields
        ws_cols = {row[1] for row in self.conn.execute("PRAGMA table_info(workspaces)").fetchall()}
        for col_name, col_def in (
            ("note", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'unlabeled'"),
            ("client_brand", "TEXT NOT NULL DEFAULT ''"),
            ("product", "TEXT NOT NULL DEFAULT ''"),
            ("design_type", "TEXT NOT NULL DEFAULT ''"),
            ("production_type", "TEXT NOT NULL DEFAULT ''"),
            ("approval_status", "TEXT NOT NULL DEFAULT ''"),
            ("style_tags_raw", "TEXT NOT NULL DEFAULT ''"),
            ("custom_fields_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            if col_name not in ws_cols:
                self.conn.execute(f"ALTER TABLE workspaces ADD COLUMN {col_name} {col_def}")
        self.conn.commit()
        # Ensure at least one workspace exists so existing items always have a home
        first_row = self.conn.execute(
            "SELECT id FROM workspaces ORDER BY sort_order, created_at LIMIT 1"
        ).fetchone()
        if first_row is None:
            now = utc_now_iso()
            first_ws_id = str(uuid.uuid4())
            self.conn.execute(
                "INSERT INTO workspaces(id, name, is_temp, sort_order, created_at, updated_at) "
                "VALUES (?, 'Workspace 1', 0, 0, ?, ?)",
                (first_ws_id, now, now),
            )
            self.conn.commit()
        else:
            first_ws_id = str(first_row["id"])

        cols = {row[1] for row in self.conn.execute("PRAGMA table_info(workspace_items)").fetchall()}
        if not cols:
            self.conn.execute(
                "CREATE TABLE workspace_items ("
                "id TEXT PRIMARY KEY, "
                "workspace_id TEXT NOT NULL, "
                "item_type TEXT NOT NULL CHECK (item_type IN ('file', 'screenshot')), "
                "item_id TEXT NOT NULL, "
                "sort_order INTEGER NOT NULL DEFAULT 0, "
                "added_at TEXT NOT NULL, "
                "UNIQUE (workspace_id, item_type, item_id))"
            )
        elif "workspace_id" not in cols:
            # Lossless rebuild: move every existing row into the first workspace
            self.conn.execute("PRAGMA foreign_keys = OFF;")
            try:
                self.conn.execute(
                    "CREATE TABLE workspace_items_new ("
                    "id TEXT PRIMARY KEY, "
                    "workspace_id TEXT NOT NULL, "
                    "item_type TEXT NOT NULL CHECK (item_type IN ('file', 'screenshot')), "
                    "item_id TEXT NOT NULL, "
                    "sort_order INTEGER NOT NULL DEFAULT 0, "
                    "added_at TEXT NOT NULL, "
                    "UNIQUE (workspace_id, item_type, item_id))"
                )
                self.conn.execute(
                    "INSERT INTO workspace_items_new(id, workspace_id, item_type, item_id, sort_order, added_at) "
                    "SELECT id, ?, item_type, item_id, sort_order, added_at FROM workspace_items",
                    (first_ws_id,),
                )
                self.conn.execute("DROP TABLE workspace_items")
                self.conn.execute("ALTER TABLE workspace_items_new RENAME TO workspace_items")
                self.conn.commit()
            finally:
                self.conn.execute("PRAGMA foreign_keys = ON;")

        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_workspace_items_ws ON workspace_items(workspace_id, sort_order)"
        )
        # Ensure active_workspace_id points at a real workspace
        cur_active = self.conn.execute(
            "SELECT value FROM app_meta WHERE key = 'active_workspace_id'"
        ).fetchone()
        valid_active = False
        if cur_active:
            valid_active = bool(
                self.conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (cur_active["value"],)).fetchone()
            )
        if not valid_active:
            self.conn.execute(
                "INSERT INTO app_meta(key, value, updated_at) VALUES ('active_workspace_id', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (first_ws_id, utc_now_iso()),
            )
        self.conn.commit()

    def _ensure_workspace_screenshots_table(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS workspace_screenshots ("
            "id TEXT PRIMARY KEY, "
            "title TEXT NOT NULL DEFAULT '', "
            "source_kind TEXT NOT NULL DEFAULT 'clipboard', "
            "image_relpath TEXT NOT NULL, "
            "sha256 TEXT NOT NULL, "
            "width_px INTEGER NOT NULL DEFAULT 0, "
            "height_px INTEGER NOT NULL DEFAULT 0, "
            "note TEXT NOT NULL DEFAULT '', "
            "status TEXT NOT NULL DEFAULT 'in_progress', "
            "created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL)"
        )
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(workspace_screenshots)").fetchall()}
        if "status" not in cols:
            self.conn.execute(
                "ALTER TABLE workspace_screenshots ADD COLUMN status TEXT NOT NULL DEFAULT 'in_progress'"
            )
        if "status_manual" not in cols:
            self.conn.execute(
                "ALTER TABLE workspace_screenshots ADD COLUMN status_manual INTEGER NOT NULL DEFAULT 0"
            )
        self.conn.commit()

    def _sync_item_status_from_membership(self, item_type: str, item_id: str) -> bool:
        """Recompute auto-managed status for one file or screenshot after workspace changes.

        Rules:
        - Manual status set directly on the file (status_manual=1) is never overwritten.
        - Done stays Done until its last reachable export is deleted (handled by reconcile_missing_exports).
        - Otherwise: in_progress if in >=1 workspace, else unlabeled.
        """
        if not item_id or item_type not in ("file", "screenshot"):
            return False
        table = "files" if item_type == "file" else "workspace_screenshots"
        row = self.conn.execute(
            f"SELECT status, COALESCE(status_manual, 0) AS status_manual FROM {table} WHERE id = ?",
            (item_id,),
        ).fetchone()
        if row is None:
            return False
        cur_status = str(row["status"] or "unlabeled")
        if int(row["status_manual"] or 0) == 1:
            return False
        if cur_status == "done":
            return False

        has_export = (
            self.conn.execute(
                "SELECT 1 FROM export_items WHERE item_type = ? AND item_id = ? LIMIT 1",
                (item_type, item_id),
            ).fetchone()
            is not None
        )
        if has_export:
            new_status = "done"
        else:
            in_ws = (
                self.conn.execute(
                    "SELECT 1 FROM workspace_items WHERE item_type = ? AND item_id = ? LIMIT 1",
                    (item_type, item_id),
                ).fetchone()
                is not None
            )
            new_status = "in_progress" if in_ws else "unlabeled"

        if new_status == cur_status:
            return False
        self.conn.execute(
            f"UPDATE {table} SET status = ?, updated_at = ? WHERE id = ?",
            (new_status, utc_now_iso(), item_id),
        )
        if item_type == "file":
            self._update_fts_for_file(item_id)
        return True

    def reconcile_workspace_statuses(self) -> dict[str, int]:
        """Repair any auto-managed files/screenshots stuck in the wrong workspace status.

        Manual statuses and legacy Done marks (no export record) are always kept intact.
        """
        fixed_files = 0
        fixed_shots = 0
        f_rows = self.conn.execute(
            "SELECT id FROM files WHERE COALESCE(status_manual, 0) = 0 AND status != 'done'"
        ).fetchall()
        for r in f_rows:
            if self._sync_item_status_from_membership("file", str(r["id"])):
                fixed_files += 1
        s_rows = self.conn.execute(
            "SELECT id FROM workspace_screenshots WHERE COALESCE(status_manual, 0) = 0 AND status != 'done'"
        ).fetchall()
        for r in s_rows:
            if self._sync_item_status_from_membership("screenshot", str(r["id"])):
                fixed_shots += 1
        if fixed_files or fixed_shots:
            self.conn.commit()
        return {"files": fixed_files, "screenshots": fixed_shots}

    # ------------------------------------------------------------------
    # Multi-workspace CRUD (saved & temporary workspaces)
    # ------------------------------------------------------------------

    @staticmethod
    def _decode_workspace_row(row) -> dict[str, Any]:
        d = dict(row)
        raw_cf = d.get("custom_fields_json") or "{}"
        try:
            cf = json.loads(raw_cf)
            d["custom_fields"] = cf if isinstance(cf, dict) else {}
        except (TypeError, json.JSONDecodeError):
            d["custom_fields"] = {}
        d.setdefault("note", "")
        d.setdefault("status", "unlabeled")
        d.setdefault("client_brand", "")
        d.setdefault("product", "")
        d.setdefault("design_type", "")
        d.setdefault("production_type", "")
        d.setdefault("approval_status", "")
        d.setdefault("style_tags_raw", "")
        return d

    def list_workspaces(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT w.*, (SELECT COUNT(*) FROM workspace_items wi WHERE wi.workspace_id = w.id) AS item_count "
            "FROM workspaces w ORDER BY w.sort_order, w.created_at, w.name COLLATE NOCASE"
        ).fetchall()
        if not rows:
            ws = self.create_workspace("Workspace 1", is_temp=False)
            self.set_active_workspace(ws["id"])
            return [ws]
        return [self._decode_workspace_row(r) for r in rows]

    def get_workspace(self, workspace_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT w.*, (SELECT COUNT(*) FROM workspace_items wi WHERE wi.workspace_id = w.id) AS item_count "
            "FROM workspaces w WHERE w.id = ?",
            (workspace_id,),
        ).fetchone()
        return self._decode_workspace_row(row) if row else None

    def save_workspace_labels(
        self,
        workspace_id: str,
        *,
        name: str | None = None,
        note: str | None = None,
        status: str | None = None,
        client_brand: str | None = None,
        product: str | None = None,
        design_type: str | None = None,
        production_type: str | None = None,
        approval_status: str | None = None,
        style_tags_raw: str | None = None,
        custom_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Save workspace-level title, note, and label fields without touching item notes."""
        cur = self.get_workspace(workspace_id)
        if cur is None:
            raise KeyError(workspace_id)
        new_name = (name.strip() if name is not None and name.strip() else cur["name"])
        new_cf = dict(cur.get("custom_fields") or {})
        if custom_fields is not None:
            new_cf.update(custom_fields)
        self.conn.execute(
            "UPDATE workspaces SET "
            "name = ?, note = ?, status = ?, client_brand = ?, product = ?, "
            "design_type = ?, production_type = ?, approval_status = ?, "
            "style_tags_raw = ?, custom_fields_json = ?, updated_at = ? "
            "WHERE id = ?",
            (
                new_name,
                cur["note"] if note is None else note,
                cur["status"] if status is None else status,
                cur["client_brand"] if client_brand is None else client_brand,
                cur["product"] if product is None else product,
                cur["design_type"] if design_type is None else design_type,
                cur["production_type"] if production_type is None else production_type,
                cur["approval_status"] if approval_status is None else approval_status,
                cur["style_tags_raw"] if style_tags_raw is None else style_tags_raw,
                json.dumps(new_cf),
                utc_now_iso(),
                workspace_id,
            ),
        )
        self.conn.commit()
        return self.get_workspace(workspace_id)  # type: ignore[return-value]

    def get_active_workspace_id(self) -> str:
        ws_id = self.get_meta("active_workspace_id", "")
        if ws_id and self.conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (ws_id,)).fetchone():
            return ws_id
        all_ws = self.list_workspaces()
        chosen = all_ws[0]["id"]
        self.set_meta("active_workspace_id", chosen)
        return chosen

    def set_active_workspace(self, workspace_id: str) -> dict[str, Any]:
        ws = self.get_workspace(workspace_id)
        if ws is None:
            raise KeyError(workspace_id)
        self.set_meta("active_workspace_id", workspace_id)
        return ws

    def next_workspace_name(self, is_temp: bool = False) -> str:
        prefix = "Temp" if is_temp else "Workspace"
        existing = {w["name"].strip().lower() for w in self.list_workspaces()}
        n = 1
        while f"{prefix.lower()} {n}" in existing:
            n += 1
        return f"{prefix} {n}"

    def create_workspace(self, name: str, *, is_temp: bool = False, activate: bool = True) -> dict[str, Any]:
        cleaned = (name or "").strip() or self.next_workspace_name(is_temp=is_temp)
        now = utc_now_iso()
        max_ord = int(self.conn.execute("SELECT COALESCE(MAX(sort_order), -1) FROM workspaces").fetchone()[0])
        ws_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO workspaces(id, name, is_temp, sort_order, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (ws_id, cleaned, 1 if is_temp else 0, max_ord + 1, now, now),
        )
        self.conn.commit()
        if activate:
            self.set_meta("active_workspace_id", ws_id)
        return self.get_workspace(ws_id)  # type: ignore[return-value]

    def rename_workspace(self, workspace_id: str, new_name: str) -> dict[str, Any]:
        cleaned = (new_name or "").strip()
        if not cleaned:
            raise ValueError("Workspace name cannot be empty.")
        cur = self.get_workspace(workspace_id)
        if cur is None:
            raise KeyError(workspace_id)
        self.conn.execute(
            "UPDATE workspaces SET name = ?, updated_at = ? WHERE id = ?",
            (cleaned, utc_now_iso(), workspace_id),
        )
        self.conn.commit()
        return self.get_workspace(workspace_id)  # type: ignore[return-value]

    def reorder_workspaces(self, ordered_ids: list[str]) -> None:
        """Persist explicit workspace order in `workspaces.sort_order`."""
        now = utc_now_iso()
        seen: set[str] = set()
        idx = 0
        for wid in ordered_ids:
            s = str(wid)
            if s in seen:
                continue
            seen.add(s)
            self.conn.execute(
                "UPDATE workspaces SET sort_order = ?, updated_at = ? WHERE id = ?",
                (idx, now, s),
            )
            idx += 1
        # Keep any unlisted workspaces cleanly at the end in existing order
        rem = self.conn.execute(
            "SELECT id FROM workspaces ORDER BY sort_order, created_at, name COLLATE NOCASE"
        ).fetchall()
        for r in rem:
            rid = str(r["id"])
            if rid not in seen:
                self.conn.execute(
                    "UPDATE workspaces SET sort_order = ?, updated_at = ? WHERE id = ?",
                    (idx, now, rid),
                )
                idx += 1
        self.conn.commit()

    def set_workspace_temp(self, workspace_id: str, is_temp: bool) -> dict[str, Any]:
        cur = self.get_workspace(workspace_id)
        if cur is None:
            raise KeyError(workspace_id)
        self.conn.execute(
            "UPDATE workspaces SET is_temp = ?, updated_at = ? WHERE id = ?",
            (1 if is_temp else 0, utc_now_iso(), workspace_id),
        )
        self.conn.commit()
        return self.get_workspace(workspace_id)  # type: ignore[return-value]

    def duplicate_workspace(
        self, workspace_id: str, *, new_name: str | None = None, activate: bool = True
    ) -> dict[str, Any]:
        src = self.get_workspace(workspace_id)
        if src is None:
            raise KeyError(workspace_id)
        existing_names = {w["name"].strip().lower() for w in self.list_workspaces()}
        if new_name and new_name.strip():
            target_name = new_name.strip()
        else:
            base = f"{src['name']} Copy"
            target_name = base
            idx = 2
            while target_name.lower() in existing_names:
                target_name = f"{base} {idx}"
                idx += 1
        new_ws = self.create_workspace(target_name, is_temp=bool(src["is_temp"]), activate=activate)
        self.save_workspace_labels(
            new_ws["id"],
            note=src.get("note") or "",
            status=src.get("status") or "unlabeled",
            client_brand=src.get("client_brand") or "",
            product=src.get("product") or "",
            design_type=src.get("design_type") or "",
            production_type=src.get("production_type") or "",
            approval_status=src.get("approval_status") or "",
            style_tags_raw=src.get("style_tags_raw") or "",
            custom_fields=dict(src.get("custom_fields") or {}),
        )
        rows = self.conn.execute(
            "SELECT item_type, item_id, sort_order FROM workspace_items "
            "WHERE workspace_id = ? ORDER BY sort_order, added_at",
            (workspace_id,),
        ).fetchall()
        now = utc_now_iso()
        for r in rows:
            self.conn.execute(
                "INSERT OR IGNORE INTO workspace_items(id, workspace_id, item_type, item_id, sort_order, added_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), new_ws["id"], r["item_type"], r["item_id"], r["sort_order"], now),
            )
        self.conn.commit()
        return self.get_workspace(new_ws["id"])  # type: ignore[return-value]

    def delete_workspace(self, workspace_id: str) -> dict[str, Any]:
        """Delete a workspace and its item links only (NEVER deletes real files or labels).

        Returns an undo snapshot compatible with `restore_workspace_snapshot()`.
        """
        ws = self.get_workspace(workspace_id)
        if ws is None:
            raise KeyError(workspace_id)
        prev_active = self.get_meta("active_workspace_id", "")
        raw_items = [
            dict(r)
            for r in self.conn.execute(
                "SELECT id, workspace_id, item_type, item_id, sort_order, added_at "
                "FROM workspace_items WHERE workspace_id = ? ORDER BY sort_order, added_at",
                (workspace_id,),
            ).fetchall()
        ]
        snapshot = {
            "workspace": {
                "id": ws["id"],
                "name": ws["name"],
                "is_temp": ws["is_temp"],
                "sort_order": ws["sort_order"],
                "created_at": ws["created_at"],
                "updated_at": ws["updated_at"],
            },
            "items": raw_items,
            "workflows": [
                dict(r)
                for r in self.conn.execute(
                    "SELECT id, workspace_id, name, is_default, viewport_json, created_at, updated_at "
                    "FROM workflows WHERE workspace_id = ?",
                    (workspace_id,),
                ).fetchall()
            ],
            "workflow_nodes": [
                dict(r)
                for r in self.conn.execute(
                    "SELECT wn.* FROM workflow_nodes wn "
                    "JOIN workflows w ON w.id = wn.workflow_id "
                    "WHERE w.workspace_id = ?",
                    (workspace_id,),
                ).fetchall()
            ],
            "workflow_edges": [
                dict(r)
                for r in self.conn.execute(
                    "SELECT we.* FROM workflow_edges we "
                    "JOIN workflows w ON w.id = we.workflow_id "
                    "WHERE w.workspace_id = ?",
                    (workspace_id,),
                ).fetchall()
            ],
            "workflow_groups": [
                dict(r)
                for r in self.conn.execute(
                    "SELECT wg.* FROM workflow_groups wg "
                    "JOIN workflows w ON w.id = wg.workflow_id "
                    "WHERE w.workspace_id = ?",
                    (workspace_id,),
                ).fetchall()
            ],
            "was_active": prev_active == workspace_id,
            "prev_active_id": prev_active,
        }
        self.conn.execute("DELETE FROM workflows WHERE workspace_id = ?", (workspace_id,))
        self.conn.execute("DELETE FROM workspace_items WHERE workspace_id = ?", (workspace_id,))
        self.conn.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
        for item in raw_items:
            self._sync_item_status_from_membership(str(item["item_type"]), str(item["item_id"]))
        self.conn.commit()
        # Keep app always pointing at a valid workspace (auto-creating Workspace 1 if none left)
        remaining = self.conn.execute(
            "SELECT id FROM workspaces ORDER BY sort_order, created_at LIMIT 1"
        ).fetchone()
        if remaining is None:
            fallback = self.create_workspace("Workspace 1", is_temp=False, activate=True)
            snapshot["created_fallback_id"] = fallback["id"]
        elif prev_active == workspace_id:
            self.set_meta("active_workspace_id", str(remaining["id"]))
        return snapshot

    def restore_workspace_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Undo a workspace deletion, restoring exact workspace metadata and items."""
        ws = snapshot["workspace"]
        ws_id = ws["id"]
        # Remove empty auto-created fallback workspace only if it was just created and still empty
        fb_id = snapshot.get("created_fallback_id")
        if fb_id and fb_id != ws_id:
            fb_cnt = self.conn.execute(
                "SELECT COUNT(*) FROM workspace_items WHERE workspace_id = ?", (fb_id,)
            ).fetchone()[0]
            if fb_cnt == 0:
                self.conn.execute("DELETE FROM workspaces WHERE id = ?", (fb_id,))
        self.conn.execute(
            "INSERT INTO workspaces(id, name, is_temp, sort_order, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, is_temp=excluded.is_temp, "
            "sort_order=excluded.sort_order, updated_at=excluded.updated_at",
            (ws_id, ws["name"], ws["is_temp"], ws["sort_order"], ws["created_at"], utc_now_iso()),
        )
        for item in snapshot.get("items", []):
            self.conn.execute(
                "INSERT OR IGNORE INTO workspace_items(id, workspace_id, item_type, item_id, sort_order, added_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    item["id"],
                    ws_id,
                    item["item_type"],
                    item["item_id"],
                    item["sort_order"],
                    item["added_at"],
                ),
            )
            self._sync_item_status_from_membership(str(item["item_type"]), str(item["item_id"]))
        for wf in snapshot.get("workflows", []):
            self.conn.execute(
                "INSERT OR IGNORE INTO workflows("
                "id, workspace_id, name, is_default, job_id, viewport_json, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    wf["id"],
                    ws_id,
                    wf["name"],
                    int(wf.get("is_default", 1)),
                    str(wf.get("job_id") or ""),
                    wf.get("viewport_json", "{}"),
                    wf["created_at"],
                    wf.get("updated_at") or utc_now_iso(),
                ),
            )
        for wn in snapshot.get("workflow_nodes", []):
            self.conn.execute(
                "INSERT OR IGNORE INTO workflow_nodes("
                "id, workflow_id, node_kind, ref_type, ref_id, title, note, step_kind, color, "
                "x, y, width, height, meta_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    wn["id"],
                    wn["workflow_id"],
                    wn.get("node_kind", "file"),
                    wn.get("ref_type", "file"),
                    wn.get("ref_id", ""),
                    wn.get("title", ""),
                    wn.get("note", ""),
                    wn.get("step_kind", ""),
                    wn.get("color", ""),
                    float(wn.get("x", 0.0)),
                    float(wn.get("y", 0.0)),
                    float(wn.get("width", 210.0)),
                    float(wn.get("height", 74.0)),
                    wn.get("meta_json", "{}"),
                    wn.get("updated_at") or utc_now_iso(),
                ),
            )
        for we in snapshot.get("workflow_edges", []):
            self.conn.execute(
                "INSERT OR IGNORE INTO workflow_edges("
                "id, workflow_id, source_node_id, source_port, target_node_id, target_port, "
                "label, note, style_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    we["id"],
                    we["workflow_id"],
                    we["source_node_id"],
                    we.get("source_port", "out"),
                    we["target_node_id"],
                    we.get("target_port", "in"),
                    we.get("label", ""),
                    we.get("note", ""),
                    we.get("style_json", "{}"),
                    we.get("updated_at") or utc_now_iso(),
                ),
            )
        for wg in snapshot.get("workflow_groups", []):
            self.conn.execute(
                "INSERT OR IGNORE INTO workflow_groups("
                "id, workflow_id, title, color, x, y, width, height, meta_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    wg["id"],
                    wg["workflow_id"],
                    wg.get("title", "Group"),
                    wg.get("color", "#0078D4"),
                    float(wg.get("x", 0.0)),
                    float(wg.get("y", 0.0)),
                    float(wg.get("width", 320.0)),
                    float(wg.get("height", 180.0)),
                    wg.get("meta_json", "{}"),
                    wg.get("updated_at") or utc_now_iso(),
                ),
            )
        self.conn.commit()
        if snapshot.get("was_active", True):
            self.set_meta("active_workspace_id", ws_id)
        return self.get_workspace(ws_id)  # type: ignore[return-value]

    def _touch_workspace(self, workspace_id: str) -> None:
        self.conn.execute(
            "UPDATE workspaces SET updated_at = ? WHERE id = ?",
            (utc_now_iso(), workspace_id),
        )

    # ------------------------------------------------------------------
    # Workflow Canvas (Phase 1: per-workspace workflow + viewport state)
    # ------------------------------------------------------------------

    def _ensure_workflows_tables(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS workflows ("
            "id TEXT PRIMARY KEY, "
            "workspace_id TEXT NOT NULL, "
            "name TEXT NOT NULL, "
            "is_default INTEGER NOT NULL DEFAULT 1, "
            "job_id TEXT NOT NULL DEFAULT '', "
            "viewport_json TEXT NOT NULL DEFAULT '{}', "
            "created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL)"
        )
        # Safe in-place migration for existing DBs (preserves all existing workflows)
        wf_cols = {
            r[1] for r in self.conn.execute("PRAGMA table_info(workflows)").fetchall()
        }
        if "job_id" not in wf_cols:
            self.conn.execute("ALTER TABLE workflows ADD COLUMN job_id TEXT NOT NULL DEFAULT ''")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_workflows_workspace ON workflows(workspace_id)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_workflows_job ON workflows(job_id)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS workflow_templates ("
            "id TEXT PRIMARY KEY, "
            "name TEXT NOT NULL, "
            "description TEXT NOT NULL DEFAULT '', "
            "template_json TEXT NOT NULL DEFAULT '{}', "
            "created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS workflow_nodes ("
            "id TEXT PRIMARY KEY, "
            "workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE, "
            "node_kind TEXT NOT NULL DEFAULT 'file', "
            "ref_type TEXT NOT NULL DEFAULT 'file', "
            "ref_id TEXT NOT NULL DEFAULT '', "
            "title TEXT NOT NULL DEFAULT '', "
            "note TEXT NOT NULL DEFAULT '', "
            "step_kind TEXT NOT NULL DEFAULT '', "
            "color TEXT NOT NULL DEFAULT '', "
            "x REAL NOT NULL DEFAULT 0, "
            "y REAL NOT NULL DEFAULT 0, "
            "width REAL NOT NULL DEFAULT 210, "
            "height REAL NOT NULL DEFAULT 74, "
            "meta_json TEXT NOT NULL DEFAULT '{}', "
            "updated_at TEXT NOT NULL)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_workflow_nodes_wf ON workflow_nodes(workflow_id)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_workflow_nodes_ref ON workflow_nodes(ref_type, ref_id)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS workflow_edges ("
            "id TEXT PRIMARY KEY, "
            "workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE, "
            "source_node_id TEXT NOT NULL REFERENCES workflow_nodes(id) ON DELETE CASCADE, "
            "source_port TEXT NOT NULL DEFAULT 'out', "
            "target_node_id TEXT NOT NULL REFERENCES workflow_nodes(id) ON DELETE CASCADE, "
            "target_port TEXT NOT NULL DEFAULT 'in', "
            "label TEXT NOT NULL DEFAULT '', "
            "note TEXT NOT NULL DEFAULT '', "
            "style_json TEXT NOT NULL DEFAULT '{}', "
            "updated_at TEXT NOT NULL)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_workflow_edges_wf ON workflow_edges(workflow_id)"
        )
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_edges_unique "
            "ON workflow_edges(workflow_id, source_node_id, source_port, target_node_id, target_port)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS workflow_groups ("
            "id TEXT PRIMARY KEY, "
            "workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE, "
            "title TEXT NOT NULL DEFAULT 'Group', "
            "color TEXT NOT NULL DEFAULT '#0078D4', "
            "x REAL NOT NULL DEFAULT 0, "
            "y REAL NOT NULL DEFAULT 0, "
            "width REAL NOT NULL DEFAULT 320, "
            "height REAL NOT NULL DEFAULT 180, "
            "meta_json TEXT NOT NULL DEFAULT '{}', "
            "updated_at TEXT NOT NULL)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_workflow_groups_wf ON workflow_groups(workflow_id)"
        )

    @staticmethod
    def _decode_workflow_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        try:
            vp = json.loads(d.get("viewport_json") or "{}")
            if not isinstance(vp, dict):
                vp = {}
        except (json.JSONDecodeError, TypeError):
            vp = {}
        d["viewport"] = vp
        return d

    def get_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
        ).fetchone()
        return self._decode_workflow_row(row)

    def list_workflows(self, workspace_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM workflows WHERE workspace_id = ? "
            "ORDER BY is_default DESC, created_at ASC",
            (workspace_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            dec = self._decode_workflow_row(r)
            if dec is not None:
                out.append(dec)
        return out

    def count_workspace_workflow_nodes(self, workspace_id: str) -> int:
        """Lightweight count of workflow nodes/steps linked to a workspace."""
        if not workspace_id:
            return 0
        row = self.conn.execute(
            "SELECT COUNT(*) FROM workflow_nodes wn "
            "JOIN workflows w ON w.id = wn.workflow_id "
            "WHERE w.workspace_id = ?",
            (str(workspace_id),),
        ).fetchone()
        return int(row[0]) if row else 0

    def get_workspace_workflow_summary(
        self, workspace_id: str, *, include_details: bool = False
    ) -> dict[str, Any]:
        """Return workflow counts (and optionally full graph details) for a workspace."""
        if not workspace_id:
            return {
                "workflow_count": 0,
                "node_count": 0,
                "edge_count": 0,
                "has_content": False,
                "workflows": [],
            }
        ws_id = str(workspace_id)
        if not include_details:
            wf_row = self.conn.execute(
                "SELECT COUNT(*) FROM workflows WHERE workspace_id = ?", (ws_id,)
            ).fetchone()
            n_row = self.conn.execute(
                "SELECT COUNT(*) FROM workflow_nodes wn "
                "JOIN workflows w ON w.id = wn.workflow_id "
                "WHERE w.workspace_id = ?",
                (ws_id,),
            ).fetchone()
            e_row = self.conn.execute(
                "SELECT COUNT(*) FROM workflow_edges we "
                "JOIN workflows w ON w.id = we.workflow_id "
                "WHERE w.workspace_id = ?",
                (ws_id,),
            ).fetchone()
            nc = int(n_row[0]) if n_row else 0
            ec = int(e_row[0]) if e_row else 0
            return {
                "workflow_count": int(wf_row[0]) if wf_row else 0,
                "node_count": nc,
                "edge_count": ec,
                "has_content": (nc > 0 or ec > 0),
                "workflows": [],
            }
        wfs = self.list_workflows(ws_id)
        details: list[dict[str, Any]] = []
        total_nodes = 0
        total_edges = 0
        for wf in wfs:
            wf_id = str(wf["id"])
            nodes = self.list_workflow_nodes(wf_id)
            edges = self.list_workflow_edges(wf_id)
            groups = self.list_workflow_groups(wf_id)
            total_nodes += len(nodes)
            total_edges += len(edges)
            if nodes or edges:
                entry = dict(wf)
                entry["nodes"] = nodes
                entry["edges"] = edges
                entry["groups"] = groups
                details.append(entry)
        return {
            "workflow_count": len(wfs),
            "node_count": total_nodes,
            "edge_count": total_edges,
            "has_content": (total_nodes > 0 or total_edges > 0),
            "workflows": details,
        }

    def get_or_create_default_workflow(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any]:
        if not workspace_id:
            workspace_id = self.get_active_workspace_id()
        row = self.conn.execute(
            "SELECT * FROM workflows WHERE workspace_id = ? "
            "ORDER BY is_default DESC, created_at ASC LIMIT 1",
            (workspace_id,),
        ).fetchone()
        if row is not None:
            return self._decode_workflow_row(row)  # type: ignore[return-value]
        ws = self.get_workspace(workspace_id)
        wf_name = (name or (ws["name"] if ws else "") or "Main Workflow").strip()
        wf_id = str(uuid.uuid4())
        now = utc_now_iso()
        default_vp = json.dumps({"zoom": 1.0, "cx": 0.0, "cy": 0.0})
        self.conn.execute(
            "INSERT INTO workflows("
            "id, workspace_id, name, is_default, viewport_json, created_at, updated_at"
            ") VALUES (?, ?, ?, 1, ?, ?, ?)",
            (wf_id, workspace_id, wf_name, default_vp, now, now),
        )
        self.conn.commit()
        return self.get_workflow(wf_id)  # type: ignore[return-value]

    def save_workflow_viewport(self, workflow_id: str, viewport: dict[str, Any]) -> None:
        if not workflow_id:
            return
        safe_vp = {
            "zoom": max(0.15, min(4.0, float(viewport.get("zoom", 1.0) or 1.0))),
            "cx": float(viewport.get("cx", 0.0) or 0.0),
            "cy": float(viewport.get("cy", 0.0) or 0.0),
        }
        self.conn.execute(
            "UPDATE workflows SET viewport_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(safe_vp), utc_now_iso(), workflow_id),
        )
        self.conn.commit()

    def list_workflow_nodes(self, workflow_id: str) -> list[dict[str, Any]]:
        if not workflow_id:
            return []
        rows = self.conn.execute(
            "SELECT * FROM workflow_nodes WHERE workflow_id = ? ORDER BY updated_at ASC, id ASC",
            (workflow_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if d.get("ref_type") == "file" and d.get("ref_id"):
                d["file_record"] = self.get_file_record(str(d["ref_id"]))
            else:
                d["file_record"] = None
            out.append(d)
        return out

    def find_workflow_node_by_ref(
        self, workflow_id: str, ref_type: str, ref_id: str
    ) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM workflow_nodes WHERE workflow_id = ? AND ref_type = ? AND ref_id = ? LIMIT 1",
            (workflow_id, ref_type, ref_id),
        ).fetchone()
        return dict(row) if row is not None else None

    def add_workflow_file_node(
        self,
        workflow_id: str,
        file_path: str | Path,
        *,
        x: float = 0.0,
        y: float = 0.0,
        allow_duplicate: bool = False,
        node_id: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Register file path (read-only!) and add a file node.

        Returns `(node_dict, created_bool)`. Never modifies or copies the original file.
        """
        rec = self.get_or_register_file(file_path, compute_hash=False)
        if not allow_duplicate:
            existing = self.find_workflow_node_by_ref(workflow_id, "file", str(rec["id"]))
            if existing is not None:
                existing["file_record"] = rec
                return existing, False
        nid = node_id or str(uuid.uuid4())
        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO workflow_nodes("
            "id, workflow_id, node_kind, ref_type, ref_id, title, note, step_kind, color, "
            "x, y, width, height, meta_json, updated_at"
            ") VALUES (?, ?, 'file', 'file', ?, ?, '', '', '', ?, ?, 210, 74, '{}', ?)",
            (nid, workflow_id, str(rec["id"]), str(rec.get("name") or Path(file_path).name), float(x), float(y), now),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_nodes WHERE id = ?", (nid,)).fetchone()
        out = dict(row)
        out["file_record"] = rec
        return out, True

    def update_workflow_node_positions(self, positions: dict[str, tuple[float, float]]) -> None:
        if not positions:
            return
        now = utc_now_iso()
        for node_id, (nx, ny) in positions.items():
            self.conn.execute(
                "UPDATE workflow_nodes SET x = ?, y = ?, updated_at = ? WHERE id = ?",
                (float(nx), float(ny), now, node_id),
            )
        self.conn.commit()

    def add_workflow_node(
        self,
        workflow_id: str,
        *,
        node_kind: str,
        title: str,
        step_kind: str = "",
        color: str = "",
        note: str = "",
        x: float = 0.0,
        y: float = 0.0,
        width: float = 216.0,
        height: float = 78.0,
        meta: dict[str, Any] | None = None,
        node_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a step or sticky note node on a workflow (never touches real files)."""
        nid = node_id or str(uuid.uuid4())
        now = utc_now_iso()
        meta_json = json.dumps(meta or {}, ensure_ascii=False)
        self.conn.execute(
            "INSERT INTO workflow_nodes("
            "id, workflow_id, node_kind, ref_type, ref_id, title, note, step_kind, color, "
            "x, y, width, height, meta_json, updated_at"
            ") VALUES (?, ?, ?, '', '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                nid,
                workflow_id,
                str(node_kind),
                str(title),
                str(note),
                str(step_kind),
                str(color),
                float(x),
                float(y),
                float(width),
                float(height),
                meta_json,
                now,
            ),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_nodes WHERE id = ?", (nid,)).fetchone()
        out = dict(row)
        out["file_record"] = None
        return out

    def update_workflow_node_meta(
        self,
        node_id: str,
        *,
        title: str | None = None,
        note: str | None = None,
        color: str | None = None,
        step_kind: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Update a step/sticky node's title, note, colour, step kind, or metadata (e.g. attached files)."""
        cur = self.conn.execute("SELECT * FROM workflow_nodes WHERE id = ?", (node_id,)).fetchone()
        if cur is None:
            return None
        new_title = str(cur["title"] or "") if title is None else str(title)
        new_note = str(cur["note"] or "") if note is None else str(note)
        new_color = str(cur["color"] or "") if color is None else str(color)
        new_sk = str(cur["step_kind"] or "") if step_kind is None else str(step_kind)
        new_meta = str(cur["meta_json"] or "{}") if meta is None else json.dumps(meta, ensure_ascii=False)
        self.conn.execute(
            "UPDATE workflow_nodes SET title = ?, note = ?, color = ?, step_kind = ?, "
            "meta_json = ?, updated_at = ? WHERE id = ?",
            (new_title, new_note, new_color, new_sk, new_meta, utc_now_iso(), node_id),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_nodes WHERE id = ?", (node_id,)).fetchone()
        return dict(row) if row is not None else None

    def delete_workflow_node(self, node_id: str) -> None:
        self.conn.execute(
            "DELETE FROM workflow_edges WHERE source_node_id = ? OR target_node_id = ?",
            (node_id, node_id),
        )
        self.conn.execute("DELETE FROM workflow_nodes WHERE id = ?", (node_id,))
        self.conn.commit()

    def list_workflow_edges(self, workflow_id: str) -> list[dict[str, Any]]:
        if not workflow_id:
            return []
        rows = self.conn.execute(
            "SELECT * FROM workflow_edges WHERE workflow_id = ? ORDER BY updated_at ASC, id ASC",
            (workflow_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def add_workflow_edge(
        self,
        workflow_id: str,
        source_node_id: str,
        target_node_id: str,
        *,
        source_port: str = "out",
        target_port: str = "in",
        edge_id: str | None = None,
        label: str = "",
        note: str = "",
    ) -> tuple[dict[str, Any] | None, bool]:
        """Add a directional connection between two distinct nodes (allows branch & join)."""
        if not workflow_id or not source_node_id or not target_node_id:
            return None, False
        if source_node_id == target_node_id:
            return None, False
        existing = self.conn.execute(
            "SELECT * FROM workflow_edges "
            "WHERE workflow_id = ? AND source_node_id = ? AND source_port = ? "
            "AND target_node_id = ? AND target_port = ? LIMIT 1",
            (workflow_id, source_node_id, source_port, target_node_id, target_port),
        ).fetchone()
        if existing is not None:
            return dict(existing), False
        eid = edge_id or str(uuid.uuid4())
        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO workflow_edges("
            "id, workflow_id, source_node_id, source_port, target_node_id, target_port, "
            "label, note, style_json, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)",
            (eid, workflow_id, source_node_id, source_port, target_node_id, target_port, str(label or ""), str(note or ""), now),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_edges WHERE id = ?", (eid,)).fetchone()
        return (dict(row) if row is not None else None), True

    def update_workflow_edge_endpoints(
        self,
        edge_id: str,
        source_node_id: str,
        target_node_id: str,
        *,
        source_port: str = "out",
        target_port: str = "in",
    ) -> tuple[dict[str, Any] | None, bool]:
        """Reconnect an existing edge to new endpoints (rejects self-loop or duplicate)."""
        cur = self.conn.execute("SELECT * FROM workflow_edges WHERE id = ?", (edge_id,)).fetchone()
        if cur is None or not source_node_id or not target_node_id or source_node_id == target_node_id:
            return None, False
        dup = self.conn.execute(
            "SELECT id FROM workflow_edges "
            "WHERE workflow_id = ? AND source_node_id = ? AND source_port = ? "
            "AND target_node_id = ? AND target_port = ? AND id != ? LIMIT 1",
            (cur["workflow_id"], source_node_id, source_port, target_node_id, target_port, edge_id),
        ).fetchone()
        if dup is not None:
            return None, False
        self.conn.execute(
            "UPDATE workflow_edges SET source_node_id = ?, source_port = ?, "
            "target_node_id = ?, target_port = ?, updated_at = ? WHERE id = ?",
            (source_node_id, source_port, target_node_id, target_port, utc_now_iso(), edge_id),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_edges WHERE id = ?", (edge_id,)).fetchone()
        return (dict(row) if row is not None else None), True

    def delete_workflow_edge(self, edge_id: str) -> None:
        self.conn.execute("DELETE FROM workflow_edges WHERE id = ?", (edge_id,))
        self.conn.commit()

    def update_workflow_edge_meta(
        self,
        edge_id: str,
        *,
        label: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any] | None:
        """Update an edge's short label and/or longer note without touching endpoints."""
        cur = self.conn.execute("SELECT * FROM workflow_edges WHERE id = ?", (edge_id,)).fetchone()
        if cur is None:
            return None
        new_label = str(cur["label"] or "") if label is None else " ".join(str(label).splitlines()).strip()
        new_note = str(cur["note"] or "") if note is None else str(note)
        self.conn.execute(
            "UPDATE workflow_edges SET label = ?, note = ?, updated_at = ? WHERE id = ?",
            (new_label, new_note, utc_now_iso(), edge_id),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_edges WHERE id = ?", (edge_id,)).fetchone()
        return dict(row) if row is not None else None

    def list_recent_workflow_edge_labels(self, limit: int = 12) -> list[str]:
        """Return distinct non-empty edge labels ordered most-recent first."""
        rows = self.conn.execute(
            "SELECT label, MAX(updated_at) AS last_used FROM workflow_edges "
            "WHERE TRIM(COALESCE(label, '')) != '' "
            "GROUP BY LOWER(TRIM(label)) "
            "ORDER BY last_used DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [str(r["label"]).strip() for r in rows if str(r["label"]).strip()]

    def list_workflow_groups(self, workflow_id: str) -> list[dict[str, Any]]:
        if not workflow_id:
            return []
        rows = self.conn.execute(
            "SELECT * FROM workflow_groups WHERE workflow_id = ? ORDER BY updated_at ASC, id ASC",
            (workflow_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def add_workflow_group(
        self,
        workflow_id: str,
        *,
        title: str = "Group",
        color: str = "#0078D4",
        x: float = 0.0,
        y: float = 0.0,
        width: float = 320.0,
        height: float = 180.0,
        meta: dict[str, Any] | None = None,
        group_id: str | None = None,
    ) -> dict[str, Any]:
        gid = group_id or str(uuid.uuid4())
        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO workflow_groups("
            "id, workflow_id, title, color, x, y, width, height, meta_json, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                gid,
                workflow_id,
                str(title or "Group"),
                str(color or "#0078D4"),
                float(x),
                float(y),
                float(width),
                float(height),
                json.dumps(meta or {}, ensure_ascii=False),
                now,
            ),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_groups WHERE id = ?", (gid,)).fetchone()
        return dict(row)

    def update_workflow_group(
        self,
        group_id: str,
        *,
        title: str | None = None,
        color: str | None = None,
        x: float | None = None,
        y: float | None = None,
        width: float | None = None,
        height: float | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        cur = self.conn.execute("SELECT * FROM workflow_groups WHERE id = ?", (group_id,)).fetchone()
        if cur is None:
            return None
        self.conn.execute(
            "UPDATE workflow_groups SET title=?, color=?, x=?, y=?, width=?, height=?, meta_json=?, updated_at=? WHERE id=?",
            (
                str(cur["title"]) if title is None else str(title),
                str(cur["color"]) if color is None else str(color),
                float(cur["x"]) if x is None else float(x),
                float(cur["y"]) if y is None else float(y),
                float(cur["width"]) if width is None else float(width),
                float(cur["height"]) if height is None else float(height),
                str(cur["meta_json"] or "{}") if meta is None else json.dumps(meta, ensure_ascii=False),
                utc_now_iso(),
                group_id,
            ),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_groups WHERE id = ?", (group_id,)).fetchone()
        return dict(row) if row is not None else None

    def delete_workflow_group(self, group_id: str) -> None:
        self.conn.execute("DELETE FROM workflow_groups WHERE id = ?", (group_id,))
        self.conn.commit()

    # ---------- Phase 9: Multi-workflow CRUD, Undo Snapshots, Job Links & Templates ----------

    def create_workflow(
        self,
        workspace_id: str,
        name: str,
        *,
        is_default: bool = False,
        job_id: str = "",
        workflow_id: str | None = None,
        viewport: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        target_ws = workspace_id or self.get_active_workspace_id()
        wf_id = workflow_id or str(uuid.uuid4())
        clean_name = (name or "New Workflow").strip() or "New Workflow"
        now = utc_now_iso()
        vp = json.dumps(viewport or {"zoom": 1.0, "cx": 0.0, "cy": 0.0})
        self.conn.execute(
            "INSERT INTO workflows(id, workspace_id, name, is_default, job_id, viewport_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (wf_id, target_ws, clean_name, 1 if is_default else 0, str(job_id or ""), vp, now, now),
        )
        self.conn.commit()
        return self.get_workflow(wf_id)  # type: ignore[return-value]

    def rename_workflow(self, workflow_id: str, new_name: str) -> dict[str, Any] | None:
        cleaned = (new_name or "").strip()
        if not workflow_id or not cleaned:
            return None
        self.conn.execute(
            "UPDATE workflows SET name = ?, updated_at = ? WHERE id = ?",
            (cleaned, utc_now_iso(), workflow_id),
        )
        self.conn.commit()
        return self.get_workflow(workflow_id)

    def set_workflow_job(self, workflow_id: str, job_id: str | None) -> dict[str, Any] | None:
        if not workflow_id:
            return None
        self.conn.execute(
            "UPDATE workflows SET job_id = ?, updated_at = ? WHERE id = ?",
            (str(job_id or ""), utc_now_iso(), workflow_id),
        )
        self.conn.commit()
        return self.get_workflow(workflow_id)

    def list_workflows_for_job(self, job_id: str) -> list[dict[str, Any]]:
        if not job_id:
            return []
        rows = self.conn.execute(
            "SELECT * FROM workflows WHERE job_id = ? ORDER BY is_default DESC, created_at ASC",
            (str(job_id),),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            dec = self._decode_workflow_row(r)
            if dec is not None:
                out.append(dec)
        return out

    def duplicate_workflow(
        self, workflow_id: str, new_name: str | None = None
    ) -> dict[str, Any] | None:
        src = self.get_workflow(workflow_id)
        if src is None:
            return None
        target_name = (new_name or f"{src['name']} (Copy)").strip()
        new_wf = self.create_workflow(
            str(src["workspace_id"]),
            target_name,
            is_default=False,
            job_id=str(src.get("job_id") or ""),
            viewport=src.get("viewport") or {"zoom": 1.0, "cx": 0.0, "cy": 0.0},
        )
        new_wf_id = str(new_wf["id"])
        id_map: dict[str, str] = {}
        now = utc_now_iso()

        for nd in self.list_workflow_nodes(workflow_id):
            new_nid = str(uuid.uuid4())
            id_map[str(nd["id"])] = new_nid
            self.conn.execute(
                "INSERT INTO workflow_nodes("
                "id, workflow_id, node_kind, ref_type, ref_id, title, note, step_kind, color, x, y, width, height, meta_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_nid, new_wf_id, nd["node_kind"], nd["ref_type"], nd["ref_id"],
                    nd["title"], nd["note"], nd["step_kind"], nd["color"],
                    nd["x"], nd["y"], nd["width"], nd["height"], nd["meta_json"], now,
                ),
            )

        for ed in self.list_workflow_edges(workflow_id):
            ns = id_map.get(str(ed["source_node_id"]))
            nt = id_map.get(str(ed["target_node_id"]))
            if not ns or not nt:
                continue
            self.conn.execute(
                "INSERT INTO workflow_edges("
                "id, workflow_id, source_node_id, source_port, target_node_id, target_port, label, note, style_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(uuid.uuid4()), new_wf_id, ns, ed["source_port"], nt, ed["target_port"],
                    ed["label"], ed["note"], ed.get("style_json") or "{}", now,
                ),
            )

        for gd in self.list_workflow_groups(workflow_id):
            try:
                gmeta = json.loads(gd.get("meta_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                gmeta = {}
            old_mems = gmeta.get("node_ids") if isinstance(gmeta, dict) else []
            gmeta["node_ids"] = [id_map[str(m)] for m in (old_mems or []) if str(m) in id_map]
            self.conn.execute(
                "INSERT INTO workflow_groups("
                "id, workflow_id, title, color, x, y, width, height, meta_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(uuid.uuid4()), new_wf_id, gd["title"], gd["color"],
                    gd["x"], gd["y"], gd["width"], gd["height"],
                    json.dumps(gmeta, ensure_ascii=False), now,
                ),
            )
        self.conn.commit()
        return self.get_workflow(new_wf_id)

    def delete_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        wf = self.get_workflow(workflow_id)
        if wf is None:
            return None
        snap = {
            "workflow": dict(wf),
            "nodes": [dict(r) for r in self.list_workflow_nodes(workflow_id)],
            "edges": [dict(r) for r in self.list_workflow_edges(workflow_id)],
            "groups": [dict(r) for r in self.list_workflow_groups(workflow_id)],
        }
        self.conn.execute("DELETE FROM workflow_groups WHERE workflow_id = ?", (workflow_id,))
        self.conn.execute("DELETE FROM workflow_edges WHERE workflow_id = ?", (workflow_id,))
        self.conn.execute("DELETE FROM workflow_nodes WHERE workflow_id = ?", (workflow_id,))
        self.conn.execute("DELETE FROM workflows WHERE id = ?", (workflow_id,))
        self.conn.commit()
        return snap

    def restore_workflow_snapshot(self, snap: dict[str, Any]) -> dict[str, Any] | None:
        wf = snap.get("workflow") if isinstance(snap, dict) else None
        if not isinstance(wf, dict) or not wf.get("id"):
            return None
        wf_id = str(wf["id"])
        now = utc_now_iso()
        self.conn.execute(
            "INSERT OR REPLACE INTO workflows("
            "id, workspace_id, name, is_default, job_id, viewport_json, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                wf_id, str(wf["workspace_id"]), str(wf["name"]), int(wf.get("is_default") or 0),
                str(wf.get("job_id") or ""), str(wf.get("viewport_json") or "{}"),
                str(wf.get("created_at") or now), now,
            ),
        )
        for nd in snap.get("nodes", []):
            self.conn.execute(
                "INSERT OR REPLACE INTO workflow_nodes("
                "id, workflow_id, node_kind, ref_type, ref_id, title, note, step_kind, color, x, y, width, height, meta_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    nd["id"], wf_id, nd["node_kind"], nd["ref_type"], nd["ref_id"],
                    nd["title"], nd["note"], nd["step_kind"], nd["color"],
                    nd["x"], nd["y"], nd["width"], nd["height"], nd["meta_json"], now,
                ),
            )
        for ed in snap.get("edges", []):
            self.conn.execute(
                "INSERT OR REPLACE INTO workflow_edges("
                "id, workflow_id, source_node_id, source_port, target_node_id, target_port, label, note, style_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ed["id"], wf_id, ed["source_node_id"], ed["source_port"],
                    ed["target_node_id"], ed["target_port"], ed["label"], ed["note"],
                    ed.get("style_json") or "{}", now,
                ),
            )
        for gd in snap.get("groups", []):
            self.conn.execute(
                "INSERT OR REPLACE INTO workflow_groups("
                "id, workflow_id, title, color, x, y, width, height, meta_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    gd["id"], wf_id, gd["title"], gd["color"], gd["x"], gd["y"],
                    gd["width"], gd["height"], gd.get("meta_json") or "{}", now,
                ),
            )
        self.conn.commit()
        return self.get_workflow(wf_id)

    def save_workflow_as_template(
        self, workflow_id: str, name: str, description: str = ""
    ) -> dict[str, Any]:
        """Save ONLY steps, sticky notes, arrows (labels/notes), and groups — NEVER any files."""
        clean_name = (name or "Workflow Template").strip() or "Workflow Template"
        kept_nodes: list[dict[str, Any]] = []
        id_to_idx: dict[str, int] = {}
        for nd in self.list_workflow_nodes(workflow_id):
            if str(nd.get("node_kind") or "file").lower() == "file":
                continue
            try:
                meta = json.loads(nd.get("meta_json") or "{}")
                if not isinstance(meta, dict):
                    meta = {}
            except (json.JSONDecodeError, TypeError):
                meta = {}
            # Strip attached file paths and reset step status to unlabeled for clean reuse
            meta.pop("attached_files", None)
            meta["status"] = "unlabeled"
            idx = len(kept_nodes)
            id_to_idx[str(nd["id"])] = idx
            kept_nodes.append(
                {
                    "node_kind": str(nd["node_kind"]),
                    "step_kind": str(nd.get("step_kind") or ""),
                    "title": str(nd.get("title") or ""),
                    "note": str(nd.get("note") or ""),
                    "color": str(nd.get("color") or ""),
                    "x": float(nd.get("x") or 0.0),
                    "y": float(nd.get("y") or 0.0),
                    "width": float(nd.get("width") or 216.0),
                    "height": float(nd.get("height") or 78.0),
                    "meta": meta,
                }
            )

        kept_edges: list[dict[str, Any]] = []
        for ed in self.list_workflow_edges(workflow_id):
            si = id_to_idx.get(str(ed["source_node_id"]))
            ti = id_to_idx.get(str(ed["target_node_id"]))
            if si is None or ti is None:
                continue
            kept_edges.append(
                {
                    "source_idx": si,
                    "source_port": str(ed.get("source_port") or "out"),
                    "target_idx": ti,
                    "target_port": str(ed.get("target_port") or "in"),
                    "label": str(ed.get("label") or ""),
                    "note": str(ed.get("note") or ""),
                }
            )

        kept_groups: list[dict[str, Any]] = []
        for gd in self.list_workflow_groups(workflow_id):
            try:
                gm = json.loads(gd.get("meta_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                gm = {}
            m_idxs = [id_to_idx[str(m)] for m in (gm.get("node_ids") or []) if str(m) in id_to_idx]
            if not m_idxs:
                continue
            kept_groups.append(
                {
                    "title": str(gd.get("title") or "Group"),
                    "color": str(gd.get("color") or "#0078D4"),
                    "x": float(gd.get("x") or 0.0),
                    "y": float(gd.get("y") or 0.0),
                    "width": float(gd.get("width") or 320.0),
                    "height": float(gd.get("height") or 180.0),
                    "node_idxs": m_idxs,
                }
            )

        tpl_id = str(uuid.uuid4())
        now = utc_now_iso()
        payload = {"nodes": kept_nodes, "edges": kept_edges, "groups": kept_groups}
        self.conn.execute(
            "INSERT INTO workflow_templates(id, name, description, template_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (tpl_id, clean_name, str(description or ""), json.dumps(payload, ensure_ascii=False), now, now),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM workflow_templates WHERE id = ?", (tpl_id,)).fetchone()
        res = dict(row)
        res["payload"] = payload
        return res

    def list_workflow_templates(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM workflow_templates ORDER BY created_at DESC, name COLLATE NOCASE"
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["payload"] = json.loads(d.get("template_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                d["payload"] = {"nodes": [], "edges": [], "groups": []}
            out.append(d)
        return out

    def delete_workflow_template(self, template_id: str) -> None:
        self.conn.execute("DELETE FROM workflow_templates WHERE id = ?", (template_id,))
        self.conn.commit()

    def create_workflow_from_template(
        self,
        workspace_id: str,
        template_id: str,
        name: str | None = None,
        *,
        job_id: str = "",
    ) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM workflow_templates WHERE id = ?", (template_id,)
        ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row["template_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            payload = {}
        wf_name = (name or str(row["name"]) or "New Workflow").strip()
        wf = self.create_workflow(workspace_id, wf_name, is_default=False, job_id=job_id)
        wf_id = str(wf["id"])
        idx_to_id: dict[int, str] = {}
        now = utc_now_iso()

        for idx, nd in enumerate(payload.get("nodes", [])):
            if str(nd.get("node_kind") or "").lower() == "file":
                continue
            nid = str(uuid.uuid4())
            idx_to_id[idx] = nid
            self.conn.execute(
                "INSERT INTO workflow_nodes("
                "id, workflow_id, node_kind, ref_type, ref_id, title, note, step_kind, color, x, y, width, height, meta_json, updated_at"
                ") VALUES (?, ?, ?, '', '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    nid, wf_id, str(nd.get("node_kind") or "step"),
                    str(nd.get("title") or ""), str(nd.get("note") or ""),
                    str(nd.get("step_kind") or ""), str(nd.get("color") or ""),
                    float(nd.get("x") or 0.0), float(nd.get("y") or 0.0),
                    float(nd.get("width") or 216.0), float(nd.get("height") or 78.0),
                    json.dumps(nd.get("meta") or {}, ensure_ascii=False), now,
                ),
            )
        for ed in payload.get("edges", []):
            src = idx_to_id.get(int(ed.get("source_idx", -1)))
            tgt = idx_to_id.get(int(ed.get("target_idx", -1)))
            if not src or not tgt:
                continue
            self.conn.execute(
                "INSERT INTO workflow_edges("
                "id, workflow_id, source_node_id, source_port, target_node_id, target_port, label, note, style_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)",
                (
                    str(uuid.uuid4()), wf_id, src, str(ed.get("source_port") or "out"),
                    tgt, str(ed.get("target_port") or "in"),
                    str(ed.get("label") or ""), str(ed.get("note") or ""), now,
                ),
            )
        for gd in payload.get("groups", []):
            mems = [idx_to_id[int(i)] for i in gd.get("node_idxs", []) if int(i) in idx_to_id]
            if not mems:
                continue
            self.conn.execute(
                "INSERT INTO workflow_groups("
                "id, workflow_id, title, color, x, y, width, height, meta_json, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(uuid.uuid4()), wf_id, str(gd.get("title") or "Group"),
                    str(gd.get("color") or "#0078D4"),
                    float(gd.get("x") or 0.0), float(gd.get("y") or 0.0),
                    float(gd.get("width") or 320.0), float(gd.get("height") or 180.0),
                    json.dumps({"node_ids": mems}, ensure_ascii=False), now,
                ),
            )
        self.conn.commit()
        return self.get_workflow(wf_id)

    def add_workspace_file(self, file_path: str | Path, *, workspace_id: str | None = None) -> dict[str, Any]:
        target_ws = workspace_id or self.get_active_workspace_id()
        rec = self.get_or_register_file(file_path, compute_hash=True)
        now = utc_now_iso()
        existing = self.conn.execute(
            "SELECT id FROM workspace_items WHERE workspace_id = ? AND item_type = 'file' AND item_id = ?",
            (target_ws, rec["id"]),
        ).fetchone()
        if existing:
            # Re-adding must never downgrade done; promote only unlabeled -> in_progress
            if str(rec.get("status") or "unlabeled") in ("", "unlabeled"):
                self.conn.execute(
                    "UPDATE files SET status = 'in_progress', updated_at = ? WHERE id = ? AND status IN ('', 'unlabeled')",
                    (now, rec["id"]),
                )
                self._update_fts_for_file(rec["id"])
                self.conn.commit()
                rec = self.get_file_record(rec["id"]) or rec
            return {
                "workspace_id": existing["id"],
                "ws_id": target_ws,
                "item_type": "file",
                "item_id": rec["id"],
                "record": rec,
                "already_present": True,
            }
        max_ord = int(
            self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) FROM workspace_items WHERE workspace_id = ?",
                (target_ws,),
            ).fetchone()[0]
        )
        wid = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO workspace_items(id, workspace_id, item_type, item_id, sort_order, added_at) "
            "VALUES (?, ?, 'file', ?, ?, ?)",
            (wid, target_ws, rec["id"], max_ord + 1, now),
        )
        # Mark unlabeled files as in_progress when added to a workspace (never downgrade done!)
        cur_status = str(rec.get("status") or "unlabeled")
        if cur_status in ("", "unlabeled"):
            self.conn.execute(
                "UPDATE files SET status = 'in_progress', updated_at = ? WHERE id = ? AND status IN ('', 'unlabeled')",
                (now, rec["id"]),
            )
            self._update_fts_for_file(rec["id"])
        self._touch_workspace(target_ws)
        self.conn.commit()
        refreshed = self.get_file_record(rec["id"]) or rec
        return {
            "workspace_id": wid,
            "ws_id": target_ws,
            "item_type": "file",
            "item_id": rec["id"],
            "record": refreshed,
            "already_present": False,
        }

    def reorder_workspace_items(self, workspace_id: str, ordered_row_ids: list[str]) -> None:
        """Persist explicit card order in `workspace_items.sort_order` for one workspace."""
        ws_id = str(workspace_id)
        seen: set[str] = set()
        idx = 0
        for rid in ordered_row_ids:
            s = str(rid)
            if not s or s in seen:
                continue
            seen.add(s)
            self.conn.execute(
                "UPDATE workspace_items SET sort_order = ? WHERE id = ? AND workspace_id = ?",
                (idx, s, ws_id),
            )
            idx += 1
        rem = self.conn.execute(
            "SELECT id FROM workspace_items WHERE workspace_id = ? ORDER BY sort_order, added_at",
            (ws_id,),
        ).fetchall()
        for r in rem:
            rid = str(r["id"])
            if rid not in seen:
                self.conn.execute(
                    "UPDATE workspace_items SET sort_order = ? WHERE id = ? AND workspace_id = ?",
                    (idx, rid, ws_id),
                )
                idx += 1
        self._touch_workspace(ws_id)
        self.conn.commit()

    def add_workspace_item_ref(
        self,
        item_type: str,
        item_id: str,
        *,
        workspace_id: str,
    ) -> dict[str, Any]:
        """Add an existing file or screenshot reference into `workspace_id` without touching disk."""
        target_ws = str(workspace_id)
        itype = str(item_type)
        iid = str(item_id)
        existing = self.conn.execute(
            "SELECT id FROM workspace_items WHERE workspace_id = ? AND item_type = ? AND item_id = ?",
            (target_ws, itype, iid),
        ).fetchone()
        if existing:
            return {
                "workspace_id": str(existing["id"]),
                "ws_id": target_ws,
                "item_type": itype,
                "item_id": iid,
                "already_present": True,
            }
        max_ord = int(
            self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) FROM workspace_items WHERE workspace_id = ?",
                (target_ws,),
            ).fetchone()[0]
        )
        wid = str(uuid.uuid4())
        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO workspace_items(id, workspace_id, item_type, item_id, sort_order, added_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (wid, target_ws, itype, iid, max_ord + 1, now),
        )
        self._sync_item_status_from_membership(itype, iid)
        self._touch_workspace(target_ws)
        self.conn.commit()
        return {
            "workspace_id": wid,
            "ws_id": target_ws,
            "item_type": itype,
            "item_id": iid,
            "already_present": False,
        }

    def add_workspace_screenshot(
        self,
        media_dir: Path,
        png_bytes: bytes,
        *,
        title: str = "",
        note: str = "",
        width_px: int = 0,
        height_px: int = 0,
        source_kind: str = "clipboard",
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        import hashlib

        target_ws = workspace_id or self.get_active_workspace_id()
        sid = str(uuid.uuid4())
        ws_dir = media_dir / "workspace"
        ws_dir.mkdir(parents=True, exist_ok=True)
        rel = f"workspace/{sid}.png"
        dest = media_dir / Path(*rel.split("/"))
        dest.write_bytes(png_bytes)
        sha = hashlib.sha256(png_bytes).hexdigest()

        if not title:
            count = int(self.conn.execute("SELECT COUNT(*) FROM workspace_screenshots").fetchone()[0]) + 1
            title = f"Screenshot {count}"

        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO workspace_screenshots("
            "id, title, source_kind, image_relpath, sha256, width_px, height_px, note, status, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'in_progress', ?, ?)",
            (sid, title.strip(), source_kind, rel, sha, width_px, height_px, note, now, now),
        )
        max_ord = int(
            self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) FROM workspace_items WHERE workspace_id = ?",
                (target_ws,),
            ).fetchone()[0]
        )
        wid = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO workspace_items(id, workspace_id, item_type, item_id, sort_order, added_at) "
            "VALUES (?, ?, 'screenshot', ?, ?, ?)",
            (wid, target_ws, sid, max_ord + 1, now),
        )
        self._touch_workspace(target_ws)
        self.conn.commit()
        rec = self.get_workspace_screenshot(sid)
        return {
            "workspace_id": wid,
            "ws_id": target_ws,
            "item_type": "screenshot",
            "item_id": sid,
            "record": rec,
        }

    def _ensure_exports_tables(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS exports ("
            "id TEXT PRIMARY KEY, "
            "bundle_dir TEXT NOT NULL, "
            "mode TEXT NOT NULL DEFAULT 'references', "
            "created_at TEXT NOT NULL)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS export_items ("
            "export_id TEXT NOT NULL REFERENCES exports(id) ON DELETE CASCADE, "
            "item_type TEXT NOT NULL CHECK (item_type IN ('file', 'screenshot')), "
            "item_id TEXT NOT NULL, "
            "PRIMARY KEY (export_id, item_type, item_id))"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_export_items_lookup ON export_items(item_type, item_id)"
        )

    def record_export(
        self,
        bundle_dir: str | Path,
        mode: str,
        file_ids: list[str],
        screenshot_ids: list[str],
    ) -> str:
        """Record a verified export folder and the exact items inside it."""
        export_id = str(uuid.uuid4())
        now = utc_now_iso()
        clean_mode = "resources" if mode == "resources" else "references"
        self.conn.execute(
            "INSERT INTO exports(id, bundle_dir, mode, created_at) VALUES (?, ?, ?, ?)",
            (export_id, str(bundle_dir), clean_mode, now),
        )
        for fid in dict.fromkeys(f for f in file_ids if f):
            self.conn.execute(
                "INSERT OR IGNORE INTO export_items(export_id, item_type, item_id) VALUES (?, 'file', ?)",
                (export_id, fid),
            )
        for sid in dict.fromkeys(s for s in screenshot_ids if s):
            self.conn.execute(
                "INSERT OR IGNORE INTO export_items(export_id, item_type, item_id) VALUES (?, 'screenshot', ?)",
                (export_id, sid),
            )
        self.conn.commit()
        return export_id

    def list_exports(self) -> list[dict[str, Any]]:
        """Return all recorded exports for background existence verification."""
        rows = self.conn.execute(
            "SELECT id, bundle_dir, mode, created_at FROM exports ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def reconcile_missing_exports(self, missing_export_ids: list[str]) -> dict[str, list[str]]:
        """Downgrade Done status for items whose last reachable export folder was deleted.

        Notes, labels, tags, and marks are preserved. Legacy Done items with no export_items
        record are intentionally left untouched.
        """
        ids = [eid for eid in dict.fromkeys(missing_export_ids) if eid]
        if not ids:
            return {"files": [], "screenshots": []}

        placeholders = ",".join("?" for _ in ids)
        affected_rows = self.conn.execute(
            f"SELECT DISTINCT item_type, item_id FROM export_items WHERE export_id IN ({placeholders})",
            ids,
        ).fetchall()
        self.conn.execute(f"DELETE FROM exports WHERE id IN ({placeholders})", ids)

        now = utc_now_iso()
        changed_files: list[str] = []
        changed_shots: list[str] = []

        for r in affected_rows:
            item_type = str(r["item_type"])
            item_id = str(r["item_id"])
            still_exported = self.conn.execute(
                "SELECT 1 FROM export_items WHERE item_type = ? AND item_id = ? LIMIT 1",
                (item_type, item_id),
            ).fetchone()
            if still_exported is not None:
                continue

            in_workspace = (
                self.conn.execute(
                    "SELECT 1 FROM workspace_items WHERE item_type = ? AND item_id = ? LIMIT 1",
                    (item_type, item_id),
                ).fetchone()
                is not None
            )
            new_status = "in_progress" if in_workspace else "unlabeled"

            if item_type == "file":
                cur = self.conn.execute(
                    "UPDATE files SET status = ?, updated_at = ? WHERE id = ? AND status = 'done'",
                    (new_status, now, item_id),
                )
                if cur.rowcount:
                    self._update_fts_for_file(item_id)
                    changed_files.append(item_id)
            elif item_type == "screenshot":
                cur = self.conn.execute(
                    "UPDATE workspace_screenshots SET status = ?, updated_at = ? WHERE id = ? AND status = 'done'",
                    (new_status, now, item_id),
                )
                if cur.rowcount:
                    changed_shots.append(item_id)

        self.conn.commit()
        return {"files": changed_files, "screenshots": changed_shots}

    def mark_exported_items_done(
        self, file_ids: list[str], screenshot_ids: list[str]
    ) -> int:
        """Mark successfully exported workspace files and screenshots as 'done'."""
        now = utc_now_iso()
        updated = 0
        for fid in dict.fromkeys(f for f in file_ids if f):
            cur = self.conn.execute(
                "UPDATE files SET status = 'done', updated_at = ? WHERE id = ? AND status != 'done'",
                (now, fid),
            )
            if cur.rowcount:
                self._update_fts_for_file(fid)
                updated += cur.rowcount
        for sid in dict.fromkeys(s for s in screenshot_ids if s):
            cur = self.conn.execute(
                "UPDATE workspace_screenshots SET status = 'done', updated_at = ? WHERE id = ? AND status != 'done'",
                (now, sid),
            )
            updated += cur.rowcount
        if updated:
            self.conn.commit()
        return updated

    def get_workspace_screenshot(self, screenshot_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM workspace_screenshots WHERE id = ?", (screenshot_id,)
        ).fetchone()
        return dict(row) if row else None

    def update_workspace_screenshot(
        self, screenshot_id: str, *, title: str | None = None, note: str | None = None
    ) -> dict[str, Any] | None:
        cur = self.get_workspace_screenshot(screenshot_id)
        if cur is None:
            return None
        new_title = title.strip() if title is not None else cur["title"]
        new_note = note if note is not None else cur["note"]
        now = utc_now_iso()
        self.conn.execute(
            "UPDATE workspace_screenshots SET title = ?, note = ?, updated_at = ? WHERE id = ?",
            (new_title or cur["title"], new_note, now, screenshot_id),
        )
        self.conn.commit()
        return self.get_workspace_screenshot(screenshot_id)

    def set_workspace_item_status(self, item_type: str, item_id: str, status: str) -> bool:
        """Explicitly set status ('unlabeled'|'in_progress'|'done') on a file or screenshot."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: {status}")
        now = utc_now_iso()
        if item_type == "file":
            cur = self.conn.execute(
                "UPDATE files SET status = ?, status_manual = 1, updated_at = ? WHERE id = ?",
                (status, now, item_id),
            )
            if cur.rowcount == 0:
                return False
            self._update_fts_for_file(item_id)
            self.conn.commit()
            return True
        if item_type == "screenshot":
            cur = self.conn.execute(
                "UPDATE workspace_screenshots SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, item_id),
            )
            self.conn.commit()
            return cur.rowcount > 0
        return False

    def list_workspace_items(self, workspace_id: str | None = None) -> list[dict[str, Any]]:
        target_ws = workspace_id or self.get_active_workspace_id()
        rows = self.conn.execute(
            "SELECT id, workspace_id, item_type, item_id, sort_order, added_at "
            "FROM workspace_items WHERE workspace_id = ? ORDER BY sort_order, added_at",
            (target_ws,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if r["item_type"] == "file":
                rec = self.get_file_record(r["item_id"])
                if rec is None:
                    continue
                out.append(
                    {
                        "workspace_id": r["id"],
                        "ws_id": r["workspace_id"],
                        "item_type": "file",
                        "item_id": r["item_id"],
                        "name": rec["name"],
                        "record": rec,
                    }
                )
            else:
                rec = self.get_workspace_screenshot(r["item_id"])
                if rec is None:
                    continue
                out.append(
                    {
                        "workspace_id": r["id"],
                        "ws_id": r["workspace_id"],
                        "item_type": "screenshot",
                        "item_id": r["item_id"],
                        "name": rec["title"] or "Screenshot",
                        "record": rec,
                    }
                )
        return out

    def remove_workspace_item(self, workspace_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT id, workspace_id, item_type, item_id, sort_order, added_at "
            "FROM workspace_items WHERE id = ?",
            (workspace_id,),
        ).fetchone()
        if row is None:
            return None
        snap = dict(row)
        self.conn.execute("DELETE FROM workspace_items WHERE id = ?", (workspace_id,))
        self._sync_item_status_from_membership(str(row["item_type"]), str(row["item_id"]))
        self._touch_workspace(str(row["workspace_id"]))
        self.conn.commit()
        return snap

    def restore_workspace_item_snapshot(self, snapshot: dict[str, Any]) -> bool:
        """Restore a removed workspace item link into its workspace (undo Remove)."""
        ws_id = snapshot.get("workspace_id")
        if not ws_id or self.get_workspace(ws_id) is None:
            return False
        self.conn.execute(
            "INSERT OR IGNORE INTO workspace_items(id, workspace_id, item_type, item_id, sort_order, added_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                snapshot["id"],
                ws_id,
                snapshot["item_type"],
                snapshot["item_id"],
                snapshot["sort_order"],
                snapshot["added_at"],
            ),
        )
        self._sync_item_status_from_membership(str(snapshot["item_type"]), str(snapshot["item_id"]))
        self._touch_workspace(ws_id)
        self.conn.commit()
        return True

    # ------------------------------------------------------------------
    # Non-destructive image / screenshot marks & crop (Phase 3)
    # ------------------------------------------------------------------

    def _ensure_image_marks_tables(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS image_marks ("
            "id TEXT PRIMARY KEY, "
            "owner_kind TEXT NOT NULL CHECK (owner_kind IN ('screenshot', 'file')), "
            "owner_id TEXT NOT NULL, "
            "kind TEXT NOT NULL, "
            "element_type TEXT NOT NULL DEFAULT '', "
            "number_index INTEGER, "
            "geometry_json TEXT NOT NULL, "
            "style_json TEXT NOT NULL, "
            "text_content TEXT NOT NULL DEFAULT '', "
            "note TEXT NOT NULL DEFAULT '', "
            "z_order INTEGER NOT NULL DEFAULT 0, "
            "updated_at TEXT NOT NULL)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_image_marks_owner ON image_marks(owner_kind, owner_id)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS image_crops ("
            "owner_kind TEXT NOT NULL CHECK (owner_kind IN ('screenshot', 'file')), "
            "owner_id TEXT NOT NULL, "
            "crop_json TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, "
            "PRIMARY KEY (owner_kind, owner_id))"
        )

    def get_image_marks(self, owner_kind: str, owner_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM image_marks WHERE owner_kind = ? AND owner_id = ? "
            "ORDER BY z_order, updated_at",
            (owner_kind, owner_id),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["geometry"] = json.loads(d.get("geometry_json") or "{}")
            except json.JSONDecodeError:
                d["geometry"] = {}
            try:
                d["style"] = json.loads(d.get("style_json") or "{}")
            except json.JSONDecodeError:
                d["style"] = {}
            out.append(d)
        return out

    def get_image_crop(self, owner_kind: str, owner_id: str) -> dict[str, float] | None:
        row = self.conn.execute(
            "SELECT crop_json FROM image_crops WHERE owner_kind = ? AND owner_id = ?",
            (owner_kind, owner_id),
        ).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["crop_json"])
            if all(k in data for k in ("x", "y", "w", "h")) and float(data["w"]) > 2 and float(data["h"]) > 2:
                return {k: float(data[k]) for k in ("x", "y", "w", "h")}
        except (ValueError, TypeError, json.JSONDecodeError):
            pass
        return None

    def replace_image_state(
        self,
        owner_kind: str,
        owner_id: str,
        marks: list[dict[str, Any]],
        crop: dict[str, float] | None,
    ) -> None:
        """Atomically persist the full list of marks and optional non-destructive crop."""
        now = utc_now_iso()
        self.conn.execute(
            "DELETE FROM image_marks WHERE owner_kind = ? AND owner_id = ?",
            (owner_kind, owner_id),
        )
        for idx, m in enumerate(marks):
            mid = m.get("id") or str(uuid.uuid4())
            self.conn.execute(
                "INSERT INTO image_marks("
                "id, owner_kind, owner_id, kind, element_type, number_index, "
                "geometry_json, style_json, text_content, note, z_order, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mid,
                    owner_kind,
                    owner_id,
                    m.get("kind", "rect"),
                    m.get("element_type", ""),
                    m.get("number_index"),
                    json.dumps(m.get("geometry") or {}),
                    json.dumps(m.get("style") or {}),
                    m.get("text_content", ""),
                    m.get("note", ""),
                    idx,
                    now,
                ),
            )
        self.conn.execute(
            "DELETE FROM image_crops WHERE owner_kind = ? AND owner_id = ?",
            (owner_kind, owner_id),
        )
        if crop and float(crop.get("w", 0)) > 2 and float(crop.get("h", 0)) > 2:
            self.conn.execute(
                "INSERT INTO image_crops(owner_kind, owner_id, crop_json, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (owner_kind, owner_id, json.dumps(crop), now),
            )
        self.conn.commit()

    def clear_workspace(self, workspace_id: str | None = None) -> None:
        target_ws = workspace_id or self.get_active_workspace_id()
        affected = self.conn.execute(
            "SELECT DISTINCT item_type, item_id FROM workspace_items WHERE workspace_id = ?",
            (target_ws,),
        ).fetchall()
        self.conn.execute("DELETE FROM workspace_items WHERE workspace_id = ?", (target_ws,))
        for r in affected:
            self._sync_item_status_from_membership(str(r["item_type"]), str(r["item_id"]))
        self._touch_workspace(target_ws)
        self.conn.commit()

    def get_note_name_lookup(self, file_ids: list[str] | None = None) -> dict[str, str]:
        lookup: dict[str, str] = {}
        if file_ids is not None:
            if not file_ids:
                return {}
            ws_ids = [fid[3:] for fid in file_ids if str(fid).startswith("ws:")]
            wf_ws_ids = [fid[3:] for fid in file_ids if str(fid).startswith("wf:")]
            raw_ids = [
                fid
                for fid in file_ids
                if not str(fid).startswith("ws:") and not str(fid).startswith("wf:")
            ]
            if raw_ids:
                placeholders = ",".join("?" for _ in raw_ids)
                for r in self.conn.execute(
                    f"SELECT id, name FROM files WHERE id IN ({placeholders})", raw_ids
                ).fetchall():
                    lookup[str(r["id"])] = str(r["name"])
                for r in self.conn.execute(
                    f"SELECT id, title FROM workspace_screenshots WHERE id IN ({placeholders})", raw_ids
                ).fetchall():
                    lookup[str(r["id"])] = str(r["title"] or "Screenshot")
            if ws_ids:
                ph = ",".join("?" for _ in ws_ids)
                for r in self.conn.execute(
                    f"SELECT id, name FROM workspaces WHERE id IN ({ph})", ws_ids
                ).fetchall():
                    lookup[f"ws:{r['id']}"] = str(r["name"])
            if wf_ws_ids:
                ph = ",".join("?" for _ in wf_ws_ids)
                for r in self.conn.execute(
                    f"SELECT id FROM workspaces WHERE id IN ({ph})", wf_ws_ids
                ).fetchall():
                    lookup[f"wf:{r['id']}"] = "Workflow"
            return lookup
        for r in self.conn.execute("SELECT id, name FROM files").fetchall():
            lookup[str(r["id"])] = str(r["name"])
        for r in self.conn.execute("SELECT id, title FROM workspace_screenshots").fetchall():
            lookup[str(r["id"])] = str(r["title"] or "Screenshot")
        for r in self.conn.execute("SELECT id, name FROM workspaces").fetchall():
            lookup[f"ws:{r['id']}"] = str(r["name"])
            lookup[f"wf:{r['id']}"] = "Workflow"
        return lookup

    def get_references_in_note(self, file_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT f.id, f.name, f.path_kind, f.rel_path, f.status, l.client_brand, l.note "
            "FROM note_mentions m "
            "JOIN files f ON f.id = m.target_file_id "
            "LEFT JOIN file_labels l ON l.file_id = f.id "
            "WHERE m.source_file_id = ? ORDER BY f.name COLLATE NOCASE",
            (file_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["resolved_path"] = str(resolve_stored_path(d["path_kind"], d["rel_path"], self.library_root))
            out.append(d)
        return out

    def get_mentions_of_file(self, target_file_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT f.id, f.name, f.path_kind, f.rel_path, f.status, l.client_brand, l.note "
            "FROM note_mentions m "
            "JOIN files f ON f.id = m.source_file_id "
            "LEFT JOIN file_labels l ON l.file_id = f.id "
            "WHERE m.target_file_id = ? ORDER BY f.name COLLATE NOCASE",
            (target_file_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["resolved_path"] = str(resolve_stored_path(d["path_kind"], d["rel_path"], self.library_root))
            out.append(d)
        return out

    @staticmethod
    def _build_workspace_display_names(ws_items: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, str]]:
        """Return `(display_names, folder_names)` keyed by `item_id` for workspace items.

        Files with unique names (case-insensitive) display as just their filename.
        When two or more files in the workspace share the same name, their parent folder
        name is appended as `name (Folder)` (widening by one ancestor if folders collide).
        Screenshots always display as their title (or `"Screenshot"`).
        """
        file_counts: dict[str, int] = {}
        file_parents: dict[str, Path] = {}
        folder_names: dict[str, str] = {}
        display_names: dict[str, str] = {}

        for ws in ws_items:
            iid = ws["item_id"]
            rec = ws["record"]
            if ws["item_type"] == "file":
                name = str(rec.get("name") or "")
                key = name.lower()
                file_counts[key] = file_counts.get(key, 0) + 1
                raw_path = str(rec.get("resolved_path") or "")
                parent = Path(raw_path).parent if raw_path else Path()
                file_parents[iid] = parent
                folder_names[iid] = parent.name if raw_path else ""
                display_names[iid] = name
            else:
                title = str(rec.get("title") or "").strip() or "Screenshot"
                folder_names[iid] = ""
                display_names[iid] = title

        dup_keys = {k for k, cnt in file_counts.items() if cnt > 1}
        if dup_keys:
            by_name: dict[str, list[dict[str, Any]]] = {}
            for ws in ws_items:
                if ws["item_type"] != "file":
                    continue
                name = str(ws["record"].get("name") or "")
                key = name.lower()
                if key in dup_keys:
                    by_name.setdefault(key, []).append(ws)
            for group in by_name.values():
                # Start with immediate parent folder name; widen if two duplicates share it.
                short_folders = [folder_names.get(ws["item_id"], "") for ws in group]
                has_folder_collision = len({f.lower() for f in short_folders}) < len(short_folders)
                for ws in group:
                    iid = ws["item_id"]
                    name = str(ws["record"].get("name") or "")
                    parent = file_parents.get(iid, Path())
                    if has_folder_collision and parent.parent and parent.parent.name:
                        folder_lbl = f"{parent.parent.name}/{parent.name}" if parent.name else parent.parent.name
                    else:
                        folder_lbl = folder_names.get(iid, "")
                    if folder_lbl:
                        folder_names[iid] = folder_lbl
                        display_names[iid] = f"{name} ({folder_lbl})"
        return display_names, folder_names

    def get_workspace_display_name_lookup(self, workspace_id: str | None = None) -> dict[str, str]:
        """Return `{item_id: display_name}` for items in the active (or specified) workspace."""
        target_ws = workspace_id or self.get_active_workspace_id()
        display_names, _ = self._build_workspace_display_names(self.list_workspace_items(target_ws))
        return display_names

    def search_reference_candidates(
        self,
        query: str = "",
        *,
        exclude_file_id: str | None = None,
        workspace_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """List ONLY items currently in the active (or specified) Workspace.

        Existing `[[ref:<uuid>]]` links in saved notes remain valid via `get_note_name_lookup()`.
        """
        q = (query or "").strip()
        ql = q.lower()
        target_ws = workspace_id or self.get_active_workspace_id()
        ws_items = self.list_workspace_items(target_ws)
        display_names, folder_names = self._build_workspace_display_names(ws_items)
        results: list[dict[str, Any]] = []

        for ws in ws_items:
            iid = ws["item_id"]
            if exclude_file_id and iid == exclude_file_id:
                continue
            rec = ws["record"]
            dname = display_names.get(iid, "")
            fname = folder_names.get(iid, "")
            if ws["item_type"] == "file":
                hay = f"{rec['name']} {dname} {fname} {rec.get('client_brand','')} {rec.get('note','')} {rec.get('style_tags_raw','')}".lower()
                if q and ql not in hay:
                    continue
                entry = dict(rec)
                entry["ref_kind"] = "file"
                entry["in_workspace"] = True
                entry["folder_name"] = fname
                entry["display_name"] = dname or rec["name"]
                results.append(entry)
            else:
                title = rec.get("title") or "Screenshot"
                hay = f"{title} {rec.get('note','')}".lower()
                if q and ql not in hay:
                    continue
                results.append(
                    {
                        "id": iid,
                        "name": title,
                        "display_name": dname or title,
                        "folder_name": "",
                        "ref_kind": "screenshot",
                        "in_workspace": True,
                        "status": "screenshot",
                        "client_brand": "",
                        "note": rec.get("note") or "",
                        "resolved_path": "",
                    }
                )
            if len(results) >= limit:
                return results
        return results

    @staticmethod
    def _fuzzy_score(query_lower: str, text_lower: str) -> int:
        """Return match score (>0) for substring or subsequence fuzzy match, else 0."""
        if not query_lower:
            return 100
        if query_lower in text_lower:
            return 100 + (20 if text_lower.startswith(query_lower) else 0)
        # Subsequence fuzzy match
        qi = 0
        qlen = len(query_lower)
        for ch in text_lower:
            if ch == query_lower[qi]:
                qi += 1
                if qi >= qlen:
                    return 40
        return 0

    def search_rich_reference_candidates(
        self,
        query: str = "",
        *,
        exclude_file_id: str | None = None,
        workspace_id: str | None = None,
        limit: int = 80,
        recent_cap: int = 25,
    ) -> list[dict[str, Any]]:
        """Rich @-link suggestions prioritized as:
        1. Active workspace files & captures ("In Workspace" / "Capture")
        2. Other workspaces ("Workspace", `id = "ws:<uuid>"`)
        3. Recent tracked library files ("File", capped for speed)
        """
        ql = (query or "").strip().lower()
        target_ws = workspace_id or self.get_active_workspace_id()
        ws_items = self.list_workspace_items(target_ws)
        display_names, folder_names = self._build_workspace_display_names(ws_items)
        seen_file_ids: set[str] = set()
        results: list[dict[str, Any]] = []

        # 0. Active workspace's non-empty Workflow canvas (pre-defined name: "Workflow")
        if target_ws:
            wf_sum = self.get_workspace_workflow_summary(target_ws, include_details=False)
            if wf_sum["has_content"]:
                wf_score = self._fuzzy_score(ql, "workflow canvas flow graph steps")
                if wf_score > 0:
                    results.append(
                        {
                            "id": f"wf:{target_ws}",
                            "name": "Workflow",
                            "display_name": "Workflow",
                            "folder_name": "",
                            "ref_kind": "workflow",
                            "category": "Workflow",
                            "node_count": int(wf_sum["node_count"]),
                            "edge_count": int(wf_sum["edge_count"]),
                            "in_workspace": True,
                            "status": "workflow",
                            "resolved_path": "",
                        }
                    )

        # 1. Active workspace items (prioritized first)
        ws_scored: list[tuple[int, dict[str, Any]]] = []
        for ws in ws_items:
            iid = str(ws["item_id"])
            if exclude_file_id and iid == exclude_file_id:
                continue
            rec = ws["record"]
            dname = display_names.get(iid, "")
            fname = folder_names.get(iid, "")
            if ws["item_type"] == "file":
                seen_file_ids.add(iid)
                name = str(rec["name"])
                score = self._fuzzy_score(ql, f"{dname or name} {name} {fname}".lower())
                if score <= 0:
                    continue
                entry = dict(rec)
                entry["ref_kind"] = "file"
                entry["category"] = "In Workspace"
                entry["in_workspace"] = True
                entry["folder_name"] = fname
                entry["display_name"] = dname or name
                ws_scored.append((score, entry))
            else:
                title = str(rec.get("title") or "Screenshot")
                score = self._fuzzy_score(ql, f"{dname or title} {title}".lower())
                if score <= 0:
                    continue
                ws_scored.append(
                    (
                        score,
                        {
                            "id": iid,
                            "name": title,
                            "display_name": dname or title,
                            "folder_name": "",
                            "ref_kind": "screenshot",
                            "category": "Capture",
                            "in_workspace": True,
                            "status": "screenshot",
                            "resolved_path": "",
                        },
                    )
                )
        ws_scored.sort(key=lambda t: (-t[0], t[1]["display_name"].lower()))
        results.extend(e for _s, e in ws_scored)

        # 2. Other workspaces (cross-reference links with ws:<id>)
        if len(results) < limit:
            other_scored: list[tuple[int, dict[str, Any]]] = []
            for w in self.list_workspaces():
                wid = str(w["id"])
                if wid == target_ws:
                    continue
                wname = str(w.get("name") or "Workspace")
                score = self._fuzzy_score(ql, wname.lower())
                if score <= 0:
                    continue
                other_scored.append(
                    (
                        score,
                        {
                            "id": f"ws:{wid}",
                            "name": wname,
                            "display_name": wname,
                            "folder_name": "",
                            "ref_kind": "workspace",
                            "category": "Workspace",
                            "item_count": int(w.get("item_count") or 0),
                            "in_workspace": False,
                            "resolved_path": "",
                        },
                    )
                )
            other_scored.sort(key=lambda t: (-t[0], t[1]["display_name"].lower()))
            results.extend(e for _s, e in other_scored[: max(0, limit - len(results))])

        # 3. Recent / tracked library files (capped cleanly for speed)
        if len(results) < limit and recent_cap > 0:
            rows = self.conn.execute(
                "SELECT id, name, path_kind, rel_path, status, missing, updated_at "
                "FROM files ORDER BY updated_at DESC LIMIT ?",
                (max(recent_cap * 3, 60),),
            ).fetchall()
            recent_scored: list[tuple[int, dict[str, Any]]] = []
            for r in rows:
                fid = str(r["id"])
                if fid in seen_file_ids or (exclude_file_id and fid == exclude_file_id):
                    continue
                name = str(r["name"])
                resolved = str(resolve_stored_path(r["path_kind"], r["rel_path"], self.library_root))
                score = self._fuzzy_score(ql, f"{name} {resolved}".lower())
                if score <= 0:
                    continue
                recent_scored.append(
                    (
                        score,
                        {
                            "id": fid,
                            "name": name,
                            "display_name": name,
                            "folder_name": Path(resolved).parent.name,
                            "ref_kind": "file",
                            "category": "File",
                            "in_workspace": False,
                            "status": str(r["status"] or "unlabeled"),
                            "missing": int(r["missing"] or 0),
                            "resolved_path": resolved,
                        },
                    )
                )
                if len(recent_scored) >= recent_cap:
                    break
            recent_scored.sort(key=lambda t: (-t[0], t[1]["display_name"].lower()))
            results.extend(e for _s, e in recent_scored[: max(0, limit - len(results))])

        return results[:limit]

    # ------------------------------------------------------------------
    # Phase 2: Global Search & Filters (FTS5 + structured filters)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Editable Label Panel schema (fields & choice lists)
    # ------------------------------------------------------------------

    FIELD_TYPES = (
        ("short_text", "Short text"),
        ("long_text", "Long text"),
        ("dropdown", "Dropdown"),
        ("multi_select", "Multi-select"),
        ("checkbox", "Checkbox"),
        ("number", "Number"),
        ("date", "Date"),
        ("tags", "Tags"),
    )

    DEFAULT_BUILTIN_FIELDS = (
        ("client_brand", "Client / Brand", "short_text", [], 0, 1, 1, 0, "e.g. Demo Studio", "The customer or brand name this design belongs to."),
        ("note", "Note", "long_text", [], 1, 1, 1, 0, "e.g. Keep foil margin 2 mm clear", "Notes or instructions for the design agent. Type @ to link an item."),
        ("product", "Product", "dropdown", ["Notebook", "Catalog", "Calendar", "Journal"], 2, 1, 1, 1, "e.g. Notebook", "The product or publication this design is for."),
        ("design_type", "Design Type", "dropdown", ["Cover", "Banner", "Poster", "Logo"], 3, 1, 1, 1, "e.g. Cover", "The type of artwork you are creating."),
        ("production_type", "Production", "dropdown", ["Offset", "Dai", "Punch", "Sheet"], 4, 1, 1, 1, "e.g. Offset", "The printing or cutting process used in production."),
        ("approval_status", "Approval", "dropdown", ["Draft", "Sent", "Changes asked", "Approved", "Rejected"], 5, 1, 1, 1, "e.g. Draft", "Where this design stands with the client right now."),
        ("style_tags_raw", "Style Tags", "tags", [], 6, 1, 1, 1, "e.g. minimal, foil", "Short keywords to filter and find similar designs later."),
    )

    _LEGACY_DEFAULT_OPTIONS = {
        "product": {"notebook", "journal", "catalog", "calendar"},
        "design_type": {"sticker", "box"},
        "approval_status": {"draft", "in review", "approved", "rejected", "on hold"},
    }

    DEFAULT_LIST_ITEMS = (
        # statuses
        ("status", "unlabeled", "Unlabeled", "#8B8B8B", 0),
        ("status", "in_progress", "In Progress", "#CCA700", 1),
        ("status", "done", "Done", "#73C991", 2),
        # link types
        ("link_type", "same_job", "Same job", "", 0),
        ("link_type", "same_brand_set", "Same brand / set", "", 1),
        ("link_type", "revision_of", "Revision of", "", 2),
        ("link_type", "dai_punch_sheet_of", "Dai / Punch / Sheet of", "", 3),
        ("link_type", "approved_version_of", "Approved version of", "", 4),
        ("link_type", "inspired_by", "Inspired by", "", 5),
        ("link_type", "custom", "Custom", "", 6),
        # job steps
        ("job_step", "design", "Design", "", 0),
        ("job_step", "dai", "Dai", "", 1),
        ("job_step", "punch", "Punch", "", 2),
        ("job_step", "sheet", "Sheet", "", 3),
        ("job_step", "confirmed", "Confirmed", "", 4),
    )

    def _ensure_label_schema_tables(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS label_field_defs ("
            "field_key TEXT PRIMARY KEY, "
            "label TEXT NOT NULL, "
            "field_type TEXT NOT NULL CHECK ("
            "  field_type IN ('short_text','long_text','dropdown','multi_select','checkbox','number','date','tags')"
            "), "
            "options_json TEXT NOT NULL DEFAULT '[]', "
            "sort_order INTEGER NOT NULL DEFAULT 0, "
            "visible INTEGER NOT NULL DEFAULT 1, "
            "is_builtin INTEGER NOT NULL DEFAULT 0, "
            "is_advanced INTEGER NOT NULL DEFAULT 0, "
            "placeholder TEXT NOT NULL DEFAULT '', "
            "help_text TEXT NOT NULL DEFAULT '', "
            "updated_at TEXT NOT NULL)"
        )
        # Safe additive migration for existing DBs missing placeholder / help_text
        existing_cols = {
            r[1] for r in self.conn.execute("PRAGMA table_info(label_field_defs)").fetchall()
        }
        if "placeholder" not in existing_cols:
            self.conn.execute("ALTER TABLE label_field_defs ADD COLUMN placeholder TEXT NOT NULL DEFAULT ''")
        if "help_text" not in existing_cols:
            self.conn.execute("ALTER TABLE label_field_defs ADD COLUMN help_text TEXT NOT NULL DEFAULT ''")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS label_lists ("
            "list_kind TEXT NOT NULL CHECK (list_kind IN ('status','element_type','link_type','job_step')), "
            "item_key TEXT NOT NULL, "
            "label TEXT NOT NULL, "
            "color TEXT NOT NULL DEFAULT '', "
            "sort_order INTEGER NOT NULL DEFAULT 0, "
            "is_active INTEGER NOT NULL DEFAULT 1, "
            "PRIMARY KEY (list_kind, item_key))"
        )
        now = utc_now_iso()
        if int(self.conn.execute("SELECT COUNT(*) FROM label_field_defs").fetchone()[0]) == 0:
            for key, label, ftype, opts, order, vis, builtin, adv, ph, ht in self.DEFAULT_BUILTIN_FIELDS:
                self.conn.execute(
                    "INSERT OR IGNORE INTO label_field_defs("
                    "field_key, label, field_type, options_json, sort_order, visible, is_builtin, is_advanced, "
                    "placeholder, help_text, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, label, ftype, json.dumps(opts, ensure_ascii=False), order, vis, builtin, adv, ph, ht, now),
                )
            self.set_meta("label_schema_v2_migrated", "1")
        else:
            migrated = self.get_meta("label_schema_v2_migrated", "")
            if not migrated:
                for key, _label, _ftype, new_opts, _order, _vis, _builtin, _adv, ph, ht in self.DEFAULT_BUILTIN_FIELDS:
                    row = self.conn.execute(
                        "SELECT options_json, placeholder, help_text FROM label_field_defs WHERE field_key = ?",
                        (key,),
                    ).fetchone()
                    if row is None:
                        continue
                    cur_ph = (row["placeholder"] or "").strip() or ph
                    cur_ht = (row["help_text"] or "").strip() or ht
                    try:
                        cur_opts = [str(o).strip() for o in json.loads(row["options_json"] or "[]") if str(o).strip()]
                    except (json.JSONDecodeError, TypeError):
                        cur_opts = []
                    if key == "production_type":
                        # Keep ALL current values; add Offset, Dai, Punch, Sheet if missing
                        seen_low = {o.lower() for o in cur_opts}
                        merged_opts = list(cur_opts)
                        for req in new_opts:
                            if req.lower() not in seen_low:
                                merged_opts.append(req)
                                seen_low.add(req.lower())
                    elif key in self._LEGACY_DEFAULT_OPTIONS:
                        legacy = self._LEGACY_DEFAULT_OPTIONS[key]
                        # Start with requested defaults, keeping any custom values the user added
                        merged_opts = list(new_opts)
                        seen_low = {o.lower() for o in merged_opts}
                        for existing_opt in cur_opts:
                            if existing_opt.lower() not in legacy and existing_opt.lower() not in seen_low:
                                merged_opts.append(existing_opt)
                                seen_low.add(existing_opt.lower())
                    else:
                        merged_opts = cur_opts
                    self.conn.execute(
                        "UPDATE label_field_defs SET options_json = ?, placeholder = ?, help_text = ?, updated_at = ? "
                        "WHERE field_key = ?",
                        (json.dumps(merged_opts, ensure_ascii=False), cur_ph, cur_ht, now, key),
                    )
                self.set_meta("label_schema_v2_migrated", "1")
        if int(self.conn.execute("SELECT COUNT(*) FROM label_lists").fetchone()[0]) == 0:
            for lkind, ikey, lbl, color, order in self.DEFAULT_LIST_ITEMS:
                self.conn.execute(
                    "INSERT OR IGNORE INTO label_lists(list_kind, item_key, label, color, sort_order, is_active) "
                    "VALUES (?, ?, ?, ?, ?, 1)",
                    (lkind, ikey, lbl, color, order),
                )
        self.conn.commit()

    def list_label_fields(self, *, visible_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM label_field_defs"
        if visible_only:
            sql += " WHERE visible = 1"
        sql += " ORDER BY sort_order, label COLLATE NOCASE"
        rows = self.conn.execute(sql).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["options"] = list(json.loads(d.get("options_json") or "[]"))
            except (json.JSONDecodeError, TypeError):
                d["options"] = []
            out.append(d)
        return out

    def get_label_field(self, field_key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM label_field_defs WHERE field_key = ?", (field_key,)
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        try:
            d["options"] = list(json.loads(d.get("options_json") or "[]"))
        except (json.JSONDecodeError, TypeError):
            d["options"] = []
        return d

    def add_custom_label_field(
        self,
        label: str,
        field_type: str = "short_text",
        *,
        options: list[str] | None = None,
        is_advanced: bool = False,
        placeholder: str = "",
        help_text: str = "",
    ) -> dict[str, Any]:
        import re

        cleaned = (label or "").strip()
        if not cleaned:
            raise ValueError("Field label cannot be empty.")
        valid_types = {k for k, _ in self.FIELD_TYPES}
        if field_type not in valid_types:
            raise ValueError(f"Unsupported field type: {field_type}")
        slug = re.sub(r"[^a-z0-9]+", "_", cleaned.lower()).strip("_") or "field"
        key = f"custom_{slug}"
        existing = {r[0] for r in self.conn.execute("SELECT field_key FROM label_field_defs").fetchall()}
        n = 2
        while key in existing:
            key = f"custom_{slug}_{n}"
            n += 1
        max_ord = int(self.conn.execute("SELECT COALESCE(MAX(sort_order), -1) FROM label_field_defs").fetchone()[0])
        now = utc_now_iso()
        opts = [o.strip() for o in (options or []) if o.strip()]
        self.conn.execute(
            "INSERT INTO label_field_defs("
            "field_key, label, field_type, options_json, sort_order, visible, is_builtin, is_advanced, "
            "placeholder, help_text, updated_at"
            ") VALUES (?, ?, ?, ?, ?, 1, 0, ?, ?, ?, ?)",
            (
                key,
                cleaned,
                field_type,
                json.dumps(opts, ensure_ascii=False),
                max_ord + 1,
                1 if is_advanced else 0,
                placeholder.strip(),
                help_text.strip(),
                now,
            ),
        )
        self.conn.commit()
        return self.get_label_field(key)  # type: ignore[return-value]

    def update_label_field(
        self,
        field_key: str,
        *,
        label: str | None = None,
        field_type: str | None = None,
        options: list[str] | None = None,
        visible: bool | None = None,
        sort_order: int | None = None,
        is_advanced: bool | None = None,
        placeholder: str | None = None,
        help_text: str | None = None,
    ) -> dict[str, Any]:
        cur = self.get_label_field(field_key)
        if cur is None:
            raise KeyError(field_key)
        new_label = label.strip() if label is not None else cur["label"]
        if not new_label:
            raise ValueError("Field label cannot be empty.")
        new_type = field_type if field_type is not None else cur["field_type"]
        if cur["is_builtin"]:
            # Built-in columns keep compatible core type
            new_type = cur["field_type"]
        new_opts = [o.strip() for o in options if o.strip()] if options is not None else cur["options"]
        new_vis = int(bool(visible)) if visible is not None else int(cur["visible"])
        new_ord = int(sort_order) if sort_order is not None else int(cur["sort_order"])
        new_adv = int(bool(is_advanced)) if is_advanced is not None else int(cur["is_advanced"])
        new_ph = placeholder.strip() if placeholder is not None else str(cur.get("placeholder") or "")
        new_ht = help_text.strip() if help_text is not None else str(cur.get("help_text") or "")
        self.conn.execute(
            "UPDATE label_field_defs SET label = ?, field_type = ?, options_json = ?, "
            "visible = ?, sort_order = ?, is_advanced = ?, placeholder = ?, help_text = ?, updated_at = ? "
            "WHERE field_key = ?",
            (
                new_label,
                new_type,
                json.dumps(new_opts, ensure_ascii=False),
                new_vis,
                new_ord,
                new_adv,
                new_ph,
                new_ht,
                utc_now_iso(),
                field_key,
            ),
        )
        self.conn.commit()
        return self.get_label_field(field_key)  # type: ignore[return-value]

    def remember_field_option(self, field_key: str, value: str) -> bool:
        """Append a newly typed dropdown value to its saved choices if not already present."""
        cleaned = (value or "").strip()
        if not cleaned:
            return False
        cur = self.get_label_field(field_key)
        if cur is None or cur.get("field_type") not in ("dropdown", "multi_select"):
            return False
        opts = list(cur.get("options") or [])
        if any(str(o).strip().lower() == cleaned.lower() for o in opts):
            return False
        opts.append(cleaned)
        self.conn.execute(
            "UPDATE label_field_defs SET options_json = ?, updated_at = ? WHERE field_key = ?",
            (json.dumps(opts, ensure_ascii=False), utc_now_iso(), field_key),
        )
        self.conn.commit()
        return True

    def reorder_label_fields(self, ordered_keys: list[str]) -> None:
        now = utc_now_iso()
        for idx, key in enumerate(ordered_keys):
            self.conn.execute(
                "UPDATE label_field_defs SET sort_order = ?, updated_at = ? WHERE field_key = ?",
                (idx, now, key),
            )
        self.conn.commit()

    def count_label_field_usage(self, field_key: str) -> int:
        if field_key in ("client_brand", "note", "product", "design_type", "production_type", "approval_status", "style_tags_raw"):
            return int(
                self.conn.execute(
                    f"SELECT COUNT(*) FROM file_labels WHERE TRIM(COALESCE({field_key}, '')) != ''"
                ).fetchone()[0]
            )
        rows = self.conn.execute("SELECT custom_fields_json FROM file_labels").fetchall()
        used = 0
        for r in rows:
            try:
                data = json.loads(r[0] or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            val = data.get(field_key)
            if val not in (None, "", [], False):
                used += 1
        return used

    def delete_label_field(self, field_key: str) -> None:
        cur = self.get_label_field(field_key)
        if cur is None:
            return
        if cur["is_builtin"]:
            # Hide built-in fields instead of dropping database columns
            self.update_label_field(field_key, visible=False)
            return
        self.conn.execute("DELETE FROM label_field_defs WHERE field_key = ?", (field_key,))
        self.conn.commit()

    def reset_label_schema_to_default(self) -> None:
        """Restore default field labels, order, visibility & choice lists WITHOUT losing saved data."""
        now = utc_now_iso()
        for key, label, ftype, opts, order, vis, builtin, adv, ph, ht in self.DEFAULT_BUILTIN_FIELDS:
            self.conn.execute(
                "INSERT INTO label_field_defs("
                "field_key, label, field_type, options_json, sort_order, visible, is_builtin, is_advanced, "
                "placeholder, help_text, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(field_key) DO UPDATE SET "
                "label=excluded.label, field_type=excluded.field_type, options_json=excluded.options_json, "
                "sort_order=excluded.sort_order, visible=excluded.visible, is_advanced=excluded.is_advanced, "
                "placeholder=excluded.placeholder, help_text=excluded.help_text, updated_at=excluded.updated_at",
                (key, label, ftype, json.dumps(opts, ensure_ascii=False), order, vis, builtin, adv, ph, ht, now),
            )
        for lkind, ikey, lbl, color, order in self.DEFAULT_LIST_ITEMS:
            self.conn.execute(
                "INSERT INTO label_lists(list_kind, item_key, label, color, sort_order, is_active) "
                "VALUES (?, ?, ?, ?, ?, 1) "
                "ON CONFLICT(list_kind, item_key) DO UPDATE SET "
                "label=excluded.label, color=excluded.color, sort_order=excluded.sort_order, is_active=1",
                (lkind, ikey, lbl, color, order),
            )
        self.conn.commit()

    def list_choice_items(self, list_kind: str, *, active_only: bool = True) -> list[dict[str, Any]]:
        if list_kind == "element_type":
            rows = self.list_element_types(active_only=active_only)
            return [
                {
                    "list_kind": "element_type",
                    "item_key": str(r["id"]),
                    "label": r["name"],
                    "color": "",
                    "sort_order": r["sort_order"],
                    "is_active": r["is_active"],
                }
                for r in rows
            ]
        sql = "SELECT * FROM label_lists WHERE list_kind = ?"
        if active_only:
            sql += " AND is_active = 1"
        sql += " ORDER BY sort_order, label COLLATE NOCASE"
        return [dict(r) for r in self.conn.execute(sql, (list_kind,)).fetchall()]

    def add_choice_item(self, list_kind: str, label: str, *, color: str = "") -> dict[str, Any]:
        import re

        cleaned = (label or "").strip()
        if not cleaned:
            raise ValueError("Choice name cannot be empty.")
        if list_kind == "element_type":
            r = self.add_element_type(cleaned)
            return {"list_kind": "element_type", "item_key": str(r["id"]), "label": r["name"], "color": "", "sort_order": r["sort_order"], "is_active": 1}
        slug = re.sub(r"[^a-z0-9]+", "_", cleaned.lower()).strip("_") or "item"
        existing = {
            r[0]
            for r in self.conn.execute("SELECT item_key FROM label_lists WHERE list_kind = ?", (list_kind,)).fetchall()
        }
        key = slug
        n = 2
        while key in existing:
            key = f"{slug}_{n}"
            n += 1
        max_ord = int(
            self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) FROM label_lists WHERE list_kind = ?",
                (list_kind,),
            ).fetchone()[0]
        )
        self.conn.execute(
            "INSERT INTO label_lists(list_kind, item_key, label, color, sort_order, is_active) VALUES (?, ?, ?, ?, ?, 1)",
            (list_kind, key, cleaned, color.strip(), max_ord + 1),
        )
        self.conn.commit()
        return dict(
            self.conn.execute(
                "SELECT * FROM label_lists WHERE list_kind = ? AND item_key = ?", (list_kind, key)
            ).fetchone()
        )

    def update_choice_item(
        self,
        list_kind: str,
        item_key: str,
        *,
        label: str | None = None,
        color: str | None = None,
        is_active: bool | None = None,
    ) -> None:
        if list_kind == "element_type":
            tid = int(item_key)
            if label is not None:
                self.rename_element_type(tid, label)
            if is_active is not None:
                self.conn.execute("UPDATE element_types SET is_active = ? WHERE id = ?", (1 if is_active else 0, tid))
                self.conn.commit()
            return
        cur = self.conn.execute(
            "SELECT * FROM label_lists WHERE list_kind = ? AND item_key = ?", (list_kind, item_key)
        ).fetchone()
        if cur is None:
            return
        new_lbl = label.strip() if label is not None else cur["label"]
        if not new_lbl:
            raise ValueError("Choice name cannot be empty.")
        new_col = color.strip() if color is not None else cur["color"]
        new_act = int(bool(is_active)) if is_active is not None else int(cur["is_active"])
        self.conn.execute(
            "UPDATE label_lists SET label = ?, color = ?, is_active = ? WHERE list_kind = ? AND item_key = ?",
            (new_lbl, new_col, new_act, list_kind, item_key),
        )
        self.conn.commit()

    def count_choice_usage(self, list_kind: str, item_key: str, label: str = "") -> int:
        if list_kind == "status":
            return int(self.conn.execute("SELECT COUNT(*) FROM files WHERE status = ?", (item_key,)).fetchone()[0])
        if list_kind == "link_type":
            return int(self.conn.execute("SELECT COUNT(*) FROM links WHERE link_type = ?", (item_key,)).fetchone()[0])
        if list_kind == "job_step":
            return int(self.conn.execute("SELECT COUNT(*) FROM group_items WHERE step_role = ?", (item_key,)).fetchone()[0])
        if list_kind == "element_type":
            c1 = int(self.conn.execute("SELECT COUNT(*) FROM image_marks WHERE element_type = ?", (label,)).fetchone()[0])
            c2 = int(self.conn.execute("SELECT COUNT(*) FROM annotations WHERE element_type = ?", (label,)).fetchone()[0])
            c3 = int(self.conn.execute("SELECT COUNT(*) FROM cdr_objects WHERE element_type = ?", (label,)).fetchone()[0])
            return c1 + c2 + c3
        return 0

    def delete_choice_item(self, list_kind: str, item_key: str) -> None:
        if list_kind == "element_type":
            self.delete_element_type(int(item_key))
            return
        self.conn.execute("DELETE FROM label_lists WHERE list_kind = ? AND item_key = ?", (list_kind, item_key))
        self.conn.commit()

    def reorder_choice_items(self, list_kind: str, ordered_item_keys: list[str]) -> None:
        if list_kind == "element_type":
            for idx, item_key in enumerate(ordered_item_keys):
                self.conn.execute(
                    "UPDATE element_types SET sort_order = ? WHERE id = ?",
                    (idx, int(item_key)),
                )
        else:
            for idx, item_key in enumerate(ordered_item_keys):
                self.conn.execute(
                    "UPDATE label_lists SET sort_order = ? WHERE list_kind = ? AND item_key = ?",
                    (idx, list_kind, str(item_key)),
                )
        self.conn.commit()

    def _update_fts_for_file(self, file_id: str) -> None:
        if not getattr(self, "_fts_enabled", False):
            return
        rec = self.get_file_record(file_id)
        self.conn.execute("DELETE FROM search_fts WHERE file_id = ?", (file_id,))
        if rec is None:
            self.conn.commit()
            return
        groups_text = " ".join(g["name"] for g in self.get_groups_for_file(file_id))
        note_text = note_plain_display(rec.get("note") or "", self.get_note_name_lookup(extract_ref_ids(rec.get("note") or "")))
        custom_parts: list[str] = []
        for _k, v in (rec.get("custom_fields") or {}).items():
            if isinstance(v, list):
                custom_parts.extend(str(x) for x in v if x)
            elif isinstance(v, bool):
                if v:
                    custom_parts.append("yes")
            elif v not in (None, ""):
                custom_parts.append(str(v))
        custom_text = " ".join(custom_parts)
        self.conn.execute(
            "INSERT INTO search_fts(file_id, name, rel_path, client_brand, product, "
            "design_type, production_type, approval_status, tags, note, groups_text, custom_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                file_id,
                rec.get("name") or "",
                rec.get("rel_path") or "",
                rec.get("client_brand") or "",
                rec.get("product") or "",
                rec.get("design_type") or "",
                rec.get("production_type") or "",
                rec.get("approval_status") or "",
                rec.get("style_tags_raw") or "",
                note_text,
                groups_text,
                custom_text,
            ),
        )
        self.conn.commit()

    def rebuild_search_index(self) -> None:
        if not getattr(self, "_fts_enabled", False):
            return
        self.conn.execute("DELETE FROM search_fts")
        self.conn.commit()
        ids = [r[0] for r in self.conn.execute("SELECT id FROM files").fetchall()]
        for fid in ids:
            self._update_fts_for_file(fid)

    def search_files(
        self,
        query: str = "",
        *,
        status: str = "",
        tag: str = "",
        production_type: str = "",
        ext: str = "",
        group_id: str = "",
        has_note: bool = False,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        """Search across all tracked files using FTS5 (with safe LIKE fallback) + filters."""
        q = (query or "").strip()
        clauses: list[str] = []
        params: list[Any] = []

        if q:
            if getattr(self, "_fts_enabled", False):
                # Quote each token with prefix matching for safe offline search
                tokens = [tok.replace('"', "") for tok in q.split() if tok.strip()]
                if tokens:
                    fts_expr = " AND ".join(f'"{tok}"*' for tok in tokens)
                    clauses.append("f.id IN (SELECT file_id FROM search_fts WHERE search_fts MATCH ?)")
                    params.append(fts_expr)
            else:
                like = f"%{q}%"
                clauses.append(
                    "(f.name LIKE ? OR f.rel_path LIKE ? OR COALESCE(l.client_brand,'') LIKE ? "
                    "OR COALESCE(l.note,'') LIKE ? OR COALESCE(l.style_tags_raw,'') LIKE ?)"
                )
                params.extend([like, like, like, like, like])

        if status in VALID_STATUSES:
            clauses.append("f.status = ?")
            params.append(status)
        if tag.strip():
            clauses.append(
                "EXISTS (SELECT 1 FROM file_tags ft JOIN tags t ON t.id = ft.tag_id "
                "WHERE ft.file_id = f.id AND t.name = ? COLLATE NOCASE)"
            )
            params.append(tag.strip())
        if production_type.strip():
            clauses.append("LOWER(COALESCE(l.production_type,'')) = LOWER(?)")
            params.append(production_type.strip())
        if ext.strip():
            norm_ext = ext.strip().lower()
            if not norm_ext.startswith("."):
                norm_ext = "." + norm_ext
            clauses.append("f.ext = ?")
            params.append(norm_ext)
        if group_id.strip():
            clauses.append(
                "EXISTS (SELECT 1 FROM group_items gi "
                "WHERE gi.group_id = ? AND gi.entity_type = 'file' AND gi.entity_id = f.id)"
            )
            params.append(group_id.strip())
        if has_note:
            clauses.append("TRIM(COALESCE(l.note,'')) != ''")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT f.*, COALESCE(l.client_brand,'') AS client_brand, "
            "COALESCE(l.product,'') AS product, "
            "COALESCE(l.design_type,'') AS design_type, "
            "COALESCE(l.production_type,'') AS production_type, "
            "COALESCE(l.approval_status,'') AS approval_status, "
            "COALESCE(l.style_tags_raw,'') AS style_tags_raw, "
            "COALESCE(l.note,'') AS note "
            "FROM files f LEFT JOIN file_labels l ON l.file_id = f.id "
            f"{where} ORDER BY f.updated_at DESC, f.name COLLATE NOCASE LIMIT ?"
        )
        params.append(limit)
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            # Fallback if user typed tricky FTS syntax
            return []
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["resolved_path"] = str(resolve_stored_path(d["path_kind"], d["rel_path"], self.library_root))
            out.append(d)
        return out
