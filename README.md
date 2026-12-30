<div align="center">
  <img src="app/assets/app_icon.svg" alt="" width="84" height="84" />
  <h1><img src="app/assets/Labelit-Wordmark.svg" alt="Labelit" width="194" /></h1>
  <p><strong>Offline-first Windows desktop workspace for labeling, annotating, mapping workflows, and exporting LLM-ready bundles.</strong></p>

  <p>
    <a href="https://github.com/niyaazshaikhh/Labelit/releases/latest"><img src="https://img.shields.io/github/v/release/niyaazshaikhh/Labelit?label=release&color=0078D4" alt="Latest Release" /></a>
    <a href="https://github.com/niyaazshaikhh/Labelit/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/niyaazshaikhh/Labelit/ci.yml?branch=main&label=CI" alt="CI Status" /></a>
    <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4" alt="Platform Windows" />
    <img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="Python 3.11+" />
    <img src="https://img.shields.io/badge/UI-PySide6%20%2F%20Qt6-41CD52" alt="PySide6 / Qt6" />
    <img src="https://img.shields.io/badge/mode-100%25%20offline-2EA043" alt="Offline First" />
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License" /></a>
  </p>

  <p>
    <a href="https://github.com/niyaazshaikhh/Labelit/releases/latest">Download EXE</a> ·
    <a href="#installation-clone--start">Quick Start</a> ·
    <a href="#screenshots">Screenshots</a> ·
    <a href="docs/USER_GUIDE.md">User Guide</a> ·
    <a href="docs/PRACTITIONER_GUIDE.md">Practitioner Guide</a> ·
    <a href="CONTRIBUTING.md">Contributing</a>
  </p>
</div>

