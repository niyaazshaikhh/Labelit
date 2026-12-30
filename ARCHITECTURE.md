# Labelit — Architecture Map

Offline-first Windows desktop application built with **PySide6 (Qt6)** and **SQLite** for non-destructive file labeling, workspace curation, visual workflow mapping, screenshot annotation, and structured LLM-ready export.

For contributor rules, run/test commands, and task routing, see [`AGENTS.md`](AGENTS.md).

---

## 1. High-Level Architecture

![Labelit v0.2.1 reads originals in place. The desktop connects views through AppEventBus and DirtyViewScheduler, stores data in local SQLite and media folders, and uses services to export a bundle.](docs/visuals/architecture.png)

```mermaid
flowchart LR
    Main["app/main.py<br/>Entry &amp; crash marker"] --> MW["MainWindow<br/>(app/ui/main_window.py)"]
    MW <--> Bus["AppEventBus + DirtyViewScheduler<br/>(app/ui/event_bus.py)"]

    subgraph UI["app/ui/ — Views, Panes &amp; StyledDialogs"]
        direction TB
        Nav["ExplorerNavPane / ExplorerPane<br/>SearchPane / JobsPane / LinksPane"]
        WS["WorkspacePane / WorkspaceInspectorPane<br/>InspectorPane / RichNoteEditor"]
        Editors["WorkflowCanvasPane<br/>ScreenshotEditorPane / LargePreviewOverlay"]
        Dialogs["StyledDialog Modals<br/>(CommandPalette, QuickOpen, LabelEditor,<br/>Shortcuts, SavePrompt, ExportWorkflow, ...)"]
    end

    MW --> UI
    Bus <--> UI

    subgraph Services["app/services/ — I/O, Rendering &amp; Export"]
        direction TB
        Win["win_nav.py / win_icons.py / filesystem.py<br/>(SMB-safe non-blocking helpers)"]
        Media["thumbnails.py / corel_preview.py<br/>cdr_format.py / image_render.py"]
        Export["prompt_export.py / workflow_export.py<br/>bundle_export.py / export_v2.py / backup.py"]
    end

    UI --> Services

    subgraph DB["app/db/ — Persistence"]
        direction TB
        Store["DataStore (store.py)<br/>WAL + synchronous=NORMAL + FK + FTS5"]
        Mentions["mentions.py<br/>[[ref:id|name]] tokens"]
        Schema["schema.sql + migrations<br/>33 application tables"]
    end

    MW --> Store
    UI --> Store
    Services --> Store
    Store --> Local["%LOCALAPPDATA%\\Labelit\\<br/>config.json · labelit.sqlite<br/>media/ · cache/ · session.active"]
```

---

## 2. Module Map (Verified Line Counts)

### Entry & Configuration
| File | Lines | Responsibility |
| --- | ---: | --- |
| `app/main.py` | 113 | Entry point, `WINDOWS_APP_ID = "Labelit.App.1"`, `session.active` crash marker, DB error dialog |
| `app/config.py` | 137 | `AppConfig` load/save, default splitter sizes, theme, layout flags |

