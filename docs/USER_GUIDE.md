# Labelit — Complete Usage & Troubleshooting Guidebook

Welcome to **Labelit** — an offline-first Windows desktop workspace for organizing, labeling, annotating, mapping workflows, and exporting clean, LLM-ready bundles from your files.

> **Safety guarantee:** Labelit **never modifies, moves, renames, or overwrites** your original files. All labels, pasted screenshots, editor overlays, caches, and backups live under `%LOCALAPPDATA%\Labelit\`.

---

## Table of Contents

1. [First-Time Setup](#1-first-time-setup)
2. [Workspace Tour](#2-workspace-tour)
3. [Everyday Workflow (Step by Step)](#3-everyday-workflow-step-by-step)
4. [Domain Packs (Customizing for Any Field)](#4-domain-packs-customizing-for-any-field)
5. [Supported File Types (Adapters)](#5-supported-file-types-adapters)
6. [Using `@link` Mentions & Notes](#6-using-link-mentions--notes)
7. [Quick Label Presets (`Ctrl+1..9`) & Review Mode](#7-quick-label-presets-ctrl19--review-mode)
8. [Image & Screenshot Editor](#8-image--screenshot-editor)
9. [Visual Workflow Canvas](#9-visual-workflow-canvas)
10. [Exporting LLM-Ready Bundles](#10-exporting-llm-ready-bundles)
11. [Keyboard Shortcuts Reference](#11-keyboard-shortcuts-reference)
12. [Backups, Restore & Moving PCs](#12-backups-restore--moving-pcs)
13. [Troubleshooting FAQ](#13-troubleshooting-faq)

---

## 1. First-Time Setup

1. Clone and install using `install.ps1`:
   ```powershell
   git clone https://github.com/niyaazshaikhh/Labelit.git
   cd Labelit
   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -CreateShortcut
   ```
2. Launch via **`run.bat`**, the Desktop shortcut, or `run.ps1`.
3. Open **Tools → Settings & Backups (`Ctrl+,`)** and set:
   - **Library Root** — your main working folder (files inside this folder are stored as portable relative paths).
   - **Backup Folder** — keep this outside your Library Root / Git repo (default: `%LOCALAPPDATA%\Labelit\backups`).
   - **Export Folder** — where exported bundles are saved (default: `%LOCALAPPDATA%\Labelit\exports`).
4. Pick **Dark Modern** or **Light** theme under **View → Theme**.

---

## 2. Workspace Tour

| Area | What it does |
| --- | --- |
| **Left Explorer Panel** | Browse Quick Access, drives, and folders (`Ctrl+B` toggles it). |
| **Center Browser** | View files as **List** or **Thumbnail Grid** with status dots, subfolder search, and drag-and-drop. |
| **Bottom Workspaces Tray** | Curate references (paths only — never duplicates disk files) and pasted screenshots across multiple workspaces. |
| **Right Workspace Inspector** | Title, rich `@link` note, status, Domain Pack metadata fields, style tags, **Workflow** button, and **References / Resources** export buttons. |
| **Top Menu & Corner Strip** | File, Edit, View, Go, Tools, Help menus plus quick toggles for Search, Command Palette, Workflow, Theme, and panels. |
| **Bottom Status Bar** | Live item count, selection count/size, active workspace count, and Workflow indicator. |

---

## 3. Everyday Workflow (Step by Step)

1. **Navigate** to any folder in the Explorer tree or press **`Ctrl+L`** to jump directly by path.
2. **Preview quickly** by pressing **`Space`** on any file (`Left`/`Right` step, `Home`/`End` jump, double-click toggles Fit ↔ `200%`, drag to pan when zoomed).
3. **Collect items** into a Workspace by dragging files into the bottom tray (or pressing **`Ctrl+V`** to paste screenshots). Removing a card from a workspace **never deletes the file on disk**.
4. **Create or switch workspaces:** click **`+`** in the Workspaces rail, press **`F2`** (or double-click) to rename, and press **`Alt+1..9`** to jump between workspaces.
5. **Label & annotate:** add notes, tags, metadata fields, or double-click any image/screenshot to open the non-destructive editor.
6. **Map relationships (optional):** click the **Workflow** icon to visually connect files, steps, and decisions.
7. **Export:** click **References** (lightweight brief + pointers) or **Resources** (full bundle with referenced copies).

---

## 4. Domain Packs (Customizing for Any Field)

Labelit adapts to any industry via **per-workspace Domain Packs** (JSON files in `app/domains/`):

- **Graphic / Packaging** *(default)* — Print layouts, covers, packaging, die-lines, and artwork sets.
- **UI/UX & Product** — Screens, flows, states, design reviews, and handoffs.
- **Software / QA Bugs** — Bug triage, severity, environment, reproduction notes, and logs.
- **Photography / Video** — Shoots, culling selects, aspect ratios, and color grading notes.
- **Research / Documents** — Papers, specs, evidence confidence, summaries, and citations.
- **General** — Clean, neutral fields for any project.

### Switching a Workspace's Domain Pack
1. Open the **`…`** menu in the top-right corner of the **Workspace Inspector**.
2. Choose **Domain Pack ▸** and select a pack.
3. Switching is **100% lossless** — all existing notes, tags, custom fields, and saved values are preserved.

### Adding Your Own Custom Domain Pack
Drop a `.json` file into **`%LOCALAPPDATA%\Labelit\domains\`** (e.g., `architecture.json`). Restart Labelit or reopen the **Domain Pack ▸** menu — it appears automatically!

```json
{
  "id": "architecture_cad",
  "name": "Architecture / CAD",
  "description": "Floor plans, elevations, revisions, and permit notes.",
  "icon": "layers",
  "status_pipeline": [
    {"key": "unlabeled", "label": "Draft", "color": "#8B8B8B"},
    {"key": "in_progress", "label": "Review", "color": "#CCA700"},
    {"key": "done", "label": "Issued", "color": "#73C991"}
  ],
  "default_fields": [
    {"field_key": "client_brand", "label": "Site / Building", "field_type": "short_text", "icon": "briefcase", "options": [], "is_advanced": false, "placeholder": "e.g. North Wing", "help_text": "Project site or building name."}
  ],
  "workflow_steps": [
    {"key": "concept", "label": "Concept"},
    {"key": "review", "label": "Review"},
    {"key": "issued", "label": "Issued"}
  ],
  "element_tags": ["plan", "elevation", "dimension", "revision"],
  "prompt_template": "Role: Architectural Review Assistant\nWorkspace: {workspace_name}\nReview drawings, annotations, and revisions precisely."
}
```

### Customizing Fields & Dropdowns Directly
Click **`…` → Customize Fields…** (or the sliders icon) to add, rename, reorder, hide, or delete fields and dropdown options with live usage counts.

---

## 5. Supported File Types (Adapters)

Labelit routes icons, thumbnails, previews, and LLM summaries through a single plugin registry (`app/services/file_adapters.py`):

| Category | Extensions | Capabilities |
| --- | --- | --- |
| **Images** | `.png`, `.jpg`, `.jpeg`, `.bmp`, `.gif`, `.webp`, `.tif`, `.tiff` | Async thumbnails, Quick Preview, Non-destructive Image Editor |
| **SVG Vector** | `.svg` | Crisp vector thumbnails, Quick Preview |
| **CorelDRAW** | `.cdr` | Embedded preview extraction, CorelDRAW launcher with default-app fallback |
| **Vector / CAD** | `.ai`, `.eps`, `.psd`, `.dxf` | Type icons, external launcher |
| **PDF Documents** | `.pdf` | Page count & thumbnail (when optional `PyMuPDF` is installed) |
| **Code / Text** | `.py`, `.js`, `.ts`, `.json`, `.md`, `.txt`, `.sql`, `.yaml`, `.toml`, `.html`, `.css`, `.log`, … | Bounded preview & LLM code summary |
| **Spreadsheets** | `.csv`, `.tsv`, `.xlsx`, `.xls` | Table row/header preview & LLM schema summary |
| **Audio / Video** | `.mp4`, `.mov`, `.mkv`, `.webm`, `.avi`, `.mp3`, `.wav`, `.flac`, `.m4a`, `.ogg` | Timestamp-note ready metadata |

---

## 6. Using `@link` Mentions & Notes

- Type **`@`** inside any note (or click the **`@ link`** button) to link:
  - Items in the active workspace (**In Workspace** / **Capture**)
  - Other workspaces (**Workspace**)
  - Recently tracked library files (**File**)
- Links are stored by stable internal IDs, so renaming or moving a file never breaks the link.
- **Hover** over a link to peek at a preview card; **click** to jump directly to that item.
- Broken links show an **amber wavy underline** with a warning tooltip.

---

## 7. Quick Label Presets (`Ctrl+1..9`) & Review Mode

- Press **`Ctrl+1` through `Ctrl+9`** (while focus is **not** inside a text box, editor, or workflow canvas) to stamp status, tags, and field overrides instantly on selected files (or the active workspace if nothing is selected).
- Default presets adapt automatically to your active Domain Pack (e.g., *Critical Bug / Regression / Verified Fixed* in **Software / QA Bugs**).
- Customize presets by editing **`%LOCALAPPDATA%\Labelit\label_presets.json`**.
- **Keyboard-First Review Mode** auto-advances selection to the next file immediately after applying a preset.

---

## 8. Image & Screenshot Editor

Double-click any raster image or pasted screenshot in the workspace tray to open the non-destructive editor:

- **Annotation tools:** Select (`Space`), Pan (`H`), Zoom (`Z` / `F2`–`F4`), Freehand (`F5`), Line (`L`), Arrow (`A`), Rectangle (`F6`), Ellipse (`F7`), Polygon (`Y`), Highlighter (`M`), Numbered Pointer (`N`), Callout (`K`), Text (`F8`), Measure (`D`), Blur (`B`), Crop (`C`).
- **Overlay images:** Import or paste extra images directly onto the canvas, move/resize them non-destructively.
- **Marks panel (right side):** Click lock/hide icons on any row, multi-select marks, reorder z-order, edit labels/notes, and undo/redo cleanly (`Ctrl+Z` / `Ctrl+Y` / `Ctrl+Shift+Z`).
- **Originals untouched:** All marks, crops, and overlays are saved in SQLite and `%LOCALAPPDATA%\Labelit\media\`.
- Press **`Esc`** or click **Done** to return cleanly to the main window.

---

## 9. Visual Workflow Canvas

Click the **Workflow** icon in the Workspace Inspector header to map a process visually:

- **Drag** files from the left **Workspace** or **Files** tabs onto the canvas (or paste with `Ctrl+V`).
- **Connect** nodes by dragging from an output port to an input port; double-click an edge to label it.
- **Organize** with **Groups (`Ctrl+G`)**, **Auto-Arrange (`Ctrl+Shift+L`)**, **Snap**, **Search (`Ctrl+F`)**, and **Minimap (`M`)**.
- **Offline-safe:** Mapped network/SMB drives are probed asynchronously so dead shares show an **Offline** badge instead of freezing the UI.
- **Export:** Empty workflows are omitted from exports; populated workflows appear first inside `prompt.md` and `workflow.json`.

---

## 10. Exporting LLM-Ready Bundles

Labelit creates **clean, non-overwriting export folders** tailored for AI assistants:

- **References export:** Lightweight `prompt.md` brief + metadata pointers (never duplicates bulky source files).
- **Resources export:** Full bundle copying only the referenced assets cleanly.
- **Export Pipeline v2 (`app/services/export_v2.py`):** Produces sparse, zero-fluff files:
  - `manifest.json` — counts, domain pack info, and file list
  - `prompt.md` — domain-tailored prompt brief (Workflow first when populated, then Items & Annotations)
  - `labels.jsonl` — one compact JSON line per item (empty fields omitted)
  - `workflow.json` — included **only** when the workflow has nodes

---

## 11. Keyboard Shortcuts Reference

### Global
| Keys | Action |
| --- | --- |
| `Ctrl+Shift+P` | Command Palette |
| `Ctrl+P` | Quick Open (Files & Workspaces) |
| `Ctrl+F` | Search All Files / Filter active pane |
| `Space` | Quick Preview |
| `Alt+1..9` | Switch Workspace |
| `Ctrl+1..9` | Apply Label Preset |
| `Ctrl+B` | Toggle Left Explorer Panel |
| `Ctrl+L` | Focus Folder Path Bar |
| `Ctrl+S` | Save / Repeat Last Export |
| `Ctrl+,` | Settings & Backups |
| `Alt+Left` / `Alt+Right` / `Alt+Up` | Back / Forward / Up One Folder |
| `F2` | Rename |
| `F5` | Refresh Folder |
| `F11` | Full Screen |
| `Esc` | Dismiss popup/filter or exit Editor/Workflow |

### Workflow Canvas
`V` Select · `H` Pan · `F` Fit View · `M` Minimap · `Ctrl+Shift+L` Auto-Arrange · `Ctrl+G` Group · `Ctrl+F` Search · `Ctrl+D` Duplicate · `Ctrl+Z`/`Ctrl+Y` Undo/Redo

### Rebinding Shortcuts
Open **Help → Keyboard Shortcuts** to search, rebind, check conflicts, or reset shortcuts per scope.

---

## 12. Backups, Restore & Moving PCs

- **Where live data lives:** `%LOCALAPPDATA%\Labelit\` (`db\labelit.sqlite`, `media\`, `cache\`, `config.json`, `domains\`, `label_presets.json`).
- **Auto-backup on close:** Dated, SHA-256-verified snapshots keep the **latest 10 backups** plus **1 daily backup for 30 days**.
- **Verify or restore:** Open **Tools → Settings & Backups (`Ctrl+,`)**, select a snapshot, and click **Verify** or **Restore**.
- **Moving to a new Windows PC:**
  1. Clone Labelit and run `install.ps1`.
  2. Copy your latest backup folder (or `%LOCALAPPDATA%\Labelit\`).
  3. Restore via **Tools → Settings & Backups** and update **Library Root** if your drive letter changed — relative paths reconnect automatically!

---

## 13. Troubleshooting FAQ

### PowerShell blocks `install.ps1` or `run.ps1` ("running scripts is disabled")
Use `-ExecutionPolicy Bypass`:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```
Or simply double-click **`run.bat`**.

