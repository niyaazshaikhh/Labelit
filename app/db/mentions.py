"""Canonical persistence format for @-references inside notes.

Stored inside `file_labels.note` as `[[ref:<file_uuid>|<fallback_name>]]`.
Using the stable file UUID guarantees links survive file rename or move;
the UI renders the LIVE filename from SQLite wherever available.
"""

from __future__ import annotations

import re

REF_TOKEN_RE = re.compile(r"\[\[ref:((?:ws:|wf:)?[0-9a-fA-F\-]{8,64})(?:\|([^\]]*))?\]\]")


def format_ref_token(file_id: str, fallback_name: str = "") -> str:
    safe_name = (fallback_name or "").replace("]", "").replace("|", "").strip()
    if safe_name:
        return f"[[ref:{file_id}|{safe_name}]]"
    return f"[[ref:{file_id}]]"


def extract_ref_ids(note_text: str) -> list[str]:
    """Return unique target file UUIDs referenced in `note_text`, in order."""
    seen: set[str] = set()
    ordered: list[str] = []
    for match in REF_TOKEN_RE.finditer(note_text or ""):
        fid = match.group(1)
        if fid not in seen:
            seen.add(fid)
            ordered.append(fid)
    return ordered


def note_plain_display(note_text: str, name_lookup: dict[str, str] | None = None) -> str:
    """Replace `[[ref:id|fallback]]` tokens with readable `@filename` text."""
    lookup = name_lookup or {}

    def _repl(m: re.Match[str]) -> str:
        fid = m.group(1)
        fallback = m.group(2) or fid[:8]
        return "@" + lookup.get(fid, fallback)

    return REF_TOKEN_RE.sub(_repl, note_text or "")