### Persistence (`app/db/`)
| File | Responsibility |
| --- | --- |
| `app/db/store.py` | Thin `DataStore` facade composing all 7 mixins; WAL, `synchronous = NORMAL`, `foreign_keys = ON`, `busy_timeout = 15000`, `cache_size = -16384`, `temp_store = MEMORY`; re-exports constants for backward compatibility |
| `app/db/constants.py` | `SCHEMA_VERSION`, `DEFAULT_ELEMENT_TYPES`, `VALID_STATUSES`, `VALID_LINK_TYPES`, `LINK_TYPE_LABELS`, `JOB_STEP_ROLES`, `JOB_STEP_LABEL_MAP`, `utc_now_iso()` |
| `app/db/schema.sql` | SQLite DDL defining 29 tables and performance indexes before startup migrations |
| `app/db/schema_migrations.py` | `SchemaMixin` — idempotent table, column, FTS5, and index migrations (runs once at startup) |
| `app/db/files_repo.py` | `FilesMixin` — file registration, lookup, statuses, labels, bulk apply, relink, element types, tags |
| `app/db/groups_links_repo.py` | `GroupsLinksMixin` — groups/jobs CRUD, group items, typed links, note mentions |
| `app/db/workspaces_repo.py` | `WorkspacesMixin` — workspaces CRUD, batched `list_workspace_items()` (no N+1), screenshots, exports, image marks/crops |
| `app/db/workflows_repo.py` | `WorkflowsMixin` — workflows, nodes, edges, groups, snapshots, templates |
| `app/db/search_repo.py` | `SearchMixin` — note name lookup, `@`-mention & rich candidate search, single-transaction `rebuild_search_index()`, `search_files()` |
| `app/db/label_schema_repo.py` | `LabelSchemaMixin` — dynamic label panel field defs & dropdown/choice lists |
| `app/db/mentions.py` | `REF_TOKEN_RE` parsing/formatting for `[[ref:<uuid>|<name>]]` and `[[ref:ws:<uuid>|<name>]]` |

### Services (`app/services/`)
| File | Lines | Responsibility |
| --- | ---: | --- |
| `app/services/prompt_export.py` | 1,525 | Structured prompt/references export planning & writing |
| `app/services/workflow_export.py` | 1,128 | Workflow canvas LLM-readable export & bundle assembly |
| `app/services/bundle_export.py` | 1,043 | Resource bundle export (copying referenced files cleanly) |
| `app/services/win_nav.py` | 662 | Windows Explorer navigation, SMB/UNC/WSL detection, reveal helpers |
| `app/services/image_render.py` | 437 | Rendering marks, crops, and overlay images |
| `app/services/thumbnails.py` | 400 | Async thumbnail/preview caching service |
| `app/services/win_icons.py` | 351 | Shell/file-type icon extraction |
| `app/services/backup.py` | 349 | Create, list, verify, and restore database/media backups |
| `app/services/corel_preview.py` | 273 | Embedded preview extraction for `.cdr` files |
| `app/services/cdr_format.py` | 137 | CorelDRAW format detection helpers |
| `app/services/filesystem.py` | 106 | Safe hashing (`compute_sha256`), filename validation, local path utilities |

### UI (`app/ui/`) — Core Shell & Monoliths
| File | Lines | Key Class(es) & Responsibility |
| --- | ---: | --- |
| `app/ui/workflow_canvas.py` + `workflow_items.py` | 5,238 + 1,647 | `WorkflowCanvasPane` + graphics items, view, edge popup, async bridge |
| `app/ui/main_window.py` + `main_window_chrome.py` | 4,684 + 645 | `MainWindow` + event filters, splitter, eliding labels, explorer header, export-check worker |
| `app/ui/workspace_pane.py` + `workspace_widgets.py` | 3,192 + 1,204 | `WorkspacePane` + cards, rail tiles, inline rename, reorder list, check task |
| `app/ui/explorer_pane.py` + `explorer_widgets.py` | 2,989 + 1,052 | `ExplorerPane` + delegates, smooth scroller, drag views, loader tasks |
| `app/ui/nav_pane.py` + `nav_widgets.py` | 2,351 + 1,390 | `ExplorerNavPane` + tree widget, delegate, capabilities, async loaders |
| `app/ui/screenshot_editor.py` | 3,035 | **Monolith hotspot.** `ScreenshotEditorPane` — shapes, arrows, text, blur, crop, overlay image import/paste/transform, marks panel |
| `app/ui/inspector_pane.py` | 2,254 | `InspectorPane` — single/multi-select item labeling, non-blocking SMB size/preview tasks |
| `app/ui/theme.py` | 1,679 | `theme_colors()`, Light/Dark QSS builder, SVG chevron/arrow styling |
| `app/ui/workspace_inspector.py` | 1,544 | `WorkspaceInspectorPane` — workspace title, rich note, `@link`, status, metadata, tags, Domain Pack menu, export buttons |

