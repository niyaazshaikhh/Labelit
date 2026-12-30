"""Phase 4 export bundle generators & verifier: labels.jsonl, report.pdf, and integrity checks.

Fully offline, zero extra installs (uses PySide6 QPdfWriter + QTextDocument + existing Pillow/CDR preview helpers).
In Resources mode, ALL three outputs (prompt.md, report.pdf, labels.jsonl) use strictly relative paths only.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app.db.mentions import REF_TOKEN_RE
from app.db.store import JOB_STEP_LABEL_MAP

APP_VERSION = "0.4.0"
SCHEMA_VERSION = "0.2"


def _resolve_refs_for_export(
    note_raw: str,
    plan: dict[str, Any],
    shot_rel_map: dict[str, str],
    *,
    include_resources: bool,
    copied_file_rel: dict[str, str],
) -> tuple[str, list[dict[str, str]]]:
    """Resolve `[[ref:<uuid>|<fallback>]]` tokens cleanly for JSONL / PDF export."""
    mentions: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    ref_files = plan.get("ref_file_lookup") or {}
    ref_shots = plan.get("ref_shot_titles") or {}

    def _repl(m: re.Match[str]) -> str:
        tid = m.group(1)
        fallback = m.group(2) or tid[:8]
        if tid.startswith("wf:"):
            wf_sum = plan.get("workflow_summary") or {}
            if wf_sum.get("has_content"):
                key = ("workflow", tid)
                if key not in seen:
                    seen.add(key)
                    mentions.append(
                        {"target_type": "workflow", "target_id": tid, "name": "Workflow", "path": "workflow.json"}
                    )
                return "`Workflow` (`workflow.json`)"
            return "@Workflow"
        if tid in ref_files:
            info = ref_files[tid]
            name = info["name"]
            if include_resources:
                target_path = copied_file_rel.get(tid) or "(missing)"
            else:
                target_path = info["resolved_path"]
            key = ("file", tid)
            if key not in seen:
                seen.add(key)
                mentions.append({"target_type": "file", "target_id": tid, "name": name, "path": target_path})
            return f"`{name}` (`{target_path}`)"
        if tid in ref_shots:
            title = ref_shots[tid]
            target_path = shot_rel_map.get(tid, "")
            key = ("screenshot", tid)
            if key not in seen:
                seen.add(key)
                mentions.append(
                    {"target_type": "screenshot", "target_id": tid, "name": title, "path": target_path}
                )
            return f"`{title}` (`{target_path}`)" if target_path else f"`{title}`"
        return f"@{fallback}"

    resolved = REF_TOKEN_RE.sub(_repl, note_raw or "").strip()
    return resolved, mentions


def _extract_custom_fields(rec: dict[str, Any], all_label_fields: list[dict[str, Any]]) -> dict[str, Any]:
    raw_cf = rec.get("custom_fields") or {}
    out: dict[str, Any] = {}
    for fdef in all_label_fields:
        if fdef.get("is_builtin"):
            continue
        fk = fdef["field_key"]
        if fk not in raw_cf:
            continue
        val = raw_cf[fk]
        if val is None or val == "" or val == []:
            continue
        out[fk] = val
    return out


def _prune_empty_jsonl(obj: dict[str, Any], *, keep: tuple[str, ...] = ()) -> dict[str, Any]:
    """Drop empty strings/lists/dicts/nulls so LLMs don't burn tokens on blank fields."""
    out: dict[str, Any] = {}
    for k, v in obj.items():
        if k in keep:
            out[k] = v
        elif v is None or v == "" or v == [] or v == {}:
            continue
        elif isinstance(v, dict):
            nested = _prune_empty_jsonl(v)
            if nested:
                out[k] = nested
        else:
            out[k] = v
    return out


def _tags_list(raw_tags: str | None) -> list[str]:
    if not raw_tags:
        return []
    return [t.strip() for t in str(raw_tags).split(",") if t.strip()]


