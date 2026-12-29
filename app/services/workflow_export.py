"""Workflow Canvas Phase 10 export bundle generator & verifier.

Exports a workflow as:
- workflow.png  (full high-res diagram, readable even on 300+ item graphs)
- workflow.pdf  (vector A3 overview + automatic tiled zoom pages when large + ordered details)
- prompt.md     (agent-ready process order, branches, rework loops, groups, notes, files)
- labels.jsonl  (structured JSONL with workflow_meta, group, node, edge, and summary records)
- resources/    (Resources mode only: unique copied originals with strictly relative paths)

Hard guarantees:
- Fully offline, zero extra dependencies (PySide6 QPdfWriter + QPainter + QTextDocument).
- Never modifies, moves, renames, or deletes original files.
- Never overwrites an earlier export folder.
- In Resources mode, zero original absolute paths appear in prompt.md, labels.jsonl, or workflow.pdf.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any

from PySide6.QtCore import QMarginsF, QRectF, QSize, QSizeF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QTextDocument,
)

from app.db.store import DataStore
from app.services.filesystem import compute_sha256
from app.services.win_nav import is_network_or_unc_path
from app.ui.workflow_details import WF_REF_RE

SCHEMA_VERSION = "0.2"
_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _slugify(text: str, fallback: str = "workflow") -> str:
    cleaned = _SAFE_RE.sub("-", (text or "").strip()).strip("-.")
    return cleaned[:48] or fallback


def _unique_bundle_dir(base_dir: Path, name: str, now_dt: datetime | None = None) -> Path:
    base_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now_dt or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    stem = f"{stamp}_wf_{_slugify(name)}"
    cand = base_dir / stem
    counter = 2
    while cand.exists():
        cand = base_dir / f"{stem}_{counter:02d}"
        counter += 1
    return cand


def _parse_meta(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            d = json.loads(raw)
            if isinstance(d, dict):
                return d
        except (json.JSONDecodeError, TypeError):
            pass
    return {}


@dataclass
class WorkflowExportResult:
    bundle_dir: Path
    mode: str
    png_path: Path | None = None
    pdf_path: Path | None = None
    prompt_path: Path | None = None
    jsonl_path: Path | None = None
    copied_files: int = 0
    copied_bytes: int = 0
    missing_files: list[str] = field(default_factory=list)
    offline_files: list[str] = field(default_factory=list)
    cancelled: bool = False
    warnings: list[str] = field(default_factory=list)
    verified_ok: bool = False
    leaked_original_paths: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0


def order_workflow_in_process_order(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str], dict[str, int]]:
    """Order workflow nodes in cycle-aware process order and flag rework edges.

    Returns:
        ordered_nodes: flow nodes in execution order, then isolated nodes, then sticky notes.
        rework_edge_ids: set of edge IDs that loop backward in the process.
        out_degree: {node_id: count_of_outgoing_edges}
    """
    by_id = {str(n["id"]): n for n in nodes}
    flow = [n for n in nodes if str(n.get("node_kind") or "file").lower() != "sticky"]
    stickies = [n for n in nodes if str(n.get("node_kind") or "file").lower() == "sticky"]
    flow_set = {str(n["id"]) for n in flow}

    raw_out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    indeg_raw: dict[str, int] = {str(n["id"]): 0 for n in flow}
    out_degree: dict[str, int] = defaultdict(int)
    for e in sorted(edges, key=lambda x: str(x["id"])):
        s, t = str(e["source_node_id"]), str(e["target_node_id"])
        out_degree[s] += 1
        if s in flow_set and t in flow_set and s != t:
            raw_out[s].append(e)
            indeg_raw[t] += 1

    roots = sorted(
        flow_set,
        key=lambda nid: (
            0 if indeg_raw[nid] == 0 else 1,
            0 if (str(by_id[nid].get("step_kind") or "") == "design") else 1,
            float(by_id[nid].get("x") or 0.0),
            float(by_id[nid].get("y") or 0.0),
            nid,
        ),
    )

    state: dict[str, int] = {nid: 0 for nid in flow_set}
    rework_edge_ids: set[str] = set()
    fwd_out: dict[str, list[str]] = defaultdict(list)
    fwd_in: dict[str, list[str]] = defaultdict(list)

    for r in roots:
        if state[r] != 0:
            continue
        stack: list[tuple[str, int]] = [(r, 0)]
        state[r] = 1
        while stack:
            u, idx = stack[-1]
            nbrs = raw_out.get(u, [])
            if idx >= len(nbrs):
                state[u] = 2
                stack.pop()
                continue
            stack[-1] = (u, idx + 1)
            edge = nbrs[idx]
            v = str(edge["target_node_id"])
            if state[v] == 1:
                rework_edge_ids.add(str(edge["id"]))
                continue
            fwd_out[u].append(v)
            fwd_in[v].append(u)
            if state[v] == 0:
                state[v] = 1
                stack.append((v, 0))

    # Also treat strongly backward geometric edges as rework if already acyclic
    indeg: dict[str, int] = {nid: len(fwd_in[nid]) for nid in flow_set}
    q = deque(
        sorted(
            [nid for nid in flow_set if indeg[nid] == 0],
            key=lambda nid: (float(by_id[nid].get("x") or 0.0), float(by_id[nid].get("y") or 0.0), nid),
        )
    )
    ordered_flow_ids: list[str] = []
    isolated_ids: list[str] = []
    while q:
        u = q.popleft()
        if fwd_out.get(u) or fwd_in.get(u):
            ordered_flow_ids.append(u)
        else:
            isolated_ids.append(u)
        nxt_ready: list[str] = []
        for v in fwd_out.get(u, []):
            indeg[v] -= 1
            if indeg[v] == 0:
                nxt_ready.append(v)
        nxt_ready.sort(key=lambda nid: (float(by_id[nid].get("x") or 0.0), float(by_id[nid].get("y") or 0.0), nid))
        q.extend(nxt_ready)

    # Catch any leftover nodes in case of complex disconnected cycles
    seen = set(ordered_flow_ids) | set(isolated_ids)
    leftovers = sorted(
        [nid for nid in flow_set if nid not in seen],
        key=lambda nid: (float(by_id[nid].get("x") or 0.0), float(by_id[nid].get("y") or 0.0), nid),
    )
    isolated_ids.sort(key=lambda nid: (float(by_id[nid].get("y") or 0.0), float(by_id[nid].get("x") or 0.0), nid))
    stickies.sort(key=lambda n: (float(n.get("y") or 0.0), float(n.get("x") or 0.0), str(n["id"])))

    ordered_nodes = [by_id[nid] for nid in ordered_flow_ids + leftovers + isolated_ids] + stickies
    return ordered_nodes, rework_edge_ids, dict(out_degree)


def _probe_export_entry(
    p_str: str,
    *,
    health_states: dict[str, str] | None = None,
    network_roots: set[str] | None = None,
) -> tuple[bool, int, str]:
    """Return (exists, size_bytes, health) respecting cached _health_state without blocking on offline SMB."""
    nk = os.path.normcase(os.path.normpath(p_str))
    cached = (health_states or {}).get(nk, "")
    if cached == "offline":
        return False, 0, "offline"
    if cached == "missing":
        return False, 0, "missing"
    p = Path(p_str)
    try:
        st = p.stat()
        import stat as _stat
        if _stat.S_ISREG(st.st_mode):
            return True, int(st.st_size), "ok"
        return False, 0, "missing"
    except FileNotFoundError:
        return False, 0, "missing"
    except NotADirectoryError:
        return False, 0, "missing"
    except OSError:
        if is_network_or_unc_path(p_str, network_roots):
            return False, 0, "offline"
        return False, 0, "missing"


def collect_workflow_file_paths(
    store: DataStore,
    workflow_id: str,
    *,
    health_states: dict[str, str] | None = None,
    network_roots: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Collect every unique original file referenced by a workflow (file nodes + step attachments)."""
    items: list[dict[str, Any]] = []
    seen_norm: set[str] = set()
    for nd in store.list_workflow_nodes(workflow_id):
        if str(nd.get("node_kind") or "file").lower() == "file":
            ref_id = str(nd.get("ref_id") or "")
            rec = store.get_file_record(ref_id) if ref_id else None
            p_str = str(rec.get("resolved_path") or "") if rec else ""
            if p_str:
                nk = os.path.normcase(os.path.normpath(p_str))
                if nk not in seen_norm:
                    seen_norm.add(nk)
                    exists, sz, health = _probe_export_entry(
                        p_str, health_states=health_states, network_roots=network_roots
                    )
                    items.append(
                        {
                            "file_id": ref_id,
                            "name": Path(p_str).name,
                            "path": p_str,
                            "size_bytes": sz,
                            "exists": exists,
                            "health": health,
                        }
                    )
        else:
            meta = _parse_meta(nd.get("meta_json"))
            for af in meta.get("attached_files") or []:
                p_str = str(af.get("path") or "")
                if not p_str:
                    continue
                nk = os.path.normcase(os.path.normpath(p_str))
                if nk not in seen_norm:
                    seen_norm.add(nk)
                    exists, sz, health = _probe_export_entry(
                        p_str, health_states=health_states, network_roots=network_roots
                    )
                    items.append(
                        {
                            "file_id": str(af.get("file_id") or ""),
                            "name": str(af.get("name") or Path(p_str).name),
                            "path": p_str,
                            "size_bytes": sz,
                            "exists": exists,
                            "health": health,
                        }
                    )
    return items