### UI (`app/ui/`) — Secondary Panes, Controls & Dialogs
| File | Lines | Key Class(es) |
| --- | ---: | --- |
| `app/ui/jobs_pane.py` | 1,209 | `GroupsListPane`, `JobBoardPane` |
| `app/ui/label_editor_dialog.py` | 1,016 | `LabelEditorDialog` (custom fields & dropdown lists) |
| `app/ui/note_editor.py` | 765 | `RichNoteEditor`, `HoverPreviewCard` |
| `app/ui/links_pane.py` | 755 | `LinksPane`, `AddLinkDialog` |
| `app/ui/workflow_details.py` | 696 | `WorkflowMentionNoteEdit`, detail cards |
| `app/ui/workflow_nodes.py` | 684 | Node, edge, and group graphics items |
| `app/ui/dialog_base.py` | 668 | `StyledDialog`, `StyledProgressDialog`, alert/confirm helpers |
| `app/ui/workflow_nav.py` | 650 | `WorkflowSearchBar`, minimap, toolbar helpers |
| `app/ui/save_prompt_dialog.py` | 556 | `SavePromptDialog` |
| `app/ui/dialogs.py` | 555 | `ElementTypesDialog`, `SettingsBackupDialog` |
| `app/ui/search_pane.py` | 475 | `SearchPane` |
| `app/ui/preview_overlay.py` | 438 | `LargePreviewOverlay`, `InteractivePreviewLabel` |
| `app/ui/tag_chips.py` | 372 | Tag pills & suggestion chips |
| `app/ui/shortcuts_dialog.py` | 360 | `KeyboardShortcutsDialog` |
| `app/ui/editor_controls.py` | 284 | Screenshot editor toolbar/property widgets |
| `app/ui/command_palette.py` | 280 | `CommandPaletteDialog` (`Ctrl+Shift+P`) |
| `app/ui/animations.py` | 262 | Fade/expand helpers with `_has_descendant_effect()` guard |
| `app/ui/quick_open_dialog.py` | 253 | `QuickOpenDialog` (`Ctrl+P`) |
| `app/ui/icons.py` | 231 | Lucide SVG loader (**85 SVGs** in `app/assets/icons/lucide/`) |
| `app/ui/widgets.py` | 226 | Shared layout & badge widgets (`FlowLayout`, collapsible sections) |
| `app/ui/visuals.py` | 186 | Canvas mark/overlay visual definitions |
| `app/ui/shortcuts.py` | 144 | `DEFAULT_SHORTCUTS` registry & conflict lookup |
| `app/ui/workflow_export_dialog.py` | 135 | `ExportWorkflowDialog` |
| `app/ui/error_handler.py` | 107 | Global exception hook & logging |
| `app/ui/tooltip_helper.py` | 52 | Tooltip formatting helper |
| `app/ui/guide_dialog.py` | 40 | `QuickGuideDialog` |
| `app/ui/event_bus.py` | 23 | `AppEventBus` |

---

## 3. SQLite schema inventory

On a fresh v0.2.1 database, [schema.sql](app/db/schema.sql) defines 29 tables. [Startup migrations](app/db/schema_migrations.py) add `hidden_tag_suggestions`, `workspace_screenshots`, `image_marks` and `image_crops`. The **33 application tables** below exclude SQLite internals, the FTS5 virtual index and its shadow tables.

| Domain | Tables |
| --- | --- |
| **App metadata** | `app_meta` |
| **Schema & dynamic lists** | `element_types`, `label_field_defs`, `label_lists` |
| **Core files & labels** | `files`, `file_labels`, `tags`, `file_tags`, `hidden_tag_suggestions` |
| **Groups & cross-links** | `groups`, `group_items`, `note_mentions`, `links` |
| **Workspaces** | `workspaces`, `workspace_items`, `workspace_screenshots` |
| **Workflows** | `workflows`, `workflow_templates`, `workflow_nodes`, `workflow_edges`, `workflow_groups` |
| **Screenshots & annotations** | `screenshots`, `annotations`, `file_annotations`, `image_marks`, `image_crops` |
| **CorelDRAW indexing** | `cdr_indexes`, `cdr_pages`, `cdr_layers`, `cdr_objects`, `index_jobs` |
| **Exports** | `exports`, `export_items` |

