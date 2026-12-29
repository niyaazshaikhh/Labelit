# Labelit — Regression Test Report

- **Date:** 2026-12-28
- **Note:** See the end of this report for subsequent verification of Labelit.
- **Environment:** Windows 11, Python `3.13.18` (`.venv`), PySide6 / Qt `6.12.1`, pytest `9.2.0`
- **Safety confirmed:** Every automated test, failure-mode script, and live-window check ran against isolated temporary folders, databases, configs, backups, and output directories using **synthetic files only**. Real user labels (`%LOCALAPPDATA%\Labelit`), `D:\Projects` artwork, and backups were **never touched**. `D:\Projects\sample-copies` does **not** exist (`False`).
- **Status:** Report only — **no code fixes applied yet** (per instruction to stop before fixing).

> **Data-risk check:** No test corrupted or modified any original file (7/7 synthetic originals SHA-256 unchanged). However, two **High** severity crash/startup gaps were found (`add_workspace_file` unhandled `PermissionError` on locked files; corrupt SQLite DB exits before `error_handler` is installed, showing no friendly UI dialog).

---

## 1. Summary Totals

| Suite / Check | Passed | Failed | Flaky | Not tested / Not built | Total |
| --- | :---: | :---: | :---: | :---: | :---: |
| Automated pytest suite (30 files) | 85 | 3 | 1 | 0 | **89** |
| Isolated failure-mode script (`run_regression_matrix.py`) | 17 | 1 | 0 | 0 | **18** |
| Additional targeted failure checks (locked export, corrupt DB startup, mocked hung CorelDRAW) | 2 | 1 | 0 | 0 | **3** |
| Live window mouse/keyboard smoke script | 1 | 0 | 0 | 0 | **1** |
| Original file SHA-256 integrity (7 synthetic files) | 7 | 0 | 0 | 0 | **7** |

*Note:* `test_workspace_copy_paste.py::test_copy_cut_paste_files_duplicates_and_undo` stalled >70s without `QT_QPA_PLATFORM=offscreen` inside batch C (`task-2919`) and passed cleanly when re-run with `QT_QPA_PLATFORM=offscreen` (`task-2973`).

---

## 2. Feature & Requirement Test Matrix

Status definitions: **Pass** (executed and verified in this run), **Fail** (executed and failed), **Not tested** (built, not physically/safely executable in this run), **Not built** (not implemented yet).