def build_labels_jsonl(
    plan: dict[str, Any],
    *,
    bundle_name: str,
    include_resources: bool,
    copied_file_rel: dict[str, str],
    shot_entries: list[dict[str, Any]],
    shot_rel_map: dict[str, str],
    file_mark_exports: dict[str, dict[str, Any]],
    include_report_pdf: bool = True,
    include_labels_jsonl: bool = True,
    now_dt: datetime | None = None,
) -> str:
    """Serialize the exported workspace bundle into UTF-8 JSONL (Schema v0.2)."""
    ts = (now_dt or datetime.now()).astimezone().isoformat(timespec="seconds")
    bundle_id = f"b-{(now_dt or datetime.now()).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    all_fields = plan.get("all_label_fields") or []
    ws_meta = plan.get("ws_meta") or {}
    ws_id = str(plan.get("ws_id") or ws_meta.get("id") or "")
    ws_name = str(plan.get("ws_name") or ws_meta.get("name") or "Workspace")

    records: list[dict[str, Any]] = []
    mention_links: list[dict[str, Any]] = []
    seen_links: set[tuple[str, str, str, str, str]] = set()

    def _add_link(
        lid: str,
        src_t: str,
        src_id: str,
        tgt_t: str,
        tgt_id: str,
        link_type: str,
        custom_label: str | None = None,
        note: str = "",
    ) -> None:
        key = (src_t, src_id, tgt_t, tgt_id, link_type)
        if key in seen_links:
            return
        seen_links.add(key)
        mention_links.append(
            {
                "record_type": "link",
                "id": lid,
                "source_type": src_t,
                "source_id": src_id,
                "target_type": tgt_t,
                "target_id": tgt_id,
                "link_type": link_type,
                "custom_label": custom_label,
                "note": note,
            }
        )

    # 1. bundle_meta
    records.append(
        {
            "record_type": "bundle_meta",
            "schema_version": SCHEMA_VERSION,
            "bundle_id": bundle_id,
            "bundle_name": bundle_name,
            "mode": "resources" if include_resources else "references",
            "exported_at": ts,
            "app_version": APP_VERSION,
            "library_root": None if include_resources else (plan.get("library_root") or None),
            "included_originals": bool(include_resources),
            "include_report_pdf": bool(include_report_pdf),
            "include_labels_jsonl": bool(include_labels_jsonl),
        }
    )

    # 2. workspace (ALWAYS first content record)
    ws_note_raw = (ws_meta.get("note") or "").strip()
    ws_note_res, ws_mentions = _resolve_refs_for_export(
        ws_note_raw,
        plan,
        shot_rel_map,
        include_resources=include_resources,
        copied_file_rel=copied_file_rel,
    )
    records.append(
        _prune_empty_jsonl(
            {
                "record_type": "workspace",
                "id": ws_id,
                "name": ws_name,
                "is_temp": bool(ws_meta.get("is_temp")),
                "status": (ws_meta.get("status") or "unlabeled"),
                "labels": {
                    "client_brand": (ws_meta.get("client_brand") or ""),
                    "product": (ws_meta.get("product") or ""),
                    "design_type": (ws_meta.get("design_type") or ""),
                    "production_type": (ws_meta.get("production_type") or ""),
                    "approval_status": (ws_meta.get("approval_status") or ""),
                    "tags": _tags_list(ws_meta.get("style_tags_raw")),
                    "custom_fields": _extract_custom_fields(ws_meta, all_fields),
                },
                "note_raw": ws_note_raw,
                "note_resolved": ws_note_res,
                "note_mentions": ws_mentions,
            },
            keep=("record_type", "id", "name", "status"),
        )
    )
    for m in ws_mentions:
        _add_link(
            f"lm-{uuid.uuid4().hex[:12]}",
            "workspace",
            ws_id,
            m["target_type"],
            m["target_id"],
            "note_mention",
            note="@ reference in workspace note",
        )

    # 3. jobs / groups
    file_groups_map: dict[str, list[str]] = {}
    file_steps_map: dict[str, dict[str, str]] = {}
    for gid, meta in (plan.get("job_meta") or {}).items():
        pairs = (plan.get("by_job") or {}).get(gid) or []
        members = []
        for frec, step_role in pairs:
            members.append({"file_id": frec["id"], "step_role": step_role or ""})
            file_groups_map.setdefault(frec["id"], []).append(meta.get("name") or "")
            if step_role:
                file_steps_map.setdefault(frec["id"], {})[gid] = step_role
        g_note_raw = (meta.get("note") or "").strip()
        g_note_res, g_mentions = _resolve_refs_for_export(
            g_note_raw,
            plan,
            shot_rel_map,
            include_resources=include_resources,
            copied_file_rel=copied_file_rel,
        )
        records.append(
            {
                "record_type": "job",
                "id": gid,
                "kind": meta.get("kind") or "job",
                "name": meta.get("name") or "",
                "client_brand": meta.get("client_brand") or "",
                "status": meta.get("status") or "unlabeled",
                "note_raw": g_note_raw,
                "note_resolved": g_note_res,
                "note_mentions": g_mentions,
                "members": members,
            }
        )
        for m in g_mentions:
            _add_link(
                f"lm-{uuid.uuid4().hex[:12]}",
                "job",
                gid,
                m["target_type"],
                m["target_id"],
                "note_mention",
                note="@ reference in job note",
            )

    # 4. files (workspace files + any extra @-referenced files in Resources mode)
    annotation_records: list[dict[str, Any]] = []
    emitted_fids: set[str] = set()
    all_files = list(plan.get("file_recs") or [])
    if include_resources:
        for fid, rinfo in (plan.get("resource_map") or {}).items():
            if fid not in {r["id"] for r in all_files} and rinfo.get("record"):
                all_files.append(rinfo["record"])

    for rec in all_files:
        fid = rec.get("id") or ""
        if not fid or fid in emitted_fids:
            continue
        emitted_fids.add(fid)
        res_info = (plan.get("resource_map") or {}).get(fid, {})
        missing = not bool(res_info.get("exists", False))
        f_note_raw = (rec.get("note") or "").strip()
        f_note_res, f_mentions = _resolve_refs_for_export(
            f_note_raw,
            plan,
            shot_rel_map,
            include_resources=include_resources,
            copied_file_rel=copied_file_rel,
        )
        fexp = file_mark_exports.get(fid)
        sha = rec.get("sha256") or ""
        sz = int(res_info.get("size_bytes") or rec.get("size_bytes") or 0)
        entry: dict[str, Any] = {
            "record_type": "file",
            "id": fid,
            "name": rec.get("name") or "",
            "ext": Path(rec.get("name") or "").suffix.lower(),
            "cdr_format": rec.get("cdr_format") or "",
            "size_bytes": sz,
            "sha256": sha,
            "missing": missing,
            "status": rec.get("status") or "unlabeled",
            "labels": {
                "client_brand": rec.get("client_brand") or "",
                "product": rec.get("product") or "",
                "design_type": rec.get("design_type") or "",
                "production_type": rec.get("production_type") or "",
                "approval_status": rec.get("approval_status") or "",
                "tags": _tags_list(rec.get("style_tags_raw")),
                "custom_fields": _extract_custom_fields(rec, all_fields),
            },
            "groups": file_groups_map.get(fid, []),
            "step_roles": file_steps_map.get(fid, {}),
            "note_raw": f_note_raw,
            "note_resolved": f_note_res,
            "note_mentions": f_mentions,
            "clean_image": fexp["clean_rel"] if fexp else None,
            "annotated_image": (fexp["marked_rel"] or None) if fexp else None,
        }
        if include_resources:
            rel_copy = copied_file_rel.get(fid) or None
            entry["rel_path"] = rel_copy
            entry["resource_path"] = rel_copy
        else:
            entry["rel_path"] = rec.get("rel_path") or ""
            entry["abs_path_at_export"] = rec.get("resolved_path") or ""
        entry = _prune_empty_jsonl(
            entry,
            keep=("record_type", "id", "name", "ext", "size_bytes", "missing", "status", "rel_path", "abs_path_at_export", "resource_path"),
        )
        records.append(entry)

        for m in f_mentions:
            _add_link(
                f"lm-{uuid.uuid4().hex[:12]}",
                "file",
                fid,
                m["target_type"],
                m["target_id"],
                "note_mention",
                note="@ reference in file note",
            )
        if fexp and fexp.get("marks"):
            for mk in fexp["marks"]:
                annotation_records.append(
                    {
                        "record_type": "annotation",
                        "id": str(mk.get("id") or f"a-{uuid.uuid4().hex[:10]}"),
                        "owner_kind": "file",
                        "owner_id": fid,
                        "kind": mk.get("kind") or "mark",
                        "element_type": mk.get("element_type") or "",
                        "number_index": mk.get("number_index"),
                        "geometry": mk.get("geometry") or {},
                        "style": mk.get("style") or {},
                        "text_content": mk.get("text_content") or "",
                        "note": mk.get("note") or "",
                    }
                )

    # 5. screenshots + annotations
    for sh in shot_entries:
        srec = sh["record"]
        sid = srec["id"]
        s_note_raw = (srec.get("note") or "").strip()
        s_note_res, s_mentions = _resolve_refs_for_export(
            s_note_raw,
            plan,
            shot_rel_map,
            include_resources=include_resources,
            copied_file_rel=copied_file_rel,
        )
        rel_clean = sh.get("rel_clean") or None
        rel_marked = sh.get("rel_marked") or None
        records.append(
            {
                "record_type": "screenshot",
                "id": sid,
                "title": srec.get("title") or "Screenshot",
                "source_kind": srec.get("source_kind") or "clipboard",
                "clean_image": rel_clean,
                "annotated_image": rel_marked,
                "sha256": srec.get("sha256") or "",
                "size_bytes": int(srec.get("size_bytes") or 0),
                "width_px": int(srec.get("width_px") or 0),
                "height_px": int(srec.get("height_px") or 0),
                "crop": sh.get("crop") or None,
                "missing": not bool(rel_clean),
                "note_raw": s_note_raw,
                "note_resolved": s_note_res,
                "note_mentions": s_mentions,
            }
        )
        for m in s_mentions:
            _add_link(
                f"lm-{uuid.uuid4().hex[:12]}",
                "screenshot",
                sid,
                m["target_type"],
                m["target_id"],
                "note_mention",
                note="@ reference in screenshot note",
            )
        for mk in sh.get("marks") or []:
            annotation_records.append(
                {
                    "record_type": "annotation",
                    "id": str(mk.get("id") or f"a-{uuid.uuid4().hex[:10]}"),
                    "owner_kind": "screenshot",
                    "owner_id": sid,
                    "kind": mk.get("kind") or "mark",
                    "element_type": mk.get("element_type") or "",
                    "number_index": mk.get("number_index"),
                    "geometry": mk.get("geometry") or {},
                    "style": mk.get("style") or {},
                    "text_content": mk.get("text_content") or "",
                    "note": mk.get("note") or "",
                }
            )

    records.extend(annotation_records)

    # 6. Existing database links + @ mention links
    for lk in plan.get("links") or []:
        _add_link(
            str(lk.get("id") or f"l-{uuid.uuid4().hex[:12]}"),
            str(lk.get("source_type") or ""),
            str(lk.get("source_id") or ""),
            str(lk.get("target_type") or ""),
            str(lk.get("target_id") or ""),
            str(lk.get("link_type") or "custom"),
            lk.get("custom_label"),
            str(lk.get("note") or ""),
        )
    records.extend(mention_links)

    return "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"


