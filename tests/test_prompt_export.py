"""Tests for Save Prompt (.md) export: paths only, skip empties, resolve @ refs, no overwrite."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from app.db.mentions import format_ref_token
from app.db.store import DataStore
from app.services.prompt_export import build_prompt_markdown, save_prompt_markdown


def test_save_prompt_for_job_skips_empty_fields_and_resolves_at_refs(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    d_des = lib / "2026" / "Design"
    d_dai = lib / "2026" / "Dai"
    d_des.mkdir(parents=True)
    d_dai.mkdir(parents=True)
    f_ref = d_des / "old_approved.cdr"
    f_front = d_des / "cover_front.cdr"
    f_dai = d_dai / "cover_dai.cdr"
    for f, b in ((f_ref, b"r"), (f_front, b"f"), (f_dai, b"d")):
        f.write_bytes(b)

    store = DataStore(tmp_path / "db.sqlite", lib)
    r_ref = store.get_or_register_file(f_ref)
    r_front = store.get_or_register_file(f_front)
    r_dai = store.get_or_register_file(f_dai)

    store.save_file_labels(r_ref["id"], status="done", client_brand="DemoCo")
    # Only fill client_brand and note on front; leave product/design/production/approval/tags EMPTY
    note_with_ref = f"Match foil spacing from {format_ref_token(r_ref['id'], 'old_approved.cdr')}."
    store.save_file_labels(
        r_front["id"],
        status="done",
        client_brand="DemoCo",
        note=note_with_ref,
    )
    # Leave tag_dai completely unlabeled except being part of the job
    job = store.create_group("Demo Cover", kind="job", note="300gsm matte card.")
    store.add_file_id_to_group(job["id"], r_dai["id"], step_role="dai")
    store.add_file_id_to_group(job["id"], r_front["id"], step_role="design")

    out_dir = tmp_path / "output"
    fixed_dt = datetime(2026, 12, 28, 15, 0, 0)
    p1 = save_prompt_markdown(store, out_dir, group_id=job["id"], now_dt=fixed_dt)
    p2 = save_prompt_markdown(store, out_dir, group_id=job["id"], now_dt=fixed_dt)

    # Never overwrites earlier prompt file
    assert p1 != p2
    assert p1.is_file() and p2.is_file()
    # Never copies any .Projects files into output/
    assert list(out_dir.rglob("*.cdr")) == []

    md = p1.read_text(encoding="utf-8")
    assert "## Job: Demo Cover" in md
    assert "300gsm matte card." in md
    # Ordered by step: Design before Dai
    assert md.index("Step: Design") < md.index("Step: Dai")
    # @ reference replaced with name AND full path
    assert "[[ref:" not in md
    assert str(f_ref) in md
    assert "old_approved.cdr" in md
    # Paths included, empty fields omitted
    assert str(f_front) in md
    assert str(f_dai) in md
    assert "**Product:**" not in md
    assert "**Design type:**" not in md
    assert "**Production type:**" not in md
    assert "**Approval status:**" not in md
    assert "**Style tags:**" not in md
    store.close()


def test_save_prompt_for_selected_untracked_file(tmp_path: Path) -> None:
    lib = tmp_path / "LIB"
    lib.mkdir()
    f = lib / "sample.cdr"
    f.write_bytes(b"abc")
    store = DataStore(tmp_path / "db.sqlite", lib)

    name, md = build_prompt_markdown(store, file_paths=[f])
    assert name == "sample.cdr"
    assert str(f) in md
    assert "**Client / Brand:**" not in md
    assert "**Note:**" not in md
    # Must not silently register or invent DB data
    assert store.count_files() == 0
    store.close()