| # | Area / Requirement (`PLAN.md` + later requests) | Status | How Checked | Notes |
| --- | --- | :---: | --- | --- |
| 1 | **Phase 0:** CorelDRAW 2022 read-only proof & `PLAN.md` | **Pass** | Verified docs exist (`docs/PLAN.md`, `docs/phase0_proof/`) | Not re-run against live CorelDRAW in this session |
| 2 | **Phase 1:** File explorer, tree, breadcrumbs, search, sort, list/thumbnail views | **Pass** | `test_explorer_navigation.py` (3/3), `test_ui_smoke.py`, `run_regression_matrix.py` | 400-file folder: `list=166 ms`, `grid=177 ms`; 1000+ file test passes |
| 3 | **Phase 1:** Deep/network path sync (tree, breadcrumbs, list match) | **Pass** | `test_explorer_navigation.py::test_network_path_2019_navigation_counts_only` & sequential nav | Counts only; no artwork loaded |
| 4 | **Phase 1:** Header-based CDR format & thumbnail detection (ZIP/RIFF/corrupt) | **Pass** | `test_cdr_format.py` (6/6), `run_regression_matrix.py` | Corrupt CDR returns `unknown_cdr`, `None` safely |
| 5 | **Phase 1:** Portable library-relative paths & external fallback | **Pass** | `test_store_and_paths.py` (2/2) | Survives library root change |
| 6 | **Phase 1:** Editable `element_types` (seeded, rename) | **Pass** | `test_store_and_paths.py::test_editable_element_types_seeded_and_renamed` | — |
| 7 | **Phase 1:** SHA-256 moved/renamed file recovery | **Pass** | `test_store_and_paths.py`, `run_regression_matrix.py` | Relinked moved label cleanly |
| 8 | **Phase 1:** Automated backups outside Git, 10+30d retention, deduplicated media, restore | **Pass** | `test_backup_restore.py` (5/5), `run_regression_matrix.py` | Verify + full restore passed; GC-safe screenshot pool |
| 9 | **Phase 1:** Crash recovery marker on reopen after force-close | **Pass** | `run_regression_matrix.py` | Status bar showed `'Previous session did not close cleanly — database recovered automatically.'` |
| 10 | **Phase 2:** Themes (Light / Dark Modern default / Follow system) | **Pass** | `test_phase2.py`, `test_workspace_and_bundle.py` | Dark Modern hex defaults verified |
| 11 | **Phase 2:** Multi-select apply-to-all & reusable tags | **Pass** | `test_phase2.py::test_tags_and_multiselect_apply_to_all` | — |
| 12 | **Phase 2:** Jobs across folders, production steps & notes | **Pass** | `test_phase2.py::test_jobs_across_folders_steps_and_notes` | — |
| 13 | **Phase 2:** Typed links & custom link labels | **Pass** | `test_phase2.py::test_typed_links_and_custom_labels` | — |
| 14 | **Phase 2:** `@` references survive rename & jump back | **Pass** | `test_phase2.py`, `test_at_popup.py` (2/2) | Scoped to active workspace; clean rows & folder collision suffix |
| 15 | **Phase 2:** Global search (FTS5) & filters | **Pass** | `test_phase2.py::test_global_search_fts_and_filters` | — |
| 16 | **Phase 2:** Phase 1 DB migrates cleanly to Phase 2 | **Pass** | `test_phase2.py::test_phase1_db_migrates_cleanly_to_phase2` | — |
| 17 | **Workspaces:** Multi-workspace CRUD, duplicate, delete undo, scoping | **Pass** | `test_multi_workspace.py` (3/4 in batch, 4/4 alone) | **Flaky:** `test_workspace_initials_and_collapsed_strip_drop` failed once in batch, passed standalone |
| 18 | **Workspaces:** Collapsed by default, initials strip, drop on non-active tile | **Flaky** | `test_multi_workspace.py::test_workspace_initials_and_collapsed_strip_drop` | Failed in batch A (`task-2859`), passed standalone (`task-2915`) |
| 19 | **Workspaces:** Right panel belongs to active workspace (not selected item) | **Pass** | `test_workspace_right_panel.py` (1/1) | — |
| 20 | **Workspaces:** Drag & drop from app / Explorer URLs onto all child surfaces | **Pass** | `test_workspace_and_bundle.py::test_workspace_accepts_drops_on_all_child_surfaces_and_explorer_urls` | Real OS drag from Windows Explorer not re-performed in this automated pass |
| 21 | **Workspaces:** Copy / cut / paste file paths, duplicates warning & undo | **Pass** | `test_workspace_copy_paste.py::test_copy_cut_paste_files_duplicates_and_undo` | Passed with `QT_QPA_PLATFORM=offscreen`; stalled >70s without it in batch C |
| 22 | **Workspaces:** Screenshot paste, textbox text paste & wrapped note hint | **Fail** | `test_workspace_copy_paste.py::test_screenshot_paste_textbox_paste_and_wrapped_hint` | Assertion outdated: expects `'Instructions for this workspace'`, actual is `'e.g. Keep foil margin 2 mm clear'` |
| 23 | **Menu & Icons:** Standard native `QMenuBar`, no old toolbar, Lucide offline + license | **Pass** | `test_menu_and_icons.py` (3/3), live check | `super().menuBar() is w.menuBar()` verified |
| 24 | **Windows Explorer Icons & Hidden Items:** Native shell icons & `Show Hidden Items` toggle | **Pass** | `test_win_icons_and_hidden.py` (3/3) | — |
| 25 | **Windows Left Navigation Pane:** Home, Gallery, Pinned, Drives (no duplicate user folders), Network, Linux/WSL | **Pass** | `test_nav_pane.py` (3/3) | Live sync after pinning/unpinning in real Explorer not re-tested |
| 26 | **Phase 3:** Screenshot editor inside app window (no fullscreen), tools, styles, callout, measure, sequential 1–2–3 numbering, crop, undo/redo | **Pass** | `test_screenshot_editor.py` (2/2), `test_editor_v2.py` (3/3), live check | Opened & closed with `Esc` cleanly in live window |
| 27 | **Preview:** Resizable preview height, double-click / hold Large Preview overlay, Corel preview cache key | **Pass** | `test_preview_part2.py` (3/3) | Live CorelDRAW 2022 render against real CDR not run (`cdr-test-copies` missing) |
| 28 | **Label Panel UX:** Custom fields (all types), rename keeps data, `Reset to default`, remembered dropdowns, tag chips, help texts | **Pass** | `test_label_editor_part3.py` (2/2), `test_label_fields_ux.py` (3/3), live check | `QTest.mouseClick` expanded `More fields` cleanly |
| 29 | **VS Code & CorelDRAW Shortcuts:** Editable shortcuts, conflict warnings, reset, `Ctrl+Shift+P`, `Ctrl+P`, `Open Job in Workspace` | **Pass** | `test_vscode_corel_ux.py` (4/4) | — |
| 30 | **Unified Navigation:** History for folders & `@` jumps; blocked over menubar/dialogs/popups/editor/preview | **Pass** | `test_unified_navigation.py` (2/4), `test_back_forward_stability.py` (1/1), live check | `act_refresh` stays valid after Back mouse side button |
| 31 | **Unified Navigation:** Side buttons & swipe across all 3 panels + yield on sideways-scrollable `QLineEdit` | **Fail** | `test_unified_navigation.py` (2 deterministic failures) | Tests still reference detached legacy `win.inspector` and `widgetAt(10,10)` in `_send_hwheel` — **see Failure #3/#4 below** |
| 32 | **Panel Recovery Guard:** Home button (`Alt+Home`), restore strips, startup `Restore layout` banner, safe Editor→Search/Jobs/Links | **Pass** | `test_panel_recovery_guard.py` (3/3), `test_layout_recovery.py` (1/1), live check | All 3 panels restored via `Alt+Home` |
| 33 | **Context-Aware Zoom:** Main/numpad `Ctrl++/-/=/0`, `Ctrl+wheel`, UI/Files/Workspace/Editor/Preview targets, persistence, `75%/100%/150%` accessibility | **Pass** | `test_context_zoom.py` (1/1) | Physical trackpad pinch gesture not tested |
| 34 | **Animations Batch 1:** `<= 250 ms` clamp, `system`/`on`/`reduced`/`off` setting, panels, `More fields`, cards, zero Explorer per-item anims | **Pass** | `test_animations_batch1.py` (3/3) | — |
| 35 | **Save Prompt Modes & Phase 4 Bundle:** References & portable Resources modes, `prompt.md`, `report.pdf`, `labels.jsonl` (v0.2), checkboxes, cancel cleanup, no original paths leaked in all 3 files, PDF pagination | **Pass** | `test_prompt_export.py` (2/2), `test_save_prompt_modes.py` (4/4), `test_phase4_bundle.py` (4/4) | Zero leftover dirs on cancel; long notes/large images/many marks paginate cleanly |
| 36 | **Local Error Handler:** Logs to `<data_root>/logs/app_errors.log`, in-app `Unexpected Error` dialog with `Go Home` | **Pass** | `run_regression_matrix.py` | Only active **after** `DataStore` opens — see Failure #1 |
| 37 | **CorelDRAW preview safety:** Helper missing, CorelDRAW already open (`corel_busy`), hung worker timeout & PID-specific kill | **Pass** | `run_regression_matrix.py`, `test_corel_hang_mock.py` | Mocked PID `99999` killed on timeout; **real** CorelDRAW 2022 COM hang not tested |
| 38 | **Phase 5:** `corel_worker.exe` page/layer/object indexing, object tree & canvas hit-testing, `needs_review` on hash change, 2019 CDR dry run | **Not built** | Codebase & `docs/PLAN.md` | Blocked on owner placing 3–5 copies in `D:\Projects\sample-copies` |
| 39 | **Phase 6:** Extra previews (`pypdfium2` PDF/AI/EPS/PSD) & packaged double-click Windows app | **Not built** | `docs/PLAN.md` | Planned for Phase 6 |
| 40 | **Animations Batch 2:** Home ↔ Editor transition, Save success tick, thumbnail loading placeholders, Large preview open/close | **Not built** | `docs/PLAN.md` | Planned after Batch 1 |
| 41 | **App Icon Update:** Replace current icon with owner-selected option (3 icon options pending) | **Not built** | `docs/PLAN.md` | Current icon assets load (`test_menu_and_icons.py`) |
| 42 | **Physical failure modes:** Unplugging network share live, full disk (`ENOSPC`), physical Explorer drag/cut-paste, physical trackpad pinch & swipe | **Not tested** | Environment constraint | Cannot safely disconnect live share or fill user disk; simulated missing path `Q:\...` and file-blocker path passed |