def _esc(val: Any) -> str:
    return html.escape(str(val or ""))


def _plain_note_for_html(text: str) -> str:
    return html.escape(str(text or "").replace("`", ""))


def _format_kv_rows_html(pairs: list[tuple[str, str]]) -> str:
    non_empty = [(k, v) for k, v in pairs if str(v).strip()]
    if not non_empty:
        return ""
    rows = "".join(
        f"<tr><td style='color:#555;padding:2px 8px 2px 0;font-weight:bold;white-space:nowrap;'>{_esc(k)}</td>"
        f"<td style='padding:2px 0;'>{_esc(v)}</td></tr>"
        for k, v in non_empty
    )
    return f"<table cellspacing='0' cellpadding='0' style='margin:4px 0 6px 0;font-size:9pt;'>{rows}</table>"


def _format_marks_legend_html(marks: list[dict[str, Any]], *, page_heading: str = "") -> str:
    """Build marks legend table with repeated header and chunked page breaks so rows never split."""
    if not marks:
        return ""
    header_row = (
        "<thead><tr style='background-color:#EEF2F7;'>"
        "<th style='border:1px solid #D5D9E0;padding:4px 6px;width:36px;'>#</th>"
        "<th style='border:1px solid #D5D9E0;padding:4px 6px;width:72px;text-align:left;'>Mark</th>"
        "<th style='border:1px solid #D5D9E0;padding:4px 6px;width:90px;text-align:left;'>Element</th>"
        "<th style='border:1px solid #D5D9E0;padding:4px 6px;text-align:left;'>Text / Note</th>"
        "</tr></thead>"
    )
    # Chunk long legends safely: first page after a screenshot fits ~10 rows comfortably,
    # continuation pages fit ~20 rows comfortably without Qt splitting a <tr> mid-line.
    chunks: list[list[dict[str, Any]]] = []
    idx = 0
    first_cap = 10
    cont_cap = 18
    while idx < len(marks):
        cap = first_cap if not chunks else cont_cap
        chunks.append(marks[idx : idx + cap])
        idx += cap

    out: list[str] = []
    for ci, chunk in enumerate(chunks):
        if ci > 0:
            out.append("<div style='page-break-before:always;'></div>")
            if page_heading:
                out.append(
                    f"<div style='font-size:8.5pt;color:#64748B;margin:0 0 4px 0;'>"
                    f"<b>{_esc(page_heading)}</b> — Marks (continued)</div>"
                )
        body_rows = []
        for mk in chunk:
            num = mk.get("number_index")
            num_txt = f"#{num}" if num else "—"
            kind = str(mk.get("kind") or "mark")
            etype = str(mk.get("element_type") or "")
            txt = str(mk.get("text_content") or "").strip()
            note = str(mk.get("note") or "").strip()
            detail = " — ".join(p for p in (f'"{txt}"' if txt else "", note) if p) or "—"
            body_rows.append(
                "<tr style='page-break-inside:avoid;'>"
                f"<td style='border:1px solid #D5D9E0;padding:3px 6px;font-weight:bold;color:#005A9E;text-align:center;'>{_esc(num_txt)}</td>"
                f"<td style='border:1px solid #D5D9E0;padding:3px 6px;'>{_esc(kind)}</td>"
                f"<td style='border:1px solid #D5D9E0;padding:3px 6px;'>{_esc(etype or '—')}</td>"
                f"<td style='border:1px solid #D5D9E0;padding:3px 6px;'>{_esc(detail)}</td>"
                "</tr>"
            )
        out.append(
            "<table width='100%' cellspacing='0' cellpadding='0' "
            "style='border-collapse:collapse;margin-top:6px;font-size:8.5pt;'>"
            + header_row
            + "<tbody>"
            + "".join(body_rows)
            + "</tbody></table>"
        )
    return "".join(out)