> **Non-destructive by design:** Original user files are **never** modified, moved, renamed, or overwritten. All labels, screenshots, editor overlays, caches, and backups stay strictly inside your local app-data folder (`%LOCALAPPDATA%\Labelit\`).

---

## Screenshots

*(All screenshots use 100% synthetic demo assets and placeholder paths — zero personal data.)*

### Home Workspace — Dark Modern
![Labelit Home Workspace (Dark Modern)](docs/screenshots/01-home-dark.png)

### Home Workspace — Light Theme
![Labelit Home Workspace (Light Theme)](docs/screenshots/02-home-light.png)

### Visual Workflow Canvas
![Labelit Workflow Canvas](docs/screenshots/03-workflow-canvas.png)

### Non-Destructive Image & Screenshot Editor
![Labelit Image Editor](docs/screenshots/04-image-editor.png)

### Command Palette (`Ctrl+Shift+P`)
![Labelit Command Palette](docs/screenshots/05-command-palette.png)

---

## Highlights

- **Explorer & Browser:** Fast thumbnail/list file browser with async previews, subfolder search, marquee selection, drag-and-drop, and safe SMB/network-drive isolation.
- **Multi-Workspace Rail:** Create, rename (`F2`), duplicate, reorder, filter, and switch workspaces (`Alt+1..9`) with live status dots and counts.
- **Domain Packs (Per-Workspace):** 6 built-in portable JSON packs under `app/domains/` (*Graphic / Packaging*, *UI/UX & Product*, *Software / QA Bugs*, *Photography / Video*, *Research / Documents*, *General*) — switchable per workspace with **zero data loss**. Add custom packs in `%LOCALAPPDATA%\Labelit\domains\`.
- **Universal File Adapters:** Pluggable preview, thumbnail, icon, and LLM summary handlers (`app/services/file_adapters.py`) for Images, SVG, CorelDRAW (`.cdr`), Vector/CAD, PDF, Code/Text, CSV/Spreadsheets, and Audio/Video.
- **Visual Workflow Canvas:** Node-and-edge canvas to map file relationships, steps, rework loops, and notes — never executes or modifies real files.
- **Non-Destructive Image / Screenshot Editor:** Draw shapes, arrows, callouts, blur, crop, and import/paste overlay images on any screenshot or raster file without touching the original.
- **Keyboard-First Labeling:** One-click/hotkey macro presets (`Ctrl+1..9`), Review Mode auto-advance, rich `@link` mentions across files and workspaces, and editable custom fields (`Edit Label Panel`).
- **Structured LLM-Ready Export Pipeline (v2):** Token-efficient, sparse, collision-safe bundles (`manifest.json`, `prompt.md`, `labels.jsonl`, and `workflow.json` only when populated).

---

## Requirements

- **OS:** Windows 10 / 11 (64-bit)
- **Python:** 3.11 or newer (3.12 / 3.13 recommended) — make sure **"Add Python to PATH"** is checked during installation.
- **Internet:** Required **only once** during `install.ps1` to install PySide6 and Pillow; Labelit itself runs 100% offline.

---

## Installation (Clone & Start)

### Option A — Standalone Windows Executable (No Python Needed)

Download **`Labelit-v0.2.1-windows-x64.zip`** from [Releases](https://github.com/niyaazshaikhh/Labelit/releases), extract it anywhere, and double-click **`Labelit.exe`**.

To build the `.exe` yourself from source:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build_exe.ps1
```

This builds `dist\Labelit\Labelit.exe` and `dist\Labelit-v0.2.1-windows-x64.zip`.

### Option B — Clone & Start From Source (Recommended for Development)

### 1. Clone the repository

```powershell
git clone https://github.com/niyaazshaikhh/Labelit.git
cd Labelit
```

### 2. Run the one-command installer

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -CreateShortcut
```

What `install.ps1` does:
- Detects your installed Python 3.11+ interpreter.
- Creates a clean virtual environment at **`%LOCALAPPDATA%\Labelit\.venv`** (outside the Git repo so your clone stays clean).
- Installs dependencies from `requirements.txt` (`PySide6`, `Pillow`, `pytest`).
- Verifies imports and prints `Labelit v0.2.1 ready.`
- `-CreateShortcut` (optional) places a **Labelit** shortcut with the app icon on your Desktop.

### 3. Launch Labelit

Double-click **`run.bat`** (or the Desktop shortcut), **or** run from PowerShell:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1
```

To see console logs while troubleshooting:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -Console
```

### Manual Installation (Alternative)

```powershell
python -m venv "$env:LOCALAPPDATA\Labelit\.venv"
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m pip install -r requirements.txt
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m app.main
```

---

## Quick Usage Guide

1. **Choose your folders:** On first launch, open **Tools → Settings & Backups (`Ctrl+,`)** to pick your **Library Root** (default: `Documents`), **Backup Folder**, and **Export Folder**.
2. **Browse & curate:** Use the left **Explorer** tree and center file browser to navigate folders. Drag files (or paste screenshots with `Ctrl+V`) into the bottom **Workspaces** tray.
3. **Switch Domain Pack (optional):** In the right **Workspace Inspector**, open the **`…`** menu → **Domain Pack ▸** and pick the pack matching your project (*Graphic / Packaging*, *UI/UX & Product*, *Software / QA Bugs*, *Photography / Video*, *Research / Documents*, or *General*). All existing notes and labels are preserved.
4. **Label & link with `@`:**
   - Fill in the **Workspace Inspector** note/fields, or select any file in the browser to label it individually.
   - Type **`@`** inside any note to link active workspace items, other workspaces, or recent files. Hover to peek; click to jump.
   - Press **`Ctrl+1..9`** (outside text fields) to stamp quick label presets.
   - Customize fields and dropdown choices via **Customize Fields…** (`LabelEditorDialog`).
5. **Annotate images & screenshots:** Double-click any image or pasted screenshot in the workspace tray to open the non-destructive **Image Editor** (arrows, callouts, blur, crop, overlay images). Press `Esc` or click **Done** to return.
6. **Map a workflow:** Click the **Workflow** icon in the workspace header to arrange files, steps, groups, and labeled connections visually.
7. **Export an LLM-ready bundle:** Click **References** or **Resources** at the bottom of the Workspace Inspector (or use the Workflow **Export** button) to create a clean, collision-safe export folder containing structured Markdown/JSON files ready to drop into any AI assistant.

---

## Essential Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+Shift+P` | Command Palette |
| `Ctrl+P` | Quick Open (files & workspaces) |
| `Ctrl+F` | Search All Files (or active pane filter) |
| `Space` | Quick Preview selected file/item |
| `Alt+1` .. `Alt+9` | Switch workspace |
| `Ctrl+1` .. `Ctrl+9` | Apply Label Preset (outside text inputs) |
| `Ctrl+B` | Toggle left Explorer panel |
| `Ctrl+L` | Focus folder path bar |
| `Ctrl+S` | Save / Repeat Last Export |
| `Ctrl+,` | Settings & Backups |
| `Alt+Left` / `Alt+Right` / `Alt+Up` | Back / Forward / Up one folder |
| `F2` | Rename selected folder, file, or workspace |
| `F5` | Refresh current folder (Freehand tool in Editor) |
| `F11` | Toggle Full Screen |
| `Esc` | Close popup/filter or exit Editor/Workflow |

View or customize all shortcuts inside **Help → Keyboard Shortcuts** (supports App, Image Editor, and Workflow Canvas scopes).

---

## Local Data, Backups & Portability

All runtime data lives under **`%LOCALAPPDATA%\Labelit\`** (never inside the Git repo):

| Path | Purpose |
| --- | --- |
| `db\labelit.sqlite` | SQLite database (WAL mode, foreign keys ON, FTS5 full-text search) |
| `media\` | Pasted workspace screenshots and editor image overlays |
| `cache\thumbnails\` | Regenerable thumbnail cache |
| `domains\` | Optional custom user Domain Pack JSON files |
| `label_presets.json` | Optional custom `Ctrl+1..9` label presets |
| `config.json` | Theme, layout ratios, folder paths, and custom shortcuts |

- **Automatic backups on close:** SHA-256-verified snapshots keep the **latest 10 backups** plus **1 daily backup for 30 days** (configurable in **Tools → Settings & Backups**).
- **Portable relative paths:** Files inside your configured Library Root are stored with relative `/` paths so labels survive drive-letter changes or PC moves.

---

## Running Tests & Verification Gate

```powershell
# Run the Phases 2–10 verification gate (includes zero-Qt-warning check)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\verify_all.ps1

# Run any individual test file headless
$env:QT_QPA_PLATFORM = "offscreen"
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m pytest tests\test_export_v2_phase10.py -v
```

---

## Documentation (Users · Practitioners · Developers)

- **Users:** [Complete Usage & Troubleshooting Guidebook (`docs/USER_GUIDE.md`)](docs/USER_GUIDE.md)
- **Practitioners:** [Domain Workflows & AI-Ready Data Guide (`docs/PRACTITIONER_GUIDE.md`)](docs/PRACTITIONER_GUIDE.md)
- **Developers:** [Contributing Guide (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Contributor & AI Agent Guide (`AGENTS.md`)](AGENTS.md) · [Architecture Map (`ARCHITECTURE.md`)](ARCHITECTURE.md)
- **Project:** [Changelog](CHANGELOG.md) · [Security & Privacy](SECURITY.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [License](LICENSE)
- **Specs:** [Build Plan & Safeguards](docs/PLAN.md) · [`labels.jsonl` Schema](docs/LABELS_SCHEMA.md)

## Repository Layout

```text
Labelit/
├── app/
│   ├── assets/          # App icons & 85 bundled offline Lucide SVGs
│   ├── db/              # DataStore facade + 7 domain repository mixins + schema.sql
│   ├── domains/         # 6 built-in portable JSON Domain Packs
│   ├── services/        # Adapters, presets, backups, thumbnails, SMB helpers, export v2
│   └── ui/              # MainWindow, panes, editors, Workflow Canvas, ActionRegistry
├── docs/                # User Guide, Practitioner Guide, schemas & demo screenshots
├── scripts/             # Single-command verification gate (verify_all.ps1)
├── tests/               # Automated unit, sync, guardrail & regression tests
├── .github/             # CI workflow, issue forms & PR template
├── install.ps1          # One-command Windows installer
├── run.ps1 / run.bat    # Source launchers
├── Labelit.spec         # PyInstaller build spec
└── build_exe.ps1        # Standalone .exe & portable ZIP builder
```

---

## Troubleshooting

- **`powershell` says running scripts is disabled:** Always pass `-ExecutionPolicy Bypass` as shown above, or double-click `run.bat`.
- **Window fails to open:** Run `run.ps1 -Console` to view the exact error output, and check `%LOCALAPPDATA%\Labelit\` for any crash log.
- **PDF thumbnails don't appear:** Install the optional PDF renderer inside the venv: `& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m pip install PyMuPDF`.
- **Missing local labels after moving PCs:** Copy your existing `labelit.sqlite` backup into `%LOCALAPPDATA%\Labelit\db\labelit.sqlite` (or restore via **Tools → Settings & Backups**).

---

## Open-Source Libraries & Licences

| Library | Purpose | Licence |
| --- | --- | --- |
| Python 3.11+ | Runtime | PSF License 2.0 |
| PySide6 (Qt for Python) | Desktop UI, file explorer, SVG rendering, canvas | LGPLv3 |
| Pillow | Image validation & fallback thumbnail generation | MIT-CMU (HPND) |
| Lucide Icons (`app/assets/icons/lucide/`) | Bundled offline UI & editor SVG icons (85 SVGs) | ISC License |
| SQLite (stdlib `sqlite3`) | Local relational database, WAL & FTS5 | Public Domain |
| pytest | Automated test suite | MIT |
