# Contributing to Labelit

Thank you for contributing to **Labelit**! Please read [AGENTS.md](AGENTS.md) and [ARCHITECTURE.md](ARCHITECTURE.md) before making structural changes.

---

## Development Setup

```powershell
git clone https://github.com/niyaazshaikhh/Labelit.git
cd Labelit
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -IncludeDev
```

Run the app with console logging:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -Console
```

Run the single-command verification gate (Phases 2–10, including zero-Qt-warning and theme parity checks):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\verify_all.ps1
```

---

## Common Extension Recipes

### 1. Add a Domain Pack (no Python changes needed)
Create a JSON file under `app/domains/` (or `%LOCALAPPDATA%\Labelit\domains\` for local packs) matching the structure in `app/domains/general.json`. Verify every icon name matches an SVG in `app/assets/icons/lucide/`.

### 2. Add a `FileTypeAdapter` Plugin
Subclass `FileTypeAdapter` in `app/services/file_adapters.py` (or register dynamically via `register_adapter()`). Declare `id`, `name`, `extensions`, `icon`, `editor_mode`, and `supports_thumbnail`, keeping heavy optional libraries lazily imported inside methods.

### 3. Add a Keyboard Action
Register the shortcut in `app/ui/shortcuts.py` and its icon/label/tooltip metadata in `app/ui/action_registry.py`. Run `tests/test_design_guardrails_phase9.py` to confirm zero icon/shortcut drift.

### 4. Database Changes
- Keep migrations strictly idempotent in `app/db/schema_migrations.py`.
- Keep `app/db/schema.sql` valid standalone.
- Put domain queries in the matching `app/db/*_repo.py` mixin and expose through `DataStore` (`app/db/store.py`).

---

## Pull Request Checklist

- [ ] Originals are **never** modified, moved, renamed, or overwritten.
- [ ] Zero synchronous SMB/UNC/WSL probes on the UI thread.
- [ ] Colors come from `theme_colors()` (Dark Modern & Light parity preserved).
- [ ] No stray `}}` in plain QSS literals and no nested `QGraphicsOpacityEffect`.
- [ ] Literal `&` escaped as `&&` in Qt menus/buttons; `✓` prefix + accent icon for checkable menu items.
- [ ] No personal usernames, LAN IPs, drive paths, or credentials in code, tests, docs, or screenshots.
- [ ] `scripts/verify_all.ps1` passes with **zero** forbidden Qt runtime warnings.