def _try_load_file_preview_image(src_path: Path):
    """Best-effort QImage preview for raster images or ZIP-based CDR embedded previews."""
    from PySide6.QtGui import QImage

    if not src_path.is_file():
        return None
    ext = src_path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff"):
        img = QImage(str(src_path))
        if not img.isNull():
            return img
    if ext == ".cdr":
        try:
            from app.services.cdr_format import extract_cdr_thumbnail

            _fmt, raw = extract_cdr_thumbnail(src_path, max_size=360)
            if raw:
                img = QImage()
                if img.loadFromData(raw):
                    return img
        except Exception:
            return None
    return None


def build_report_html_and_resources(
    plan: dict[str, Any],
    bundle_dir: Path,
    *,
    bundle_name: str,
    include_resources: bool,
    copied_file_rel: dict[str, str],
    shot_entries: list[dict[str, Any]],
    shot_rel_map: dict[str, str],
    file_mark_exports: dict[str, dict[str, Any]],
    now_dt: datetime | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build clean printable HTML and in-memory QImage resources for `report.pdf`."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    img_resources: dict[str, Any] = {}

    def _register_img(key: str, img: QImage | None, max_w: int = 440, max_h: int = 280) -> bool:
        if img is None or img.isNull():
            return False
        scaled = img
        if img.width() > max_w or img.height() > max_h:
            scaled = img.scaled(
                max_w,
                max_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        img_resources[key] = scaled
        return True

    def _load_bundle_img(rel_path: str) -> QImage | None:
        if not rel_path:
            return None
        p = bundle_dir / Path(*rel_path.split("/"))
        if not p.is_file():
            return None
        im = QImage(str(p))
        return None if im.isNull() else im

    ws_name = str(plan.get("ws_name") or bundle_name)
    ws_meta = plan.get("ws_meta") or {}
    all_fields = plan.get("all_label_fields") or []
    label_map = plan.get("label_map") or {}
    stamp = (now_dt or datetime.now()).strftime("%Y-%m-%d %H:%M")
    mode_lbl = (
        "Resources (portable — relative paths only)"
        if include_resources
        else "References (original paths — no design files copied)"
    )

    parts: list[str] = [
        "<html><body style='font-family:Segoe UI,Arial,sans-serif;font-size:9.5pt;color:#1F2328;'>",
        "<div style='border-bottom:2px solid #0078D4;padding-bottom:8px;margin-bottom:14px;'>",
        "<h1 style='margin:0 0 4px 0;font-size:17pt;color:#0F172A;'>"
        "<span style=\"font-family:'Labelit Fold','Segoe UI',sans-serif;font-weight:700;\">Labelit</span>"
        f" Report — {_esc(ws_name)}</h1>",
        f"<div style='font-size:8.5pt;color:#57606A;'>"
        f"<b>Bundle:</b> {_esc(bundle_name)} &nbsp;|&nbsp; "
        f"<b>Generated:</b> {_esc(stamp)} &nbsp;|&nbsp; "
        f"<b>Mode:</b> {_esc(mode_lbl)}"
        f"</div></div>",
    ]

    # 1. WORKSPACE NOTES & LABELS FIRST
    ws_pairs: list[tuple[str, str]] = []
    ws_status = (ws_meta.get("status") or "").strip()
    if ws_status and ws_status != "unlabeled":
        ws_pairs.append(("Status", ws_status.replace("_", " ").title()))
    for key, fallback in (
        ("client_brand", "Client / Brand"),
        ("product", "Product"),
        ("design_type", "Design type"),
        ("production_type", "Production type"),
        ("approval_status", "Approval status"),
        ("style_tags_raw", "Style tags"),
    ):
        val = (ws_meta.get(key) or "").strip()
        if val:
            ws_pairs.append((label_map.get(key, fallback), val))
    ws_cf = _extract_custom_fields(ws_meta, all_fields)
    for fdef in all_fields:
        if fdef.get("is_builtin"):
            continue
        fk = fdef["field_key"]
        if fk in ws_cf:
            v = ws_cf[fk]
            txt = ", ".join(str(x) for x in v) if isinstance(v, list) else ("Yes" if v is True else str(v))
            if txt:
                ws_pairs.append((fdef["label"], txt))

    ws_note_raw = (ws_meta.get("note") or "").strip()
    ws_note_res, ws_mentions = _resolve_refs_for_export(
        ws_note_raw,
        plan,
        shot_rel_map,
        include_resources=include_resources,
        copied_file_rel=copied_file_rel,
    )
    if ws_pairs or ws_note_res:
        parts.append(
            "<div style='background-color:#F4F8FC;border:1px solid #CBE0F5;border-radius:4px;padding:10px 12px;margin-bottom:14px;'>"
            "<h2 style='margin:0 0 6px 0;font-size:12pt;color:#005A9E;'>Workspace Notes &amp; Labels</h2>"
        )
        parts.append(_format_kv_rows_html(ws_pairs))
        if ws_note_res:
            parts.append(f"<p style='margin:4px 0 2px 0;white-space:pre-wrap;'>{_plain_note_for_html(ws_note_res)}</p>")
        if ws_mentions:
            ref_items = "".join(
                f"<li><b>{_esc(m['name'])}</b> — <span style='font-family:Consolas,monospace;font-size:8pt;'>{_esc(m['path'])}</span></li>"
                for m in ws_mentions
            )
            parts.append(f"<div style='font-size:8.5pt;color:#333;margin-top:6px;'><b>Referenced items:</b><ul style='margin:2px 0 0 18px;'>{ref_items}</ul></div>")
        parts.append("</div>")

    # Helper to render one file card
    def _file_card_html(rec: dict[str, Any], step_role: str = "") -> str:
        fid = rec["id"]
        step_lbl = JOB_STEP_LABEL_MAP.get(step_role or "", "")
        title = rec["name"] + (f" — {step_lbl}" if step_lbl and step_lbl != "Unassigned" else "")
        res_info = (plan.get("resource_map") or {}).get(fid, {})
        if include_resources:
            path_display = copied_file_rel.get(fid) or "(missing file — could not be copied)"
        else:
            path_display = rec.get("resolved_path") or ""

        kv: list[tuple[str, str]] = [("Path", path_display)]
        st = (rec.get("status") or "").strip()
        if st and st != "unlabeled":
            kv.append(("Status", st.replace("_", " ").title()))
        if rec.get("sha256"):
            kv.append(("SHA-256", str(rec["sha256"])[:16] + "…"))
        for key, fallback in (
            ("client_brand", "Client / Brand"),
            ("product", "Product"),
            ("design_type", "Design type"),
            ("production_type", "Production type"),
            ("approval_status", "Approval status"),
            ("style_tags_raw", "Style tags"),
        ):
            val = (rec.get(key) or "").strip()
            if val:
                kv.append((label_map.get(key, fallback), val))
        cf = _extract_custom_fields(rec, all_fields)
        for fdef in all_fields:
            if fdef.get("is_builtin"):
                continue
            fk = fdef["field_key"]
            if fk in cf:
                v = cf[fk]
                txt = ", ".join(str(x) for x in v) if isinstance(v, list) else ("Yes" if v is True else str(v))
                if txt:
                    kv.append((fdef["label"], txt))

        note_raw = (rec.get("note") or "").strip()
        note_res, _ = _resolve_refs_for_export(
            note_raw,
            plan,
            shot_rel_map,
            include_resources=include_resources,
            copied_file_rel=copied_file_rel,
        )

        # Thumbnail preview (from clean exported image if present, else direct best-effort preview)
        fexp = file_mark_exports.get(fid)
        prev_key = f"prev_{fid}"
        has_prev = False
        if fexp and fexp.get("clean_rel"):
            has_prev = _register_img(prev_key, _load_bundle_img(fexp["clean_rel"]), max_w=135, max_h=105)
        elif res_info.get("exists"):
            has_prev = _register_img(prev_key, _try_load_file_preview_image(Path(res_info["src_path"])), max_w=135, max_h=105)

        thumb_cell = (
            f"<img src='{prev_key}' width='120' />"
            if has_prev
            else f"<table width='120' cellspacing='0' cellpadding='0'><tr>"
            f"<td height='72' align='center' valign='middle' style='border:1px solid #CBD5E1;background-color:#F1F5F9;color:#475569;font-weight:bold;font-size:9.5pt;'>"
            f"{_esc(Path(rec['name']).suffix.lstrip('.').upper() or 'FILE')}</td></tr></table>"
        )

        # Keep thumbnail + metadata compact; put long note FULL-WIDTH underneath so the preview box never stretches!
        card = [
            "<div style='border-top:1px solid #D0D7DE;padding:8px 0 10px 0;margin-bottom:8px;'>",
            f"<h3 style='margin:0 0 5px 0;font-size:10.5pt;color:#0F172A;'>{_esc(title)}</h3>",
            "<table width='100%' cellspacing='0' cellpadding='0'><tr>",
            f"<td width='132' valign='top' style='padding-right:10px;'>{thumb_cell}</td>",
            f"<td valign='top'>{_format_kv_rows_html(kv)}</td>",
            "</tr></table>",
        ]
        if note_res:
            card.append(
                f"<div style='margin:6px 0 0 0;font-size:9pt;white-space:pre-wrap;'>"
                f"<b>Note:</b> {_plain_note_for_html(note_res)}</div>"
            )

        # Annotated file image + numbered legend if marks exist
        if fexp and fexp.get("marked_rel"):
            mk_key = f"fmk_{fid}"
            cl_key = f"fcl_{fid}"
            c_ok = _register_img(cl_key, _load_bundle_img(fexp["clean_rel"]), max_w=260, max_h=185)
            m_ok = _register_img(mk_key, _load_bundle_img(fexp["marked_rel"]), max_w=260, max_h=185)
            if c_ok and m_ok:
                card.append(
                    "<table width='100%' cellspacing='6' cellpadding='0' style='margin-top:6px;page-break-inside:avoid;'><tr>"
                    f"<td width='50%' align='center' style='border:1px solid #E2E8F0;padding:4px;'><div style='font-size:8pt;color:#64748B;margin-bottom:3px;'>Clean</div><img src='{cl_key}' width='245'/></td>"
                    f"<td width='50%' align='center' style='border:1px solid #E2E8F0;padding:4px;'><div style='font-size:8pt;color:#64748B;margin-bottom:3px;'>Marked</div><img src='{mk_key}' width='245'/></td>"
                    "</tr></table>"
                )
            card.append(_format_marks_legend_html(fexp.get("marks") or [], page_heading=title))
        card.append("</div>")
        return "".join(card)

    # 2. JOBS / GROUPS
    step_order = {"design": 0, "dai": 1, "punch": 2, "sheet": 3, "confirmed": 4, "": 5}
    for gid, pairs in (plan.get("by_job") or {}).items():
        meta = (plan.get("job_meta") or {}).get(gid, {})
        kind_lbl = "Job" if meta.get("kind") == "job" else "Group"
        parts.append(f"<h2 style='font-size:12pt;color:#0F172A;margin:12px 0 6px 0;'>{_esc(kind_lbl)}: {_esc(meta.get('name') or '')}</h2>")
        jpairs = []
        if (meta.get("client_brand") or "").strip():
            jpairs.append(("Client / Brand", meta["client_brand"].strip()))
        if (meta.get("status") or "") not in ("", "unlabeled"):
            jpairs.append(("Status", meta["status"].replace("_", " ").title()))
        parts.append(_format_kv_rows_html(jpairs))
        g_note_res, _ = _resolve_refs_for_export(
            (meta.get("note") or "").strip(),
            plan,
            shot_rel_map,
            include_resources=include_resources,
            copied_file_rel=copied_file_rel,
        )
        if g_note_res:
            parts.append(f"<p style='margin:0 0 8px 0;font-size:9pt;white-space:pre-wrap;'>{_plain_note_for_html(g_note_res)}</p>")
        for frec, step_role in sorted(pairs, key=lambda pr: step_order.get(pr[1], 5)):
            parts.append(_file_card_html(frec, step_role))

    # 3. WORKSPACE FILES
    ungrouped = plan.get("ungrouped") or []
    if ungrouped:
        parts.append("<h2 style='font-size:12pt;color:#0F172A;margin:12px 0 6px 0;'>Workspace Files</h2>")
        for frec in ungrouped:
            parts.append(_file_card_html(frec))

    # 4. SCREENSHOTS (each starts cleanly on a new page so title, caption & images NEVER split!)
    if shot_entries:
        for idx, entry in enumerate(shot_entries, start=1):
            srec = entry["record"]
            title = srec.get("title") or f"Screenshot {idx}"
            rel_clean = entry.get("rel_clean") or ""
            rel_marked = entry.get("rel_marked") or ""
            marks = entry.get("marks") or []
            s_note_res, _ = _resolve_refs_for_export(
                (srec.get("note") or "").strip(),
                plan,
                shot_rel_map,
                include_resources=include_resources,
                copied_file_rel=copied_file_rel,
            )
            parts.append("<div style='page-break-before:always;'></div>")
            if idx == 1:
                parts.append("<h2 style='font-size:12pt;color:#0F172A;margin:0 0 8px 0;border-bottom:1px solid #CBD5E1;padding-bottom:4px;'>Screenshots &amp; Annotations</h2>")
            parts.append(f"<h3 style='margin:0 0 4px 0;font-size:10.5pt;color:#0F172A;'>{_esc(title)}</h3>")
            if s_note_res:
                parts.append(f"<p style='margin:0 0 6px 0;font-size:9pt;white-space:pre-wrap;'>{_plain_note_for_html(s_note_res)}</p>")

            cl_key = f"scl_{idx}"
            mk_key = f"smk_{idx}"
            c_ok = _register_img(cl_key, _load_bundle_img(rel_clean), max_w=275, max_h=220)
            m_ok = _register_img(mk_key, _load_bundle_img(rel_marked), max_w=275, max_h=220)
            if c_ok and m_ok:
                parts.append(
                    "<table width='100%' cellspacing='6' cellpadding='0' style='page-break-inside:avoid;'><tr>"
                    f"<td width='50%' align='center' style='border:1px solid #E2E8F0;padding:4px;'><div style='font-size:7.5pt;color:#64748B;margin-bottom:3px;'>Clean</div><img src='{cl_key}' width='245'/>"
                    f"<div style='font-size:6.5pt;color:#94A3B8;margin-top:2px;'>{_esc(rel_clean)}</div></td>"
                    f"<td width='50%' align='center' style='border:1px solid #E2E8F0;padding:4px;'><div style='font-size:7.5pt;color:#64748B;margin-bottom:3px;'>Marked</div><img src='{mk_key}' width='245'/>"
                    f"<div style='font-size:6.5pt;color:#94A3B8;margin-top:2px;'>{_esc(rel_marked)}</div></td>"
                    "</tr></table>"
                )
            elif c_ok:
                parts.append(
                    f"<div align='center' style='border:1px solid #E2E8F0;padding:4px;'><div style='font-size:7.5pt;color:#64748B;margin-bottom:3px;'>Clean</div><img src='{cl_key}' width='380'/>"
                    f"<div style='font-size:6.5pt;color:#94A3B8;margin-top:2px;'>{_esc(rel_clean)}</div></div>"
                )
            else:
                parts.append("<p style='color:#B91C1C;font-size:8.5pt;'><i>Image missing from local media store.</i></p>")
            parts.append(_format_marks_legend_html(marks, page_heading=title))

    # 5. EXTRA REFERENCED RESOURCES (Resources mode only)
    if include_resources:
        ws_ids = {r["id"] for r in (plan.get("file_recs") or [])}
        extras = [info for fid, info in (plan.get("resource_map") or {}).items() if fid not in ws_ids]
        if extras:
            parts.append("<h2 style='font-size:11.5pt;color:#0F172A;margin:12px 0 4px 0;'>Referenced Resources</h2><ul>")
            for info in extras:
                rel = copied_file_rel.get(info["id"]) or "(missing)"
                parts.append(f"<li><b>{_esc(info['name'])}</b> — <span style='font-family:Consolas,monospace;font-size:8.5pt;'>{_esc(rel)}</span></li>")
            parts.append("</ul>")

    parts.append("</body></html>")
    return "".join(parts), img_resources


def render_report_pdf(
    pdf_path: Path,
    html_text: str,
    img_resources: dict[str, Any],
) -> Path:
    """Write a crisp A4 PDF using PySide6's built-in QPdfWriter + QTextDocument (offline)."""
    from PySide6.QtCore import QMarginsF, QUrl
    from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument

    from app.branding import load_wordmark_font

    load_wordmark_font()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    writer = QPdfWriter(str(pdf_path))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(14, 14, 14, 14), QPageLayout.Unit.Millimeter)
    writer.setResolution(96)

    doc = QTextDocument()
    for key, img in img_resources.items():
        doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(key), img)
    doc.setHtml(html_text)
    doc.print_(writer)
    return pdf_path


