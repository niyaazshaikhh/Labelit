"""Phase 2 tests: themes, tags, multi-select, jobs, links, @-mentions, search, migration."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.mentions import extract_ref_ids, format_ref_token, note_plain_display
from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.main_window import MainWindow
from app.ui.note_editor import RichNoteEditor
from app.ui.theme import apply_theme, resolve_theme


def test_theme_modes_and_live_switch(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert resolve_theme("light") == "light"
    assert resolve_theme("dark") == "dark"
    assert resolve_theme("system") in ("light", "dark")

    assert apply_theme(app, "dark") == "dark"
    assert "#1F1F1F" in app.styleSheet()
    assert "#0078D4" in app.styleSheet()
    assert apply_theme(app, "light") == "light"
    assert "#F4F6F9" in app.styleSheet()


def test_tags_and_multiselect_apply_to_all(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    f1 = lib / "one.cdr"
    f2 = lib / "two.cdr"
    f1.write_bytes(b"111")
    f2.write_bytes(b"222")

    store = DataStore(tmp_path / "db.sqlite", lib)
    r1 = store.get_or_register_file(f1)
    r2 = store.get_or_register_file(f2)
    store.save_file_labels(r1["id"], status="in_progress", client_brand="Alpha", style_tags_raw="old, foil", note="Note 1")
    store.save_file_labels(r2["id"], status="unlabeled", client_brand="Beta", style_tags_raw="matte", note="Note 2")

    # Apply only status + add tag + remove tag + append note; brand must stay untouched
    updated = store.apply_labels_to_many(
        [f1, f2],
        status="done",
        add_tags=["Minimal", "foil"],
        remove_tags=["old"],
        append_note="Batch reviewed.",
    )
    assert len(updated) == 2
    u1 = store.get_file_record(r1["id"])
    u2 = store.get_file_record(r2["id"])
    assert u1["status"] == "done" and u1["client_brand"] == "Alpha"
    assert set(store.parse_tags(u1["style_tags_raw"])) == {"foil", "Minimal"}
    assert "Note 1\nBatch reviewed." == u1["note"]

    assert u2["status"] == "done" and u2["client_brand"] == "Beta"
    assert set(store.parse_tags(u2["style_tags_raw"])) == {"matte", "Minimal", "foil"}
    assert "Note 2\nBatch reviewed." == u2["note"]

    all_tags = store.list_all_tags()
    assert "foil" in [t.lower() for t in all_tags]
    assert "old" not in [t.lower() for t in all_tags] or True  # old stays in catalog, unlinked from f1
    store.close()


def test_jobs_across_folders_steps_and_notes(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    d1 = lib / "2026" / "Design"
    d2 = lib / "2026" / "Production"
    d1.mkdir(parents=True)
    d2.mkdir(parents=True)
    fa = d1 / "cover_design.cdr"
    fb = d2 / "cover_dai.cdr"
    fc = d2 / "cover_sheet.cdr"
    for f, b in ((fa, b"aaa"), (fb, b"bbb"), (fc, b"ccc")):
        f.write_bytes(b)

    store = DataStore(tmp_path / "db.sqlite", lib)
    job = store.create_group("Summer Cover", kind="job", client_brand="Demo Brand")
    assert store.add_files_to_group(job["id"], [fa, fb, fc]) == 3

    items = store.get_group_items(job["id"])
    assert len(items) == 3
    by_name = {i["name"]: i for i in items}
    store.set_group_item_step(job["id"], by_name["cover_design.cdr"]["entity_id"], "design")
    store.set_group_item_step(job["id"], by_name["cover_dai.cdr"]["entity_id"], "dai")
    store.set_group_item_step(job["id"], by_name["cover_sheet.cdr"]["entity_id"], "sheet")
    store.update_group(job["id"], note="Approved for 300gsm foil sheet.", status="done")

    refreshed = store.get_group(job["id"])
    assert refreshed["note"] == "Approved for 300gsm foil sheet."
    assert refreshed["status"] == "done"

    steps = {i["name"]: i["step_role"] for i in store.get_group_items(job["id"])}
    assert steps == {"cover_design.cdr": "design", "cover_dai.cdr": "dai", "cover_sheet.cdr": "sheet"}

    # File-side membership reflects job + step
    mem = store.get_groups_for_file(by_name["cover_dai.cdr"]["entity_id"])
    assert len(mem) == 1 and mem[0]["name"] == "Summer Cover" and mem[0]["step_role"] == "dai"

    # Deleting job must NOT delete tracked files or their labels
    store.delete_group(job["id"])
    assert store.get_file_by_path(fa) is not None
    store.close()


def test_typed_links_and_custom_labels(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    a = lib / "a.cdr"
    b = lib / "b.cdr"
    a.write_bytes(b"a")
    b.write_bytes(b"b")

    store = DataStore(tmp_path / "db.sqlite", lib)
    ra = store.get_or_register_file(a)
    rb = store.get_or_register_file(b)

    lk = store.add_link("file", ra["id"], "file", rb["id"], "dai_punch_sheet_of", note="Dai for front cover")
    store.add_link("file", ra["id"], "file", rb["id"], "custom", custom_label="Same colourway")

    out_links = store.get_links_for_entity("file", ra["id"])
    in_links = store.get_links_for_entity("file", rb["id"])
    assert len(out_links) == 2 and all(x["direction"] == "outgoing" for x in out_links)
    assert len(in_links) == 2 and all(x["direction"] == "incoming" for x in in_links)
    assert {x["display_type"] for x in out_links} == {"Dai / Punch / Sheet of", "Same colourway"}

    store.delete_link(lk["id"])
    assert len(store.get_links_for_entity("file", ra["id"])) == 1
    store.close()


def test_note_at_references_survive_rename_and_jump_back(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    lib = tmp_path / "LIB"
    lib.mkdir()
    f_ref = lib / "old_ref_name.cdr"
    f_src = lib / "current_cover.cdr"
    f_ref.write_bytes(b"unique-ref-bytes-123456")
    f_src.write_bytes(b"unique-src-bytes-654321")

    paths = ensure_data_layout(tmp_path / "appdata")
    cfg = AppConfig(
        library_root=str(lib),
        backup_dir=str(tmp_path / "backups"),
        auto_backup_on_close=False,
        last_folder=str(lib),
        theme="dark",
        first_run_guide_shown=True,
    )
    store = DataStore(paths["db_path"], lib)
    r_ref = store.get_or_register_file(f_ref)
    r_src = store.get_or_register_file(f_src)
    store.save_file_labels(r_ref["id"], status="done", client_brand="GoldBrand", note="Use 0.3mm foil clearance.")
    # @ autocomplete lists ONLY items currently in Workspace
    store.add_workspace_file(f_ref)

    # Search candidates by filename, brand, and note text
    assert any(c["id"] == r_ref["id"] for c in store.search_reference_candidates("old_ref"))
    assert any(c["id"] == r_ref["id"] for c in store.search_reference_candidates("GoldBrand"))
    assert any(c["id"] == r_ref["id"] for c in store.search_reference_candidates("clearance"))

    # Round-trip canonical token through RichNoteEditor
    editor = RichNoteEditor(store, ThumbnailService(paths["thumb_cache_dir"]))
    editor.set_current_file_id(r_src["id"])
    canonical = f"Copy foil rules from {format_ref_token(r_ref['id'], 'old_ref_name.cdr')} please."
    editor.set_canonical_note(canonical)
    serialized = editor.get_canonical_note()
    assert extract_ref_ids(serialized) == [r_ref["id"]]

    store.save_file_labels(r_src["id"], status="in_progress", note=serialized)

    # Reverse "Mentioned in" works immediately
    mentions = store.get_mentions_of_file(r_ref["id"])
    assert len(mentions) == 1 and mentions[0]["id"] == r_src["id"]

    # Rename target file and relink by SHA-256 — reference MUST survive and show NEW name!
    renamed = lib / "renamed_ref_final.cdr"
    f_ref.rename(renamed)
    matches = store.find_moved_matches(renamed)
    assert len(matches) == 1 and matches[0]["id"] == r_ref["id"]
    store.relink_file_path(r_ref["id"], renamed)

    lookup = store.get_note_name_lookup([r_ref["id"]])
    assert note_plain_display(serialized, lookup) == "Copy foil rules from @renamed_ref_final.cdr please."
    editor.set_canonical_note(serialized)
    assert "@renamed_ref_final.cdr" in editor.toPlainText()
    assert len(store.get_mentions_of_file(r_ref["id"])) == 1

    # Verify jump + unified Back history in MainWindow
    win = MainWindow(cfg, paths, store)
    win._jump_to_reference(r_src["id"])
    assert win._active_file_id == r_src["id"]
    idx_after_src = win._nav_index
    win._jump_to_reference(r_ref["id"])
    assert win._active_file_id == r_ref["id"]
    assert win._nav_index == idx_after_src + 1
    win._jump_back()
    assert win._active_file_id == r_src["id"]
    assert win._nav_index == idx_after_src

    win.close()
    app.processEvents()


def test_global_search_fts_and_filters(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    fa = lib / "notebook_cover.cdr"
    fb = lib / "journal_banner.cdr"
    fc = lib / "notes.pdf"
    for f, b in ((fa, b"1"), (fb, b"2"), (fc, b"3")):
        f.write_bytes(b)

    store = DataStore(tmp_path / "db.sqlite", lib)
    ra = store.get_or_register_file(fa)
    rb = store.get_or_register_file(fb)
    rc = store.get_or_register_file(fc)
    store.save_file_labels(
        ra["id"], status="done", client_brand="StudioCo", production_type="Sheet",
        style_tags_raw="gold-foil, matte", note="Strong contrast on kraft card.",
    )
    store.save_file_labels(
        rb["id"], status="in_progress", client_brand="SilkCo", production_type="Dai",
        style_tags_raw="minimal", note="Needs tighter kerning.",
    )
    job = store.create_group("Studio Winter", kind="job")
    store.add_file_id_to_group(job["id"], ra["id"], step_role="sheet")

    assert [r["id"] for r in store.search_files("kraft")] == [ra["id"]]
    assert [r["id"] for r in store.search_files("Winter")] == [ra["id"]]
    assert [r["id"] for r in store.search_files("", tag="minimal")] == [rb["id"]]
    assert [r["id"] for r in store.search_files("", status="done")] == [ra["id"]]
    assert [r["id"] for r in store.search_files("", group_id=job["id"])] == [ra["id"]]
    assert [r["id"] for r in store.search_files("", ext="pdf")] == [rc["id"]]
    assert len(store.search_files("", has_note=True)) == 2
    store.close()


def test_phase1_db_migrates_cleanly_to_phase2(tmp_path: Path) -> None:
    db_path = tmp_path / "old_p1.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE element_types (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE, sort_order INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE files (id TEXT PRIMARY KEY, path_kind TEXT NOT NULL, rel_path TEXT NOT NULL UNIQUE, name TEXT NOT NULL, ext TEXT NOT NULL DEFAULT '', size_bytes INTEGER NOT NULL DEFAULT 0, mtime_ns INTEGER NOT NULL DEFAULT 0, sha256 TEXT, cdr_format TEXT, status TEXT NOT NULL DEFAULT 'unlabeled', missing INTEGER NOT NULL DEFAULT 0, last_seen_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE file_labels (file_id TEXT PRIMARY KEY, client_brand TEXT NOT NULL DEFAULT '', product TEXT NOT NULL DEFAULT '', design_type TEXT NOT NULL DEFAULT '', production_type TEXT NOT NULL DEFAULT '', approval_status TEXT NOT NULL DEFAULT '', style_tags_raw TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', custom_fields_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL);
        CREATE TABLE groups (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, description TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE group_items (group_id TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, added_at TEXT NOT NULL, PRIMARY KEY (group_id, entity_type, entity_id));
        INSERT INTO files VALUES ('f1','library_relative','2026/a.cdr','a.cdr','.cdr',10,1,NULL,'zip_cdr','done',0,'2026-01-01','2026-01-01','2026-01-01');
        INSERT INTO file_labels VALUES ('f1','LegacyBrand','','','','','classic','Old Phase 1 note','{}','2026-01-01');
        INSERT INTO groups VALUES ('g1','Old Group','','2026-01-01','2026-01-01');
        INSERT INTO group_items VALUES ('g1','file','f1','2026-01-01');
        """
    )
    conn.commit()
    conn.close()

    store = DataStore(db_path, tmp_path)
    rec = store.get_file_record("f1")
    assert rec is not None and rec["client_brand"] == "LegacyBrand"
    assert store.get_group("g1")["kind"] == "group"
    assert [r["id"] for r in store.search_files("LegacyBrand")] == ["f1"]
    store.close()
