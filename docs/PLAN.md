# Labelit — Build Plan

> Personal, fully offline Windows desktop app for labeling, linking, and annotating design files (`.cdr` and supporting formats) and exporting structured training data bundles.

## Standing Rules

### Git
- Commit on `main` after each working feature or fix, once tests pass, with a clear message. Do not wait for the whole phase.
- Tag each approved phase (for example `phase-1`, `phase-2`).
- Never commit client files, the database, backups, or other personal data.
- Do not push to any remote without asking the owner first.

### UI / UX
- **Default theme: VS Code Dark Modern**
  - Main / workspace background: `#1F1F1F`
  - Side panels & chrome: `#181818`
  - Borders & splitters: `#2B2B2B`
  - Text: `#CCCCCC` (headings `#FFFFFF`, muted `#8B8B8B`)
  - Blue accent `#0078D4` **only** for the main action (`Save Prompt`) and focus borders
  - Selected rows/items: `#04395E`
  - Light and Follow system stay available in Settings / View menu.
- **Simple main screen with persistent resizable Workspace:**
  - Left: **Folders** (+ Library Home, clear `← Back` / `→ Forward` navigation)
  - Middle top: **Files** — Windows File Explorer-style single-row top bar (**updated 2026-12-28**, replacing the earlier request to remove Back/Forward/Up/Refresh): `Back`, `Forward`, `Up`, `Refresh` icons (greyed out when unavailable), wide address bar (PC icon, clickable `>` breadcrumbs, collapses start to `…` on narrow widths, click empty space to edit path — no pencil), **`Search <folder name>`** recursive background search box (cancelable, `Esc` clears), plus `Sort`, `List`, and `Thumbnails` icons.
  - Middle bottom (separated by a resizable horizontal splitter): **Workspace**
    - Drag & drop files from inside the app OR from Windows Explorer (paths only — never copies design files)
    - Paste screenshots with `Ctrl+V` (each screenshot gets its own note; leaves room for drawing/annotation tools in Phase 3)
    - Click any file or screenshot in the Workspace to label it on the right
    - Typing `@` in a note lists **Workspace items first**
    - Remove an item without deleting the real file
    - Persisted in SQLite so the Workspace stays saved across restarts
  - **Right panel belongs to the current Workspace (updated 2026-12-28):** Shows **one** workspace title, **one** workspace note (with `@` mentions of items in this workspace), and **one** set of label fields (customizable via `Edit > Edit Label Panel…`), plus the single blue `Save Prompt` button. Clicking a file or screenshot does **not** change the right panel; only switching workspace does.
  - **Per-item notes stay separate and optional:** Right-click any Workspace card → **Edit Item Note & Labels…** to edit that file or screenshot's own note/labels without deleting or merging existing item notes or screenshot marks. Cards that have a note show a small note icon.
  - **Save Prompt order:** Writes the **Workspace note & labels first**, then each item (jobs, files, screenshots) with its own note and marks.
  - Top bar: **one** `Save Prompt` button (no duplicate button), `← Back to Files`, `More` menu (`Jobs`, `Links`, `Search`, `Tags`, `Command List Ctrl+K`, `Guide`, `Element Types`, `Settings & Backups`)
- **Export buttons (updated 2026-12-28):** Replaced the single `Save Prompt` button with **`Export with References`** and **`Export with Resources`** in the right panel and `File` menu (`Ctrl+S` repeats the last used mode). Each opens the export window pre-set to that mode (no mode radio shown) with name, remembered save location + **Browse…**, `report.pdf` and `labels.jsonl` tick boxes, size summary, progress, and **Cancel**.
- **Automatic Workspace status icons (updated 2026-12-28):** Adding a file or screenshot to a Workspace marks it **`In progress`** (never downgrading items already **`Done`**). After a successful, verified export, exported files and screenshots become **`Done`** and stay `Done` across restarts, workspace switches, and re-adds. Cancelled or failed exports never mark anything `Done`.
- **VS Code scrollbars (updated 2026-12-28):** Plain dark track with a clearly visible solid handle that brightens on hover, no dotted pattern or arrows, across the entire app (matching Light mode palette too).
  1. **Export with References:** saves a new non-overwriting folder `<save_dir>/<date>_<name>/` containing `prompt.md` with original file paths + `images/` for clean and marked screenshots. No design files are copied.
  2. **Export with Resources:** also copies every file the prompt uses (Workspace files, `@`-referenced files, and annotated image sources) into `resources/`. `prompt.md` points **only** to those relative copies (`resources/...`, `images/...`) with **no original paths**, so the whole folder can be moved anywhere. Shows total size first, copies with progress + **Cancel**, keeps duplicate filenames separate (`name.cdr`, `name_2.cdr`), verifies every copy (size + SHA-256), and reports any missing files.
  - Both modes never modify originals, never overwrite earlier output, and saved output must **never** be committed to Git wherever it is saved.
  - Only non-empty user-entered fields are included, grouped by job/file/step.