---

## 3. Isolated Failure-Mode Test Results

Executed via `scratch/run_regression_matrix.py` + targeted subprocess checks (synthetic files only):

| Failure Scenario | Result | Observed Behaviour |
| --- | :---: | --- |
| Network / disconnected folder (`Q:\__does_not_exist__\...`) | **Pass** | Fell back safely to `C:\Users\User` without crash |
| Corrupt CDR / PNG / PDF files | **Pass** | No crash; `cdr_format='unknown_cdr'`, `thumb=('unknown_cdr', None)` |
| Unicode (`डिज़ाइन_吊牌_تصميم_{PRINT}, A&B #1.cdr`) & 238-char deep path | **Pass** | `deep_count=1`, `verify_ok=True`, `missing=[]` |
| Large folder (400 synthetic files) | **Pass** | `count=400`, `list_ms=166 ms`, `grid_ms=177 ms` |
| Missing file in Workspace during Resources export | **Pass** | Reported `['will_disappear.cdr']` in `missing_files` |
| Renamed / moved file SHA-256 recovery | **Pass** | Found by SHA-256 and relinked label cleanly |
| **Locked file when adding to Workspace** (`msvcrt.LK_NBLCK`) | **Fail** | **Unhandled `PermissionError: [Errno 13] Permission denied`** escaped `DataStore.add_workspace_file()` → `get_or_register_file()` → `compute_sha256()` |
| Locked file *already in* Workspace during Resources export | **Pass (with Low gap)** | Caught in `prompt_export.py:895`, recorded in `failed_files`, UI shows Warning dialog (`main_window.py:2207`). *Gap:* `verify_export_bundle()` itself still returns `ok: True` with empty `warnings` |
| Bad clipboard data (empty, folder URL, garbage MIME) | **Pass** | Returned `(False, False, False)` with no crash |
| Cancelling a Save Prompt Resources export | **Pass** | Stopped cleanly with `ExportCancelledError`; `leftover_dirs=0` |
| Read-only / unwritable save location (existing file blocking dir) | **Pass** | Raised clean `OSError [WinError 183]` without corrupting data |
| Damaged `config.json` (invalid JSON + wrong field types) | **Pass** | Recovered defaults cleanly (`theme`, `dict`, `list`) |
| **Damaged SQLite database at app startup** (`app/main.py`) | **Fail** | `DataStore(db_path)` runs **before** `install_error_handler()` (`app/main.py:40` vs `:53`). Subprocess exited `1` with raw `sqlite3.DatabaseError: file is not a database` on stderr and **no friendly dialog** (existing DB file was not overwritten) |
| CorelDRAW helper missing | **Pass** | Returned `None` gracefully without launching CorelDRAW |
| CorelDRAW already open (`is_corel_running=True` mock) | **Pass** | Emitted `('corel_busy', 'CorelDRAW is already open — showing embedded thumbnail.')` |
| CorelDRAW hung worker timeout (`test_corel_hang_mock.py`) | **Pass** | Timed out cleanly, emitted `timeout`, called `_kill_pid_if_corel(99999)` only for spawned PID |
| Backup, verify & full restore | **Pass** | `verify=True (Backup verified)` and restored cleanly |
| Local error log (`app_errors.log`) | **Pass** | Wrote timestamped traceback to `<data_root>/logs/app_errors.log` |
| Live window flow (`QTest.mouseClick` / `keyClicks` / `Alt+Home` / `BackButton`) | **Pass** | `more_open=True popup_vis=True ed_open=True ed_closed=True home_ok=True act_ok=True menubar_same=True` |
| Force-close / crash recovery marker on reopen | **Pass** | Status bar displayed automatic DB recovery message |
| **Original file SHA-256 integrity (7 synthetic files)** | **Pass** | `changed=[]` — every byte unchanged |