def _extract_pdf_text(pdf_path: Path) -> str:
    """Extract searchable text from every page of `pdf_path` (QPdfDocument + zlib fallback)."""
    chunks: list[str] = []
    try:
        from PySide6.QtPdf import QPdfDocument

        doc = QPdfDocument()
        err = doc.load(str(pdf_path))
        if err == QPdfDocument.Error.None_:
            for page_idx in range(doc.pageCount()):
                chunks.append(doc.getAllText(page_idx).text())
        doc.close()
    except Exception:
        pass

    if not "".join(chunks).strip():
        import zlib

        raw = pdf_path.read_bytes()
        chunks.append(raw.decode("latin-1", errors="ignore"))
        for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.DOTALL):
            try:
                dec = zlib.decompress(match.group(1))
                chunks.append(dec.decode("latin-1", errors="ignore"))
            except Exception:
                continue
    return "\n".join(chunks)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_export_bundle(
    bundle_dir: Path,
    *,
    include_resources: bool,
    include_report_pdf: bool,
    include_labels_jsonl: bool,
    copied_files: list[dict[str, Any]],
    shot_entries: list[dict[str, Any]],
    file_mark_exports: dict[str, dict[str, Any]],
    missing_files: list[dict[str, str]],
    missing_screenshots: list[str],
    failed_files: list[dict[str, str]] | None = None,
    forbidden_abs_paths: list[str] | None = None,
    report_html_text: str | None = None,
) -> dict[str, Any]:
    """Verify every written output in the bundle and report anything missing or mismatched."""
    missing: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []
    checked = 0

    def _check_file(rel: str, label: str = "") -> Path | None:
        nonlocal checked
        checked += 1
        p = bundle_dir / Path(*rel.split("/"))
        if not p.is_file():
            missing.append(label or rel)
            return None
        if p.stat().st_size == 0:
            errors.append(f"Empty file: {rel}")
            return None
        return p

    # Core prompt.md
    prompt_p = _check_file("prompt.md")
    if include_report_pdf:
        pdf_p = _check_file("report.pdf")
        if pdf_p is not None:
            head = pdf_p.read_bytes()[:5]
            if head != b"%PDF-":
                errors.append("report.pdf header invalid (missing %PDF-)")
    if include_labels_jsonl:
        jsonl_p = _check_file("labels.jsonl")
        if jsonl_p is not None:
            for ln, line in enumerate(jsonl_p.read_text(encoding="utf-8").splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    if not isinstance(obj, dict) or "record_type" not in obj:
                        errors.append(f"labels.jsonl line {ln}: missing record_type")
                except json.JSONDecodeError as exc:
                    errors.append(f"labels.jsonl line {ln}: invalid JSON ({exc.msg})")

    # Verify exported clean & marked images
    for sh in shot_entries:
        if sh.get("rel_clean"):
            _check_file(sh["rel_clean"])
        if sh.get("rel_marked"):
            _check_file(sh["rel_marked"])
    for fexp in file_mark_exports.values():
        if fexp.get("clean_rel"):
            _check_file(fexp["clean_rel"])
        if fexp.get("marked_rel"):
            _check_file(fexp["marked_rel"])

    # Verify copied resource files (existence + size + SHA-256)
    if include_resources:
        for cf in copied_files:
            rel = cf.get("rel_path") or ""
            p = _check_file(rel)
            if p is None:
                continue
            exp_sz = int(cf.get("size_bytes") or 0)
            if exp_sz and p.stat().st_size != exp_sz:
                errors.append(f"Size mismatch: {rel}")
            exp_sha = cf.get("sha256") or ""
            if exp_sha and _sha256_file(p) != exp_sha:
                errors.append(f"SHA-256 mismatch: {rel}")

        # Ensure zero original absolute paths leaked into prompt.md, labels.jsonl, OR report.pdf
        if forbidden_abs_paths:
            targets: list[tuple[str, str]] = []
            if prompt_p is not None and prompt_p.is_file():
                targets.append(("prompt.md", prompt_p.read_text(encoding="utf-8", errors="ignore")))
            jsonl_p_chk = bundle_dir / "labels.jsonl" if include_labels_jsonl else None
            if jsonl_p_chk is not None and jsonl_p_chk.is_file():
                targets.append(("labels.jsonl", jsonl_p_chk.read_text(encoding="utf-8", errors="ignore")))
            pdf_p_chk = bundle_dir / "report.pdf" if include_report_pdf else None
            if pdf_p_chk is not None and pdf_p_chk.is_file():
                pdf_txt = _extract_pdf_text(pdf_p_chk)
                if report_html_text:
                    pdf_txt = pdf_txt + "\n" + report_html_text
                targets.append(("report.pdf", pdf_txt))

            for fname, content in targets:
                # Normalize PDF line-wrapping, soft-hyphens (U+00AD / U+FFFE), and whitespace
                normalized_hyphen = content.replace("\ufffe", "-").replace("\u00ad", "-")
                compact_content = re.sub(r"\s+", "", normalized_hyphen)
                for abs_p in forbidden_abs_paths:
                    if not abs_p:
                        continue
                    norm_bs = abs_p.replace("/", "\\")
                    norm_fs = abs_p.replace("\\", "/")
                    if (
                        norm_bs in normalized_hyphen
                        or norm_fs in normalized_hyphen
                        or norm_bs.replace(" ", "") in compact_content
                        or norm_fs.replace(" ", "") in compact_content
                    ):
                        errors.append(f"Absolute source path leaked into {fname}: {abs_p}")

    for mf in missing_files:
        warnings.append(f"Missing source file: {mf.get('name') or mf.get('src_path', '')}")
    for ms in missing_screenshots:
        warnings.append(f"Missing screenshot: {ms}")
    for ff in failed_files or []:
        warnings.append(f"Failed to copy file: {ff.get('name') or ff.get('src_path', '')} ({ff.get('error', '')})")

    return {
        "ok": (len(missing) == 0 and len(errors) == 0),
        "checked_count": checked,
        "missing": missing,
        "errors": errors,
        "warnings": warnings,
    }