def _resolve_wf_note_tokens(note_raw: str, title_by_id: dict[str, str]) -> str:
    def _repl(m: re.Match[str]) -> str:
        iid = m.group(2)
        fallback = m.group(3)
        return f"@{title_by_id.get(iid) or fallback or iid[:8]}"
    return WF_REF_RE.sub(_repl, note_raw or "").strip()


def _copy_resources(
    file_entries: list[dict[str, Any]],
    bundle_dir: Path,
    *,
    cancel_event: threading.Event | None = None,
    progress_cb=None,
    network_roots: set[str] | None = None,
) -> tuple[dict[str, str], int, int, list[str], list[str], bool]:
    """Copy referenced originals into bundle_dir/resources/ with unique collision-safe names."""
    res_dir = bundle_dir / "resources"
    res_dir.mkdir(parents=True, exist_ok=True)
    path_to_rel: dict[str, str] = {}
    used_names: set[str] = set()
    copied_count = 0
    copied_bytes = 0
    missing: list[str] = []
    offline: list[str] = []
    total = len(file_entries)

    for idx, fe in enumerate(file_entries, start=1):
        if cancel_event is not None and cancel_event.is_set():
            return path_to_rel, copied_count, copied_bytes, missing, offline, True
        src = Path(fe["path"])
        nk = os.path.normcase(os.path.normpath(fe["path"]))
        if progress_cb is not None:
            try:
                progress_cb(idx - 1, max(1, total), src.name)
            except Exception:
                pass
        health = str(fe.get("health") or "")
        if health == "offline":
            offline.append(fe["path"])
            continue
        if health == "missing" or not fe.get("exists", True):
            missing.append(fe["path"])
            continue
        try:
            if not src.is_file():
                missing.append(fe["path"])
                continue
        except OSError:
            if is_network_or_unc_path(fe["path"], network_roots):
                offline.append(fe["path"])
            else:
                missing.append(fe["path"])
            continue
        safe_name = _SAFE_RE.sub("_", src.name).strip("._") or f"file_{idx}"
        cand_name = safe_name
        stem = Path(safe_name).stem
        ext = Path(safe_name).suffix
        n = 2
        while cand_name.lower() in used_names:
            cand_name = f"{stem}_{n:02d}{ext}"
            n += 1
        used_names.add(cand_name.lower())
        dst = res_dir / cand_name
        try:
            shutil.copy2(src, dst)
            rel = f"resources/{cand_name}"
            path_to_rel[nk] = rel
            copied_count += 1
            copied_bytes += dst.stat().st_size
        except FileNotFoundError:
            missing.append(fe["path"])
        except OSError:
            if is_network_or_unc_path(fe["path"], network_roots):
                offline.append(fe["path"])
            else:
                missing.append(fe["path"])
    if progress_cb is not None:
        try:
            progress_cb(total, max(1, total), "Verifying bundle…")
        except Exception:
            pass
    return path_to_rel, copied_count, copied_bytes, missing, offline, False