---

## 4. Silently Swallowed Errors Audit

Key broad/silent `except` blocks found across `app/db/`, `app/services/`, and `app/ui/`:

| Location | Pattern | Risk / Recommendation |
| --- | --- | --- |
| `app/db/store.py:384` | `except OSError: pass` on background SHA-256 update | Silent: if a file is temporarily locked during label save, hash stays stale with no log |
| `app/db/store.py:1595` | `except (ValueError, TypeError, json.JSONDecodeError): pass` | Returns `None` crop silently on corrupt `crop_json` |
| `app/services/corel_preview.py:52, 75, 101, 196` | `except Exception: return False / pass` | Hides `tasklist`, `taskkill`, `csc.exe` compile errors, and `proc.kill()` failures — user cannot see *why* compile/kill failed |
| `app/services/backup.py:164` | `except (OSError, json.JSONDecodeError): pass` | Marks backup `valid: False` without recording the parse error reason |
| `app/services/backup.py:183` | `except (OSError, json.JSONDecodeError): return 0` | Safely skips GC when a manifest is unreadable, but does not log which manifest |
| `app/services/bundle_export.py:858, 870` | `except Exception: pass / continue` in `_extract_pdf_text` | Falls back to zlib/latin-1 silently if `QPdfDocument` fails |
| `app/services/cdr_format.py:94, 133, 136` | `except Exception / BadZipFile: return None / continue` | Expected fallback for corrupt artwork, though no debug log records why a preview failed |
| `app/services/thumbnails.py:122, 136` | `except Exception: return None` | Expected icon fallback for unreadable SVG/raster; silent |
| `app/services/win_icons.py:158` | `except Exception: return None` | Shell COM icon fallback; silent |
| `app/services/win_nav.py:72, 164, 186` | `except Exception: return []` | Silent if PowerShell/WSL query fails; Explorer pane omits pinned/WSL items with no explanation |
| `app/ui/animations.py:38` | `except Exception: return True` | Benign fallback for Windows SPI animation query |
| `app/ui/explorer_pane.py:661` | `except Exception: statuses = {}` | **Hides DB read failures** as if all files were `unlabeled` (could confuse user) |
| `app/ui/explorer_pane.py:791` | `except Exception: pass` | Intended to ignore late thumbnail signals after DB close; should catch closed-DB specifically |
| `app/ui/workspace_pane.py:915` | `except Exception: marks_cnt = 0` | Hides DB error by showing 0 marks on card |
| `app/ui/error_handler.py:84, 109` | `except Exception: pass` | Acceptable last-resort guard inside error dialog / stderr write |

