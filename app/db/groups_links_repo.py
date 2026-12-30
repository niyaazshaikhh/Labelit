"""Groups/jobs CRUD, group memberships, typed links, and note mentions."""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Any

from app.db.constants import LINK_TYPE_LABELS, VALID_LINK_TYPES, VALID_STATUSES, utc_now_iso
from app.db.mentions import extract_ref_ids
from app.services.filesystem import resolve_stored_path


class GroupsLinksMixin:
    """Groups/jobs CRUD, group memberships, typed links, and note mentions."""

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
