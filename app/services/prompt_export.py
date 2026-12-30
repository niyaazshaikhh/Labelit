"""Export selected files or a Job as an agent-ready Markdown prompt (.md).

Hard guarantees:
- Never copies any design files — includes only file paths.
- Includes ONLY labels and notes actually entered by the user (skips empty fields,
  never invents values).
- Resolves @-reference tokens (`[[ref:<uuid>|<name>]]`) to the referenced file's
  live filename and full path.
- Never overwrites an earlier `.md` file in `output/`.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from app.db.mentions import REF_TOKEN_RE
from app.db.store import JOB_STEP_LABEL_MAP, DataStore

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _slugify(text: str, fallback: str = "prompt") -> str:
    cleaned = _SAFE_NAME_RE.sub("-", (text or "").strip()).strip("-.")
    return (cleaned[:48] or fallback)


def _unique_output_path(output_dir: Path, base_name: str, now_dt: datetime | None = None) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now_dt or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    stem = f"{stamp}_{_slugify(base_name)}"
    candidate = output_dir / f"{stem}.md"
    counter = 2
    while candidate.exists():
        candidate = output_dir / f"{stem}_{counter:02d}.md"
        counter += 1
    return candidate


def _resolve_note_refs(note_raw: str, store: DataStore) -> tuple[str, list[dict[str, str]]]:
    """Replace `[[ref:<uuid>|<fallback>]]` with live `name (path)` text.

    Returns (resolved_note_text, list_of_referenced_file_dicts).
    """
    refs: list[dict[str, str]] = []
    seen: set[str] = set()

    def _repl(match: re.Match[str]) -> str:
        fid = match.group(1)
        fallback = match.group(2) or fid[:8]
        rec = store.get_file_record(fid)
        if rec is None:
            return f"@{fallback} (missing from database)"
        name = rec["name"]
        path_str = rec["resolved_path"]
        if fid not in seen:
            seen.add(fid)
            refs.append({"name": name, "path": path_str})
        return f"`{name}` (`{path_str}`)"

    resolved = REF_TOKEN_RE.sub(_repl, note_raw or "").strip()
    return resolved, refs


def _format_file_section(
    rec: dict[str, Any],
    store: DataStore,
    *,
    heading_level: str = "###",
    step_role: str = "",
) -> list[str]:
    lines: list[str] = []
    step_label = JOB_STEP_LABEL_MAP.get(step_role or "", "")
    title = rec["name"]
    if step_label and step_label != "Unassigned":
        title = f"{title} — Step: {step_label}"
    lines.append(f"{heading_level} {title}")
    lines.append(f"- **File path:** `{rec['resolved_path']}`")

    if rec.get("path_kind") == "library_relative" and rec.get("rel_path"):
        lines.append(f"- **Relative path:** `{rec['rel_path']}`")

    # Emit ONLY non-empty fields the user actually entered; skip unlabeled/empty defaults
    status = (rec.get("status") or "").strip()
    if status and status != "unlabeled":
        lines.append(f"- **Status:** {status.replace('_', ' ')}")

    label_map = {f["field_key"]: f["label"] for f in store.list_label_fields(visible_only=False)}
    optional_fields = (
        (label_map.get("client_brand", "Client / Brand"), rec.get("client_brand")),
        (label_map.get("product", "Product"), rec.get("product")),
        (label_map.get("design_type", "Design type"), rec.get("design_type")),
        (label_map.get("production_type", "Production type"), rec.get("production_type")),
        (label_map.get("approval_status", "Approval status"), rec.get("approval_status")),
        (label_map.get("style_tags_raw", "Style tags"), rec.get("style_tags_raw")),
    )
    for label, val in optional_fields:
        text = (val or "").strip()
        if text:
            lines.append(f"- **{label}:** {text}")

    custom_fields = rec.get("custom_fields") or {}
    for fdef in store.list_label_fields(visible_only=False):
        if fdef.get("is_builtin"):
            continue
        val = custom_fields.get(fdef["field_key"])
        if isinstance(val, list):
            txt = ", ".join(str(x) for x in val if str(x).strip())
        elif isinstance(val, bool):
            txt = "Yes" if val else ""
        else:
            txt = str(val).strip() if val is not None else ""
        if txt:
            lines.append(f"- **{fdef['label']}:** {txt}")

    note_raw = (rec.get("note") or "").strip()
    if note_raw:
        resolved_note, refs = _resolve_note_refs(note_raw, store)
        lines.append("- **Note:**")
        for nline in resolved_note.splitlines():
            lines.append(f"  {nline}" if nline.strip() else "")
        if refs:
            lines.append("- **Referenced files:**")
            for r in refs:
                lines.append(f"  - `{r['name']}` — `{r['path']}`")

    lines.append("")
    return lines


def build_prompt_markdown(
    store: DataStore,
    *,
    file_paths: list[Path] | None = None,
    group_id: str | None = None,
    now_dt: datetime | None = None,
) -> tuple[str, str]:
    """Build (suggested_name, markdown_text) for selected files or a Job/Group.

    Does not copy any design files and includes only non-empty user-entered fields.
    """
    stamp = (now_dt or datetime.now()).strftime("%Y-%m-%d %H:%M")
    header = [
        "# Labelit Design Brief (From Saved Labels)",
        "",
        f"Generated: {stamp}",
        "",
        "Read the design file paths, labels, and notes below carefully. "
        "Do **not** modify, move, or overwrite any original file. "
        "Follow only what is written here and ask if anything important is missing.",
        "",
    ]

    if group_id:
        group = store.get_group(group_id)
        if group is None:
            raise ValueError(f"Job or group not found: {group_id}")
        kind_label = "Job" if group.get("kind") == "job" else "Group"
        lines = header + [f"## {kind_label}: {group['name']}"]
        if (group.get("client_brand") or "").strip():
            lines.append(f"- **Client / Brand:** {group['client_brand'].strip()}")
        g_status = (group.get("status") or "").strip()
        if g_status and g_status != "unlabeled":
            lines.append(f"- **Status:** {g_status.replace('_', ' ')}")
        g_note_raw = (group.get("note") or "").strip()
        if g_note_raw:
            resolved_gnote, g_refs = _resolve_note_refs(g_note_raw, store)
            lines.append("- **Job note:**")
            for nline in resolved_gnote.splitlines():
                lines.append(f"  {nline}" if nline.strip() else "")
            if g_refs:
                lines.append("- **Referenced files in job note:**")
                for r in g_refs:
                    lines.append(f"  - `{r['name']}` — `{r['path']}`")
        lines.append("")

        items = store.get_group_items(group_id)
        # Order cleanly by workflow step when assigned
        step_order = {"design": 0, "dai": 1, "punch": 2, "sheet": 3, "confirmed": 4, "": 5}
        items = sorted(items, key=lambda i: (step_order.get(i.get("step_role") or "", 5), i.get("sort_order", 0)))
        for item in items:
            if item.get("entity_type") != "file":
                continue
            rec = store.get_file_record(item["entity_id"])
            if rec is None:
                continue
            lines.extend(
                _format_file_section(
                    rec,
                    store,
                    heading_level="###",
                    step_role=item.get("step_role") or "",
                )
            )
        return group["name"], "\n".join(lines).rstrip() + "\n"

    # Selected files mode — group by Job/Group when files share one, otherwise Ungrouped
    paths = list(file_paths or [])
    if not paths:
        raise ValueError("Select at least one file or open a job first.")

    recs: list[dict[str, Any]] = []
    for p in paths:
        rec = store.get_file_by_path(p)
        if rec is None:
            # Never silently mutate labels; include file path only without writing fake fields
            recs.append(
                {
                    "id": "",
                    "name": p.name,
                    "resolved_path": str(p),
                    "path_kind": "",
                    "rel_path": "",
                    "status": "unlabeled",
                }
            )
        else:
            recs.append(rec)

    by_job: dict[str, list[tuple[dict[str, Any], str]]] = {}
    job_meta: dict[str, dict[str, Any]] = {}
    ungrouped: list[dict[str, Any]] = []

    for rec in recs:
        memberships = store.get_groups_for_file(rec["id"]) if rec.get("id") else []
        if memberships:
            g = memberships[0]
            gid = g["id"]
            if gid not in job_meta:
                full = store.get_group(gid)
                if full:
                    job_meta[gid] = full
            by_job.setdefault(gid, []).append((rec, g.get("step_role") or ""))
        else:
            ungrouped.append(rec)

    lines = list(header)
    step_order = {"design": 0, "dai": 1, "punch": 2, "sheet": 3, "confirmed": 4, "": 5}
    for gid, pairs in by_job.items():
        meta = job_meta.get(gid, {})
        kind_label = "Job" if meta.get("kind") == "job" else "Group"
        lines.append(f"## {kind_label}: {meta.get('name', 'Group')}")
        if (meta.get("client_brand") or "").strip():
            lines.append(f"- **Client / Brand:** {meta['client_brand'].strip()}")
        g_note_raw = (meta.get("note") or "").strip()
        if g_note_raw:
            resolved_gnote, _ = _resolve_note_refs(g_note_raw, store)
            lines.append("- **Job note:**")
            for nline in resolved_gnote.splitlines():
                lines.append(f"  {nline}" if nline.strip() else "")
        lines.append("")
        pairs.sort(key=lambda pair: step_order.get(pair[1], 5))
        for rec, step_role in pairs:
            lines.extend(_format_file_section(rec, store, heading_level="###", step_role=step_role))

    if ungrouped:
        lines.append("## Selected Files" if not by_job else "## Other Selected Files")
        lines.append("")
        for rec in ungrouped:
            lines.extend(_format_file_section(rec, store, heading_level="###"))

    suggested = recs[0]["name"] if len(recs) == 1 else f"{len(recs)}-files"
    if len(by_job) == 1 and not ungrouped:
        only_gid = next(iter(by_job))
        suggested = job_meta.get(only_gid, {}).get("name", suggested)
    return suggested, "\n".join(lines).rstrip() + "\n"


def save_prompt_markdown(
    store: DataStore,
    output_dir: Path,
    *,
    file_paths: list[Path] | None = None,
    group_id: str | None = None,
    now_dt: datetime | None = None,
) -> Path:
    """Write a non-overwriting `.md` prompt file into `output_dir` and return its path."""
    name, md = build_prompt_markdown(
        store, file_paths=file_paths, group_id=group_id, now_dt=now_dt
    )
    target = _unique_output_path(Path(output_dir), name, now_dt=now_dt)
    target.write_text(md, encoding="utf-8")
    return target


def _unique_output_folder(output_dir: Path, base_name: str, now_dt: datetime | None = None) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now_dt or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    stem = f"{stamp}_{_slugify(base_name, fallback='workspace')}"
    candidate = output_dir / stem
    counter = 2
    while candidate.exists():
        candidate = output_dir / f"{stem}_{counter:02d}"
        counter += 1
    return candidate


def _resolve_note_refs_with_shots(
    note_raw: str, store: DataStore, shot_rel_map: dict[str, str]
) -> tuple[str, list[dict[str, str]]]:
    refs: list[dict[str, str]] = []
    seen: set[str] = set()

    def _repl(match: re.Match[str]) -> str:
        tid = match.group(1)
        fallback = match.group(2) or tid[:8]
        frec = store.get_file_record(tid)
        if frec is not None:
            name = frec["name"]
            path_str = frec["resolved_path"]
            if tid not in seen:
                seen.add(tid)
                refs.append({"name": name, "path": path_str})
            return f"`{name}` (`{path_str}`)"
        srec = store.get_workspace_screenshot(tid)
        if srec is not None:
            name = srec.get("title") or "Screenshot"
            img_rel = shot_rel_map.get(tid, "")
            if tid not in seen:
                seen.add(tid)
                refs.append({"name": name, "path": img_rel or name})
            return f"`{name}` (`{img_rel}`)" if img_rel else f"`{name}`"
        return f"@{fallback} (missing from database)"

    return REF_TOKEN_RE.sub(_repl, note_raw or "").strip(), refs


# ---------------------------------------------------------------------------
# Workspace Save Prompt (References mode + portable Resources mode)
# ---------------------------------------------------------------------------

import hashlib
import shutil
from dataclasses import dataclass, field
from typing import Callable

_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_COPY_CHUNK_BYTES = 1024 * 1024  # 1 MB


class ExportCancelledError(Exception):
    """Raised when the user cancels a Resources export."""


@dataclass
class PromptExportResult:
    bundle_dir: Path
    prompt_path: Path
    mode: str  # "references" or "resources"
    copied_files: list[dict[str, Any]] = field(default_factory=list)
    missing_files: list[dict[str, str]] = field(default_factory=list)
    failed_files: list[dict[str, str]] = field(default_factory=list)
    screenshot_count: int = 0
    missing_screenshots: list[str] = field(default_factory=list)
    total_bytes_copied: int = 0
    duplicate_names: list[str] = field(default_factory=list)
    report_path: Path | None = None
    jsonl_path: Path | None = None
    workflow_json_path: Path | None = None
    verification: dict[str, Any] = field(default_factory=dict)


def format_bytes(num_bytes: int) -> str:
    val = float(max(0, int(num_bytes)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(val)} B"
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{int(num_bytes)} B"


def _safe_resource_filename(raw_name: str, used_lower: set[str]) -> tuple[str, bool]:
    """Return (unique_windows_safe_filename, was_renamed_for_collision)."""
    cleaned = _INVALID_WIN_CHARS_RE.sub("_", (raw_name or "file").strip()).strip(" .")
    if not cleaned:
        cleaned = "file"
    p = Path(cleaned)
    stem = (p.stem or "file").strip(" .") or "file"
    suffix = p.suffix
    candidate = f"{stem}{suffix}"
    if candidate.lower() not in used_lower:
        used_lower.add(candidate.lower())
        return candidate, False
    idx = 2
    while True:
        candidate = f"{stem}_{idx}{suffix}"
        if candidate.lower() not in used_lower:
            used_lower.add(candidate.lower())
            return candidate, True
        idx += 1


def _sha256_file(path: Path, *, cancel_check: Callable[[], bool] | None = None) -> tuple[int, str]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            if cancel_check and cancel_check():
                raise ExportCancelledError("Cancelled while verifying copy.")
            chunk = fh.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
    return total, h.hexdigest()


def _copy_file_verified(
    src: Path,
    dst: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
    on_chunk: Callable[[int], None] | None = None,
) -> tuple[int, str]:
    """Read-only copy in chunks with cancellation + post-write size & SHA-256 verification."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_hash = hashlib.sha256()
    src_size = 0
    try:
        with src.open("rb") as rf, dst.open("wb") as wf:
            while True:
                if cancel_check and cancel_check():
                    raise ExportCancelledError("Export cancelled.")
                chunk = rf.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                wf.write(chunk)
                n = len(chunk)
                src_size += n
                src_hash.update(chunk)
                if on_chunk:
                    on_chunk(n)
            wf.flush()
    except ExportCancelledError:
        try:
            dst.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except Exception:
        try:
            dst.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    # Verify copied bytes and SHA-256 digest
    dst_size, dst_digest = _sha256_file(dst, cancel_check=cancel_check)
    src_digest = src_hash.hexdigest()
    if dst_size != src_size or dst_digest != src_digest:
        try:
            dst.unlink(missing_ok=True)
        except OSError:
            pass
        raise OSError(f"Copy verification failed for {src.name} (size/hash mismatch).")
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass
    return dst_size, dst_digest