def prepare_workflow_export_dir(
    output_root: Path,
    bundle_name: str,
    *,
    now_dt: datetime | None = None,
) -> Path:
    """Create and return a unique non-overwriting bundle directory."""
    bundle_dir = _unique_bundle_dir(Path(output_root), bundle_name or "Workflow", now_dt=now_dt)
    bundle_dir.mkdir(parents=True, exist_ok=True)
    return bundle_dir


def render_workflow_visuals(
    store: DataStore,
    workflow_id: str,
    bundle_dir: Path,
    *,
    include_resources: bool,
    scene,
    content_rect: QRectF | None = None,
    bg_color: QColor | None = None,
    health_states: dict[str, str] | None = None,
    network_roots: set[str] | None = None,
) -> tuple[Path | None, Path | None]:
    """Render workflow.png and workflow.pdf safely on the Qt UI thread before starting async copy."""
    if scene is None:
        return None, None
    wf = store.get_workflow(workflow_id)
    if wf is None:
        return None, None
    wf_name = str(wf.get("name") or "Workflow")
    mode = "resources" if include_resources else "references"
    nodes = store.list_workflow_nodes(workflow_id)
    edges = store.list_workflow_edges(workflow_id)
    groups = store.list_workflow_groups(workflow_id)
    ordered_nodes, rework_edge_ids, _out = order_workflow_in_process_order(nodes, edges)
    file_recs: dict[str, dict[str, Any]] = {}
    for nd in nodes:
        if str(nd.get("node_kind") or "file").lower() == "file":
            ref_id = str(nd.get("ref_id") or "")
            rec = store.get_file_record(ref_id) if ref_id else None
            if rec is not None:
                file_recs[str(nd["id"])] = rec

    title_by_id: dict[str, str] = {}
    for nd in nodes:
        nid = str(nd["id"])
        rec = file_recs.get(nid)
        title_by_id[nid] = str((rec.get("name") if rec else "") or nd.get("title") or nid[:8])
    for g in groups:
        title_by_id[str(g["id"])] = str(g.get("title") or "Group")
    for e in edges:
        title_by_id[str(e["id"])] = str(e.get("label") or "").strip() or (
            f"{title_by_id.get(str(e['source_node_id']), '')} -> {title_by_id.get(str(e['target_node_id']), '')}"
        )

    def _node_path_display(nd: dict[str, Any]) -> str:
        rec = file_recs.get(str(nd["id"]))
        if rec is None:
            return ""
        raw_p = str(rec.get("resolved_path") or "")
        if not raw_p:
            return ""
        if include_resources:
            nk = os.path.normcase(os.path.normpath(raw_p))
            hs = (health_states or {}).get(nk, "")
            if hs == "offline":
                return "(offline)"
            if hs == "missing":
                return "(missing)"
            safe_name = _SAFE_RE.sub("_", Path(raw_p).name).strip("._") or "file"
            return f"resources/{safe_name}"
        return raw_p

    bg = bg_color or QColor("#1F1F1F")
    rect = content_rect if content_rect is not None else scene.itemsBoundingRect()
    png_path = bundle_dir / "workflow.png"
    _render_scene_png(scene, rect, png_path, bg)
    pdf_path = bundle_dir / "workflow.pdf"
    _render_workflow_pdf(
        scene,
        rect,
        pdf_path,
        wf_name=wf_name,
        mode=mode,
        ordered_nodes=ordered_nodes,
        edges=edges,
        rework_edge_ids=rework_edge_ids,
        groups=groups,
        path_display_fn=_node_path_display,
        title_by_id=title_by_id,
        bg_color=bg,
    )
    return png_path, pdf_path


