# Labelit

Personal, fully offline Windows desktop workspace for labeling, linking, and annotating design files (`.cdr` and supporting formats) and exporting structured training data bundles.

Original files are **never modified, moved, renamed, or re-saved**.

## Docs

- [Build Plan & Phase 5 Safeguards](docs/PLAN.md)
- [`labels.jsonl` Schema Draft](docs/LABELS_SCHEMA.md)
- [Phase 0 CorelDRAW Read-Only Proof](docs/phase0_proof/README.md)

## Storage & Backup Layout

- **Live local storage** (fast, avoids SMB SQLite locking): `%LOCALAPPDATA%\Labelit\`
  - `db/labelit.sqlite` (SQLite WAL)
  - `media/` (copied screenshots/attachments)
  - `cache/thumbnails/` (regenerable disk thumbnail cache)
  - `config.json` (library root, backup folder, retention count)
- **Automatic backups on close:** Dated, SHA-256-verified snapshots of both `labelit.sqlite` and `media/` saved **outside** the Git project folder in `D:\Labelit-Backups` (configurable in **Tools → Settings & Backups**). Keeps the **latest 10 backups**, plus **1 backup per day for 30 days**.
- **Portable file paths:** Paths inside the configured library root (`D:\Projects`) are stored relative with `/` separators so labels survive drive-letter changes or moving to another PC.

## Running (Phase 1)

From ``:

```powershell
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m app.main
```

## Running Tests

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m pytest -q
```

## Open-Source Libraries & Licences

| Library | Purpose | Licence |
| --- | --- | --- |
| Python 3.13 | Runtime | PSF License 2.0 |
| PySide6 (Qt for Python) | Desktop UI, file explorer, SVG rendering, canvas | LGPLv3 |
| Pillow | Image validation & thumbnail generation | MIT-CMU (HPND) |
| Lucide Icons (`app/assets/icons/lucide/`) | Bundled offline UI & editor SVG icons | ISC License |
| SQLite (stdlib `sqlite3`) | Local relational database & snapshots | Public Domain |
| pytest | Automated test suite | MIT |
