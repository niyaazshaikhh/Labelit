"""Tests for Phase 2 DB layer modularization, indexes, PRAGMAs, and batch queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.db.mentions import format_ref_token
from app.db.store import (
    DEFAULT_ELEMENT_TYPES,
    JOB_STEP_LABEL_MAP,
    JOB_STEP_ROLES,
    LINK_TYPE_LABELS,
    VALID_STATUSES,
    DataStore,
)


EXPECTED_INDEXES = {
    "idx_files_updated_at",
    "idx_files_status_updated",
    "idx_file_tags_tag",
    "idx_group_items_entity",
    "idx_workspace_items_ws_order",
    "idx_workspace_items_item",
    "idx_image_marks_owner_order",
    "idx_screenshots_file",
    "idx_annotations_shot",
    "idx_cdr_layers_page",
    "idx_index_jobs_file",
}


def test_facade_exports_and_pragmas(tmp_path: Path) -> None:
    assert "design" in JOB_STEP_LABEL_MAP
    assert len(JOB_STEP_ROLES) >= 5
    assert "same_job" in LINK_TYPE_LABELS
    assert "done" in VALID_STATUSES
    assert "logo" in DEFAULT_ELEMENT_TYPES

    st = DataStore(tmp_path / "test.sqlite", tmp_path)
    try:
        assert st.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert st.conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert st.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert st.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
        assert st.conn.execute("PRAGMA cache_size").fetchone()[0] == -16384
        assert st.conn.execute("PRAGMA temp_store").fetchone()[0] == 2
    finally:
        st.close()


def test_performance_indexes_created_fresh_and_upgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.sqlite"
    st = DataStore(db_path, tmp_path)
    try:
        found = {
            r[0]
            for r in st.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert EXPECTED_INDEXES.issubset(found)

        # Simulate an older database missing the Phase 2 indexes
        for idx in EXPECTED_INDEXES:
            st.conn.execute(f"DROP INDEX IF EXISTS {idx}")
        st.conn.commit()
    finally:
        st.close()

    # Re-open must re-create all indexes idempotently
    st2 = DataStore(db_path, tmp_path)
    try:
        found2 = {
            r[0]
            for r in st2.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert EXPECTED_INDEXES.issubset(found2)
    finally:
        st2.close()


def test_list_workspace_items_batched_no_n_plus_one(tmp_path: Path) -> None:
    st = DataStore(tmp_path / "ws.sqlite", tmp_path)
    try:
        ws_id = st.get_active_workspace_id()
        expected_names: list[str] = []
        for i in range(40):
            f = tmp_path / f"item_{i:02d}.png"
            f.write_bytes(b"\x89PNG\r\n\x1a\n" + str(i).encode())
            rec = st.add_workspace_file(f, workspace_id=ws_id)
            assert rec is not None
            expected_names.append(f.name)

        # Also add a screenshot card interleaved at the end
        shot_rec = st.add_workspace_screenshot(
            tmp_path,
            b"\x89PNG\r\n\x1a\nSHOT",
            title="Annotated Check",
            workspace_id=ws_id,
        )
        assert shot_rec is not None
        expected_names.append("Annotated Check")

        sql_log: list[str] = []
        st.conn.set_trace_callback(sql_log.append)
        items = st.list_workspace_items(ws_id)
        st.conn.set_trace_callback(None)

        assert [it["name"] for it in items] == expected_names
        assert items[-1]["item_type"] == "screenshot"
        assert items[0]["item_type"] == "file"
        assert "resolved_path" in items[0]["record"]
        assert "custom_fields" in items[0]["record"]
        # Strictly batched: 1 items query + 1 files query + 1 screenshots query
        assert len(sql_log) <= 3, f"Expected <= 3 SQL queries, got {len(sql_log)}: {sql_log}"
    finally:
        st.close()


def test_rebuild_search_index_batched_and_complete(tmp_path: Path) -> None:
    st = DataStore(tmp_path / "fts.sqlite", tmp_path)
    try:
        target = tmp_path / "MasterLogo.cdr"
        target.write_bytes(b"CDR1")
        src = tmp_path / "Cover.cdr"
        src.write_bytes(b"CDR2")

        target_rec = st.get_or_register_file(target)
        src_rec = st.get_or_register_file(src)

        grp = st.create_group("Summer Drop", kind="job")
        st.add_file_id_to_group(grp["id"], src_rec["id"])

        cf = st.add_custom_label_field("Material", "short_text")
        token = format_ref_token(target_rec["id"], target_rec["name"])
        st.save_file_labels(
            src_rec["id"],
            client_brand="NovaPress",
            style_tags_raw="foil, minimal",
            note=f"Check margin with {token}",
            custom_fields={cf["field_key"]: "RecycledPaper"},
        )

        st.rebuild_search_index()

        # Matches brand, tag, group name, custom field, and resolved mention display name
        for q in ("NovaPress", "minimal", "Summer", "RecycledPaper", "MasterLogo"):
            hits = st.search_files(q)
            ids = {h["id"] for h in hits}
            assert src_rec["id"] in ids, f"Missing {src_rec['id']} for query {q!r}"

        # Hidden tag lookup executes zero DDL
        sql_log: list[str] = []
        st.conn.set_trace_callback(sql_log.append)
        assert st._hidden_tag_keys() == set()
        st.conn.set_trace_callback(None)
        assert not any("CREATE" in s.upper() for s in sql_log)
    finally:
        st.close()


def test_schema_sql_executes_cleanly_standalone(tmp_path: Path) -> None:
    schema_path = Path(__file__).resolve().parents[1] / "app" / "db" / "schema.sql"
    conn = sqlite3.connect(str(tmp_path / "standalone.sqlite"))
    try:
        conn.executescript(schema_path.read_text(encoding="utf-8"))
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "files" in tables
        assert "workspace_items" in tables
        assert "workflows" in tables
    finally:
        conn.close()
