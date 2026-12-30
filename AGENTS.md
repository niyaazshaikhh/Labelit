# Labelit — Contributor & AI Agent Guide

**Labelit** (`Labelit`) is an offline-first Windows desktop app (PySide6 / Qt6) for browsing, organizing, labeling, annotating, mapping workflows, and exporting structured LLM-ready bundles for design and multi-domain files.

For module layout, schema tables, event signals, and monolith hotspots, see [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## 1. Run & Test Commands

Run commands from the repository root (`Labelit\`):

```powershell
# Launch the desktop app
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m app.main

# Run a targeted pytest file (headless)
$env:QT_QPA_PLATFORM="offscreen"
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m pytest tests/<test_file>.py -v

# Run the single-command verification gate (Phases 2-10)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\verify_all.ps1
```

- **Python environment:** `%LOCALAPPDATA%\Labelit\.venv\Scripts\python.exe` (created by `install.ps1`; system Python may not have `pytest`).
- **Pytest config:** [`pyproject.toml`](pyproject.toml) (`pythonpath = ["."]`, `testpaths = ["tests"]`, `addopts = "-p no:cacheprovider"`).
- **Test suite size:** 95 test files under `tests/test_*.py`.

---

## 2. Non-Negotiable Technical Rules

1. **Never modify original user files.** Originals are never moved, overwritten, or deleted by Labelit. All generated artifacts, pasted screenshots (`media/workspace/`), and editor overlays (`media/editor_overlays/`) live under `%LOCALAPPDATA%\Labelit\`.
2. **Never probe SMB/UNC/WSL paths synchronously on the UI thread.** Use helpers in [`app/services/win_nav.py`](app/services/win_nav.py) and run disk/network checks on isolated `QThreadPool`s with monotonic generation tokens, cancellation, and explicit `shutdown()` in `MainWindow.closeEvent()`.
3. **Theme tokens & QSS hygiene.**
   - Pull all colors from `theme_colors()` in [`app/ui/theme.py`](app/ui/theme.py); do not hardcode hex colors in widgets or dialogs.
   - Never leave stray `}}` in non-f-string QSS literals (causes `Could not parse stylesheet` warnings).
   - Use integer alpha `rgba(r, g, b, 0..255)` in QSS — Qt QSS treats float alpha unpredictably.
   - Never nest a `QGraphicsOpacityEffect` on a parent whose descendant already owns one (causes `QPainter::begin` / `QPainter::translate` warnings). Use [`app/ui/animations.py`](app/ui/animations.py) which guards via `_has_descendant_effect()`.
4. **Qt menu & button rules.**
   - Qt suppresses native menu checkboxes when a `QAction` also has an icon. Use a `✓` prefix plus an accent-tinted icon (`link_fg` vs `muted`) instead.
   - Escape literal `&` as `&&` in menu items, buttons, and labels so Qt does not turn it into a mnemonic underscore.
   - Dialogs inherit `StyledDialog` from [`app/ui/dialog_base.py`](app/ui/dialog_base.py) with the native OS close button (`on_close=None`) — never add a second header `×` button.
5. **UI/UX principle — "Let Icons Talk First".**
   - Prefer crisp icon-only toolbar buttons with concise tooltips over verbose text labels.
   - Keep resting status chrome quiet (hide idle badges like `Saved` / `Offline` unless meaningful or actionable).
   - Bundled Lucide icons (**85 SVGs**) live in `app/assets/icons/lucide/` and load via [`app/ui/icons.py`](app/ui/icons.py).
6. **Cross-pane sync via `AppEventBus`.** Emit the matching signal on [`app/ui/event_bus.py`](app/ui/event_bus.py) whenever mutating DB state so Explorer, Workspaces, Inspector, Workflow, Jobs, Links, and Search stay synchronized.
7. **Default layout baseline.** `window = 1440×860`, `splitter_sizes = [188, 861, 391]`, `mid_splitter_sizes = [486, 314]`, `ws_list_visible = True`, `ws_list_width = 200` (defined in [`app/config.py`](app/config.py) and applied post-show in [`app/ui/main_window.py`](app/ui/main_window.py)).

---

## 3. Fast Task Routing ("Where to Look")

| Task | Primary file(s) |
| --- | --- |
| App startup, crash marker, single-instance ID | [`app/main.py`](app/main.py) |
| Config & default layout ratios | [`app/config.py`](app/config.py) |
| Shell window, menus, global shortcuts, `Ctrl+S`/`Esc`, sync wiring | [`app/ui/main_window.py`](app/ui/main_window.py) |
| Cross-pane event bus | [`app/ui/event_bus.py`](app/ui/event_bus.py) |
| Theme tokens, QSS, Lucide arrow/chevron icons | [`app/ui/theme.py`](app/ui/theme.py), [`app/ui/icons.py`](app/ui/icons.py) |
| SQLite schema, WAL, FTS5, CRUD, queries | [`app/db/schema.sql`](app/db/schema.sql), [`app/db/store.py`](app/db/store.py), [`app/db/mentions.py`](app/db/mentions.py) |
| Left navigation tree | [`app/ui/nav_pane.py`](app/ui/nav_pane.py) |
| File browser grid/list & drag source | [`app/ui/explorer_pane.py`](app/ui/explorer_pane.py) |
| Workspaces rail & active workspace tray | [`app/ui/workspace_pane.py`](app/ui/workspace_pane.py) |
| Workspace inspector (note, `@` links, status, tags, export buttons) | [`app/ui/workspace_inspector.py`](app/ui/workspace_inspector.py), [`app/ui/note_editor.py`](app/ui/note_editor.py), [`app/ui/tag_chips.py`](app/ui/tag_chips.py) |
| Item label inspector & field/list customization dialog | [`app/ui/inspector_pane.py`](app/ui/inspector_pane.py), [`app/ui/label_editor_dialog.py`](app/ui/label_editor_dialog.py) |
| Workflow canvas, nodes, minimap, search, details | [`app/ui/workflow_canvas.py`](app/ui/workflow_canvas.py), [`app/ui/workflow_nodes.py`](app/ui/workflow_nodes.py), [`app/ui/workflow_nav.py`](app/ui/workflow_nav.py), [`app/ui/workflow_details.py`](app/ui/workflow_details.py) |
| Screenshot editor, overlays & Quick Preview overlay | [`app/ui/screenshot_editor.py`](app/ui/screenshot_editor.py), [`app/ui/editor_controls.py`](app/ui/editor_controls.py), [`app/ui/preview_overlay.py`](app/ui/preview_overlay.py), [`app/services/image_render.py`](app/services/image_render.py) |
| Jobs/Groups, Links/Mentions, Search | [`app/ui/jobs_pane.py`](app/ui/jobs_pane.py), [`app/ui/links_pane.py`](app/ui/links_pane.py), [`app/ui/search_pane.py`](app/ui/search_pane.py) |
| Command Palette, Quick Open, Shortcuts, Settings, Guide | [`app/ui/command_palette.py`](app/ui/command_palette.py), [`app/ui/quick_open_dialog.py`](app/ui/quick_open_dialog.py), [`app/ui/shortcuts_dialog.py`](app/ui/shortcuts_dialog.py), [`app/ui/dialogs.py`](app/ui/dialogs.py), [`app/ui/guide_dialog.py`](app/ui/guide_dialog.py) |
| LLM-ready prompt, workflow & bundle exports | [`app/services/prompt_export.py`](app/services/prompt_export.py), [`app/services/workflow_export.py`](app/services/workflow_export.py), [`app/services/bundle_export.py`](app/services/bundle_export.py), [`app/ui/save_prompt_dialog.py`](app/ui/save_prompt_dialog.py), [`app/ui/workflow_export_dialog.py`](app/ui/workflow_export_dialog.py) |
| Windows shell/SMB safety, thumbnails, CorelDraw previews, backups | [`app/services/win_nav.py`](app/services/win_nav.py), [`app/services/thumbnails.py`](app/services/thumbnails.py), [`app/services/corel_preview.py`](app/services/corel_preview.py), [`app/services/backup.py`](app/services/backup.py) |

---

## 4. Local Data Directory (`%LOCALAPPDATA%\Labelit\`)

| Path | Purpose |
| --- | --- |
| `config.json` | User settings, theme, splitter sizes, shortcuts, layout state |
| `db\labelit.sqlite` | SQLite database (WAL mode, foreign keys on, FTS5 when supported) |
| `media\` | Saved screenshots (`workspace/`), editor overlays (`editor_overlays/`) |
| `cache\thumbnails\`, `cache\previews\` | Generated thumbnail and preview caches |
| `session.active` | Crash-recovery session marker |

---

## 5. Known Pre-Existing Test Caveats

- `tests/test_label_editor_part3.py::test_custom_fields_all_types_rename_keeps_data_search_prompt_backup_reset` aborts when invoked directly without a `QApplication` (`QPdfWriter`).
- `tests/test_menu_and_icons.py::test_standard_menu_bar_and_no_toolbar_or_bottom_more_settings` has a stale empty-workspace tooltip assertion (`"Export with References"` vs `"Add items to workspace first"`).

---

## 6. Git Scope Rules

- Work and commit from the `Labelit\` repository root.
- Commit only the intended files using paths relative to this repository root.
- Never stage or modify unrelated files.
- Do **not** push to remote unless explicitly requested.
