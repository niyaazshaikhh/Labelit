# Changelog

All notable changes to **Labelit** are documented here.

## [Unreleased]

### Changed
- The About dialog, exported PDF report heading and README now use the custom Labelit Fold wordmark. The app loads the font locally without a system installation.

## [0.2.1] — 2026-12-31

### Changed
- **Refreshed Application Icon:** Replaced `app/assets/app_icon.svg` and 16-size `app/assets/app_icon.ico` (`16×16` through `256×256`) with the new folded golden-amber ribbon tag emblem across the README hero, window/taskbar icon, Desktop shortcut, and standalone Windows executable.

## [0.2.0] — 2026-12-30

### Added
- **Standalone Windows Executable:** Reproducible `Labelit.spec` + `build_exe.ps1` packaging `Labelit.exe` and `Labelit-v0.2.0-windows-x64.zip` (no Python required).
- **One-Command Setup & Launchers:** `install.ps1` (supports `-IncludeDev`, `-CreateShortcut`), `run.ps1` (`-Console`), `run.bat`, and `requirements-dev.txt`.
- **Developer & Architecture Docs:** `AGENTS.md`, `ARCHITECTURE.md`, `CONTRIBUTING.md`, `docs/USER_GUIDE.md`, `docs/PRACTITIONER_GUIDE.md`, `LICENSE`, and 5 sanitized real-Windows UI screenshots.
- **Portable Domain Packs (Phase 5):** 6 built-in JSON packs under `app/domains/` with lossless per-workspace switching and `%LOCALAPPDATA%\Labelit\domains\` custom pack support.
- **Universal FileTypeAdapter Registry (Phase 6):** Pluggable handlers for Images, SVG, CorelDRAW, Vector/CAD, PDF (lazy `fitz`), Code/Text, Spreadsheets, and Audio/Video.
- **Labeling Workbench (Phase 7):** Multi-format `AnnotationSpan`s (`pdf_page`, `text_span`, `media_timestamp`), `Ctrl+1..9` `LabelPreset` macro stamps, and Keyboard-First Review Mode.
- **ActionRegistry & Zero-Anomaly Guardrails (Phase 9):** Single-source action registry, Dark/Light token parity test, static QSS check, and runtime zero-Qt-warning guardrail.
- **Export Pipeline v2 (Phase 10):** Sparse, collision-safe, LLM-ready bundles (`manifest.json`, `prompt.md`, `labels.jsonl`, and `workflow.json` when populated) plus `scripts/verify_all.ps1`.

### Changed
- **Modular Database Layer (Phase 2):** Split `DataStore` into 7 focused repository mixins + facade, added 11 composite/lookup indexes, tuned SQLite PRAGMAs, batched `list_workspace_items()` and `rebuild_search_index()`.
- **Typed EventBus & Lazy Sync (Phase 3):** Frozen typed domain events with `origin` echo suppression, re-entry guard, and `DirtyViewScheduler`.
- **Zero-Jank Startup (Phase 4):** Indexed `count_workspace_items()`, 5s TTL network-drive cache, normalized thumbnail keys, reused `QSvgRenderer`, and pre-bound tooltip Qt enums.
- **Modular UI Shell (Phase 8):** Extracted sibling widget/helper modules from the 5 largest UI files (`workflow_items.py`, `main_window_chrome.py`, `workspace_widgets.py`, `explorer_widgets.py`, `nav_widgets.py`).
- **Portable Defaults:** Default library root (`Documents`), backups, and exports now resolve cleanly on any Windows PC without hardcoded drive letters.