def _render_scene_png(scene, content_rect: QRectF, out_path: Path, bg_color: QColor) -> tuple[int, int]:
    """Render entire workflow scene to a crisp high-res PNG (clamped safely for 300+ item graphs)."""
    pad = 48.0
    src_rect = content_rect.adjusted(-pad, -pad, pad, pad) if not content_rect.isEmpty() else QRectF(-400, -240, 800, 480)
    # Render at 1.5x crispness up to max 6000 px on the longest side so huge graphs stay readable & fast
    max_side = 6000.0
    scale = min(1.5, max_side / max(1.0, max(src_rect.width(), src_rect.height())))
    scale = max(0.35, scale)
    img_w = max(800, int(math.ceil(src_rect.width() * scale)))
    img_h = max(500, int(math.ceil(src_rect.height() * scale)))

    img = QImage(img_w, img_h, QImage.Format.Format_ARGB32)
    img.fill(bg_color)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    scene.render(painter, QRectF(0, 0, img_w, img_h), src_rect)
    painter.end()
    img.save(str(out_path), "PNG")
    return img_w, img_h


def _render_workflow_pdf(
    scene,
    content_rect: QRectF,
    out_path: Path,
    *,
    wf_name: str,
    mode: str,
    ordered_nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    rework_edge_ids: set[str],
    groups: list[dict[str, Any]],
    path_display_fn,
    title_by_id: dict[str, str],
    bg_color: QColor,
) -> int:
    """Write readable vector A3 overview + automatic zoomed tiles (for large graphs) + process summary."""
    writer = QPdfWriter(str(out_path))
    writer.setResolution(150)
    writer.setPageLayout(
        QPageLayout(
            QPageSize(QPageSize.PageSizeId.A3),
            QPageLayout.Orientation.Landscape,
            QMarginsF(10, 10, 10, 10),
            QPageLayout.Unit.Millimeter,
        )
    )
    painter = QPainter(writer)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    page_count = 1
    page_rect = QRectF(writer.pageLayout().paintRectPixels(writer.resolution()))
    pad = 44.0
    src_rect = content_rect.adjusted(-pad, -pad, pad, pad) if not content_rect.isEmpty() else QRectF(-400, -240, 800, 480)

    # Page 1: full vector overview
    painter.fillRect(page_rect, bg_color)
    painter.setPen(QColor("#CCCCCC" if bg_color.lightness() < 128 else "#1E293B"))
    hdr_h = 46.0
    painter.drawText(
        QRectF(page_rect.x() + 10, page_rect.y() + 6, page_rect.width() - 20, hdr_h - 10),
        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
        f"Workflow: {wf_name}   ·   Mode: {mode.title()}   ·   {len(ordered_nodes)} item(s)   ·   {len(edges)} connection(s)   ·   Overview",
    )
    diagram_rect = page_rect.adjusted(4, hdr_h, -4, -4)
    scene.render(painter, diagram_rect, src_rect, Qt.AspectRatioMode.KeepAspectRatio)

    # Automatic readable zoom tiles when the workflow is large (e.g. > 24 nodes or > 2000 px wide)
    cols = 1
    rows = 1
    if len(ordered_nodes) > 24 or src_rect.width() > 2200:
        cols = min(3, max(2, int(math.ceil(src_rect.width() / 1600.0))))
        rows = min(3, max(1, int(math.ceil(src_rect.height() / 1000.0))))
    if cols * rows > 1:
        tw = src_rect.width() / cols
        th = src_rect.height() / rows
        for r in range(rows):
            for c in range(cols):
                writer.newPage()
                page_count += 1
                tile = QRectF(src_rect.x() + c * tw, src_rect.y() + r * th, tw, th).adjusted(-24, -24, 24, 24)
                painter.fillRect(page_rect, bg_color)
                painter.setPen(QColor("#CCCCCC" if bg_color.lightness() < 128 else "#1E293B"))
                painter.drawText(
                    QRectF(page_rect.x() + 10, page_rect.y() + 6, page_rect.width() - 20, hdr_h - 10),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    f"Workflow: {wf_name}   ·   Zoom Tile ({r + 1},{c + 1}) of {rows}x{cols}",
                )
                scene.render(painter, diagram_rect, tile, Qt.AspectRatioMode.KeepAspectRatio)

    # Process summary pages (clean HTML pagination, strictly relative paths in Resources mode!)
    writer.newPage()
    page_count += 1
    out_edges_by_src: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in edges:
        out_edges_by_src[str(e["source_node_id"])].append(e)

    parts: list[str] = [
        f"<h2>{html.escape(wf_name)} — Process Summary</h2>",
        f"<p><b>Mode:</b> {html.escape(mode.title())} &nbsp;|&nbsp; "
        f"<b>Items:</b> {len(ordered_nodes)} &nbsp;|&nbsp; "
        f"<b>Connections:</b> {len(edges)} &nbsp;|&nbsp; "
        f"<b>Groups:</b> {len(groups)}</p>",
    ]
    if groups:
        parts.append("<h3>Groups</h3><ul>")
        for g in groups:
            gm = _parse_meta(g.get("meta_json"))
            mnames = [title_by_id.get(str(m), str(m)[:8]) for m in (gm.get("node_ids") or [])]
            parts.append(f"<li><b>{html.escape(str(g['title']))}</b>: {html.escape(', '.join(mnames) or '(empty)')}</li>")
        parts.append("</ul>")

    parts.append("<h3>Process Order</h3><ol>")
    for nd in ordered_nodes:
        nid = str(nd["id"])
        kind = str(nd.get("node_kind") or "file")
        title = html.escape(title_by_id.get(nid, str(nd.get("title") or nid[:8])))
        meta = _parse_meta(nd.get("meta_json"))
        st = str(meta.get("status") or nd.get("status") or "")
        st_html = f" <i>[{html.escape(st.replace('_', ' '))}]</i>" if st and st != "unlabeled" else ""
        line = f"<li><b>{title}</b> ({html.escape(kind)}){st_html}"
        if kind == "file":
            p_disp = path_display_fn(nd)
            if p_disp:
                line += f"<br/><span style='font-size:8pt;color:#475569;'>{html.escape(p_disp)}</span>"
        note_clean = _resolve_wf_note_tokens(str(nd.get("note") or ""), title_by_id)
        if note_clean:
            line += f"<br/>Note: {html.escape(note_clean)}"
        outs = out_edges_by_src.get(nid, [])
        if outs:
            line += "<ul>"
            for e in outs:
                arrow = "↺ REWORK to" if str(e["id"]) in rework_edge_ids else "→"
                tgt_t = html.escape(title_by_id.get(str(e["target_node_id"]), ""))
                lbl = str(e.get("label") or "").strip()
                enote = _resolve_wf_note_tokens(str(e.get("note") or ""), title_by_id)
                extra = f" — <i>{html.escape(lbl)}</i>" if lbl else ""
                if enote:
                    extra += f" (Note: {html.escape(enote)})"
                line += f"<li>{arrow} <b>{tgt_t}</b>{extra}</li>"
            line += "</ul>"
        line += "</li>"
        parts.append(line)
    parts.append("</ol>")

    doc = QTextDocument()
    doc.setHtml("<html><body style='font-family:Segoe UI,sans-serif;font-size:9pt;'>" + "".join(parts) + "</body></html>")
    doc.setPageSize(QSizeF(page_rect.width(), page_rect.height()))
    # Print paginated QTextDocument slices cleanly across pages
    total_h = doc.size().height()
    y_off = 0.0
    first_html_page = True
    while y_off < total_h or first_html_page:
        if not first_html_page:
            writer.newPage()
            page_count += 1
        first_html_page = False
        painter.save()
        painter.translate(page_rect.x(), page_rect.y() - y_off)
        clip = QRectF(0, y_off, page_rect.width(), page_rect.height())
        doc.drawContents(painter, clip)
        painter.restore()
        y_off += page_rect.height()
        if y_off > total_h + 1.0:
            break
    painter.end()
    return page_count