*Clean by comparison:* `app/services/prompt_export.py:443` cleans up the partial temp file and **re-raises** the original exception (not swallowed). `app/services/backup.py:302` cleans staging and **re-raises**.

---

## 5. Failures Ranked by Severity

### Critical (Data loss or original-file corruption)
- *None found.* All 7 synthetic originals verified byte-for-byte unchanged via SHA-256. Corrupt DB is never overwritten.

### High
1. **Corrupt SQLite DB crashes startup before `error_handler` is installed**
   - *Where:* `app/main.py:40` (runs before `install_error_handler()` at line `53`).
   - *Effect:* App exits with code `1` and raw stderr traceback; user sees no friendly dialog, no recovery guidance (restore backup), and no entry in `app_errors.log`.
2. **Unhandled `PermissionError` when adding a locked file to Workspace**
   - *Where:* `app/db/store.py:1341` → `get_or_register_file(compute_hash=True)` → `app/services/filesystem.py:53`.
   - *Effect:* Dropping/adding a file locked by CorelDRAW or another app triggers an unhandled `PermissionError` instead of adding path-only with a deferred hash or showing a clear warning.

### Medium
3. **`test_unified_navigation.py` fails 2 deterministic assertions**
   - `test_side_buttons_and_swipe_work_across_all_three_panels_without_clicking` (`line 159`): references legacy detached `win.inspector.note_edit.viewport()` instead of the active `win.workspace_inspector`.
   - `test_swipe_yields_when_widget_scrolls_sideways` (`line 278`): `_resolve_target_widget()` queries `QApplication.widgetAt(globalPos)` (`(10, 10)`) rather than the target `client_edit`, allowing horizontal swipe to navigate Back unexpectedly during the test.