*Full-text search:* `DataStore` builds an **FTS5** virtual index when available in the runtime SQLite build and falls back cleanly if unavailable.

---

## 4. `AppEventBus` & `DirtyViewScheduler` (`app/ui/event_bus.py`)

`AppEventBus` emits **typed frozen dataclass events** (all carrying `origin: str = ""` for self-echo suppression and protected by a re-entry guard in `publish()`), and automatically mirrors them to the legacy signals for full backward compatibility.

| Typed Event | Signal | Mirrored Legacy Signal(s) |
| --- | --- | --- |
| `EntityChanged(kind, entity_id, origin)` | `entity_changed` | `labels_changed`, `tags_changed`, `links_changed`, `exports_changed`, `jobs_changed` |
| `WorkspaceChanged(action, workspace_id, origin)` | `workspace_changed` | `workspaces_changed`, `active_workspace_changed` |
| `WorkflowChanged(workflow_id, workspace_id, action, origin)` | `workflow_changed` | — |
| `SchemaChanged(origin)` | `schema_event` | `schema_changed` |
| `FolderChanged(folder_path, origin)` | `folder_changed` | `folder_fs_changed` |

`DirtyViewScheduler` marks hidden views (`"jobs"`, `"search"`, `"search_filters"`, `"links"`, `"workflow"`, `"workflow_sources"`) stale instead of wasting CPU/DB work, then flushes them **once** when `MainWindow._switch_center_view()` or `_open_workflow_canvas()` brings that view to the front.

---

## 5. Monolith Hotspots & Roadmap Alignment

The 6 remaining UI files above 3,000 lines (`workflow_canvas.py`, `main_window.py`, `workspace_pane.py`, `explorer_pane.py`, `nav_pane.py`, `screenshot_editor.py`) are the primary candidates for incremental decomposition in later roadmap phases.