def snapshot_workflow_for_export(
    store: DataStore,
    workflow_id: str,
    *,
    health_states: dict[str, str] | None = None,
    network_roots: set[str] | None = None,
) -> dict[str, Any]:
    """Snapshot all SQLite rows on the UI thread so async export workers never touch SQLite connections."""
    wf = store.get_workflow(workflow_id)
    if wf is None:
        raise ValueError(f"Workflow not found: {workflow_id}")
    nodes = store.list_workflow_nodes(workflow_id)
    edges = store.list_workflow_edges(workflow_id)
    groups = store.list_workflow_groups(workflow_id)
    file_recs: dict[str, dict[str, Any]] = {}
    for nd in nodes:
        if str(nd.get("node_kind") or "file").lower() == "file":
            ref_id = str(nd.get("ref_id") or "")
            rec = store.get_file_record(ref_id) if ref_id else None
            if rec is not None:
                file_recs[str(nd["id"])] = dict(rec)
    job_name = ""
    if wf.get("job_id"):
        job = store.get_group(str(wf["job_id"]))
        if job is not None:
            job_name = str(job.get("name") or "")
    file_entries = collect_workflow_file_paths(
        store, workflow_id, health_states=health_states, network_roots=network_roots
    )
    return {
        "wf": dict(wf),
        "nodes": [dict(n) for n in nodes],
        "edges": [dict(e) for e in edges],
        "groups": [dict(g) for g in groups],
        "file_recs": file_recs,
        "file_entries": [dict(fe) for fe in file_entries],
        "job_name": job_name,
    }