4. **Silent error fallbacks that mask real DB/system problems**
   - `app/ui/explorer_pane.py:661` (renders all files as `unlabeled` on DB error), `app/ui/workspace_pane.py:915` (shows `0` marks on DB error), `app/services/corel_preview.py:52, 75, 101` (hides `csc.exe` compile errors and `taskkill` errors).

### Low
5. **Outdated placeholder assertion in `test_workspace_copy_paste.py:164`**
   - Expects `'Instructions for this workspace'`, while a later change updated it to `'e.g. Keep foil margin 2 mm clear'`. Functionality (text paste + wrapped placeholder) works.
6. **Flaky test under full-suite load: `test_multi_workspace.py::test_workspace_initials_and_collapsed_strip_drop`**
   - Failed once in batch A (`task-2859`), passed 4/4 standalone (`task-2915`). Likely timing/animation settle sensitivity.
7. **`verify_export_bundle()` does not factor `failed_files` into its return dict**
   - `app/services/bundle_export.py:883`: returns `ok: True` with empty `warnings` even when a locked file failed to copy (UI `main_window.py:2207` *does* catch `res.failed_files` and displays a Warning dialog, so end-users are still warned).
8. **`test_copy_cut_paste_files_duplicates_and_undo` stalled without `QT_QPA_PLATFORM=offscreen`**
   - Hung >70s in batch C (`task-2919`) against live Windows clipboard; passed immediately with `offscreen` (`task-2973`).

---

## 6. Recommended Next Steps (Awaiting Owner Approval)
1. Fix **High #1** (move startup error handling / corrupt-DB friendly dialog offering Restore Backup before `DataStore()`).
2. Fix **High #2** (handle `PermissionError` in `get_or_register_file` / `add_workspace_file` gracefully so locked files don't crash or drop).
3. Update **Medium #3** (`test_unified_navigation.py` for `workspace_inspector` + double-check real swipe yielding) and **Low #5** (placeholder assertion) + **Low #7** (`verify_export_bundle` warning for `failed_files`).
4. Add lightweight local logging to **Medium #4** (`explorer_pane.py:661`, `corel_preview.py`, `backup.py`, `win_nav.py`) without spamming dialogs.
5. Investigate **Low #6** flaky animation settle and **Low #8** Windows clipboard stall.
6. Place 3–5 old CDR copies in `D:\Projects\sample-copies` when ready for the Phase 5 dry run.

---

## 7. Post-Rename & Fix Verification (2026-12-28)

