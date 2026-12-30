"""File registration, lookup, labels, element types, tags, and bulk edits."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
import uuid

from app.db.constants import VALID_STATUSES, utc_now_iso
from app.services.filesystem import compute_sha256, resolve_stored_path, to_stored_path


class FilesMixin:
    """File registration, lookup, labels, element types, tags, and bulk edits."""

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

    def _hidden_tag_keys(self) -> set[str]:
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
    # Multi-format file annotations (PDF pages, text line spans, timestamps)
    # ------------------------------------------------------------------

    def list_file_annotations(self, file_id: str, *, kind: str = "") -> list[dict[str, Any]]:
        if kind:
            rows = self.conn.execute(
                "SELECT * FROM file_annotations WHERE file_id = ? AND kind = ? "
                "ORDER BY created_at, id",
                (file_id, kind),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM file_annotations WHERE file_id = ? ORDER BY created_at, id",
                (file_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["anchor"] = json.loads(d.get("anchor_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                d["anchor"] = {}
            out.append(d)
        return out

    def add_file_annotation(
        self,
        file_id: str,
        kind: str,
        anchor: dict[str, Any],
        *,
        label: str = "",
        tag: str = "",
        note: str = "",
        color: str = "",
    ) -> dict[str, Any]:
        if kind not in ("pdf_page", "text_span", "media_timestamp"):
            raise ValueError(f"Unsupported annotation kind: {kind}")
        aid = str(uuid.uuid4())
        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO file_annotations("
            "id, file_id, kind, anchor_json, label, tag, note, color, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                aid,
                file_id,
                kind,
                json.dumps(anchor or {}),
                label.strip(),
                tag.strip(),
                note.strip(),
                color.strip(),
                now,
                now,
            ),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM file_annotations WHERE id = ?", (aid,)).fetchone()
        d = dict(row)
        d["anchor"] = dict(anchor or {})
        return d

    def delete_file_annotation(self, annotation_id: str) -> bool:
        cur = self.conn.execute("DELETE FROM file_annotations WHERE id = ?", (annotation_id,))
        self.conn.commit()
        return cur.rowcount > 0