def export_workflow_bundle(
    store: DataStore | None,
    workflow_id: str,
    output_root: Path,
    *,
    bundle_name: str | None = None,
    include_resources: bool = False,
    scene=None,
    content_rect: QRectF | None = None,
    bg_color: QColor | None = None,
    now_dt: datetime | None = None,
    bundle_dir: Path | None = None,
    pre_rendered_png: Path | None = None,
    pre_rendered_pdf: Path | None = None,
    health_states: dict[str, str] | None = None,
    network_roots: set[str] | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb=None,
    snapshot: dict[str, Any] | None = None,
) -> WorkflowExportResult:
    """Export a full workflow bundle (PNG, PDF, prompt.md, labels.jsonl, optional resources/)."""
    import time

    t0 = time.monotonic()
    if snapshot is None:
        if store is None:
            raise ValueError("Either store or snapshot must be provided")
        snapshot = snapshot_workflow_for_export(
            store, workflow_id, health_states=health_states, network_roots=network_roots
        )
    wf = snapshot["wf"]
    wf_name = str(wf.get("name") or "Workflow")
    mode = "resources" if include_resources else "references"
    if bundle_dir is None:
        bundle_dir = prepare_workflow_export_dir(output_root, bundle_name or wf_name, now_dt=now_dt)
    else:
        bundle_dir = Path(bundle_dir)
        bundle_dir.mkdir(parents=True, exist_ok=True)
    res = WorkflowExportResult(bundle_dir=bundle_dir, mode=mode)
    if pre_rendered_png is not None:
        res.png_path = Path(pre_rendered_png)
    if pre_rendered_pdf is not None:
        res.pdf_path = Path(pre_rendered_pdf)

    nodes = snapshot["nodes"]
    edges = snapshot["edges"]
    groups = snapshot["groups"]
    ordered_nodes, rework_edge_ids, out_degree = order_workflow_in_process_order(nodes, edges)
    file_recs: dict[str, dict[str, Any]] = snapshot["file_recs"]

    # Copy resources ONLY in Resources mode
    file_entries = snapshot["file_entries"]
    orig_paths_to_check = [fe["path"] for fe in file_entries]
    path_to_rel: dict[str, str] = {}
    if include_resources:
        path_to_rel, res.copied_files, res.copied_bytes, res.missing_files, res.offline_files, was_cancelled = _copy_resources(
            file_entries,
            bundle_dir,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
            network_roots=network_roots,
        )
        if was_cancelled:
            res.cancelled = True
            res.warnings.append("Export cancelled by user")
            res.elapsed_ms = (time.monotonic() - t0) * 1000.0
            return res
    else:
        for fe in file_entries:
            if fe.get("health") == "offline":
                res.offline_files.append(fe["path"])
            elif not fe["exists"]:
                res.missing_files.append(fe["path"])
        if progress_cb is not None:
            try:
                progress_cb(1, 1, "Writing prompt & labels…")
            except Exception:
                pass

    if cancel_event is not None and cancel_event.is_set():
        res.cancelled = True
        res.warnings.append("Export cancelled by user")
        res.elapsed_ms = (time.monotonic() - t0) * 1000.0
        return res

    def _display_path_for_raw(raw_path: str) -> str:
        if not raw_path:
            return ""
        if include_resources:
            nk = os.path.normcase(os.path.normpath(raw_path))
            if raw_path in res.offline_files:
                return "(offline)"
            return path_to_rel.get(nk, "(missing)")
        return raw_path

    def _node_path_display(nd: dict[str, Any]) -> str:
        rec = file_recs.get(str(nd["id"]))
        if rec is None:
            return ""
        return _display_path_for_raw(str(rec.get("resolved_path") or ""))

    title_by_id: dict[str, str] = {}
    for nd in nodes:
        nid = str(nd["id"])
        rec = file_recs.get(nid)
        title_by_id[nid] = str((rec.get("name") if rec else "") or nd.get("title") or nid[:8])
    for g in groups:
        title_by_id[str(g["id"])] = str(g.get("title") or "Group")
    for e in edges:
        title_by_id[str(e["id"])] = str(e.get("label") or "").strip() or (
            f"{title_by_id.get(str(e['source_node_id']), '')} -> {title_by_id.get(str(e['target_node_id']), '')}"
        )

    # Map node -> groups
    node_groups: dict[str, list[str]] = defaultdict(list)
    for g in groups:
        gm = _parse_meta(g.get("meta_json"))
        for mid in gm.get("node_ids") or []:
            node_groups[str(mid)].append(str(g["id"]))

    # 1. workflow.png & workflow.pdf (only render if not pre-rendered safely on UI thread)
    bg = bg_color or QColor("#1F1F1F")
    if scene is not None and (res.png_path is None or res.pdf_path is None):
        rect = content_rect if content_rect is not None else scene.itemsBoundingRect()
        if res.png_path is None:
            png_path = bundle_dir / "workflow.png"
            _render_scene_png(scene, rect, png_path, bg)
            res.png_path = png_path
        if res.pdf_path is None:
            pdf_path = bundle_dir / "workflow.pdf"
            _render_workflow_pdf(
                scene,
                rect,
                pdf_path,
                wf_name=wf_name,
                mode=mode,
                ordered_nodes=ordered_nodes,
                edges=edges,
                rework_edge_ids=rework_edge_ids,
                groups=groups,
                path_display_fn=_node_path_display,
                title_by_id=title_by_id,
                bg_color=bg,
            )
            res.pdf_path = pdf_path

    # 2. prompt.md (process order, branches, rework loops, groups, sticky notes, zero original paths in Resources!)
    job_name = str(snapshot.get("job_name") or "")

    out_edges_by_src: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in sorted(edges, key=lambda x: str(x["id"])):
        out_edges_by_src[str(e["source_node_id"])].append(e)

    md: list[str] = [
        f"# Workflow: {wf_name}",
        "",
        f"- **Mode:** {mode.title()}",
        f"- **Exported:** {(now_dt or datetime.now()).strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    if job_name:
        md.append(f"- **Linked Job:** {job_name}")
    if res.png_path is not None:
        md.append("")
        md.append("![Workflow Diagram](workflow.png)")
    md.append("")

    if groups:
        md.append("## Groups")
        for g in groups:
            gm = _parse_meta(g.get("meta_json"))
            mnames = [title_by_id.get(str(m), str(m)[:8]) for m in (gm.get("node_ids") or [])]
            md.append(f"- **{g['title']}** ({len(mnames)} item(s)): {', '.join(mnames) or '—'}")
        md.append("")

    md.append("## Process Order")
    step_num = 0
    stickies_md: list[str] = []
    for nd in ordered_nodes:
        nid = str(nd["id"])
        kind = str(nd.get("node_kind") or "file").lower()
        title = title_by_id.get(nid, nid[:8])
        meta = _parse_meta(nd.get("meta_json"))
        note_clean = _resolve_wf_note_tokens(str(nd.get("note") or ""), title_by_id)

        if kind == "sticky":
            stickies_md.append(f"- **{title}:** {note_clean or '—'}")
            continue

        step_num += 1
        md.append(f"### {step_num}. {title} (`{kind}`)")
        if kind == "file":
            p_disp = _node_path_display(nd)
            if p_disp:
                md.append(f"- **File:** `{p_disp}`")
            rec = file_recs.get(nid)
            if rec is not None:
                st = str(rec.get("status") or "")
                if st and st != "unlabeled":
                    md.append(f"- **Status:** {st.replace('_', ' ')}")
                for lbl, key in (
                    ("Client / Brand", "client_brand"),
                    ("Product", "product"),
                    ("Design Type", "design_type"),
                    ("Production", "production_type"),
                    ("Approval", "approval_status"),
                    ("Tags", "style_tags_raw"),
                ):
                    val = str(rec.get(key) or "").strip()
                    if val:
                        md.append(f"- **{lbl}:** {val}")
                fnote = _resolve_wf_note_tokens(str(rec.get("note") or ""), title_by_id)
                if fnote:
                    md.append(f"- **Label Note:** {fnote}")
        else:
            sk = str(nd.get("step_kind") or "")
            if sk:
                md.append(f"- **Step Type:** {sk}")
            st = str(meta.get("status") or "")
            if st and st != "unlabeled":
                md.append(f"- **Status:** {st.replace('_', ' ')}")
            attached = meta.get("attached_files") or []
            if attached:
                att_list = []
                for af in attached:
                    ap = _display_path_for_raw(str(af.get("path") or ""))
                    an = str(af.get("name") or Path(ap).name)
                    att_list.append(f"`{an}` (`{ap}`)" if ap else f"`{an}`")
                md.append(f"- **Attached Files:** {', '.join(att_list)}")
        if note_clean:
            md.append(f"- **Note:** {note_clean}")

        outs = out_edges_by_src.get(nid, [])
        if outs:
            branch_tag = " *(branch)*" if len(outs) > 1 else ""
            md.append(f"- **Next{branch_tag}:**")
            for e in outs:
                is_rw = str(e["id"]) in rework_edge_ids
                tgt_t = title_by_id.get(str(e["target_node_id"]), "")
                lbl = str(e.get("label") or "").strip()
                enote = _resolve_wf_note_tokens(str(e.get("note") or ""), title_by_id)
                prefix = "Rework loop back to" if is_rw else "To"
                line = f"  - {prefix} **{tgt_t}**"
                if lbl:
                    line += f" — *{lbl}*"
                if enote:
                    line += f" (Note: {enote})"
                md.append(line)
        md.append("")

    if stickies_md:
        md.append("## Sticky Notes & Remarks")
        md.extend(stickies_md)
        md.append("")

    prompt_path = bundle_dir / "prompt.md"
    prompt_path.write_text("\n".join(md).strip() + "\n", encoding="utf-8")
    res.prompt_path = prompt_path

    # 3. labels.jsonl (structured, process-ordered, zero original paths in Resources mode!)
    ts = (now_dt or datetime.now()).astimezone().isoformat(timespec="seconds")
    jsonl_lines: list[dict[str, Any]] = [
        {
            "record_type": "workflow_meta",
            "schema_version": SCHEMA_VERSION,
            "workflow_id": str(wf["id"]),
            "workflow_name": wf_name,
            "workspace_id": str(wf["workspace_id"]),
            "job_id": str(wf.get("job_id") or "") or None,
            "job_name": job_name or None,
            "mode": mode,
            "exported_at": ts,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "group_count": len(groups),
        }
    ]
    for g in groups:
        gm = _parse_meta(g.get("meta_json"))
        jsonl_lines.append(
            {
                "record_type": "workflow_group",
                "id": str(g["id"]),
                "title": str(g["title"]),
                "color": str(g.get("color") or ""),
                "member_node_ids": [str(m) for m in (gm.get("node_ids") or [])],
            }
        )
    for order_idx, nd in enumerate(ordered_nodes):
        nid = str(nd["id"])
        kind = str(nd.get("node_kind") or "file").lower()
        meta = _parse_meta(nd.get("meta_json"))
        rec = file_recs.get(nid)
        obj: dict[str, Any] = {
            "record_type": "workflow_node",
            "id": nid,
            "process_order": order_idx,
            "node_kind": kind,
            "title": title_by_id.get(nid, ""),
            "step_kind": str(nd.get("step_kind") or "") or None,
            "status": str((rec.get("status") if rec else meta.get("status")) or "unlabeled"),
            "note": str(nd.get("note") or ""),
            "resolved_note": _resolve_wf_note_tokens(str(nd.get("note") or ""), title_by_id),
            "group_ids": node_groups.get(nid, []),
            "x": float(nd.get("x") or 0.0),
            "y": float(nd.get("y") or 0.0),
        }
        if kind == "file" and rec is not None:
            obj["file_id"] = str(rec["id"])
            obj["path"] = _node_path_display(nd)
            obj["sha256"] = rec.get("sha256")
            obj["client_brand"] = str(rec.get("client_brand") or "")
            obj["product"] = str(rec.get("product") or "")
            obj["design_type"] = str(rec.get("design_type") or "")
            obj["production_type"] = str(rec.get("production_type") or "")
            obj["approval_status"] = str(rec.get("approval_status") or "")
            obj["tags"] = [t.strip() for t in str(rec.get("style_tags_raw") or "").split(",") if t.strip()]
            obj["label_note"] = str(rec.get("note") or "")
        elif kind == "step":
            att_out = []
            for af in meta.get("attached_files") or []:
                att_out.append(
                    {
                        "name": str(af.get("name") or ""),
                        "path": _display_path_for_raw(str(af.get("path") or "")),
                    }
                )
            obj["attached_files"] = att_out
        jsonl_lines.append(obj)

    for e in sorted(edges, key=lambda x: str(x["id"])):
        sid = str(e["source_node_id"])
        jsonl_lines.append(
            {
                "record_type": "workflow_edge",
                "id": str(e["id"]),
                "source_node_id": sid,
                "target_node_id": str(e["target_node_id"]),
                "source_port": str(e.get("source_port") or "out"),
                "target_port": str(e.get("target_port") or "in"),
                "label": str(e.get("label") or ""),
                "note": str(e.get("note") or ""),
                "resolved_note": _resolve_wf_note_tokens(str(e.get("note") or ""), title_by_id),
                "is_rework": str(e["id"]) in rework_edge_ids,
                "is_branch": out_degree.get(sid, 0) > 1,
            }
        )

    jsonl_lines.append(
        {
            "record_type": "workflow_summary",
            "ordered_node_ids": [str(n["id"]) for n in ordered_nodes],
            "branch_node_ids": sorted(nid for nid, deg in out_degree.items() if deg > 1),
            "rework_edge_ids": sorted(rework_edge_ids),
        }
    )

    jsonl_path = bundle_dir / "labels.jsonl"
    jsonl_path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in jsonl_lines) + "\n",
        encoding="utf-8",
    )
    res.jsonl_path = jsonl_path

    # 4. Verify output integrity & zero original path leaks in Resources mode!
    _verify_workflow_export(res, orig_paths_to_check, path_to_rel)
    res.elapsed_ms = (time.monotonic() - t0) * 1000.0
    return res