After verifying the application name `Labelit` (`%LOCALAPPDATA%\Labelit`, `D:\Labelit-Backups`, taskbar ID `Labelit.App.1`):

- **High #1 Fixed:** `app/main.py` now initializes `QApplication` and logs/shows a calm `Labelit — Database Error` recovery dialog (with **Open Backup Folder** / **Open Data Folder** / **Close**) before `DataStore(...)`, without modifying or overwriting a corrupt DB. Verified via isolated subprocess test (`EXIT=1`, dialog shown, `app_errors.log` written, DB bytes intact).
- **High #2 Fixed:** `app/db/store.py` (`get_or_register_file`) catches `OSError` / `PermissionError` when hashing a locked file, logs a warning, and stores `sha256=None` instead of crashing. Verified with `msvcrt.LK_NBLCK` (`LOCKED_ADD_OK: lk.cdr sha256= None`).
- **Medium #3 Fixed:** `tests/test_unified_navigation.py` updated to target the active `win.workspace_inspector` (`note_edit`, `client_edit`) instead of detached legacy `win.inspector`. Passed **4/4**.
- **Medium #4 Fixed:** Added `logging.warning` to previously silent catches in `corel_preview.py`, `explorer_pane.py`, and `workspace_pane.py`.
- **Low #5 Fixed:** `tests/test_workspace_copy_paste.py` placeholder assertion updated to match `'Keep foil margin 2 mm clear'`. Passed **2/2** (`offscreen`).
- **Low #6 Fixed:** `workspace_pane.py` skips unnecessary widen/collapse animation when already collapsed (`width <= 52`), and `test_multi_workspace.py` gives the animation settle loop `1.5s` headroom under heavy load. Passed **4/4**.
- **Low #7 Fixed:** `verify_export_bundle()` now accepts `failed_files` and emits warning strings. Verified (`EXPORT_FAILED: 1`, warning emitted).
- **Live Data Migration Verified:** Consistent SQLite backup created and restore-verified in `D:\Labelit-Backups\backup_2026-12-28_223144_pre_rename`; copied to `%LOCALAPPDATA%\Labelit` with `ROW_COUNT_DIFFS={}`. Old folders and shortcut kept intact pending owner confirmation.

---

## 8. Bug Hunt & Full Regression Pass (2026-12-29)

Ran **only on isolated synthetic temp files, DBs, configs, and output folders** — zero real labels or originals touched.

### Status of the 8 Specifically Reported Problems

| Reported Issue | Result | Notes |
| --- | :---: | --- |
| Back/Forward crash (`deleted QAction`) | **Fixed / Verified** | 6 rapid folder + workspace + editor round-trips + `nav_back()` / `nav_forward()`; `act_refresh` stays valid. `test_back_forward_stability.py` passes. |
| Stuck screen with panels missing | **Fixed / Verified** | Hiding all 3 panels leaves clickable restore strips; `Alt+Home` restores all 3 cleanly. `test_panel_recovery_guard.py` & `test_layout_recovery.py` pass. |
| Slowness | **Fixed / Verified** | 1,000-file synthetic folder: `list=238 ms`, `grid=108 ms`; note typing max keystroke `53.1 ms`; cold synthetic startup `2.4–2.8 s` (initial Qt + Windows shell icon init). |
| Stuck selection in Workspace | **Fixed / Verified** | Click selects 1 card; `Esc` / empty-space / outside click clears; Ctrl/Shift multi-select; right panel unchanged. `test_selection_behavior.py` passes. |
| Status colours not updating | **Fixed / Verified** | Immediate updates on add, remove, undo remove, clear, delete workspace, undo delete, switch workspace, export, and startup repair. Right panel clearly labeled `Workspace Status`. |
| `"Done"` after export is deleted | **Fixed (including race condition)** | Deleting last reachable export reverts to `In progress` / `Unlabeled`; unreachable drives & legacy `Done` kept safe. **New race bug found & fixed below.** |
| Half-typed style tags | **Fixed / Verified** | `TagChipsEditor` commits only on `Enter`, `,`, completer pick, or leaving field; bad suggestions deletable via right-click. |
| Reversed-looking scroll bars | **Fixed / Verified** | Dark track `#181818` vs solid handle `#424242` (higher luminance on dark; `#F4F6F9` vs `#C1C1C1` on light). |

