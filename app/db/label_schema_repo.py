"""Editable label panel field definitions and dropdown/choice lists."""

from __future__ import annotations

import json
from typing import Any

from app.db.constants import utc_now_iso


class LabelSchemaMixin:
    """Editable label panel field definitions and dropdown/choice lists."""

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

    def apply_domain_pack(self, pack: dict[str, Any], *, merge_only: bool = True) -> dict[str, int]:
        """Apply a Domain Pack's fields, workflow steps, and element tags without deleting saved data.

        - Updates labels/placeholders/help_text/options on matching field keys (preserving custom values).
        - Adds missing workflow steps (``job_step``) and element tags (``element_types``).
        - Preserves any user-created custom fields and existing file/workspace values.
        """
        now = utc_now_iso()
        stats = {"fields_added": 0, "fields_updated": 0, "steps_added": 0, "elements_added": 0}
        valid_types = {k for k, _ in self.FIELD_TYPES}

        for idx, fdef in enumerate(pack.get("default_fields") or []):
            fkey = str(fdef.get("field_key") or "").strip()
            label = str(fdef.get("label") or "").strip()
            if not fkey or not label:
                continue
            ftype = str(fdef.get("field_type") or "short_text").strip()
            if ftype not in valid_types:
                ftype = "short_text"
            opts = [str(o).strip() for o in (fdef.get("options") or []) if str(o).strip()]
            is_adv = 1 if fdef.get("is_advanced") else 0
            ph = str(fdef.get("placeholder") or "")
            ht = str(fdef.get("help_text") or "")

            existing = self.conn.execute(
                "SELECT field_key, options_json FROM label_field_defs WHERE field_key = ?",
                (fkey,),
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    "INSERT INTO label_field_defs("
                    "field_key, label, field_type, options_json, sort_order, visible, "
                    "is_builtin, is_advanced, placeholder, help_text, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, 1, 0, ?, ?, ?, ?)",
                    (fkey, label, ftype, json.dumps(opts), idx, is_adv, ph, ht, now),
                )
                stats["fields_added"] += 1
            else:
                if merge_only:
                    try:
                        cur_opts = list(json.loads(existing["options_json"] or "[]"))
                    except (TypeError, json.JSONDecodeError):
                        cur_opts = []
                    seen_low = {str(o).lower() for o in cur_opts}
                    merged_opts = list(cur_opts)
                    for o in opts:
                        if o.lower() not in seen_low:
                            merged_opts.append(o)
                            seen_low.add(o.lower())
                else:
                    merged_opts = opts
                self.conn.execute(
                    "UPDATE label_field_defs SET label = ?, options_json = ?, placeholder = ?, "
                    "help_text = ?, updated_at = ? WHERE field_key = ?",
                    (label, json.dumps(merged_opts), ph, ht, now, fkey),
                )
                stats["fields_updated"] += 1

        for idx, step in enumerate(pack.get("workflow_steps") or []):
            skey = str(step.get("key") or "").strip().lower()
            slabel = str(step.get("label") or skey.title()).strip()
            if not skey:
                continue
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO label_lists(list_kind, item_key, label, color, sort_order, is_active) "
                "VALUES ('job_step', ?, ?, '', ?, 1)",
                (skey, slabel, idx),
            )
            if cur.rowcount > 0:
                stats["steps_added"] += 1

        max_el = int(self.conn.execute("SELECT COALESCE(MAX(sort_order), -1) FROM element_types").fetchone()[0])
        for el in pack.get("element_tags") or []:
            el_name = str(el).strip()
            if not el_name:
                continue
            max_el += 1
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO element_types(name, sort_order, is_active, created_at) "
                "VALUES (?, ?, 1, ?)",
                (el_name, max_el, now),
            )
            if cur.rowcount > 0:
                stats["elements_added"] += 1

        self.conn.commit()
        return stats