def _verify_workflow_export(
    res: WorkflowExportResult,
    original_paths: list[str],
    path_to_rel: dict[str, str],
) -> None:
    ok = True
    for label, p in (
        ("workflow.png", res.png_path),
        ("workflow.pdf", res.pdf_path),
        ("prompt.md", res.prompt_path),
        ("labels.jsonl", res.jsonl_path),
    ):
        if p is not None and (not p.is_file() or p.stat().st_size == 0):
            res.warnings.append(f"Missing or empty output: {label}")
            ok = False

    if res.jsonl_path is not None and res.jsonl_path.is_file():
        for i, line in enumerate(res.jsonl_path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                json.loads(line)
            except json.JSONDecodeError as exc:
                res.warnings.append(f"Invalid JSONL at line {i}: {exc}")
                ok = False

    if res.mode == "resources":
        # Verify copied files exist and match original SHA-256
        for orig_p in original_paths:
            nk = os.path.normcase(os.path.normpath(orig_p))
            rel = path_to_rel.get(nk)
            if not rel:
                continue
            dst = res.bundle_dir / Path(*rel.split("/"))
            if not dst.is_file():
                res.warnings.append(f"Missing copied resource: {rel}")
                ok = False
                continue
            try:
                if compute_sha256(Path(orig_p)) != compute_sha256(dst):
                    res.warnings.append(f"SHA-256 mismatch on copied resource: {rel}")
                    ok = False
            except OSError:
                res.warnings.append(f"Could not verify resource: {rel}")
                ok = False

        # Verify ZERO original paths leaked into prompt.md, labels.jsonl, or workflow.pdf
        texts: list[tuple[str, str]] = []
        if res.prompt_path and res.prompt_path.is_file():
            texts.append(("prompt.md", res.prompt_path.read_text(encoding="utf-8")))
        if res.jsonl_path and res.jsonl_path.is_file():
            texts.append(("labels.jsonl", res.jsonl_path.read_text(encoding="utf-8")))
        if res.pdf_path and res.pdf_path.is_file():
            try:
                raw_pdf = res.pdf_path.read_bytes().decode("latin-1", errors="ignore")
                texts.append(("workflow.pdf", raw_pdf))
            except OSError:
                pass
        for op in original_paths:
            if not op:
                continue
            variants = {op, op.replace("\\", "/"), op.replace("/", "\\")}
            for fname, body in texts:
                body_low = body.lower()
                for v in variants:
                    if len(v) >= 6 and v.lower() in body_low:
                        res.leaked_original_paths.append(f"{fname}: {op}")
                        ok = False
                        break

    if res.missing_files:
        res.warnings.append(f"{len(res.missing_files)} referenced source file(s) missing on disk")
    if res.offline_files:
        res.warnings.append(f"{len(res.offline_files)} referenced source file(s) offline / unreachable on network")
    res.verified_ok = ok