### App closes immediately or fails to open
Launch in console mode to see the exact Python traceback:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -Console
```
Also check `%LOCALAPPDATA%\Labelit\` for any crash log file.

### "Python 3.11+ was not found on PATH"
Install Python 3.12 or 3.13 from https://www.python.org/downloads/ and make sure to check **"Add Python to PATH"** during setup. Then re-run `install.ps1`.

### PDF thumbnails or page counts don't appear
Install the optional `PyMuPDF` package inside Labelit's virtual environment:
```powershell
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m pip install PyMuPDF
```

### Mapped network / SMB drive shows "Offline" or feels slow
Labelit intentionally avoids blocking the UI thread when a network share is sleeping or unreachable. Check that Windows File Explorer can open the share, then click **Retry** / **Refresh (`F5`)**.

### Panels look collapsed or squished
Press **`Alt+Home`** or click **View → Home Layout (Show All Panels)** (or **View → Reset Layout**). Your folders, workspaces, and labels are never affected.

### Database error on startup
Labelit **never overwrites** a damaged database. Use the buttons in the recovery dialog (**Open Backup Folder** / **Open Data Folder**) to inspect the error log and restore the newest verified snapshot.

### Running the automated verification suite
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\verify_all.ps1
```
The gate validates database performance & indexes, event-bus sync, startup lazy-import budgets, Domain Packs, FileTypeAdapters, presets, Dark/Light theme parity, QSS cleanliness, **zero Qt runtime warnings**, and Export Pipeline v2.