- **Back & Forward navigation:**
  - **Mouse side buttons** (`BackButton` / `ForwardButton`) and **`Alt + Left` / `Alt + Right`**: fully reliable across the app.
  - **Two-finger trackpad swipe:** Best-effort heuristic only (Windows Precision Touchpads report horizontal swipes to Qt as standard `QWheelEvent` scroll events, not distinct gesture events). Disabled whenever focused in a text box, drawing on a screenshot, or over a horizontally scrollable area; kept optional in Settings so it never hijacks sideways scrolling.
- A beginner should be able to use the app without help, while an advanced user still has every powerful tool.
- Provide tooltips with keyboard shortcuts, a searchable command list (`Ctrl+K`), a short first-run guide, undo, and helpful messages on empty screens.
- Use plain words, and remember layout (splitter/window sizes) and view settings.
- **Compact icon-first UI (standing rule added 2026-12-28):**
  - Save space everywhere: use clear bundled Lucide icons for buttons, and tighten padding, gaps, and large help texts.
  - On Workspace cards, replace `"Remove"` text with a small `x` icon button, and allow **undoing** any item removal (inline Undo banner + menu action).
  - Every icon shows its **name and keyboard shortcut** when hovered for about **1 second** (`~1000 ms` wake-up delay), **including greyed-out (disabled) icons**.
  - **Keep clear text** on `Save Prompt`, menu items, and confirmation buttons (`Yes`/`No`, `Done`, `Move Label Here`, etc.) so important actions stay unambiguous.
  - **App icon:** present 3 original options (folded ribbon or bookmark; bold, simple, colourful, readable at small sizes, inspired by the polish of ChatGPT/Claude/CorelDRAW without copying shapes/logos) before applying one to the title bar, Windows taskbar (with explicit AppUserModelID so Python's icon never shows), and desktop shortcut.
- **Let icons and visuals talk first (standing rule added 2026-12-28 — applies to every screen):**
  1. Where an icon, thumbnail, colour, or shape says it clearly, use that instead of words (status as a coloured shaped dot, production step as a compact badge, `"path only"`, `"pasted image"`, `"has note"`, `"linked"`, and mark counts as small icons).
  2. Remove repeated headings, long hints, and extra text. Empty areas show a clean icon/picture plus a few words.
  3. Keep short plain text for `Save Prompt`, menus, delete confirmations, warnings, and field names/values where an icon could be misread.
  4. Every icon has a tooltip with its name and shortcut (including disabled icons). **Never rely on colour alone** — always pair colour with a distinct shape or icon plus tooltip.
  5. Use **one consistent icon per meaning** across the entire app (centralized icon map / legend).
- **VS Code & CorelDRAW 2022 familiarity (standing rule added 2026-12-28):**
  - App-wide, follow VS Code conventions: `Ctrl+Shift+P` Command Palette, `Ctrl+P` Quick Open (files & workspaces), `Ctrl+B` toggle left panel, `Ctrl+,` Settings, and a slim status bar.
  - In the screenshot editor, follow CorelDRAW 2022's default shortcuts and tool arrangement: **tools on the left** (vertical toolbox), **options for the selected tool on top** (property bar), **marks and properties on the right** (docker panel).
  - Make shortcuts **editable**, with search, conflict warnings, and reset to defaults.
  - Keep layout flexible: resizable and hideable panels, remembered layout, and `Reset Layout`.
  - Keep it simple: no duplicate controls, common actions first.
- **Owner decisions recorded 2026-12-28:**
  - Current build tagged as `checkpoint-2026-12-28`; tag `phase-2` and `phase-3` only after owner tests and approves them.
  - Old CDR dry run folder: `D:\Projects\sample-copies` (3–5 copies, run locally before Phase 5; never load contents into agent context).
  - When CorelDRAW is already open: **skip, queue for later, and tell the user clearly** — never touch the user's session.
  - Keep both **Workspaces** and **Jobs**; add **"Open Job in Workspace"**.
  - Build **Phase 4** (`report.pdf` + `labels.jsonl` + verification) **before Phase 5** (CDR page/object indexing).
- **Smooth animations (standing rule added 2026-12-28 — never slow the user down):**
  - Keep animations quick: **~100–200 ms**, **never more than 250 ms**.
  - **Never block clicks or typing**; any new action immediately interrupts the running animation.
  - **No animation while drawing, zooming, typing, or resizing dividers/windows by hand.**
  - **Don't animate hundreds of file thumbnails at once**; keep mapped network drives and large folders instant and smooth (zero per-item animation on the Explorer file list/grid).
  - **Settings:** `Follow Windows` (**default**, reads Windows `SPI_GETCLIENTAREAANIMATION`), `On`, `Reduced` (short fade-only), or `Off`.
  - **No bouncing, flashing, or looping decoration** — use calm `OutCubic` / `OutQuad` easing only.
  - Scope:
    - Batch 1: panels & `More fields` opening/closing, Workspace sidebar expand/collapse, Workspace cards added/removed/dragged/drop targets.
    - Batch 2: home ↔ editor switch, hover/selection & Save success tick, thumbnail loading placeholders, Large preview opening/closing.
  - Keep the **desktop shortcut** until Phase 6 packaging.
  - Keep **Git local** — do not push.

---

## Hard Rules

1. **Never modify, move, rename, or re-save an original file.** All labels, links, notes, and annotations live in the app's own SQLite database.
2. **Fully offline.** No cloud services, uploads, or telemetry. Client artwork stays on this PC.
3. **Synthetic/sample test data only** during development. Do not load client artwork previews or text into agent context.
4. **Keep database, media, caches, backups, compiled helpers, and all saved prompt/bundle output (including `output/` and any Resources export saved elsewhere) out of Git.** Never commit saved output to Git, wherever it is saved.
5. **Single `main` branch.** Commit at the end of each approved phase.

---

## Phase 0 Findings (Verified 2026-12-28)

- **Repository state:** `Labelit/` is a standalone Git repo on `main`.
- **Environment:**
  - CorelDRAW Graphics Suite 2022 (`24.1.360`, ProgID `CorelDRAW.Application.24`)
  - 64-bit .NET Framework compiler `csc.exe` (`v4.0.30319`) and `Corel.Interop.VGCore.dll` PIA
  - Python `3.15.3` and `3.14` installed globally (no GUI packages yet), plus `uv`
  - `powershell.exe` 5.1 (`pwsh` not on `PATH`)
- **Storage note:** Live SQLite databases (especially WAL mode) must stay on a **local fixed drive** (`%LOCALAPPDATA%\Labelit\`) to prevent locking/corruption.
- **CorelDRAW read-only proof:** `docs/phase0_proof/Phase0CorelProof.cs` created a 2-page synthetic `.cdr`, reopened it via `OpenDocumentAsCopy`, extracted page/layer/object data and PNG previews (`900x500`), verified `StaticID` stability across two opens (`6, 5, 4, 12`), confirmed SHA-256 and UTC mtime unchanged (`841 ms` read time), and exited with zero lingering `CorelDRW` processes.
- **CDR container finding:** CorelDRAW 2022 `.cdr` files are ZIP containers holding `previews/thumbnail.png`, `previews/page1.png`, `previews/page2.png`, `META-INF/textinfo.xml`, `META-INF/metadata.xml`, and `color/docPalette.xml`.

---

## Stack Decisions

- **Desktop app:** Python + **PySide6 (Qt)** + **SQLite (WAL mode)** — pinned to Python 3.12 or 3.13 via `uv` inside `.venv/` if `PySide6` wheels are unavailable for 3.14/3.15.
- **CorelDRAW 2022 automation (Phase 5):** Small compiled **C# VGCore helper** (`corel_worker.exe`), built locally with `csc.exe` against `Corel.Interop.VGCore.dll`, instead of `pywin32`. Gives strongly typed COM access, exact `HRESULT` error codes, zero Python COM wheel issues, and clean out-of-process crash isolation.
- **CDR explorer thumbnails:** Pure-Python **file-header detection** (`PK\x03\x04` ZIP vs `RIFF...CDR` vs unknown). Never infer format from file year — ZIP-based `.cdr` dates back to ~X4 (2008). Probe multiple known thumbnail locations across versions; fall back to a clean CDR icon if absent.
- **PDF & images:** `Pillow`, `reportlab` (PDF export in Phase 4), optional `pypdfium2` (PDF preview in Phase 6).

---

## Storage & Backup Architecture

- **Live local storage** (`%LOCALAPPDATA%\Labelit\`):
  - `db/labelit.sqlite` (SQLite WAL, foreign keys ON)
  - `media/` (immutable copies of pasted/imported screenshots)
  - `cache/thumbnails/` (regenerable disk thumbnail cache)
  - `cache/previews/` (Phase 5 rendered Corel page previews)
  - `config.json` (library root, backup folder, retention count, UI state)
- **Portable file paths:** Stored **relative to a configurable library root** (default `D:\Projects`) using POSIX slashes, plus `path_kind` (`library_relative` or `external_absolute`). Changing drive letter or moving to a new PC only requires updating the library root setting.
- **Automatic backup on app close:** Copies both the SQLite database (via consistent SQLite `backup()` API snapshot) **and** the `media/` folder into a dated directory **outside** the Git project folder (default `D:\Labelit-Backups`). Keeps the **latest 10 backups**, plus **1 backup per day for 30 days**, verifying each new backup before pruning older ones. Restore is available from the UI and verified by automated tests.

---

## Database Schema Overview

- `app_meta`: schema version, library root, backup timestamps, crash-recovery marker
- `files`: `id` (UUID PK), `path_kind`, `rel_path`, `abs_path_fallback`, `name`, `ext`, `size_bytes`, `mtime_ns`, `sha256`, `cdr_format`, `status` (`unlabeled|in_progress|done`), `missing`, `last_seen_at`, `created_at`, `updated_at`
- `file_labels`: `file_id` (PK/FK), `client_brand`, `product`, `design_type`, `production_type`, `approval_status`, `style_tags_raw`, `note`, `custom_fields_json`, `updated_at`
- `element_types`: `id`, `name` (UNIQUE NOCASE), `sort_order`, `is_active`, `created_at` — seeded with editable defaults: `logo`, `brand name`, `price`, `size`, `barcode`, `body text`, `safe margin`, `emboss area`, `foil area`
- `tags` / `file_tags`: reusable normalized tags with autocomplete (Phase 2)
- `groups` / `group_items`: named groups of files, pages, objects, or screenshots (Phase 2)
- `links`: typed relationships (`same_job`, `same_brand_set`, `revision_of`, `dai_punch_sheet_of`, `approved_version_of`, `inspired_by`, `custom`) (Phase 2)
- `cdr_indexes`: `file_id` (PK/FK), `indexed_sha256`, `indexed_at`, `corel_version`, `page_count`, `status`, `error_log` (Phase 5)
- `cdr_pages`: `id`, `file_id`, `page_index`, `name`, `width_mm`, `height_mm`, `left_mm`, `bottom_mm`, `preview_relpath`, `label`, `note`, `status`, `review_flag` (Phase 5)
- `cdr_layers`: `id`, `page_id`, `order_index`, `name`, `visible`, `printable`, `editable` (Phase 5)
- `cdr_objects`: `id`, `file_id`, `page_id`, `layer_id`, `parent_object_id`, `static_id`, `name`, `shape_type`, `element_type`, `order_index`, `bbox_mm_json`, `rotation_deg`, `fill_json`, `outline_json`, `text_preview`, `font_name`, `font_size_pt`, `label`, `note`, `review_flag` (`ok|needs_review|missing_after_reindex`) (Phase 5)
- `screenshots`: `id`, `file_id`, `page_id`, `title`, `source_kind`, `image_relpath`, `sha256`, `width_px`, `height_px`, `note`, `created_at`, `updated_at` (Phase 3)
- `annotations`: `id`, `screenshot_id`, `kind`, `element_type`, `geometry_json`, `style_json`, `number_index`, `label`, `note`, `z_order`, `updated_at` (Phase 3)
- `index_jobs`: batch indexing run logs, PID tracking, per-file pass/fail/timing/error codes (Phase 5)
- `search_fts`: FTS5 virtual table for notes, labels, tags, filenames, and element types (Phase 2)

See [LABELS_SCHEMA.md](LABELS_SCHEMA.md) for the draft `labels.jsonl` export contract and synthetic example.

---

## Screen Layout

- **Top toolbar:** Back / Forward / Up, clickable/editable path breadcrumbs, search, status/type filter, List/Grid toggle, Open in CorelDRAW, Open in Default App, Settings/Backups, Element Types.
- **Left pane (updated 2026-12-28):** Shows Desktop, Downloads, user folders, live Windows pinned Quick Access folders, **This PC** (drives/devices only), **Network**, and **Linux** (if WSL is installed). **Home** and **Gallery** are removed from the Explorer panel (replaces the earlier request to match File Explorer for those two items); the top-bar **Home** button (`Alt+Home`) stays to return to the main layout. Any saved `last_folder` or history entry pointing to Home/Gallery falls back cleanly to a valid folder.
- **Center pane:** File Explorer (List & Thumbnail Grid views); later phases add Preview/Object Hit-Test and Annotation Canvas tabs.
- **Right inspector:** Autosaving file status, structured fields (`client_brand`, `product`, `design_type`, `production_type`, `approval_status`, `style_tags`), free note, and quick actions; later phases add Links and Pages/Objects tabs.
- **Status bar:** Item count, selection count, autosave timestamp, backup status, `Offline` badge.

---

## Phase 5 Specific Safeguards (Required)

1. **PID-specific timeout termination:** Killing `corel_worker.exe` alone may leave its spawned `CorelDRW.exe` running. Record the exact child `CorelDRW.exe` process ID emitted by the worker on startup (only if `preexisting == false`). On timeout or cancel, terminate **only that recorded PID** (after verifying it is still a `CorelDRW.exe` instance we spawned).
2. **Respect pre-existing CorelDRAW sessions:** Explicitly test launching the indexer while CorelDRAW 2022 is already open with a document. Verify the worker refuses to close, alter, or take over the user's session (either cleanly opens a separate idle hidden instance if supported, or reports `corel_busy` and leaves the user's session untouched).
3. **Whole-file hash change invalidation:** If a file's SHA-256 changes on re-index, mark **all** of its `cdr_pages` and `cdr_objects` labels as `needs_review` — **even if `StaticID` values still match** — because pages can be reordered or artwork changed around the same IDs. Never silently drop or reattach labels.
4. **Old-file dry run first (2019 copies):** Before building full Phase 5 UI/indexing, test `corel_worker.exe` locally on **copies** of a few old (2019) files chosen by the owner. Report **only** pass/fail, timings, and COM/error codes — **never** load previews or text from those files into agent context.

---

- **Phase 4 implemented (2026-12-28 — awaiting owner approval):**
  - Extended the existing **Save Prompt** dialog (no new button) with `[x] report.pdf` and `[x] labels.jsonl` checkboxes (both ON by default).
  - `report.pdf` is generated 100% offline via PySide6 `QPdfWriter` + `QTextDocument` (zero extra dependencies): workspace note & labels first, then jobs/files with previews, paths, custom fields, notes, and clean/marked screenshots with numbered legends.
  - `labels.jsonl` follows updated [LABELS_SCHEMA.md](LABELS_SCHEMA.md) v0.2 (`bundle_meta`, `workspace`, `job`, `file`, `screenshot`, `annotation`, `link` including `note_mention` edges and `custom_fields`).
  - **Resources mode** uses strictly **relative paths only** across all three outputs (`prompt.md`, `report.pdf`, `labels.jsonl`), keeping duplicate filenames separate so the entire folder can be moved anywhere.
  - Post-write verification checks every expected file, PDF header, JSONL validity, clean/marked images, copied resource sizes & SHA-256 hashes, and asserts zero leaked absolute source paths in Resources mode. Never overwrites earlier folders.
## Later Enhancements (Recorded 2026-12-28)

- **Deduplicated backup media (Phase 3+):** Do **not** copy the same unchanged image/screenshot into every dated backup. Move to a shared content-addressed media pool (or SHA-256 hardlinks/dedup manifest) so repeated daily backups stay small as screenshots accumulate.
- **Safe `element_type` deletion (Phase 3/5):** Do **not** delete an `element_type` that is currently referenced by any `cdr_objects` or `annotations` row without warning the user first — display the exact usage count and require explicit confirmation (or let the user reassign/cancel).

---

## Current Project Status (Updated 2026-12-29)

> **Latest full test suite (all 47 test files, including Workflow Canvas Phase 10):** **120 / 120 passed, exit code `0`** (Batch 1: 46 passed, Batch 2: 39 passed, Batch 3: 35 passed).

Status definitions:
- **Done:** Built and verified with automated tests (and real-window checks where noted).
- **Partly done:** Core parts built, with specific items still pending (listed explicitly).
- **Not tested:** Built, waiting for hardware/real-file testing (no claim of full pass yet).
- **Not started:** Not implemented yet.

### Main App Phases & Features

| Area / Feature | Status | Notes |
| --- | :---: | --- |
| **Phase 0:** Repo check, CorelDRAW 2022 read-only proof, architecture, schema & plan | **Done** | Proof verified on synthetic `.cdr` (`docs/phase0_proof/`); SHA-256 unchanged. |
| **Phase 1:** App shell, File Explorer (tree, breadcrumbs, back/fwd/up/refresh, search, sort, list/thumbs), header-based CDR thumbnails, relative paths, labels/notes autosave, editable `element_types`, auto-backup on close (`10 + 30d` outside Git), restore, moved-file hash recovery | **Done** | Live DB stays local (`%LOCALAPPDATA%\Labelit\`); backups go to `D:\Labelit-Backups`. |
| **Phase 2:** Themes (Dark Modern default / Light / Follow system), Jobs & Groups across folders with steps & job notes, multi-select apply-to-all, reusable tags & chips, typed links, `@` references surviving rename, global FTS5 search & filters | **Done** | Awaiting owner approval to apply `phase-2` tag. |
| **Multi-Workspaces & Main Screen:** Collapsed-by-default workspace sidebar with initials strip, create/rename/duplicate/delete + undo, vertical card wrap, right panel scoped to active workspace, optional per-item notes, copy/cut/paste/drop paths only, Explorer top bar, native Windows icons & hidden-items toggle, Explorer nav pane (Home/Gallery removed) | **Done** | Live Explorer Quick Access pin/unpin sync is listed under *Not tested*. |
| **UI/UX, Chrome & Stability:** Native menu bar, bundled Lucide icons (offline + license), Icons First, VS Code scrollbars, shared dialog style (`dialog_base.py`), Home layout recovery (`Alt+Home`), dynamic CorelDRAW-style title bar, Animations (`Follow Windows` default), context-aware Zoom (`Ctrl++/-/0`), VS Code & CorelDRAW editable shortcuts, `AppEventBus` sync, offscreen clipboard & clean shutdown fix | **Done** | `closeEvent()` stops timers/pools cleanly before closing SQLite. |
| **Customizable Label Panel (`Edit > Edit Label Panel…`):** Add/rename/reorder/hide/delete custom fields (all types), dropdowns with remembered values, plain examples & tooltips, safe delete warnings, search/export/backup integration, Reset to default | **Done** | Inline right-panel "Customize" pencil mode mockup awaits owner sign-off (not started separately). |
| **Phase 3:** Screenshot paste (`Ctrl+V`), external image import, full editable annotation editor inside app window (no fullscreen), shapes/arrows/callout/measure/blur/crop, sequential 1–2–3 numbering, fill/opacity/line styles, undo/redo, lock/hide/reorder/align/group, `element_type` per mark, clean + marked images preserved | **Done** | Awaiting owner approval to apply `phase-3` tag. |
| **Phase 4:** Save/Export bundles (**Export with References** & **Export with Resources**): `prompt.md`, `report.pdf` (offline `QPdfWriter`, multi-page safe), `labels.jsonl` (Schema v0.2), `images/`, portable `resources/` with strictly relative paths & zero leaked originals, post-write SHA-256 verification, never overwrites, automatic `Done` tracking tied to existing exports | **Done** | Awaiting owner approval to apply `phase-4` tag. |
| **Previews (Part 2):** Resizable preview height, double-click & press-and-hold Large Preview overlay, background CorelDRAW preview cache helper | **Partly done** | UI overlay and cache key/safety check work; live CorelDRAW 2022 render against real old `.cdr` files is **Not tested** (see below). |
| **Phase 5 — Old-file (2019) CorelDRAW dry run:** Test `corel_worker.exe` locally on 3–5 copies in `D:\Projects\sample-copies` (pass/fail, timings, error codes only) | **Not started** | Waiting for `D:\Projects\sample-copies` folder (does not exist yet). |
| **Phase 5 — CDR Page, Layer & Object Indexing & Labeling:** Compiled C# `corel_worker.exe` with PID-specific timeout kill, skip-if-CorelDRAW-open rule, background indexing of pages/layers/objects/IDs/colours/fonts, click-on-preview / object-tree labeling, whole-file hash change `needs_review` invalidation, failure log & cancel | **Not started** | Safeguards and schema are planned above; no indexing worker or object-labeling UI built yet. |
| **Phase 6 — Extra Previews (`pypdfium2`) & Double-Click Windows Packaging:** PDF/AI/EPS/PSD/TIFF richer previews, final polish, and packaged double-click Windows app (replacing the dev `.venv` desktop shortcut) | **Not started** | `scripts/create_desktop_shortcut.ps1` exists for launching during development; no PyInstaller/executable bundle yet. |
| **Later Enhancements:** Content-addressed backup media deduplication & safe `element_type` delete warning | **Done** | Media files are stored once by hash in backup pool; `Edit Label Panel` warns before deleting in-use types/choices. |

### Workflow Canvas (10 Phases — Mapping Only, Never Executes)

| Phase | Scope | Status |
| :---: | --- | :---: |
| 1 | Canvas shell, dot grid, pan/zoom/Fit, autosave, dynamic title bar | **Done** |
| 2 | Synced file nodes (Workspace, Files, Explorer drag/drop, paste, paths only) | **Done** |
| 3 | Curved directional Bézier arrows, branch/join, reconnect handles, undo | **Done** |
| 4 | Inline edge labels, recent/common suggestions, notes, collision avoidance | **Done** |
| 5 | Step nodes (Design, Approval, Dai, Punch, Sheet, Custom), sticky notes, file attach, rework loops | **Done** |
| 6 | Multi-select (box/Ctrl/Ctrl+A), move/copy/paste/duplicate, full undo/redo, align/distribute/snap, named groups | **Done** |
| 7 | Hideable minimap (`M`), search (`Ctrl+F`), left-to-right auto-arrange (`Ctrl+Shift+L`), right-click menus, editable shortcuts | **Done** |
| 8 | One unified Details panel (reusing `InspectorPane`), `@` canvas jump links, synced status & progress pill, missing/renamed/moved badges & confirmed relink | **Done** |
| 9 | Reusable templates (no files), multiple workflows per workspace, confirm + undo delete, bidirectional Job links, safe legacy DB migration | **Done** |
| 10 | Export (`workflow.png`, tiled A3 vector `workflow.pdf`, process-ordered `prompt.md` & `labels.jsonl`), References/Resources modes (zero leaked paths), verify, non-overwrite, 305-item speed optimization | **Done** |

### Not Tested / Needs Owner Hardware or Real Files
- **Real CorelDRAW 2022 indexing & preview rendering on old (2019) `.cdr` copies:** `D:\Projects\sample-copies` does not exist yet.
- **Physical two-finger trackpad swipe navigation:** Heuristic is guarded against horizontal scrolling/typing/drawing, but needs testing on your actual laptop trackpad.
- **Live Explorer Quick Access pin/unpin sync:** Automated tree tests pass; live sync after pinning/unpinning a folder in Windows File Explorer has not been re-tested manually.
- **Real OS drag-and-drop from Windows Explorer** into Workspace & Workflow Canvas (automated MIME/URL drop tests pass).
- **Real CorelDRAW session safety:** Testing launching a CorelDRAW worker while your own CorelDRAW 2022 window is open with an unsaved document (applies when Phase 5 starts).
- **Full clean-PC / moved-drive test & real-world `Resources` export move** on a large multi-GB folder of CDRs.
- **Git phase tags pending owner approval:** `phase-2`, `phase-3`, `phase-4`, and workflow canvas tags (only `phase-1` and `checkpoint-*` are currently tagged).

---

## Build Phases (Original Plan Reference)

- **Phase 0 (Done):** Repo check, CorelDRAW 2022 read-only proof, architecture, schema, plan.
- **Phase 1 (Done):** App shell, file explorer, header-based CDR thumbnail detection, relative paths, file labels/notes with autosave, editable `element_types`, `labels.jsonl` schema draft, automatic DB + media backup on close to `D:\Labelit-Backups` with restore test, hash-based moved-file recovery prompt, and network/deep-folder sync fix.
- **Phase 2 (Done — awaiting `phase-2` tag):** Theme modes, Jobs & Groups, multi-select apply-to-all, tags with autocomplete, typed links, `@` references surviving rename, global FTS5 search & filters.
- **Phase 2.5 — VS Code Dark Modern, Persistent Workspace & Save Prompt (Done):** Dark Modern palette, persistent Workspace, Export References/Resources, Back/Forward navigation.
- **Phase 3 (Done — awaiting `phase-3` tag):** Screenshot paste (`Ctrl+V`), external image import, full editable annotation canvas with `element_type` per shape.
- **Phase 4 (Done — awaiting `phase-4` tag):** Export bundles (`report.pdf`, `labels.jsonl`, `images/`, optional `resources/` copies with size preview) + verification.
- **Phase 5 (Not started):** Old-file (2019) dry run + CorelDRAW `corel_worker.exe` with PID tracking, background page/object indexing, object overlay clicking, `needs_review` flagging on hash change.
- **Phase 6 (Not started):** Richer previews (`pypdfium2` for PDF/AI/EPS/etc.), final polish, double-click packaged Windows app (PyInstaller / standalone launcher).

## Standing App-Wide Rules (Icons First & Always in Sync)
1. **ICONS FIRST:** Use a clear icon, badge, or thumbnail whenever it says enough, with a descriptive tooltip (including shortcut). Keep clear words on export, delete, warnings, errors, and field names.
2. **ALWAYS IN SYNC:** Any change must appear everywhere at once without manual refresh or restart — status, names, notes, tags, custom fields, workspaces, jobs, `@` links, counts, title bar, and files renamed, moved, or deleted in Windows Explorer.
   - Route broadcasts through one shared `AppEventBus` (`app/ui/event_bus.py`) so every view listens to one source of truth instead of keeping stale copies.
   - Coalesce/debounce refreshes (and refresh hidden views lazily when shown) so typing and large folders stay instant.

## Workflow Canvas Feature Plan (10 Phases — Mapping Only, Never Executes)
- **Purpose:** Visual n8n-inspired canvas inside Labelit's main window (like the image editor, with `Done` and `Esc`, keeping menu bar, status bar, and taskbar visible) to **map** the real production workflow by linking files, steps, decisions, rework loops, and notes. **Never executes, automates, moves, renames, or modifies real files.**
- **Entry point:** A node-connection icon beside the workspace name (with tooltip `"Workflow Canvas"`). Title bar updates to `Labelit - Workflow: <name>` while open and restores on close.
- **Library choice & licence:** Built directly on **PySide6 (`QtWidgets.QGraphicsView` / `QGraphicsScene`, LGPL-3.0)** — already installed, 100% offline, hardware-friendly, zero new dependencies, matches Dark Modern / Light themes and UI zoom natively, and stays fast even with hundreds of nodes.
- **Data storage (SQLite, same DB & backups):**
  - `workflows(id, workspace_id, name, is_default, viewport_json, created_at, updated_at)`
  - `workflow_nodes(id, workflow_id, node_kind, ref_type, ref_id, title, note, step_kind, color, x, y, width, height, meta_json, updated_at)`
  - `workflow_edges(id, workflow_id, source_node_id, source_port, target_node_id, target_port, label, note, style_json, updated_at)`
  - `workflow_groups(id, workflow_id, title, color, x, y, width, height, updated_at)`
- **Standing rules applied:** Dark Modern / Light via `theme.py` & `dialog_base.py`; **Icons First**; **Always in Sync** via `AppEventBus` (status dots, missing/renamed flags, names, `@` links, counts, title bar); fast startup (lazy-loaded when opened), bounded thumbnails, and smooth pan/zoom.
- **Build phases (one at a time, test + commit + stop for OK after each):**
  1. **Canvas shell:** Open/close inside app window (`Done` / `Esc`), workspace icon button, dot grid, smooth pan & zoom, Fit-to-view, empty state, and debounced autosave (plus dynamic title bar).
  2. **File nodes:** Add from active Workspace, Files list, or Windows Explorer drag-and-drop (paths only), with cached thumbnails, Windows shell fallback icons, and status dots.
  3. **Connections:** Drag between input/output ports to connect, reconnect an existing end, delete, curved directional Bézier arrows with arrowheads, and highlight on hover/select.
  4. **Edge labels & notes:** Click any connection to edit its short label (e.g., `"approved, send to Dai"`) and detailed note inline/in the details panel; autosaves cleanly.
  5. **Step nodes, decisions & rework loops:** Design, Approval, Dai, Punch, Sheet, custom step nodes, sticky notes, decision branches (`OK` / `Changes`), and dashed rework loop edges back to earlier steps.
  6. **Editing:** Multi-select (rubber-band / Ctrl / Shift), copy, paste, duplicate, undo/redo (bounded), align/distribute, and visual named node groups/frames.
  7. **Navigation & power tools:** Collapsible minimap corner overlay, live node/edge search (zooms to match), simple auto-arrange layout (left-to-right layered DAG), right-click menus, and editable keyboard shortcuts.
  8. **Details & live sync:** Collapsible right details panel for selected node/edge/note, `@` references inside notes, live status sync from `AppEventBus`, and clear warning badges when a linked file is missing or renamed (with hash-based relink).
  9. **Templates, multi-workflow & Jobs:** Built-in starter templates (e.g., *Tag: Design → Dai → Punch → Sheet*), multiple named workflows per workspace (create/rename/duplicate/delete), and link/open a Job as a workflow.
  10. **Export & scale:** Export PNG picture, PDF diagram (vector/high-res), `prompt.md`, and `labels.jsonl` containing every node, group, edge, label, and note (compatible with References & Resources modes); benchmark & optimize for 300+ nodes.
