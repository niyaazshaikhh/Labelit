"""Tests for Save Prompt dialog, References mode, portable Resources mode, move test, and Cancel."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.mentions import format_ref_token
from app.db.store import DataStore
from app.services.prompt_export import (
    ExportCancelledError,
    collect_workspace_prompt_plan,
    estimate_workspace_resources,
    execute_workspace_prompt_plan,
    format_bytes,
    save_workspace_prompt_bundle_detailed,
)
from app.ui.save_prompt_dialog import SavePromptDialog, _looks_inside_git_outside_output


def _png_bytes(color=(20, 130, 220)) -> bytes:
    img = Image.new("RGB", (64, 48), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _setup_workspace(tmp_path: Path):
    QApplication.instance() or QApplication([])
    lib = tmp_path / "ORIG_LIB_SECRET"
    dir_a = lib / "ClientA"
    dir_b = lib / "ClientB"
    dir_shared = lib / "Shared"
    for d in (dir_a, dir_b, dir_shared):
        d.mkdir(parents=True)

    # Two DIFFERENT files sharing the exact same filename "logo.cdr"
    logo_a = dir_a / "logo.cdr"
    logo_b = dir_b / "logo.cdr"
    logo_a.write_bytes(b"CDR-LOGO-CLIENT-A-" * 50)
    logo_b.write_bytes(b"CDR-LOGO-CLIENT-B-" * 60)

    # An @-referenced file NOT directly in the Workspace
    ref_guide = dir_shared / "foil_guide.pdf"
    ref_guide.write_bytes(b"%PDF-SYNTHETIC-GUIDE-" * 40)

    # A Job-note @-referenced file NOT in the Workspace
    job_ref = dir_shared / "dai_spec.txt"
    job_ref.write_bytes(b"DAI-SPEC-SYNTHETIC-TEXT")

    # A missing file referenced via @ token
    gone = dir_shared / "deleted_old.cdr"
    gone.write_bytes(b"temp-bytes-then-deleted")

    # An annotated image file in Workspace
    art_img = dir_a / "mockup.png"
    art_img.write_bytes(_png_bytes((200, 80, 40)))

    data_paths = ensure_data_layout(tmp_path / "appdata")
    store = DataStore(data_paths["db_path"], lib)

    r_logo_a = store.get_or_register_file(logo_a)
    r_logo_b = store.get_or_register_file(logo_b)
    r_guide = store.get_or_register_file(ref_guide)
    r_job_ref = store.get_or_register_file(job_ref)
    r_gone = store.get_or_register_file(gone)
    r_art = store.get_or_register_file(art_img)

    # Delete the missing file from disk after registration
    gone.unlink()

    # Add workspace files + pasted screenshot
    store.add_workspace_file(logo_a)
    store.add_workspace_file(logo_b)
    store.add_workspace_file(art_img)
    shot = store.add_workspace_screenshot(
        data_paths["media_dir"],
        _png_bytes((30, 180, 90)),
        title="Placement Shot",
        note=f"Check spacing against {format_ref_token(r_guide['id'], 'foil_guide.pdf')}.",
        width_px=64,
        height_px=48,
    )
    store.replace_image_state(
        "screenshot",
        shot["item_id"],
        [
            {
                "kind": "pointer",
                "geometry": {"x": 12, "y": 12},
                "style": {"color": "#FF3B30", "width": 3},
                "element_type": "logo",
                "note": "Keep 2mm clear",
                "number_index": 1,
            }
        ],
        None,
    )

    # Label logo_a with @ references to ref_guide AND missing file
    store.save_file_labels(
        r_logo_a["id"],
        status="done",
        client_brand="Apex",
        note=(
            f"Follow {format_ref_token(r_guide['id'], 'foil_guide.pdf')} and "
            f"compare {format_ref_token(r_gone['id'], 'deleted_old.cdr')}."
        ),
    )
    store.save_file_labels(r_logo_b["id"], status="in_progress", client_brand="Beta", note="Backup mark.")

    # Put logo_a inside a Job whose note references job_ref
    job = store.create_group("Summer Cover Job", kind="job")
    store.update_group(
        job["id"],
        note=f"Check spec {format_ref_token(r_job_ref['id'], 'dai_spec.txt')}.",
    )
    store.add_files_to_group(job["id"], [logo_a])

    originals = {
        "logo_a": (logo_a, _sha256(logo_a)),
        "logo_b": (logo_b, _sha256(logo_b)),
        "ref_guide": (ref_guide, _sha256(ref_guide)),
        "job_ref": (job_ref, _sha256(job_ref)),
        "art_img": (art_img, _sha256(art_img)),
    }
    return lib, data_paths, store, originals, r_gone


def test_save_with_references_mode(tmp_path: Path) -> None:
    lib, data_paths, store, originals, _r_gone = _setup_workspace(tmp_path)
    out_dir = tmp_path / "output"
    fixed_dt = datetime(2026, 12, 28, 17, 45, 0)

    res1 = save_workspace_prompt_bundle_detailed(
        store,
        data_paths["media_dir"],
        out_dir,
        bundle_name="refs-demo",
        include_resources=False,
        now_dt=fixed_dt,
    )
    res2 = save_workspace_prompt_bundle_detailed(
        store,
        data_paths["media_dir"],
        out_dir,
        bundle_name="refs-demo",
        include_resources=False,
        now_dt=fixed_dt,
    )

    assert res1.bundle_dir != res2.bundle_dir  # never overwrites earlier output
    assert res1.mode == "references"
    assert not (res1.bundle_dir / "resources").exists()
    assert (res1.bundle_dir / "images").is_dir()
    assert res1.screenshot_count == 1
    assert len(res1.missing_files) == 1
    assert res1.missing_files[0]["name"] == "deleted_old.cdr"

    md = res1.prompt_path.read_text(encoding="utf-8")
    # Original paths MUST be present in References mode
    assert str(originals["logo_a"][0]) in md
    assert str(originals["ref_guide"][0]) in md
    assert "![Placement Shot clean](images/" in md
    assert "![Placement Shot marked](images/" in md
    assert "Keep 2mm clear" in md

    # Originals untouched
    for p, digest in originals.values():
        assert _sha256(p) == digest
    store.close()


def test_save_with_resources_portable_move_and_no_original_paths(tmp_path: Path) -> None:
    import re

    lib, data_paths, store, originals, _r_gone = _setup_workspace(tmp_path)
    out_dir = tmp_path / "output"
    fixed_dt = datetime(2026, 12, 28, 17, 50, 0)

    # Size estimate before copying
    est = estimate_workspace_resources(store, data_paths["media_dir"])
    assert est["existing_file_count"] == 5  # logo_a, logo_b, art_img, ref_guide, job_ref
    assert est["missing_count"] == 1
    assert est["missing_files"][0]["name"] == "deleted_old.cdr"
    assert any("logo.cdr" in d and "logo_2.cdr" in d for d in est["duplicate_names"])
    expected_design = sum(p.stat().st_size for p, _ in originals.values())
    assert est["design_bytes"] == expected_design
    assert est["total_bytes"] >= expected_design

    progress_events: list[tuple[int, int, str]] = []
    res = save_workspace_prompt_bundle_detailed(
        store,
        data_paths["media_dir"],
        out_dir,
        bundle_name="portable-demo",
        include_resources=True,
        now_dt=fixed_dt,
        progress_callback=lambda d, t, msg: progress_events.append((d, t, msg)),
    )
    assert res.mode == "resources"
    assert len(progress_events) > 0
    assert len(res.copied_files) == 5
    assert all(f["verified"] for f in res.copied_files)
    assert len(res.failed_files) == 0
    assert len(res.missing_files) == 1
    assert res.missing_files[0]["name"] == "deleted_old.cdr"

    # Duplicate filenames MUST be kept separate with exact contents
    res_dir = res.bundle_dir / "resources"
    assert (res_dir / "logo.cdr").is_file()
    assert (res_dir / "logo_2.cdr").is_file()
    assert (res_dir / "foil_guide.pdf").is_file()
    assert (res_dir / "dai_spec.txt").is_file()
    assert (res_dir / "mockup.png").is_file()
    assert _sha256(res_dir / "logo.cdr") == originals["logo_a"][1]
    assert _sha256(res_dir / "logo_2.cdr") == originals["logo_b"][1]
    assert _sha256(res_dir / "foil_guide.pdf") == originals["ref_guide"][1]
    assert _sha256(res_dir / "dai_spec.txt") == originals["job_ref"][1]
    assert _sha256(res_dir / "mockup.png") == originals["art_img"][1]

    # Originals untouched
    for p, digest in originals.values():
        assert _sha256(p) == digest

    # MOVE the entire Resources folder somewhere completely different AND remove original library
    moved_dir = tmp_path / "ELSEWHERE" / "moved_bundle"
    moved_dir.parent.mkdir(parents=True)
    shutil.move(str(res.bundle_dir), str(moved_dir))
    shutil.rmtree(lib)

    moved_md = (moved_dir / "prompt.md").read_text(encoding="utf-8")

    # ZERO original paths anywhere in prompt.md!
    assert "ORIG_LIB_SECRET" not in moved_md
    assert "ClientA" not in moved_md
    assert "ClientB" not in moved_md
    assert "Relative path:" not in moved_md
    assert "File path:" not in moved_md
    assert str(tmp_path) not in moved_md
    assert "missing file" in moved_md  # missing deleted_old.cdr reported cleanly

    # Every relative link to resources/ and images/ MUST exist inside the MOVED folder!
    rel_links = set(re.findall(r"(?:resources|images)/[A-Za-z0-9._-]+", moved_md))
    assert "resources/logo.cdr" in rel_links
    assert "resources/logo_2.cdr" in rel_links
    assert "resources/foil_guide.pdf" in rel_links
    assert "resources/dai_spec.txt" in rel_links
    assert "resources/mockup.png" in rel_links
    for rel in rel_links:
        target = moved_dir / Path(*rel.split("/"))
        assert target.is_file(), f"Broken relative link after move: {rel}"

    store.close()


def test_resources_export_cancel_leaves_no_partial_folder(tmp_path: Path) -> None:
    _lib, data_paths, store, originals, _r_gone = _setup_workspace(tmp_path)
    out_dir = tmp_path / "output"
    plan = collect_workspace_prompt_plan(store, data_paths["media_dir"])

    checks = {"count": 0}

    def _cancel_midway() -> bool:
        checks["count"] += 1
        return checks["count"] >= 3

    with pytest.raises(ExportCancelledError):
        execute_workspace_prompt_plan(
            plan,
            out_dir,
            bundle_name="cancelled-run",
            include_resources=True,
            now_dt=datetime(2026, 12, 28, 18, 0, 0),
            cancel_check=_cancel_midway,
        )

    # No partial bundle folder left behind
    assert list(out_dir.iterdir()) == []
    # Originals completely untouched
    for p, digest in originals.values():
        assert _sha256(p) == digest
    store.close()


def test_save_prompt_dialog_remembers_location_and_shows_size(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    _lib, data_paths, store, _originals, _r_gone = _setup_workspace(tmp_path)
    plan = collect_workspace_prompt_plan(store, data_paths["media_dir"])

    custom_out = tmp_path / "custom_exports"
    custom_out.mkdir()
    cfg = AppConfig(export_dir=str(tmp_path / "default_out"))
    initial_dir = cfg.last_prompt_export_dir or cfg.export_dir

    dlg = SavePromptDialog(plan, plan["ws_name"], initial_dir)
    assert dlg.radio_refs.isChecked() is True
    assert "no design files copied" in dlg.summary_label.text().lower()

    # Switch to Resources -> shows exact total size & missing warning & duplicate notice
    dlg.radio_res.setChecked(True)
    app.processEvents()
    summary = dlg.summary_label.text()
    assert format_bytes(plan["total_bytes"]) in summary
    assert "deleted_old.cdr" in summary
    assert "logo_2.cdr" in summary

    # Change save location -> persist & reload config -> remembered across restart
    dlg.dir_edit.setText(str(custom_out))
    cfg.last_prompt_export_dir = str(dlg.save_dir())
    cfg.save(data_paths["root"])

    reloaded = AppConfig.load(data_paths["root"])
    assert reloaded.last_prompt_export_dir == str(custom_out)

    # Git repo warning helper check
    fake_repo = tmp_path / "repo"
    (fake_repo / ".git").mkdir(parents=True)
    inside = fake_repo / "sub"
    inside.mkdir()
    out_inside = fake_repo / "output"
    out_inside.mkdir()
    assert _looks_inside_git_outside_output(inside) is True
    assert _looks_inside_git_outside_output(out_inside) is False

    dlg.close()
    store.close()
    app.processEvents()
