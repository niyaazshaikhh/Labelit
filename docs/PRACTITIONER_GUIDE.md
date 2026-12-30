# Labelit — Practitioner Guide (Domain Workflows & AI-Ready Data)

A concise field guide for **designers, QA engineers, researchers, media editors, and data curators** who want consistent, reusable, token-efficient datasets out of Labelit.

For installation and basic navigation, see [USER_GUIDE.md](USER_GUIDE.md). For architecture and plugin development, see [../CONTRIBUTING.md](../CONTRIBUTING.md).

---

## 1. Pick or Author the Right Domain Pack

Start each workspace with the Domain Pack closest to your deliverable (**Workspace Inspector `…` → Domain Pack ▸**):

| Domain Pack | Best For | Pipeline Stages |
| --- | --- | --- |
| `graphic_packaging` | Print, labels, packaging, CDR/vector sets | `Unlabeled` → `In Progress` → `Done` |
| `ui_ux_product` | Screens, flows, critique, design systems | `Unlabeled` → `In Review` → `Approved` |
| `software_qa` | Bug repros, UI glitches, logs, regressions | `Open` → `Triaging` → `Resolved` |
| `photo_video` | Shoots, culling selects, color/edit review | `Raw` → `Editing` → `Final` |
| `research_docs` | Papers, specs, citations, synthesis | `Unread` → `Reading` → `Synthesized` |
| `general` | Any cross-functional file bundle | `Unlabeled` → `In Progress` → `Done` |

**Tip:** Create team-specific packs by placing JSON files in `%LOCALAPPDATA%\Labelit\domains\` (one pack per file). Fields, options, workflow steps, element tags, and prompt templates merge **non-destructively** — existing records are never wiped.

---

## 2. Standardize Tagging With Presets (`Ctrl+1..9`)

Configure recurring status + tag + field combinations in `%LOCALAPPDATA%\Labelit\label_presets.json` so reviews stay consistent across hundreds of files:

```json
[
  {"slot": 1, "name": "Needs Revision", "status": "in_progress", "tags": ["revise"], "fields": {"approval_status": "Changes asked"}},
  {"slot": 2, "name": "Approved Final", "status": "done", "tags": ["approved"], "fields": {"approval_status": "Approved"}},
  {"slot": 3, "name": "Reference Only", "status": "done", "tags": ["reference"], "fields": {}}
]
```

Combine presets with **Keyboard-First Review Mode** to stamp an item and jump straight to the next file automatically.

---

## 3. Write Notes That Both Humans & LLMs Read Cleanly

- Lead with the **decision or constraint** (e.g., *"Keep 3 mm safe margin around barcode"*), not fluff.
- Use **`@link`** mentions instead of pasted paths so references survive moves and renames.
- Anchor multi-format feedback precisely:
  - PDFs → `p.3` (`pdf_page`)
  - Code / text / logs → `L12–L28` (`text_span`)
  - Audio / video → `01:24–01:45` (`media_timestamp`)
- Use the **Image Editor** numbered pointers (`1`, `2`, `3`) when referencing visual regions.

---

## 4. Model Multi-File Processes in Workflow Canvas

- Use **Groups (`Ctrl+G`)** to cluster parallel assets or review rounds.
- Label **every edge** with a short verb or handoff (`specs`, `submit`, `rework`, `approved`).
- Keep empty canvases clean — Labelit automatically omits empty workflows from exports.

---

## 5. Produce Clean, Token-Efficient LLM Bundles

With **Export Pipeline v2** (`app/services/export_v2.py`):
- **`manifest.json`** gives exact counts and domain metadata.
- **`prompt.md`** opens with the Domain Pack role, puts **Workflow** first when populated, then lists concise item summaries and annotations.
- **`labels.jsonl`** emits one compact JSON line per item with empty keys stripped.
- **`workflow.json`** appears **only** when the workflow contains nodes.

**Quality habit:** Keep **Auto-backup on close** enabled in **Tools → Settings & Backups (`Ctrl+,`)** and verify snapshots periodically before major migrations.
