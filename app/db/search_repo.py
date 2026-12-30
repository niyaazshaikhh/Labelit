"""Reference/@-mention lookup, FTS5 indexing, and structured file search."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from app.db.constants import VALID_STATUSES
from app.db.mentions import extract_ref_ids, note_plain_display
from app.services.filesystem import resolve_stored_path


class SearchMixin:
    """Reference/@-mention lookup, FTS5 indexing, and structured file search."""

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
        # Pre-load all rows once and rebuild inside a single transaction (no N+1/N-commits)
        rows = self.conn.execute(
            "SELECT f.id, f.name, f.rel_path, l.client_brand, l.product, "
            "l.design_type, l.production_type, l.approval_status, l.style_tags_raw, "
            "l.note, l.custom_fields_json "
            "FROM files f LEFT JOIN file_labels l ON l.file_id = f.id"
        ).fetchall()
        groups_by_file: dict[str, list[str]] = {}
        for gr in self.conn.execute(
            "SELECT gi.entity_id, g.name FROM group_items gi "
            "JOIN groups g ON g.id = gi.group_id WHERE gi.entity_type = 'file'"
        ).fetchall():
            groups_by_file.setdefault(str(gr["entity_id"]), []).append(str(gr["name"]))

        all_ref_ids: set[str] = set()
        parsed_refs: dict[str, list[str]] = {}
        for r in rows:
            note_raw = r["note"] or ""
            if note_raw:
                refs = extract_ref_ids(note_raw)
                if refs:
                    parsed_refs[str(r["id"])] = refs
                    all_ref_ids.update(refs)
        name_lookup = self.get_note_name_lookup(list(all_ref_ids)) if all_ref_ids else {}

        payload: list[tuple[str, ...]] = []
        import json as _json

        for r in rows:
            fid = str(r["id"])
            groups_text = " ".join(groups_by_file.get(fid, ()))
            note_raw = r["note"] or ""
            note_text = note_plain_display(note_raw, name_lookup) if fid in parsed_refs else note_raw
            custom_parts: list[str] = []
            raw_cf = r["custom_fields_json"]
            if raw_cf and raw_cf != "{}":
                try:
                    cf = _json.loads(raw_cf)
                except (TypeError, _json.JSONDecodeError):
                    cf = {}
                if isinstance(cf, dict):
                    for _k, v in cf.items():
                        if isinstance(v, list):
                            custom_parts.extend(str(x) for x in v if x)
                        elif isinstance(v, bool):
                            if v:
                                custom_parts.append("yes")
                        elif v not in (None, ""):
                            custom_parts.append(str(v))
            payload.append(
                (
                    fid,
                    r["name"] or "",
                    r["rel_path"] or "",
                    r["client_brand"] or "",
                    r["product"] or "",
                    r["design_type"] or "",
                    r["production_type"] or "",
                    r["approval_status"] or "",
                    r["style_tags_raw"] or "",
                    note_text,
                    groups_text,
                    " ".join(custom_parts),
                )
            )
        self.conn.execute("DELETE FROM search_fts")
        if payload:
            self.conn.executemany(
                "INSERT INTO search_fts(file_id, name, rel_path, client_brand, product, "
                "design_type, production_type, approval_status, tags, note, groups_text, custom_text) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                payload,
            )
        self.conn.commit()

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