def collect_workspace_prompt_plan(
    store: DataStore,
    media_dir: Path,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Read all DB & filesystem metadata for a Workspace export on the calling thread.

    Returned dict is pure Python data (no live DataStore handle), safe to pass to a worker thread.
    """
    from app.services.filesystem import RASTER_PREVIEW_EXTENSIONS

    target_ws_id = workspace_id or store.get_active_workspace_id()
    ws_meta = store.get_workspace(target_ws_id) or {}
    ws_name = ws_meta.get("name") or "workspace"

    items = store.list_workspace_items(target_ws_id)
    wf_summary = store.get_workspace_workflow_summary(target_ws_id, include_details=True)
    if not items and not wf_summary.get("has_content"):
        raise ValueError(f"Workspace '{ws_name}' is empty. Drop files or paste a screenshot first.")

    file_recs: list[dict[str, Any]] = []
    file_mark_meta: dict[str, dict[str, Any]] = {}
    shot_items: list[dict[str, Any]] = []
    all_used_files: dict[str, dict[str, Any]] = {}
    ref_file_lookup: dict[str, dict[str, str]] = {}
    ref_shot_titles: dict[str, str] = {}

    def _register_used_file(rec: dict[str, Any]) -> None:
        fid = rec.get("id") or ""
        if not fid:
            return
        if fid not in all_used_files:
            all_used_files[fid] = dict(rec)
        ref_file_lookup[fid] = {"name": rec["name"], "resolved_path": rec["resolved_path"]}

    def _collect_refs_in_note(note_text: str) -> None:
        if not note_text:
            return
        for match in REF_TOKEN_RE.finditer(note_text):
            tid = match.group(1)
            frec = store.get_file_record(tid)
            if frec is not None:
                _register_used_file(frec)
                continue
            srec = store.get_workspace_screenshot(tid)
            if srec is not None:
                ref_shot_titles[tid] = srec.get("title") or "Screenshot"

    # Scan the workspace-level note for @ references too so Resources bundles them
    _collect_refs_in_note(ws_meta.get("note") or "")

    for item in items:
        if item["item_type"] == "file":
            rec = dict(item["record"])
            file_recs.append(rec)
            _register_used_file(rec)
            _collect_refs_in_note(rec.get("note") or "")
            ext = Path(rec["resolved_path"]).suffix.lower()
            marks = store.get_image_marks("file", rec["id"])
            crop = store.get_image_crop("file", rec["id"])
            if ext in RASTER_PREVIEW_EXTENSIONS and (marks or crop):
                file_mark_meta[rec["id"]] = {
                    "src_path": Path(rec["resolved_path"]),
                    "ext": ext,
                    "name": rec["name"],
                    "marks": marks,
                    "crop": crop,
                }
        else:
            srec = dict(item["record"])
            src = media_dir / Path(*srec["image_relpath"].split("/"))
            marks = store.get_image_marks("screenshot", srec["id"])
            crop = store.get_image_crop("screenshot", srec["id"])
            ref_shot_titles[srec["id"]] = srec.get("title") or "Screenshot"
            _collect_refs_in_note(srec.get("note") or "")
            shot_items.append(
                {"record": srec, "src_path": src, "exists": src.is_file(), "marks": marks, "crop": crop}
            )

    # Group files by Job/Group and inspect Job notes for @ references too
    by_job: dict[str, list[tuple[dict[str, Any], str]]] = {}
    job_meta: dict[str, dict[str, Any]] = {}
    ungrouped: list[dict[str, Any]] = []
    for rec in file_recs:
        memberships = store.get_groups_for_file(rec["id"])
        if memberships:
            g = memberships[0]
            gid = g["id"]
            if gid not in job_meta:
                full = store.get_group(gid)
                if full:
                    job_meta[gid] = dict(full)
                    _collect_refs_in_note(full.get("note") or "")
            by_job.setdefault(gid, []).append((rec, g.get("step_role") or ""))
        else:
            ungrouped.append(rec)

    # Assign unique case-insensitive filenames inside resources/
    used_res_lower: set[str] = set()
    resource_map: dict[str, dict[str, Any]] = {}
    missing_files: list[dict[str, str]] = []
    duplicate_names: list[str] = []
    total_design_bytes = 0

    from app.services.win_nav import is_network_or_unc_path

    for fid, rec in all_used_files.items():
        src_path = Path(rec["resolved_path"])
        is_net = is_network_or_unc_path(str(src_path))
        size_bytes = 0
        offline_err = False
        try:
            exists = src_path.is_file()
            if exists:
                size_bytes = src_path.stat().st_size
        except OSError:
            exists = False
            offline_err = True
        unique_name, collided = _safe_resource_filename(rec["name"], used_res_lower)
        if collided:
            duplicate_names.append(f"{rec['name']} -> {unique_name}")
        rel_path = f"resources/{unique_name}"
        resource_map[fid] = {
            "id": fid,
            "name": rec["name"],
            "src_path": src_path,
            "dest_name": unique_name,
            "rel_path": rel_path,
            "exists": exists,
            "offline": bool(not exists and (is_net or offline_err)),
            "size_bytes": size_bytes,
            "record": dict(rec),
        }
        if exists:
            total_design_bytes += size_bytes
        else:
            is_offline = bool(is_net or offline_err)
            missing_files.append(
                {
                    "id": fid,
                    "name": rec["name"],
                    "src_path": str(src_path),
                    "kind": "offline" if is_offline else "missing",
                    "reason": "Offline / unreachable drive" if is_offline else "File not found on disk",
                }
            )

    total_screenshot_bytes = 0
    missing_screenshots: list[str] = []
    for sh in shot_items:
        if sh["exists"]:
            try:
                total_screenshot_bytes += sh["src_path"].stat().st_size
            except OSError:
                sh["exists"] = False
                missing_screenshots.append(sh["record"].get("title") or "Screenshot")
        else:
            missing_screenshots.append(sh["record"].get("title") or "Screenshot")

    all_label_fields = [dict(f) for f in store.list_label_fields(visible_only=False)]
    label_map = {f["field_key"]: f["label"] for f in all_label_fields}

    # Collect database links touching workspace files or screenshots (deduplicated)
    seen_link_ids: set[str] = set()
    links: list[dict[str, Any]] = []
    for fid in all_used_files:
        for lk in store.get_links_for_entity("file", fid):
            lid = str(lk.get("id") or "")
            if lid and lid not in seen_link_ids:
                seen_link_ids.add(lid)
                links.append(dict(lk))
    for sh in shot_items:
        sid = str(sh["record"].get("id") or "")
        for lk in store.get_links_for_entity("screenshot", sid):
            lid = str(lk.get("id") or "")
            if lid and lid not in seen_link_ids:
                seen_link_ids.add(lid)
                links.append(dict(lk))

    return {
        "library_root": store.library_root,
        "ws_id": target_ws_id,
        "ws_name": ws_name,
        "ws_meta": dict(ws_meta),
        "file_recs": file_recs,
        "file_mark_meta": file_mark_meta,
        "shot_items": shot_items,
        "by_job": by_job,
        "job_meta": job_meta,
        "ungrouped": ungrouped,
        "resource_map": resource_map,
        "missing_files": missing_files,
        "missing_screenshots": missing_screenshots,
        "duplicate_names": duplicate_names,
        "ref_file_lookup": ref_file_lookup,
        "ref_shot_titles": ref_shot_titles,
        "all_label_fields": all_label_fields,
        "label_map": label_map,
        "links": links,
        "workflow_summary": wf_summary,
        "total_design_bytes": total_design_bytes,
        "total_screenshot_bytes": total_screenshot_bytes,
        "total_bytes": total_design_bytes + total_screenshot_bytes,
    }


def estimate_workspace_resources(
    store: DataStore,
    media_dir: Path,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Return size & count summary before exporting (does not write any files)."""
    plan = collect_workspace_prompt_plan(store, media_dir, workspace_id=workspace_id)
    existing_files = [r for r in plan["resource_map"].values() if r["exists"]]
    existing_shots = [s for s in plan["shot_items"] if s["exists"]]
    return {
        "ws_name": plan["ws_name"],
        "workspace_file_count": len(plan["file_recs"]),
        "total_used_file_count": len(plan["resource_map"]),
        "existing_file_count": len(existing_files),
        "missing_files": plan["missing_files"],
        "missing_count": len(plan["missing_files"]),
        "screenshot_count": len(existing_shots),
        "missing_screenshots": plan["missing_screenshots"],
        "duplicate_names": plan["duplicate_names"],
        "design_bytes": plan["total_design_bytes"],
        "screenshot_bytes": plan["total_screenshot_bytes"],
        "total_bytes": plan["total_bytes"],
        "total_bytes_text": format_bytes(plan["total_bytes"]),
    }


def _resolve_plan_note_refs(
    note_raw: str,
    plan: dict[str, Any],
    shot_rel_map: dict[str, str],
    *,
    include_resources: bool,
    copied_file_rel: dict[str, str],
) -> tuple[str, list[dict[str, str]]]:
    refs: list[dict[str, str]] = []
    seen: set[str] = set()
    ref_files = plan["ref_file_lookup"]
    ref_shots = plan["ref_shot_titles"]

    def _repl(match: re.Match[str]) -> str:
        tid = match.group(1)
        fallback = match.group(2) or tid[:8]
        if tid.startswith("wf:"):
            wf_sum = plan.get("workflow_summary") or {}
            if wf_sum.get("has_content"):
                if tid not in seen:
                    seen.add(tid)
                    refs.append({"name": "Workflow", "path": "workflow.json"})
                return "`Workflow` (`workflow.json`)"
            return "@Workflow (empty workflow)"
        if tid in ref_files:
            name = ref_files[tid]["name"]
            if include_resources:
                rel = copied_file_rel.get(tid, "")
                if rel:
                    if tid not in seen:
                        seen.add(tid)
                        refs.append({"name": name, "path": rel})
                    return f"`{name}` (`{rel}`)"
                if tid not in seen:
                    seen.add(tid)
                    refs.append({"name": name, "path": "missing file — could not be copied"})
                return f"`{name}` *(missing file — could not be copied)*"
            path_str = ref_files[tid]["resolved_path"]
            if tid not in seen:
                seen.add(tid)
                refs.append({"name": name, "path": path_str})
            return f"`{name}` (`{path_str}`)"
        if tid in ref_shots:
            name = ref_shots[tid]
            img_rel = shot_rel_map.get(tid, "")
            if tid not in seen:
                seen.add(tid)
                refs.append({"name": name, "path": img_rel or name})
            return f"`{name}` (`{img_rel}`)" if img_rel else f"`{name}`"
        return f"@{fallback} (missing from database)"

    return REF_TOKEN_RE.sub(_repl, note_raw or "").strip(), refs


def build_workspace_workflow_export(
    plan: dict[str, Any],
    *,
    include_resources: bool = False,
    copied_file_rel: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Build an LLM-readable structured workflow graph dict, or None when empty."""
    wf_sum = plan.get("workflow_summary") or {}
    if not wf_sum.get("has_content"):
        return None
    ref_files = plan.get("ref_file_lookup") or {}
    copied = copied_file_rel or {}
    out_wfs: list[dict[str, Any]] = []
    for wf in wf_sum.get("workflows") or []:
        node_labels: dict[str, str] = {}
        nodes_out: list[dict[str, Any]] = []
        for n in wf.get("nodes") or []:
            nid = str(n.get("id") or "")
            nkind = str(n.get("node_kind") or "file")
            ref_type = str(n.get("ref_type") or "")
            ref_id = str(n.get("ref_id") or "")
            title = str(n.get("title") or "").strip()
            file_info: dict[str, str] | None = None
            if ref_type == "file" and (ref_id in ref_files or isinstance(n.get("file_record"), dict)):
                frec = ref_files[ref_id] if ref_id in ref_files else n["file_record"]
                fname = str(frec.get("name") or "")
                if not title:
                    title = fname
                if include_resources:
                    fpath = copied.get(ref_id, "")
                else:
                    fpath = str(frec.get("resolved_path") or "")
                file_info = {"name": fname, "path": fpath}
            if not title:
                title = f"{nkind.title()} node"
            node_labels[nid] = title
            n_entry: dict[str, Any] = {
                "id": nid,
                "kind": nkind,
                "label": title,
            }
            step_kind = str(n.get("step_kind") or "").strip()
            if step_kind:
                n_entry["step"] = step_kind
            note_txt = str(n.get("note") or "").strip()
            if note_txt:
                n_entry["note"] = note_txt
            if file_info is not None:
                n_entry["file"] = file_info
            n_entry["position"] = {
                "x": round(float(n.get("x") or 0.0), 1),
                "y": round(float(n.get("y") or 0.0), 1),
            }
            nodes_out.append(n_entry)

        edges_out: list[dict[str, Any]] = []
        for e in wf.get("edges") or []:
            sid = str(e.get("source_node_id") or "")
            tid = str(e.get("target_node_id") or "")
            e_entry: dict[str, Any] = {
                "id": str(e.get("id") or ""),
                "from_node_id": sid,
                "from_label": node_labels.get(sid, sid[:8]),
                "to_node_id": tid,
                "to_label": node_labels.get(tid, tid[:8]),
            }
            lbl = str(e.get("label") or "").strip()
            if lbl:
                e_entry["label"] = lbl
            enote = str(e.get("note") or "").strip()
            if enote:
                e_entry["note"] = enote
            edges_out.append(e_entry)

        groups_out: list[dict[str, Any]] = []
        for g in wf.get("groups") or []:
            g_title = str(g.get("title") or g.get("name") or "").strip()
            groups_out.append(
                {
                    "id": str(g.get("id") or ""),
                    "title": g_title or "Group",
                }
            )

        out_wfs.append(
            {
                "id": str(wf.get("id") or ""),
                "name": str(wf.get("name") or "Workflow"),
                "is_default": bool(wf.get("is_default", 0)),
                "nodes": nodes_out,
                "edges": edges_out,
                "groups": groups_out,
            }
        )
    if not out_wfs:
        return None
    return {
        "schema": "labelit.workflow/v1",
        "workspace": str(plan.get("ws_name") or ""),
        "workflow_count": len(out_wfs),
        "total_nodes": sum(len(w["nodes"]) for w in out_wfs),
        "total_edges": sum(len(w["edges"]) for w in out_wfs),
        "workflows": out_wfs,
    }


def render_workflow_markdown_section(wf_export: dict[str, Any]) -> list[str]:
    """Render an LLM-friendly Markdown summary of exported workflow graphs."""
    out: list[str] = [
        "## Workflow",
        "",
        "Structured graph exported in `workflow.json` (`labelit.workflow/v1`).",
        "",
    ]
    for wf in wf_export.get("workflows") or []:
        out.append(f"### {wf['name']}")
        nodes = wf.get("nodes") or []
        edges = wf.get("edges") or []
        if nodes:
            out.append("**Nodes:**")
            for n in nodes:
                meta_parts = [n["kind"]]
                if n.get("step"):
                    meta_parts.append(f"step: {n['step']}")
                line = f"- **{n['label']}** ({', '.join(meta_parts)})"
                finfo = n.get("file")
                if finfo and finfo.get("path"):
                    line += f" — `{finfo['path']}`"
                elif finfo and finfo.get("name"):
                    line += f" — `{finfo['name']}`"
                if n.get("note"):
                    line += f": {n['note']}"
                out.append(line)
            out.append("")
        if edges:
            out.append("**Connections:**")
            for e in edges:
                arrow = f"--[{e['label']}]-->" if e.get("label") else "-->"
                line = f"- {e['from_label']} {arrow} {e['to_label']}"
                if e.get("note"):
                    line += f": {e['note']}"
                out.append(line)
            out.append("")
    return out


def _build_rendered_image_cache(plan: dict[str, Any]) -> dict[str, Any]:
    """Render annotated QImages on the calling thread (safe for Qt font/text rendering)."""
    from app.services.image_render import render_annotated_qimage

    rendered: dict[str, Any] = {}
    for fid, meta in plan["file_mark_meta"].items():
        if meta["src_path"].is_file():
            img = render_annotated_qimage(meta["src_path"], meta["marks"], meta["crop"])
            if not img.isNull():
                rendered[f"file:{fid}"] = img
    for sh in plan["shot_items"]:
        if sh["exists"] and (sh["marks"] or sh["crop"]):
            img = render_annotated_qimage(sh["src_path"], sh["marks"], sh["crop"])
            if not img.isNull():
                rendered[f"shot:{sh['record']['id']}"] = img
    return rendered


def execute_workspace_prompt_plan(
    plan: dict[str, Any],
    output_dir: Path,
    *,
    bundle_name: str | None = None,
    include_resources: bool = False,
    include_report_pdf: bool = True,
    include_labels_jsonl: bool = True,
    defer_pdf_render: bool = False,
    now_dt: datetime | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    pre_rendered_images: dict[str, Any] | None = None,
) -> PromptExportResult:
    """Write a complete non-overwriting prompt folder from a collected plan (SQLite-free).

    - `include_resources=False` ("Save with References"): `prompt.md` + `images/` (original paths).
    - `include_resources=True`  ("Save with Resources"):  `prompt.md` + `images/` + `resources/`
      with **relative paths only** and zero original paths in `prompt.md`.
    """
    ws_name = plan["ws_name"]
    effective_name = (bundle_name or "").strip() or ws_name
    bundle_dir = _unique_output_folder(Path(output_dir), effective_name, now_dt=now_dt)
    bundle_dir.mkdir(parents=True, exist_ok=False)
    images_dir = bundle_dir / "images"
    resources_dir = bundle_dir / "resources"

    rendered_map = pre_rendered_images if pre_rendered_images is not None else _build_rendered_image_cache(plan)

    total_bytes = max(1, int(plan["total_bytes"])) if include_resources else max(1, int(plan["total_screenshot_bytes"]))
    done_bytes = 0

    def _emit_progress(status_text: str) -> None:
        if progress_callback:
            progress_callback(min(done_bytes, total_bytes), total_bytes, status_text)

    def _on_chunk(n: int, label: str) -> None:
        nonlocal done_bytes
        done_bytes += n
        _emit_progress(label)

    copied_files: list[dict[str, Any]] = []
    copied_file_rel: dict[str, str] = {}
    failed_files: list[dict[str, str]] = []
    missing_files: list[dict[str, str]] = list(plan["missing_files"])
    shot_rel_map: dict[str, str] = {}
    shot_entries: list[dict[str, Any]] = []
    file_mark_exports: dict[str, dict[str, Any]] = {}
    total_bytes_copied = 0

    try:
        # 1. Copy clean + marked images into images/
        shot_idx = 0
        for fid, meta in plan["file_mark_meta"].items():
            src: Path = meta["src_path"]
            if not src.is_file():
                continue
            if cancel_check and cancel_check():
                raise ExportCancelledError("Export cancelled.")
            shot_idx += 1
            images_dir.mkdir(parents=True, exist_ok=True)
            slug = _slugify(Path(meta["name"]).stem, fallback="image")
            clean_name = f"{shot_idx:02d}_{slug}_clean{meta['ext']}"
            _emit_progress(f"Saving image {clean_name}…")
            _copy_file_verified(src, images_dir / clean_name, cancel_check=cancel_check)
            marked_name = f"{shot_idx:02d}_{slug}_marked.png"
            rel_marked = ""
            r_img = rendered_map.get(f"file:{fid}")
            if r_img is not None and not r_img.isNull():
                r_img.save(str(images_dir / marked_name), "PNG")
                rel_marked = f"images/{marked_name}"
            file_mark_exports[fid] = {
                "clean_rel": f"images/{clean_name}",
                "marked_rel": rel_marked,
                "marks": meta["marks"],
                "crop": meta["crop"],
            }

        for sh in plan["shot_items"]:
            srec = sh["record"]
            src = sh["src_path"]
            marks = sh["marks"]
            crop = sh["crop"]
            if cancel_check and cancel_check():
                raise ExportCancelledError("Export cancelled.")
            if sh["exists"] and src.is_file():
                shot_idx += 1
                images_dir.mkdir(parents=True, exist_ok=True)
                slug = _slugify(srec.get("title") or f"screenshot-{shot_idx}", fallback="screenshot")
                clean_name = f"{shot_idx:02d}_{slug}_clean.png"
                _emit_progress(f"Saving screenshot {srec.get('title') or clean_name}…")
                sz, _dg = _copy_file_verified(
                    src,
                    images_dir / clean_name,
                    cancel_check=cancel_check,
                    on_chunk=lambda n, nm=clean_name: _on_chunk(n, f"Saving screenshot {nm}…"),
                )
                total_bytes_copied += sz
                rel_clean = f"images/{clean_name}"
                rel_marked = ""
                r_img = rendered_map.get(f"shot:{srec['id']}")
                if r_img is not None and not r_img.isNull():
                    marked_name = f"{shot_idx:02d}_{slug}_marked.png"
                    r_img.save(str(images_dir / marked_name), "PNG")
                    rel_marked = f"images/{marked_name}"
                shot_rel_map[srec["id"]] = rel_marked or rel_clean
                shot_entries.append(
                    {"record": srec, "rel_clean": rel_clean, "rel_marked": rel_marked, "marks": marks, "crop": crop}
                )
            else:
                shot_entries.append(
                    {"record": srec, "rel_clean": "", "rel_marked": "", "marks": marks, "crop": crop}
                )

        # 2. Resources mode: copy every used file (workspace + @-referenced) into resources/ & verify
        if include_resources:
            for fid, info in plan["resource_map"].items():
                if not info["exists"]:
                    continue
                if cancel_check and cancel_check():
                    raise ExportCancelledError("Export cancelled.")
                resources_dir.mkdir(parents=True, exist_ok=True)
                src = info["src_path"]
                dst = resources_dir / info["dest_name"]
                label = f"Copying & verifying {info['dest_name']}…"
                _emit_progress(label)
                try:
                    sz, digest = _copy_file_verified(
                        src,
                        dst,
                        cancel_check=cancel_check,
                        on_chunk=lambda n, lbl=label: _on_chunk(n, lbl),
                    )
                    total_bytes_copied += sz
                    copied_file_rel[fid] = info["rel_path"]
                    copied_files.append(
                        {
                            "id": fid,
                            "name": info["name"],
                            "dest_name": info["dest_name"],
                            "rel_path": info["rel_path"],
                            "size_bytes": sz,
                            "sha256": digest,
                            "verified": True,
                        }
                    )
                except ExportCancelledError:
                    raise
                except Exception as exc:
                    failed_files.append(
                        {
                            "id": fid,
                            "name": info["name"],
                            "src_path": str(src),
                            "error": str(exc),
                        }
                    )

        # 3. Write prompt.md
        stamp = (now_dt or datetime.now()).strftime("%Y-%m-%d %H:%M")
        if include_resources:
            intro = (
                "All design files, referenced files, and screenshots used by this prompt "
                "are bundled inside this folder (`resources/` and `images/`). "
                "Every path below is **relative** so this entire folder can be moved anywhere."
            )
        else:
            intro = (
                "Read the file paths, labels, notes, and screenshots below carefully. "
                "Do **not** modify, move, or overwrite any original file. "
                "Follow only what is written here and ask if anything important is missing."
            )

        lines = [
            f"# Labelit Design Prompt — {ws_name}",
            "",
            f"Generated: {stamp}",
            "",
            intro,
            "",
        ]

        label_map = plan["label_map"]
        all_label_fields = plan["all_label_fields"]
        step_order = {"design": 0, "dai": 1, "punch": 2, "sheet": 3, "confirmed": 4, "": 5}

        # Write Workspace-level labels & note FIRST before individual items
        ws_meta = plan.get("ws_meta") or {}
        ws_section_lines: list[str] = []
        ws_status = (ws_meta.get("status") or "").strip()
        if ws_status and ws_status != "unlabeled":
            ws_section_lines.append(f"- **Status:** {ws_status.replace('_', ' ')}")
        for lbl, val in (
            (label_map.get("client_brand", "Client / Brand"), ws_meta.get("client_brand")),
            (label_map.get("product", "Product"), ws_meta.get("product")),
            (label_map.get("design_type", "Design type"), ws_meta.get("design_type")),
            (label_map.get("production_type", "Production type"), ws_meta.get("production_type")),
            (label_map.get("approval_status", "Approval status"), ws_meta.get("approval_status")),
            (label_map.get("style_tags_raw", "Style tags"), ws_meta.get("style_tags_raw")),
        ):
            txt = (val or "").strip()
            if txt:
                ws_section_lines.append(f"- **{lbl}:** {txt}")
        ws_cf = ws_meta.get("custom_fields") or {}
        for fdef in all_label_fields:
            if fdef.get("is_builtin"):
                continue
            val = ws_cf.get(fdef["field_key"])
            if isinstance(val, list):
                ctxt = ", ".join(str(x) for x in val if str(x).strip())
            elif isinstance(val, bool):
                ctxt = "Yes" if val else ""
            else:
                ctxt = str(val).strip() if val is not None else ""
            if ctxt:
                ws_section_lines.append(f"- **{fdef['label']}:** {ctxt}")
        ws_note_raw = (ws_meta.get("note") or "").strip()
        if ws_note_raw:
            w_resolved, w_refs = _resolve_plan_note_refs(
                ws_note_raw,
                plan,
                shot_rel_map,
                include_resources=include_resources,
                copied_file_rel=copied_file_rel,
            )
            ws_section_lines.append("- **Note:**")
            for nl in w_resolved.splitlines():
                ws_section_lines.append(f"  {nl}" if nl.strip() else "")
            if w_refs:
                ws_section_lines.append("- **Referenced items:**")
                for rf in w_refs:
                    ws_section_lines.append(f"  - `{rf['name']}` — `{rf['path']}`")
        if ws_section_lines:
            lines.append("## Workspace Notes & Labels")
            lines.append("")
            lines.extend(ws_section_lines)
            lines.append("")

        def _append_file(rec: dict[str, Any], step_role: str = "") -> None:
            step_label = JOB_STEP_LABEL_MAP.get(step_role or "", "")
            title = rec["name"]
            if step_label and step_label != "Unassigned":
                title = f"{title} — Step: {step_label}"
            lines.append(f"### {title}")
            if include_resources:
                rel_res = copied_file_rel.get(rec["id"], "")
                if rel_res:
                    lines.append(f"- **File:** `{rel_res}`")
                else:
                    lines.append("- **File:** *(missing file — could not be copied)*")
            else:
                lines.append(f"- **File path:** `{rec['resolved_path']}`")
                if rec.get("path_kind") == "library_relative" and rec.get("rel_path"):
                    lines.append(f"- **Relative path:** `{rec['rel_path']}`")
                if not plan["resource_map"].get(rec["id"], {}).get("exists", True):
                    lines.append("- **Warning:** *(original file was not found on disk when saved)*")
            status = (rec.get("status") or "").strip()
            if status and status != "unlabeled":
                lines.append(f"- **Status:** {status.replace('_', ' ')}")
            for lbl, val in (
                (label_map.get("client_brand", "Client / Brand"), rec.get("client_brand")),
                (label_map.get("product", "Product"), rec.get("product")),
                (label_map.get("design_type", "Design type"), rec.get("design_type")),
                (label_map.get("production_type", "Production type"), rec.get("production_type")),
                (label_map.get("approval_status", "Approval status"), rec.get("approval_status")),
                (label_map.get("style_tags_raw", "Style tags"), rec.get("style_tags_raw")),
            ):
                txt = (val or "").strip()
                if txt:
                    lines.append(f"- **{lbl}:** {txt}")
            custom_fields = rec.get("custom_fields") or {}
            for fdef in all_label_fields:
                if fdef.get("is_builtin"):
                    continue
                val = custom_fields.get(fdef["field_key"])
                if isinstance(val, list):
                    ctxt = ", ".join(str(x) for x in val if str(x).strip())
                elif isinstance(val, bool):
                    ctxt = "Yes" if val else ""
                else:
                    ctxt = str(val).strip() if val is not None else ""
                if ctxt:
                    lines.append(f"- **{fdef['label']}:** {ctxt}")
            note_raw = (rec.get("note") or "").strip()
            if note_raw:
                resolved, refs = _resolve_plan_note_refs(
                    note_raw,
                    plan,
                    shot_rel_map,
                    include_resources=include_resources,
                    copied_file_rel=copied_file_rel,
                )
                lines.append("- **Note:**")
                for nl in resolved.splitlines():
                    lines.append(f"  {nl}" if nl.strip() else "")
                if refs:
                    lines.append("- **Referenced items:**")
                    for rf in refs:
                        lines.append(f"  - `{rf['name']}` — `{rf['path']}`")
            fexp = file_mark_exports.get(rec["id"])
            if fexp:
                lines.append(f"- **Clean image:**\n\n  ![{rec['name']} clean]({fexp['clean_rel']})\n")
                if fexp["marked_rel"]:
                    lines.append(f"- **Marked image:**\n\n  ![{rec['name']} marked]({fexp['marked_rel']})\n")
                if fexp["marks"]:
                    lines.append("- **Marks:**")
                    for mk in fexp["marks"]:
                        num = mk.get("number_index") or ""
                        kind = mk.get("kind", "mark")
                        etype = (mk.get("element_type") or "").strip()
                        mnote = (mk.get("note") or "").strip()
                        mtext = (mk.get("text_content") or "").strip()
                        parts = [
                            p
                            for p in (
                                f"#{num}" if num else "",
                                kind,
                                f"[{etype}]" if etype else "",
                                f'"{mtext}"' if mtext else "",
                            )
                            if p
                        ]
                        line = "  - " + " ".join(parts)
                        if mnote:
                            line += f": {mnote}"
                        lines.append(line)
            lines.append("")

        if plan["file_recs"]:
            for gid, pairs in plan["by_job"].items():
                meta = plan["job_meta"].get(gid, {})
                kind_lbl = "Job" if meta.get("kind") == "job" else "Group"
                lines.append(f"## {kind_lbl}: {meta.get('name', 'Group')}")
                if (meta.get("client_brand") or "").strip():
                    lines.append(f"- **Client / Brand:** {meta['client_brand'].strip()}")
                g_note = (meta.get("note") or "").strip()
                if g_note:
                    resolved, g_refs = _resolve_plan_note_refs(
                        g_note,
                        plan,
                        shot_rel_map,
                        include_resources=include_resources,
                        copied_file_rel=copied_file_rel,
                    )
                    lines.append("- **Job note:**")
                    for nl in resolved.splitlines():
                        lines.append(f"  {nl}" if nl.strip() else "")
                    if g_refs:
                        lines.append("- **Referenced items:**")
                        for rf in g_refs:
                            lines.append(f"  - `{rf['name']}` — `{rf['path']}`")
                lines.append("")
                pairs_sorted = sorted(pairs, key=lambda pair: step_order.get(pair[1], 5))
                for rec, step_role in pairs_sorted:
                    _append_file(rec, step_role)

            if plan["ungrouped"]:
                lines.append("## Workspace Files")
                lines.append("")
                for rec in plan["ungrouped"]:
                    _append_file(rec)

        # In Resources mode, also list any @-referenced files not already in Workspace
        if include_resources:
            ws_ids = {r["id"] for r in plan["file_recs"]}
            extra_refs = [info for fid, info in plan["resource_map"].items() if fid not in ws_ids]
            if extra_refs:
                lines.append("## Referenced Resources")
                lines.append("")
                for info in extra_refs:
                    rel = copied_file_rel.get(info["id"], "")
                    if rel:
                        lines.append(f"- `{info['name']}` — `{rel}`")
                    else:
                        lines.append(f"- `{info['name']}` — *(missing file — could not be copied)*")
                lines.append("")

        if shot_entries:
            lines.append("## Screenshots")
            lines.append("")
            for entry in shot_entries:
                srec = entry["record"]
                rel_clean = entry["rel_clean"]
                rel_marked = entry["rel_marked"]
                marks = entry["marks"]
                title = srec.get("title") or "Screenshot"
                lines.append(f"### {title}")
                if rel_clean:
                    lines.append("**Clean image:**")
                    lines.append(f"![{title} clean]({rel_clean})")
                else:
                    lines.append("*(Image file missing from local media store)*")
                if rel_marked:
                    lines.append("")
                    lines.append("**Marked image:**")
                    lines.append(f"![{title} marked]({rel_marked})")
                note_raw = (srec.get("note") or "").strip()
                if note_raw:
                    resolved, _ = _resolve_plan_note_refs(
                        note_raw,
                        plan,
                        shot_rel_map,
                        include_resources=include_resources,
                        copied_file_rel=copied_file_rel,
                    )
                    lines.append("- **Note:**")
                    for nl in resolved.splitlines():
                        lines.append(f"  {nl}" if nl.strip() else "")
                if marks:
                    lines.append("- **Marks:**")
                    for mk in marks:
                        num = mk.get("number_index") or ""
                        kind = mk.get("kind", "mark")
                        etype = (mk.get("element_type") or "").strip()
                        mnote = (mk.get("note") or "").strip()
                        mtext = (mk.get("text_content") or "").strip()
                        parts = [
                            p
                            for p in (
                                f"#{num}" if num else "",
                                kind,
                                f"[{etype}]" if etype else "",
                                f'"{mtext}"' if mtext else "",
                            )
                            if p
                        ]
                        line = "  - " + " ".join(parts)
                        if mnote:
                            line += f": {mnote}"
                        lines.append(line)
                lines.append("")

        # Write structured LLM-readable workflow.json & append Markdown summary when non-empty
        wf_export = build_workspace_workflow_export(
            plan,
            include_resources=include_resources,
            copied_file_rel=copied_file_rel,
        )
        workflow_json_path: Path | None = None
        if wf_export is not None:
            workflow_json_path = bundle_dir / "workflow.json"
            workflow_json_path.write_text(
                json.dumps(wf_export, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            lines.extend(render_workflow_markdown_section(wf_export))

        prompt_path = bundle_dir / "prompt.md"
        prompt_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

        from app.services.bundle_export import (
            build_labels_jsonl,
            build_report_html_and_resources,
            render_report_pdf,
            verify_export_bundle,
        )

        jsonl_path: Path | None = None
        if include_labels_jsonl:
            _emit_progress("Writing labels.jsonl…")
            jsonl_text = build_labels_jsonl(
                plan,
                bundle_name=effective_name,
                include_resources=include_resources,
                copied_file_rel=copied_file_rel,
                shot_entries=shot_entries,
                shot_rel_map=shot_rel_map,
                file_mark_exports=file_mark_exports,
                include_report_pdf=include_report_pdf,
                include_labels_jsonl=include_labels_jsonl,
                now_dt=now_dt,
            )
            jsonl_path = bundle_dir / "labels.jsonl"
            jsonl_path.write_text(jsonl_text, encoding="utf-8")

        report_path: Path | None = None
        report_html_text: str | None = None
        pdf_context: dict[str, Any] | None = None
        if include_report_pdf:
            if defer_pdf_render:
                # Worker thread hands pure context back to GUI thread for thread-safe QPdfWriter rendering
                pdf_context = {
                    "copied_file_rel": dict(copied_file_rel),
                    "shot_entries": list(shot_entries),
                    "shot_rel_map": dict(shot_rel_map),
                    "file_mark_exports": dict(file_mark_exports),
                    "effective_name": effective_name,
                    "now_dt": now_dt,
                }
            else:
                _emit_progress("Rendering report.pdf…")
                report_html_text, img_res = build_report_html_and_resources(
                    plan,
                    bundle_dir,
                    bundle_name=effective_name,
                    include_resources=include_resources,
                    copied_file_rel=copied_file_rel,
                    shot_entries=shot_entries,
                    shot_rel_map=shot_rel_map,
                    file_mark_exports=file_mark_exports,
                    now_dt=now_dt,
                )
                report_path = render_report_pdf(bundle_dir / "report.pdf", report_html_text, img_res)

        forbidden_paths = (
            [str(info["src_path"]) for info in (plan.get("resource_map") or {}).values()]
            if include_resources
            else []
        )
        verification: dict[str, Any] = {}
        if not (include_report_pdf and defer_pdf_render):
            _emit_progress("Verifying output bundle…")
            verification = verify_export_bundle(
                bundle_dir,
                include_resources=include_resources,
                include_report_pdf=include_report_pdf,
                include_labels_jsonl=include_labels_jsonl,
                copied_files=copied_files,
                shot_entries=shot_entries,
                file_mark_exports=file_mark_exports,
                missing_files=missing_files,
                missing_screenshots=list(plan["missing_screenshots"]),
                failed_files=failed_files,
                forbidden_abs_paths=forbidden_paths,
                report_html_text=report_html_text,
            )
        else:
            verification = {"_pdf_context": pdf_context, "_forbidden_abs_paths": forbidden_paths, "_shot_entries": shot_entries, "_file_mark_exports": file_mark_exports}

        _emit_progress("Done.")

        return PromptExportResult(
            bundle_dir=bundle_dir,
            prompt_path=prompt_path,
            mode="resources" if include_resources else "references",
            copied_files=copied_files,
            missing_files=missing_files,
            failed_files=failed_files,
            screenshot_count=sum(1 for e in shot_entries if e["rel_clean"]),
            missing_screenshots=list(plan["missing_screenshots"]),
            total_bytes_copied=total_bytes_copied,
            duplicate_names=list(plan["duplicate_names"]),
            report_path=report_path,
            jsonl_path=jsonl_path,
            workflow_json_path=workflow_json_path,
            verification=verification,
        )
    except ExportCancelledError:
        shutil.rmtree(bundle_dir, ignore_errors=True)
        raise


def save_workspace_prompt_bundle_detailed(
    store: DataStore,
    media_dir: Path,
    output_dir: Path,
    *,
    workspace_id: str | None = None,
    bundle_name: str | None = None,
    include_resources: bool = False,
    include_report_pdf: bool = True,
    include_labels_jsonl: bool = True,
    now_dt: datetime | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> PromptExportResult:
    plan = collect_workspace_prompt_plan(store, media_dir, workspace_id=workspace_id)
    return execute_workspace_prompt_plan(
        plan,
        output_dir,
        bundle_name=bundle_name,
        include_resources=include_resources,
        include_report_pdf=include_report_pdf,
        include_labels_jsonl=include_labels_jsonl,
        now_dt=now_dt,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
    )


def save_workspace_prompt_bundle(
    store: DataStore,
    media_dir: Path,
    output_dir: Path,
    *,
    workspace_id: str | None = None,
    bundle_name: str | None = None,
    include_resources: bool = False,
    now_dt: datetime | None = None,
) -> Path:
    """Save the active (or specified) Workspace into a NEW folder and return its path.

    - `include_resources=False` (default): `prompt.md` with original paths + `images/`.
    - `include_resources=True`: also copies every used file into `resources/` and uses
      relative paths only in `prompt.md`.
    Never modifies originals and never overwrites older output folders.
    """
    result = save_workspace_prompt_bundle_detailed(
        store,
        media_dir,
        output_dir,
        workspace_id=workspace_id,
        bundle_name=bundle_name,
        include_resources=include_resources,
        now_dt=now_dt,
    )
    return result.bundle_dir
