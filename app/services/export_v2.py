"""Unified schema-driven LLM-ready export pipeline (v2).

Composes Phase 5 Domain Packs, Phase 6 FileTypeAdapters, and Phase 7 multi-format
annotation spans into ultra-clean, zero-fluff, token-efficient bundles:

- ``manifest.json`` — compact bundle index (omits empty optional artifacts)
- ``prompt.md``     — domain-tailored prompt brief with item & workflow summaries
- ``labels.jsonl``  — one sparse JSON line per workspace item (no empty keys)
- ``workflow.json`` — written ONLY when the workspace workflow has nodes
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.db.mentions import note_plain_display
from app.db.store import DataStore
from app.services.domain_packs import get_domain_pack, render_domain_prompt_header
from app.services.file_adapters import get_adapter
from app.services.labeling_workbench import annotation_to_llm_line

EXPORT_V2_SCHEMA_VERSION = "2.0"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True, slots=True)
class ExportV2Result:
    """Summary of a completed v2 export bundle."""

    bundle_dir: Path
    written_files: tuple[str, ...]
    item_count: int
    annotation_count: int
    workflow_nodes: int
    workflow_edges: int


def _safe_folder_name(raw: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", (raw or "").strip()).strip("._-")
    return cleaned or "workspace"


def _unique_bundle_dir(parent: Path, base_name: str) -> Path:
    """Return a non-existing directory under ``parent`` (never overwrites prior exports)."""
    parent.mkdir(parents=True, exist_ok=True)
    slug = _safe_folder_name(base_name)
    candidate = parent / slug
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        alt = parent / f"{slug}_{idx}"
        if not alt.exists():
            return alt
        idx += 1


def _sparse_dict(mapping: dict[str, Any]) -> dict[str, Any]:
    """Drop empty strings, None, empty lists/dicts so LLMs receive zero noise."""
    return {
        k: v
        for k, v in mapping.items()
        if v not in (None, "", [], {})
    }


def _collect_workflow_payload(store: DataStore, workspace_id: str) -> dict[str, Any] | None:
    """Return compact workflow JSON dict when the workspace has >= 1 node, else None."""
    workflows = store.list_workflows(workspace_id)
    if not workflows:
        return None
    wf = workflows[0]
    wf_id = str(wf["id"])
    nodes_raw = store.list_workflow_nodes(wf_id)
    if not nodes_raw:
        return None
    edges_raw = store.list_workflow_edges(wf_id)
    groups_raw = store.list_workflow_groups(wf_id)

    nodes = [
        _sparse_dict(
            {
                "id": str(n["id"]),
                "kind": str(n.get("node_kind") or "file"),
                "title": str(n.get("title") or ""),
                "step": str(n.get("step_kind") or ""),
                "ref_id": str(n.get("ref_id") or ""),
                "note": str(n.get("note") or ""),
            }
        )
        for n in nodes_raw
    ]
    edges = [
        _sparse_dict(
            {
                "from": str(e["source_node_id"]),
                "to": str(e["target_node_id"]),
                "label": str(e.get("label") or ""),
                "note": str(e.get("note") or ""),
            }
        )
        for e in edges_raw
    ]
    groups = [
        _sparse_dict(
            {
                "id": str(g["id"]),
                "title": str(g.get("title") or ""),
            }
        )
        for g in groups_raw
    ]
    out: dict[str, Any] = {
        "name": str(wf.get("name") or "Workflow"),
        "nodes": nodes,
    }
    if edges:
        out["edges"] = edges
    if groups:
        out["groups"] = groups
    return out


def export_workspace_bundle_v2(
    store: DataStore,
    workspace_id: str,
    out_parent_dir: Path,
    *,
    folder_name: str | None = None,
    user_domains_dir: Path | None = None,
    include_workflow: bool = True,
    max_adapter_chars: int = 400,
) -> ExportV2Result:
    """Export a clean, token-efficient, LLM-ready v2 bundle without modifying originals."""
    ws = store.get_workspace(workspace_id)
    if ws is None:
        raise KeyError(f"Workspace not found: {workspace_id}")

    ws_name = str(ws.get("name") or "Workspace")
    domain_id = store.get_workspace_domain(workspace_id)
    pack = get_domain_pack(domain_id, user_dir=user_domains_dir)
    items = store.list_workspace_items(workspace_id)
    name_lookup = store.get_workspace_display_name_lookup(workspace_id)
    field_labels = {f["field_key"]: f["label"] for f in store.list_label_fields()}

    bundle_dir = _unique_bundle_dir(Path(out_parent_dir), folder_name or ws_name)
    bundle_dir.mkdir(parents=True, exist_ok=True)

    wf_payload = _collect_workflow_payload(store, workspace_id) if include_workflow else None

    jsonl_lines: list[str] = []
    prompt_sections: list[str] = [render_domain_prompt_header(pack, ws_name)]

    ws_note = note_plain_display(str(ws.get("note") or ""), name_lookup).strip()
    ws_meta_pairs = [
        (field_labels.get(k, k), str(ws.get(k) or "").strip())
        for k in ("client_brand", "product", "design_type", "production_type", "approval_status", "style_tags_raw")
        if str(ws.get(k) or "").strip()
    ]
    if ws_meta_pairs or ws_note:
        ws_lines = ["", "## Workspace Brief"]
        for lbl, val in ws_meta_pairs:
            ws_lines.append(f"- **{lbl}:** {val}")
        if ws_note:
            ws_lines.append(ws_note)
        prompt_sections.append("\n".join(ws_lines))

    # Workflow appears first when present (matching project rule #10)
    if wf_payload is not None:
        wf_lines = [
            "",
            f"## Workflow ({len(wf_payload['nodes'])} nodes, {len(wf_payload.get('edges', []))} edges)",
        ]
        node_titles = {n["id"]: (n.get("title") or n["id"]) for n in wf_payload["nodes"]}
        for n in wf_payload["nodes"]:
            step_txt = f" [{n['step']}]" if n.get("step") else ""
            note_txt = f" — {n['note']}" if n.get("note") else ""
            wf_lines.append(f"- {n.get('title') or n['id']}{step_txt}{note_txt}")
        for e in wf_payload.get("edges", []):
            src_t = node_titles.get(e["from"], e["from"])
            dst_t = node_titles.get(e["to"], e["to"])
            lbl = f" ({e['label']})" if e.get("label") else ""
            wf_lines.append(f"  - {src_t} -> {dst_t}{lbl}")
        prompt_sections.append("\n".join(wf_lines))

    total_annotations = 0
    item_lines = ["", f"## Items ({len(items)})"] if items else []
    for idx, entry in enumerate(items, start=1):
        itype = str(entry["item_type"])
        iid = str(entry["item_id"])
        rec = entry.get("record") or {}
        name = str(entry.get("name") or rec.get("name") or rec.get("title") or iid)

        status = str(rec.get("status") or "unlabeled")
        raw_note = str(rec.get("note") or "")
        plain_note = note_plain_display(raw_note, name_lookup).strip()
        raw_tags = str(rec.get("style_tags_raw") or "")
        tags = store.parse_tags(raw_tags) if raw_tags else []

        fields = _sparse_dict(
            {
                k: str(rec.get(k) or "").strip()
                for k in ("client_brand", "product", "design_type", "production_type", "approval_status")
            }
        )
        custom = _sparse_dict(dict(rec.get("custom_fields") or {}))

        adapter_id = "screenshot"
        adapter_summary = ""
        ann_dicts: list[dict[str, Any]] = []
        ann_llm_lines: list[str] = []

        if itype == "file":
            resolved = Path(str(rec.get("resolved_path") or name))
            adp = get_adapter(resolved)
            adapter_id = adp.id
            if resolved.is_file():
                adapter_summary = adp.llm_export_summary(resolved, max_chars=max_adapter_chars)
            for a in store.list_file_annotations(iid):
                anchor = a.get("anchor") or {}
                ann_dicts.append(
                    _sparse_dict(
                        {
                            "kind": a["kind"],
                            "anchor": anchor,
                            "label": a.get("label") or "",
                            "tag": a.get("tag") or "",
                            "note": a.get("note") or "",
                        }
                    )
                )
                ann_llm_lines.append(
                    annotation_to_llm_line(
                        a["kind"],
                        anchor,
                        label=a.get("label") or "",
                        tag=a.get("tag") or "",
                        note=a.get("note") or "",
                    )
                )
            total_annotations += len(ann_dicts)

        row = _sparse_dict(
            {
                "index": idx,
                "id": iid,
                "kind": itype,
                "name": name,
                "adapter": adapter_id,
                "status": status,
                "fields": fields,
                "tags": tags,
                "note": plain_note,
                "custom": custom,
                "annotations": ann_dicts,
            }
        )
        jsonl_lines.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")))

        header = f"{idx}. **{name}** (`{adapter_id}`, {status})"
        item_lines.append(header)
        if tags:
            item_lines.append(f"   - Tags: {', '.join(tags)}")
        for fk, fv in fields.items():
            item_lines.append(f"   - {field_labels.get(fk, fk)}: {fv}")
        if plain_note:
            item_lines.append(f"   - Note: {plain_note}")
        if adapter_summary and adapter_summary.strip() and adapter_summary.strip() != name:
            compact = adapter_summary.strip().splitlines()
            if len(compact) == 1:
                item_lines.append(f"   - File: {compact[0]}")
            else:
                item_lines.append(f"   - File: {compact[0]}")
                item_lines.append("     ```")
                item_lines.extend(f"     {ln}" for ln in compact[1:12])
                item_lines.append("     ```")
        for line in ann_llm_lines:
            item_lines.append(f"   - Annotation: {line}")

    if item_lines:
        prompt_sections.append("\n".join(item_lines))

    written: list[str] = []

    prompt_path = bundle_dir / "prompt.md"
    prompt_path.write_text("\n\n".join(prompt_sections).strip() + "\n", encoding="utf-8")
    written.append("prompt.md")

    labels_path = bundle_dir / "labels.jsonl"
    labels_path.write_text("\n".join(jsonl_lines) + ("\n" if jsonl_lines else ""), encoding="utf-8")
    written.append("labels.jsonl")

    wf_nodes_n = 0
    wf_edges_n = 0
    if wf_payload is not None:
        wf_nodes_n = len(wf_payload["nodes"])
        wf_edges_n = len(wf_payload.get("edges", []))
        (bundle_dir / "workflow.json").write_text(
            json.dumps(wf_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        written.append("workflow.json")

    manifest = {
        "schema_version": EXPORT_V2_SCHEMA_VERSION,
        "workspace": {
            "id": workspace_id,
            "name": ws_name,
            "domain_id": pack.id,
            "domain_name": pack.name,
        },
        "counts": {
            "items": len(items),
            "annotations": total_annotations,
            "workflow_nodes": wf_nodes_n,
            "workflow_edges": wf_edges_n,
        },
        "files": sorted(written + ["manifest.json"]),
    }
    (bundle_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    written.append("manifest.json")

    return ExportV2Result(
        bundle_dir=bundle_dir,
        written_files=tuple(sorted(written)),
        item_count=len(items),
        annotation_count=total_annotations,
        workflow_nodes=wf_nodes_n,
        workflow_edges=wf_edges_n,
    )
