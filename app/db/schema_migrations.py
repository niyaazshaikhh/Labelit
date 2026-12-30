"""Idempotent SQLite schema initialization and table/index migrations."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

from app.db.constants import DEFAULT_ELEMENT_TYPES, SCHEMA_VERSION, utc_now_iso


class SchemaMixin:
    """Idempotent SQLite schema initialization and table/index migrations."""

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
        self._ensure_hidden_tags_table()
        self._ensure_image_marks_tables()
        self._ensure_label_schema_tables()
        self._ensure_exports_tables()
        self._ensure_workflows_tables()
        # Performance indexes for existing databases upgraded in-place
        for idx_sql in (
            "CREATE INDEX IF NOT EXISTS idx_files_updated_at ON files(updated_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_files_status_updated ON files(status, updated_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_file_tags_tag ON file_tags(tag_id)",
            "CREATE INDEX IF NOT EXISTS idx_group_items_entity ON group_items(entity_type, entity_id)",
            "CREATE INDEX IF NOT EXISTS idx_workspace_items_ws_order ON workspace_items(workspace_id, sort_order, added_at)",
            "CREATE INDEX IF NOT EXISTS idx_workspace_items_item ON workspace_items(item_type, item_id)",
            "CREATE INDEX IF NOT EXISTS idx_image_marks_owner_order ON image_marks(owner_kind, owner_id, z_order)",
            "CREATE INDEX IF NOT EXISTS idx_screenshots_file ON screenshots(file_id)",
            "CREATE INDEX IF NOT EXISTS idx_annotations_shot ON annotations(screenshot_id)",
            "CREATE INDEX IF NOT EXISTS idx_cdr_layers_page ON cdr_layers(page_id)",
            "CREATE INDEX IF NOT EXISTS idx_index_jobs_file ON index_jobs(file_id)",
            "CREATE INDEX IF NOT EXISTS idx_file_annotations_file ON file_annotations(file_id, kind)",
        ):
            self.conn.execute(idx_sql)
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

    def _ensure_hidden_tags_table(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS hidden_tag_suggestions ("
            "tag_key TEXT PRIMARY KEY, "
            "tag_name TEXT NOT NULL, "
            "hidden_at TEXT NOT NULL"
            ")"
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
            ("domain_id", "TEXT NOT NULL DEFAULT 'graphic_packaging'"),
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
