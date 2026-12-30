"""Tests for Phase 10 Structured LLM-Ready Export Pipeline v2."""

from __future__ import annotations

import json
from pathlib import Path

from app.db.store import DataStore
from app.services.export_v2 import EXPORT_V2_SCHEMA_VERSION, export_workspace_bundle_v2


def test_export_v2_omits_empty_workflow_and_fluff_keys(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    py_file = lib / "worker.py"
    py_file.write_text("def run():\n    return 42\n", encoding="utf-8")
    csv_file = lib / "metrics.csv"
    csv_file.write_text("name,ms\nload,12\nsearch,3\n", encoding="utf-8")

    st = DataStore(tmp_path / "exp.sqlite", lib)
    try:
        ws_id = st.get_active_workspace_id()
        st.rename_workspace(ws_id, "QA Audit")
        st.set_workspace_domain(ws_id, "software_qa")

        r_py = st.add_workspace_file(py_file, workspace_id=ws_id)
        r_csv = st.add_workspace_file(csv_file, workspace_id=ws_id)
        st.save_file_labels(r_py["item_id"], status="in_progress", style_tags_raw="perf", note="Check latency")
        st.add_file_annotation(
            r_py["item_id"],
            "text_span",
            {"start_line": 1, "end_line": 2},
            label="Hot path",
            tag="perf",
            note="Keep allocation-free",
        )
        assert r_csv is not None

        out_root = tmp_path / "exports"
        res1 = export_workspace_bundle_v2(st, ws_id, out_root)

        # Empty workflow MUST NOT emit workflow.json
        assert "workflow.json" not in res1.written_files
        assert not (res1.bundle_dir / "workflow.json").exists()
        assert set(res1.written_files) == {"labels.jsonl", "manifest.json", "prompt.md"}
        assert res1.item_count == 2
        assert res1.annotation_count == 1
        assert res1.workflow_nodes == 0

        manifest = json.loads((res1.bundle_dir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["schema_version"] == EXPORT_V2_SCHEMA_VERSION
        assert manifest["workspace"]["domain_id"] == "software_qa"
        assert manifest["counts"] == {"items": 2, "annotations": 1, "workflow_nodes": 0, "workflow_edges": 0}

        # Sparse JSONL: zero empty keys
        rows = [
            json.loads(line)
            for line in (res1.bundle_dir / "labels.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(rows) == 2
        assert rows[0]["adapter"] == "code_text"
        assert rows[0]["annotations"][0]["anchor"] == {"start_line": 1, "end_line": 2}
        assert "custom" not in rows[1]
        assert "note" not in rows[1]
        assert "annotations" not in rows[1]

        prompt = (res1.bundle_dir / "prompt.md").read_text(encoding="utf-8")
        assert "Software & QA Engineer" in prompt
        assert "[L1–L2] #perf Hot path — Keep allocation-free" in prompt
        assert "columns: name, ms" in prompt

        # Collision-safe: second export creates a sibling folder instead of overwriting
        res2 = export_workspace_bundle_v2(st, ws_id, out_root)
        assert res2.bundle_dir != res1.bundle_dir
        assert res1.bundle_dir.is_dir() and res2.bundle_dir.is_dir()
    finally:
        st.close()


def test_export_v2_includes_workflow_json_when_populated(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    doc = lib / "brief.pdf"
    doc.write_bytes(b"%PDF-1.4")

    st = DataStore(tmp_path / "exp_wf.sqlite", lib)
    try:
        ws_id = st.get_active_workspace_id()
        st.add_workspace_file(doc, workspace_id=ws_id)
        wf = st.get_or_create_default_workflow(ws_id, "Main Flow")
        n1 = st.add_workflow_node(wf["id"], node_kind="step", title="Ingest", step_kind="design")
        n2 = st.add_workflow_node(wf["id"], node_kind="step", title="Verify", step_kind="confirmed")
        st.add_workflow_edge(wf["id"], n1["id"], n2["id"], label="passes to")

        res = export_workspace_bundle_v2(st, ws_id, tmp_path / "exports")
        assert "workflow.json" in res.written_files
        assert res.workflow_nodes == 2
        assert res.workflow_edges == 1

        wf_json = json.loads((res.bundle_dir / "workflow.json").read_text(encoding="utf-8"))
        assert len(wf_json["nodes"]) == 2
        assert wf_json["edges"][0]["label"] == "passes to"

        prompt = (res.bundle_dir / "prompt.md").read_text(encoding="utf-8")
        assert "## Workflow (2 nodes, 1 edges)" in prompt
        assert "Ingest -> Verify (passes to)" in prompt
        # Workflow section precedes Items section
        assert prompt.index("## Workflow") < prompt.index("## Items")
    finally:
        st.close()
