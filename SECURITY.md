# Security & Privacy Policy

## Design Principles

- **Offline-first:** Labelit operates entirely locally with zero telemetry, analytics, or background network calls.
- **Non-destructive:** Original user files are never modified, moved, renamed, or overwritten.
- **Local storage isolation:** Live SQLite databases, pasted screenshots, overlays, caches, and backups live under `%LOCALAPPDATA%\Labelit\`.
- **Safe network handling:** Mapped SMB/UNC paths are probed asynchronously off the UI thread so unreachable shares cannot freeze the application.

## Reporting a Vulnerability

Please report security concerns privately by opening a **GitHub Security Advisory** on https://github.com/niyaazshaikhh/Labelit/security/advisories/new rather than posting sensitive details in a public issue.
