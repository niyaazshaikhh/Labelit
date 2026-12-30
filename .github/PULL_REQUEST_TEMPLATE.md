## Summary

<!-- Describe what this PR changes and why. -->

## Type of Change

- [ ] Bug fix
- [ ] Feature / Domain Pack / FileTypeAdapter
- [ ] Performance or architecture refactor
- [ ] Documentation

## Checklist

- [ ] Original user files are never modified, moved, renamed, or overwritten.
- [ ] Zero synchronous SMB/UNC/WSL probes on the UI thread.
- [ ] Colors use `theme_colors()` (Dark Modern & Light parity preserved).
- [ ] No stray `}}` in plain QSS literals and no nested `QGraphicsOpacityEffect`.
- [ ] Literal `&` escaped as `&&` in Qt menus/buttons.
- [ ] No personal paths, usernames, LAN IPs, credentials, or sensitive screenshots.
- [ ] Relevant tests / `scripts/verify_all.ps1` pass with zero forbidden Qt warnings.