### Bugs Found & Fixed (in priority order, separate commits)

| Severity | Bug & Steps to Reproduce | Root Cause | Fix & Commit | Test |
| --- | --- | --- | --- | --- |
| **Data safety / High** | Corrupt SQLite DB left an open OS file handle on Windows (`WinError 32` when replacing/deleting the file). Steps: open a non-SQLite file with `DataStore(bad_db, lib)`. | `DataStore.__init__()` ran `_init_schema()` without closing `self.conn` if `sqlite3.DatabaseError` was raised. | Wrapped PRAGMAs + `_init_schema()` in `try/except` that closes `self.conn` before re-raising. | `test_store_and_paths.py::test_corrupt_db_closes_handle_without_overwrite` |
| **Crash / High** | Re-hashing an **already-registered** file while locked (`msvcrt.LK_NBLCK`, e.g., open in CorelDRAW) raised unhandled `PermissionError`. | Only the new-file branch of `get_or_register_file()` caught `OSError`; line 249 (`else:` branch) was unguarded. | Caught `OSError`, logged warning, kept prior DB hash. | `test_store_and_paths.py::test_locked_existing_file_rehash_does_not_crash` |
| **Wrong result / Medium** | Pressing **Refresh** (`F5`) right after deleting an export folder while a startup or activation export check was already running silently dropped the refresh, leaving `Done` stuck. Caught by full pytest baseline (`test_done_depends_on_export_and_refresh_updates_ui:174`). | `_check_exports_in_background()` returned early when `_export_check_in_flight` was `True` without queuing a follow-up check. | Added `_export_check_pending` flag so forced Refresh queues one fresh run immediately when the in-flight check ends. | `test_export_done_tracking_and_tags.py::test_done_depends_on_export_and_refresh_updates_ui` |
| **Stale tests / Low** | `test_multi_workspace.py:246` expected `back_btn` absent (before Explorer top bar returned); `test_ui_smoke.py:74` expected `"Save Prompt"` (before `References` / `Resources` buttons). | Tests weren't updated after approved UI changes. | Updated both assertions to match current approved controls. | `test_multi_workspace.py`, `test_ui_smoke.py`, `test_menu_and_icons.py` |

### Stress & Failure-Mode Checks (Synthetic Data Only)
- **Pass:** Scrollbar contrast (Dark & Light), 1,000-file folder (`list=238 ms`, `grid=108 ms`), 6× Back/Forward + editor round-trips, panel restore strips + `Alt+Home`, note typing (`max=53.1 ms`), Workspace selection + `Esc`, disconnected drive `Q:\` + unreachable UNC `\\__no_such_host__`, locked file add to Workspace, corrupt CDR (`unknown_cdr`, `None`), cancelled Resources export (`leftover=0`, stays `in_progress`), Style Tags no half-typed words, missing file during export, original synthetic file SHA-256 unchanged (`changed=[]`), damaged `config.json` recovery, damaged SQLite DB preserved without overwrite, force-close `.running` marker.

### What Wasn't Fixed / Couldn't Be Tested
- **Not fixed (known lower-priority notes):** Cold synthetic startup is `~2.4–2.8 s` (mostly first-time Qt + Windows shell icon init); `test_multi_workspace.py` drag test emits PySide6 deprecation warnings for the 5-arg `QDragEnterEvent` constructor.
- **Not tested (physical/external limits):** Physically unplugging the live network share, truly full disk (`ENOSPC`), physical two-finger trackpad swipe/pinch hardware gestures, live CorelDRAW 2022 COM hang against `D:\Projects\sample-copies` (folder not yet populated), and Phase 5/6 unbuilt features.
