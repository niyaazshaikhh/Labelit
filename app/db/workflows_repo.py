"""Workflow graphs: workflows, nodes, edges, groups, snapshots, and templates."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from app.db.constants import utc_now_iso


class WorkflowsMixin:
    """Workflow graphs: workflows, nodes, edges, groups, snapshots, and templates."""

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
