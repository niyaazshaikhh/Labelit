"""Workspaces CRUD, items, screenshots, exports tracking, and image marks/crops."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from app.db.constants import VALID_STATUSES, utc_now_iso
from app.services.filesystem import compute_sha256, resolve_stored_path


class WorkspacesMixin:
    """Workspaces CRUD, items, screenshots, exports tracking, and image marks/crops."""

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
        d.setdefault("domain_id", "graphic_packaging")
        if not d.get("domain_id"):
            d["domain_id"] = "graphic_packaging"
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

    def get_workspace_domain(self, workspace_id: str | None = None) -> str:
        target_ws = workspace_id or self.get_active_workspace_id()
        row = self.conn.execute(
            "SELECT domain_id FROM workspaces WHERE id = ?",
            (target_ws,),
        ).fetchone()
        val = str(row["domain_id"]).strip() if row and row["domain_id"] else ""
        return val or "graphic_packaging"

    def set_workspace_domain(self, workspace_id: str, domain_id: str) -> dict[str, Any]:
        """Switch a workspace's Domain Pack losslessly (never deletes any saved labels/fields)."""
        target_id = (domain_id or "").strip() or "graphic_packaging"
        self.conn.execute(
            "UPDATE workspaces SET domain_id = ?, updated_at = ? WHERE id = ?",
            (target_id, utc_now_iso(), str(workspace_id)),
        )
        self.conn.commit()
        ws = self.get_workspace(str(workspace_id))
        if ws is None:
            raise KeyError(workspace_id)
        return ws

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

    def count_workspace_items(self, workspace_id: str | None = None) -> int:
        """Fast indexed count of items in a workspace (no record loading or JSON decode)."""
        target_ws = workspace_id or self.get_active_workspace_id()
        row = self.conn.execute(
            "SELECT COUNT(*) FROM workspace_items WHERE workspace_id = ?",
            (target_ws,),
        ).fetchone()
        return int(row[0]) if row else 0

    def list_workspace_items(self, workspace_id: str | None = None) -> list[dict[str, Any]]:
        target_ws = workspace_id or self.get_active_workspace_id()
        rows = self.conn.execute(
            "SELECT id, workspace_id, item_type, item_id, sort_order, added_at "
            "FROM workspace_items WHERE workspace_id = ? ORDER BY sort_order, added_at",
            (target_ws,),
        ).fetchall()
        if not rows:
            return []

        file_ids = [str(r["item_id"]) for r in rows if r["item_type"] == "file"]
        shot_ids = [str(r["item_id"]) for r in rows if r["item_type"] != "file"]
        chunk_size = 450

        files_map: dict[str, dict[str, Any]] = {}
        for i in range(0, len(file_ids), chunk_size):
            batch = file_ids[i : i + chunk_size]
            ph = ",".join("?" for _ in batch)
            frows = self.conn.execute(
                "SELECT f.*, l.client_brand, l.product, l.design_type, l.production_type, "
                "l.approval_status, l.style_tags_raw, l.note, l.custom_fields_json, "
                "l.updated_at AS label_updated_at "
                "FROM files f LEFT JOIN file_labels l ON l.file_id = f.id "
                f"WHERE f.id IN ({ph})",
                batch,
            ).fetchall()
            for fr in frows:
                data = dict(fr)
                data["resolved_path"] = str(
                    resolve_stored_path(data["path_kind"], data["rel_path"], self.library_root)
                )
                try:
                    data["custom_fields"] = json.loads(data.get("custom_fields_json") or "{}")
                except json.JSONDecodeError:
                    data["custom_fields"] = {}
                files_map[str(data["id"])] = data

        shots_map: dict[str, dict[str, Any]] = {}
        for i in range(0, len(shot_ids), chunk_size):
            batch = shot_ids[i : i + chunk_size]
            ph = ",".join("?" for _ in batch)
            srows = self.conn.execute(
                f"SELECT * FROM workspace_screenshots WHERE id IN ({ph})",
                batch,
            ).fetchall()
            for sr in srows:
                d = dict(sr)
                shots_map[str(d["id"])] = d

        out: list[dict[str, Any]] = []
        for r in rows:
            iid = str(r["item_id"])
            if r["item_type"] == "file":
                rec = files_map.get(iid)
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
                rec = shots_map.get(iid)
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
