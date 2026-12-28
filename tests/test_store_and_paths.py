"""Tests for portable relative paths, DataStore labels, and editable element_types."""

from __future__ import annotations

from pathlib import Path

from app.db.store import DEFAULT_ELEMENT_TYPES, DataStore
from app.services.filesystem import compute_sha256, resolve_stored_path, to_stored_path


def test_relative_paths_survive_library_root_change(tmp_path: Path) -> None:
    root_old = tmp_path / "SampleLibrary"
    sub = root_old / "2026" / "DemoBrand"
    sub.mkdir(parents=True)
    cdr = sub / "cover_front.cdr"
    cdr.write_bytes(b"synthetic-cdr-content")
    before_hash = compute_sha256(cdr)

    db_path = tmp_path / "local" / "labelit.sqlite"
    store = DataStore(db_path, root_old)
    rec = store.get_or_register_file(cdr, compute_hash=True, cdr_format="zip_cdr")
    assert rec["path_kind"] == "library_relative"
    assert rec["rel_path"] == "2026/DemoBrand/cover_front.cdr"

    store.save_file_labels(
        rec["id"],
        status="done",
        client_brand="Demo Brand",
        product="notebook",
        design_type="cover",
        production_type="Sheet",
        approval_status="approved",
        style_tags_raw="minimal, foil",
        note="Crisp hierarchy.",
    )
    store.close()

    # Simulate moving the library to a different drive/root folder
    root_new = tmp_path / "Z_MOVED_LIBRARY"
    new_sub = root_new / "2026" / "DemoBrand"
    new_sub.mkdir(parents=True)
    moved_cdr = new_sub / "cover_front.cdr"
    moved_cdr.write_bytes(b"synthetic-cdr-content")

    reopened = DataStore(db_path, root_new)
    loaded = reopened.get_file_by_path(moved_cdr)
    assert loaded is not None
    assert loaded["id"] == rec["id"]
    assert loaded["status"] == "done"
    assert loaded["client_brand"] == "Demo Brand"
    assert loaded["production_type"] == "Sheet"
    assert loaded["note"] == "Crisp hierarchy."
    assert Path(loaded["resolved_path"]) == moved_cdr
    reopened.close()

    assert compute_sha256(cdr) == before_hash


def test_external_path_fallback(tmp_path: Path) -> None:
    lib_root = tmp_path / "Library"
    other = tmp_path / "Outside" / "sample.png"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"img")

    kind, stored = to_stored_path(other, lib_root)
    assert kind == "external_absolute"
    assert resolve_stored_path(kind, stored, lib_root) == other


def test_editable_element_types_seeded_and_renamed(tmp_path: Path) -> None:
    db_path = tmp_path / "labels.sqlite"
    store = DataStore(db_path, tmp_path)

    names = [row["name"] for row in store.list_element_types()]
    for expected in DEFAULT_ELEMENT_TYPES:
        assert expected in names

    added = store.add_element_type("weave badge")
    assert added["name"] == "weave badge"

    # Insert a synthetic screenshot + annotation referencing element_type and verify rename cascades
    f = tmp_path / "a.cdr"
    f.write_bytes(b"x")
    rec = store.get_or_register_file(f)
    store.conn.execute(
        "INSERT INTO screenshots(id, file_id, source_kind, image_relpath, sha256, created_at, updated_at) "
        "VALUES ('s1', ?, 'clipboard', 's1.png', 'abc', '2026-01-01', '2026-01-01')",
        (rec["id"],),
    )
    store.conn.execute(
        "INSERT INTO annotations(id, screenshot_id, kind, element_type, geometry_json, style_json, updated_at) "
        "VALUES ('a1', 's1', 'rect', 'weave badge', '{}', '{}', '2026-01-01')"
    )
    store.conn.commit()

    store.rename_element_type(added["id"], "custom badge")
    ann_type = store.conn.execute("SELECT element_type FROM annotations WHERE id='a1'").fetchone()[0]
    assert ann_type == "custom badge"

    store.delete_element_type(added["id"])
    assert "custom badge" not in [row["name"] for row in store.list_element_types()]
    store.close()


def test_find_and_relink_moved_or_renamed_file_by_hash(tmp_path: Path) -> None:
    lib = tmp_path / "Library"
    old_dir = lib / "2026" / "Old"
    new_dir = lib / "2026" / "New"
    old_dir.mkdir(parents=True)
    new_dir.mkdir(parents=True)

    original = old_dir / "cover_v1.cdr"
    payload = b"unique-synthetic-cdr-bytes-for-hash-match"
    original.write_bytes(payload)

    store = DataStore(tmp_path / "labels.sqlite", lib)
    rec = store.get_or_register_file(original)
    # save_file_labels must record sha256 automatically
    store.save_file_labels(
        rec["id"],
        status="done",
        client_brand="Hash Match Brand",
        note="Keep this note after rename!",
    )
    saved = store.get_file_record(rec["id"])
    assert saved is not None and saved["sha256"] == compute_sha256(original)

    # Simulate user renaming and moving the file in Windows Explorer
    moved = new_dir / "cover_final_renamed.cdr"
    original.rename(moved)

    matches = store.find_moved_matches(moved)
    assert len(matches) == 1
    assert matches[0]["id"] == rec["id"]
    assert matches[0]["rel_path"] == "2026/Old/cover_v1.cdr"

    # Simulate user clicking "Move Label Here"
    relinked = store.relink_file_path(matches[0]["id"], moved)
    assert relinked["id"] == rec["id"]
    assert relinked["rel_path"] == "2026/New/cover_final_renamed.cdr"
    assert relinked["status"] == "done"
    assert relinked["client_brand"] == "Hash Match Brand"
    assert relinked["note"] == "Keep this note after rename!"

    # A different file of different content must NOT match
    unrelated = new_dir / "other.cdr"
    unrelated.write_bytes(b"different-content")
    assert store.find_moved_matches(unrelated) == []
    store.close()


def test_corrupt_db_closes_handle_without_overwrite(tmp_path: Path) -> None:
    import sqlite3

    import pytest

    bad_db = tmp_path / "corrupt.sqlite"
    sentinel = b"NOT A REAL SQLITE DATABASE"
    bad_db.write_bytes(sentinel)

    with pytest.raises(sqlite3.DatabaseError):
        DataStore(bad_db, tmp_path)

    # Bytes must remain untouched AND file handle must be released immediately on Windows
    assert bad_db.read_bytes() == sentinel
    bad_db.unlink()
    assert not bad_db.exists()


def test_locked_existing_file_rehash_does_not_crash(tmp_path: Path) -> None:
    import sys

    if sys.platform != "win32":
        return
    import msvcrt

    lib = tmp_path / "lib"
    lib.mkdir()
    sample = lib / "open_in_corel.cdr"
    sample.write_bytes(b"v1-original-bytes")

    store = DataStore(tmp_path / "labels.sqlite", lib)
    try:
        # Register first without hash (sha256 is None)
        rec = store.get_or_register_file(sample, compute_hash=False)
        assert rec["sha256"] is None

        # Lock bytes of the already-registered file and call get_or_register_file(compute_hash=True)
        fh = open(sample, "r+b")
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 4)
            try:
                refreshed = store.get_or_register_file(sample, compute_hash=True)
                assert refreshed["id"] == rec["id"]
                assert refreshed["sha256"] is None
            finally:
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 4)
        finally:
            fh.close()

        # Once unlocked, hash succeeds cleanly
        unlocked = store.get_or_register_file(sample, compute_hash=True)
        assert unlocked["sha256"] == compute_sha256(sample)
    finally:
        store.close()