**Roadmap status notes:**
- **Phase 1 — AI & Developer Map:** Complete (`AGENTS.md` + `ARCHITECTURE.md`).
- **Phase 2 — DB Layer Audit & Modularization:** Complete. Split `store.py` (4,261 lines) into 7 focused repository mixins + `constants.py` + thin `DataStore` facade; added 11 missing performance indexes (verified by `EXPLAIN QUERY PLAN`); tuned desktop PRAGMAs (`cache_size = -16384`, `temp_store = MEMORY`, `busy_timeout = 15000`); removed DDL from `_hidden_tag_keys()` read path; batched `list_workspace_items()` (2 queries vs N+1) and `rebuild_search_index()` (single transaction, ~23× faster on 500 files).
- **Phase 3 — Typed `AppEventBus` & Dirty-View Scheduler:** Complete. Added frozen dataclass events (`EntityChanged`, `WorkspaceChanged`, `WorkflowChanged`, `SchemaChanged`, `FolderChanged`) with `origin` loop-suppression helpers, `publish()` re-entry guard mirroring legacy signals, and `DirtyViewScheduler` wired to `MainWindow` so hidden views (`Jobs`, `Search`, `Links`, `Workflow`) stay lazy while hidden and flush **once** when shown.
- **Phase 4 — Zero-Jank Startup & Background I/O:** Complete. Profiled startup imports/cProfile and confirmed heavy modules (`PIL`, `fitz`, exporters, `workflow_canvas`, dialogs) stay lazy; replaced `list_workspace_items()` in `_update_counts()` with indexed `count_workspace_items()` and single-syscall `os.stat()` + cached `_net_roots`; added 5s TTL cache to `win_nav.get_network_drive_roots()`; normalized `ThumbnailService` cache keys without `path.resolve()` or repeated `mkdir`; reused `QSvgRenderer` across `1x`/`2x` HiDPI icon renders; pre-bound Qt enum constants in `tooltip_helper.py`; added startup/lazy-import budget test (`tests/test_perf_phase4.py`).
- **Phase 5 — Domain Profile & Schema Engine:** Complete. Added 6 portable JSON Domain Packs under `app/domains/` (`graphic_packaging`, `ui_ux_product`, `software_qa`, `photo_video`, `research_docs`, `general`), loader/auto-icon/prompt-template registry (`app/services/domain_packs.py`), user-pack extension support (`%LOCALAPPDATA%\Labelit\domains\`), lossless per-workspace `workspaces.domain_id` migration, non-destructive `apply_domain_pack()`, and an icons-first `Domain Pack ▸` submenu in `WorkspaceInspectorPane` wired through `AppEventBus` (`tests/test_domain_packs_phase5.py`).
- **Phase 6 — Universal File Preview & Adapter Plugin Registry:** Complete. Added `app/services/file_adapters.py` (`FileTypeAdapter`, `PreviewData`, `register_adapter`, `get_adapter`, `thumbnail_extensions`, `image_editor_extensions`, `supports_thumbnail`, `is_editable_image`, `adapter_icon_name`) with 8 built-in adapters (*Raster Image*, *SVG*, *CorelDRAW*, *Vector/CAD*, *PDF* with lazy `fitz`, *Code/Text*, *Spreadsheet*, *Audio/Video*) + *Generic* fallback; replaced scattered `RASTER_PREVIEW_EXTENSIONS` / `CDR_EXTENSIONS` / `SVG_EXTENSIONS` checks across `thumbnails.py`, `main_window.py`, and `workspace_pane.py` (`tests/test_file_adapters_phase6.py`).
- **Phase 7 — Domain-Agnostic Labeling & Annotation Workbench:** Complete. Added `app/services/labeling_workbench.py` (`AnnotationSpan` for PDF pages, text/code line spans, and audio/video timestamps; `LabelPreset` `Ctrl+1..9` macro stamps with per-domain defaults & atomic JSON persistence), additive `file_annotations` SQLite table + `FilesMixin` CRUD, `ExplorerPane.select_next_file()`, and `MainWindow.apply_label_preset()` + `toggle_review_mode()` with strict focus/editor guards (`tests/test_workbench_phase7.py`).
- **Phase 8 — Modularize the 5 UI Monoliths:** Complete (clean widget/helper extraction pass). Extracted **~5,938 lines** into 5 sibling modules with full re-export compatibility (`workflow_items.py` 1,647, `nav_widgets.py` 1,390, `workspace_widgets.py` 1,204, `explorer_widgets.py` 1,052, `main_window_chrome.py` 645).
- **Phase 9 — "Let Icons Talk First" Design System & Zero-Anomaly Guardrails:** Complete. Added single-source `app/ui/action_registry.py` (`ActionSpec`, `ACTION_SPECS`, `ACTION_BY_ID`, `format_tooltip`, `validate_action_registry`) linking icons, labels, `&&` escaping, and live `effective_shortcut()` resolution; added automated guardrails (`tests/test_design_guardrails_phase9.py`) asserting Dark/Light token parity, no stray `}}` in plain QSS literals, and **zero forbidden Qt warnings** across startup, theme toggling, and view switching.
- **Phase 10 — Structured LLM-Ready Export Pipeline v2 + Verification Gate:** Complete. Added `app/services/export_v2.py` composing Domain Packs, FileTypeAdapters, and multi-format `AnnotationSpan`s into clean, sparse, collision-safe bundles (`manifest.json`, `prompt.md`, `labels.jsonl`, and `workflow.json` only when populated); registered `fast` marker in `pyproject.toml`; added single-command verification gate `scripts/verify_all.ps1` (`tests/test_export_v2_phase10.py`). **All 10/10 roadmap phases complete.**
