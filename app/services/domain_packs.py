"""Portable Domain Pack loader, registry, auto-icon matcher, and prompt renderer.

Built-in JSON packs live under ``app/domains/*.json``; user custom packs may be
placed in ``%LOCALAPPDATA%/Labelit/domains/*.json`` to extend or override them
without touching source code.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

BUILTIN_DOMAINS_DIR = Path(__file__).resolve().parents[1] / "domains"
DEFAULT_DOMAIN_ID = "graphic_packaging"

_PACK_ORDER = (
    "graphic_packaging",
    "ui_ux_product",
    "software_qa",
    "photo_video",
    "research_docs",
    "general",
)

# Keyword → verified bundled Lucide SVG icon name (used for beginner-friendly auto-icons)
_LABEL_ICON_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("tag", "label", "keyword", "style"), "tag"),
    (("brand", "client", "customer", "company", "org", "project", "job", "module"), "briefcase"),
    (("note", "comment", "summary", "desc", "repro", "reason"), "message-square"),
    (("status", "approval", "review", "triage", "stage", "select"), "circle-check"),
    (("date", "time", "deadline", "created", "updated", "schedule"), "clock"),
    (("code", "bug", "issue", "error", "api", "service", "script"), "file-code"),
    (("image", "photo", "media", "thumb", "frame", "shot", "video"), "file-image"),
    (("color", "grade", "theme", "palette", "foil"), "palette"),
    (("crop", "ratio", "size", "dimension", "aspect"), "crop"),
    (("workflow", "step", "flow", "pipeline", "process"), "workflow"),
    (("link", "url", "source", "ref", "citation"), "link"),
    (("doc", "paper", "study", "topic", "book", "report"), "book-open"),
    (("folder", "category", "group", "bucket"), "folder"),
    (("priority", "severity", "level", "weight", "prod", "env", "state"), "sliders-horizontal"),
    (("platform", "screen", "layout", "design", "type", "layer"), "layers"),
    (("number", "count", "price", "cost", "score", "qty", "hash"), "hash"),
)

_TYPE_ICON_FALLBACKS = {
    "short_text": "type",
    "long_text": "file-text",
    "dropdown": "sliders-horizontal",
    "multi_select": "layers",
    "checkbox": "square-check",
    "number": "hash",
    "date": "clock",
    "tags": "tag",
}


def auto_icon_for_field_label(label: str, field_type: str = "") -> str:
    """Return a bundled Lucide icon name inferred deterministically from a field label."""
    low = (label or "").strip().lower()
    if low:
        for keywords, icon_name in _LABEL_ICON_RULES:
            if any(kw in low for kw in keywords):
                return icon_name
    return _TYPE_ICON_FALLBACKS.get((field_type or "").lower(), "tag")


@dataclass(frozen=True, slots=True)
class DomainPack:
    """Portable, domain-specific configuration for fields, steps, tags, and prompts."""

    id: str
    name: str
    description: str
    icon: str
    status_pipeline: tuple[dict[str, str], ...] = ()
    default_fields: tuple[dict[str, Any], ...] = ()
    workflow_steps: tuple[dict[str, str], ...] = ()
    link_types: tuple[dict[str, str], ...] = ()
    element_tags: tuple[str, ...] = ()
    prompt_template: str = ""
    is_builtin: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, is_builtin: bool = True) -> DomainPack:
        pid = str(data.get("id") or "").strip()
        name = str(data.get("name") or pid).strip()
        if not pid or not name:
            raise ValueError("Domain pack must include non-empty 'id' and 'name'.")
        return cls(
            id=pid,
            name=name,
            description=str(data.get("description") or "").strip(),
            icon=str(data.get("icon") or "folder").strip(),
            status_pipeline=tuple(dict(x) for x in (data.get("status_pipeline") or [])),
            default_fields=tuple(dict(x) for x in (data.get("default_fields") or [])),
            workflow_steps=tuple(dict(x) for x in (data.get("workflow_steps") or [])),
            link_types=tuple(dict(x) for x in (data.get("link_types") or [])),
            element_tags=tuple(str(x).strip() for x in (data.get("element_tags") or []) if str(x).strip()),
            prompt_template=str(data.get("prompt_template") or "").strip(),
            is_builtin=is_builtin,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "icon": self.icon,
            "status_pipeline": [dict(x) for x in self.status_pipeline],
            "default_fields": [dict(x) for x in self.default_fields],
            "workflow_steps": [dict(x) for x in self.workflow_steps],
            "link_types": [dict(x) for x in self.link_types],
            "element_tags": list(self.element_tags),
            "prompt_template": self.prompt_template,
        }


_BUILTIN_CACHE: dict[str, DomainPack] | None = None


def _load_dir(folder: Path, *, is_builtin: bool) -> dict[str, DomainPack]:
    out: dict[str, DomainPack] = {}
    if not folder.is_dir():
        return out
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
    except OSError:
        return out
    for entry in entries:
        if not entry.name.endswith(".json") or not entry.is_file(follow_symlinks=False):
            continue
        try:
            raw = json.loads(Path(entry.path).read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                pack = DomainPack.from_dict(raw, is_builtin=is_builtin)
                out[pack.id] = pack
        except Exception as exc:
            _log.warning("Skipping invalid domain pack %s: %s", entry.path, exc)
    return out


def load_builtin_packs(*, force_reload: bool = False) -> dict[str, DomainPack]:
    global _BUILTIN_CACHE
    if force_reload or _BUILTIN_CACHE is None:
        _BUILTIN_CACHE = _load_dir(BUILTIN_DOMAINS_DIR, is_builtin=True)
    return dict(_BUILTIN_CACHE)


def load_all_packs(user_dir: Path | None = None) -> list[DomainPack]:
    """Return built-in + optional user custom packs in a stable user-friendly order."""
    merged = load_builtin_packs()
    if user_dir is not None:
        merged.update(_load_dir(Path(user_dir), is_builtin=False))

    order_index = {pid: idx for idx, pid in enumerate(_PACK_ORDER)}
    return sorted(
        merged.values(),
        key=lambda p: (0 if p.id in order_index else 1, order_index.get(p.id, 999), p.name.lower()),
    )


def get_domain_pack(domain_id: str | None, *, user_dir: Path | None = None) -> DomainPack:
    """Resolve ``domain_id`` safely, falling back to default/general if missing."""
    target = (domain_id or "").strip() or DEFAULT_DOMAIN_ID
    merged = load_builtin_packs()
    if user_dir is not None:
        merged.update(_load_dir(Path(user_dir), is_builtin=False))
    if target in merged:
        return merged[target]
    return merged.get(DEFAULT_DOMAIN_ID) or merged["general"]


def save_user_pack(pack: DomainPack, user_dir: Path) -> Path:
    """Persist a custom user Domain Pack atomically as JSON."""
    folder = Path(user_dir)
    folder.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(ch for ch in pack.id.lower() if ch.isalnum() or ch in ("_", "-")) or "custom"
    target = folder / f"{safe_id}.json"
    tmp = folder / f"{safe_id}.json.tmp"
    tmp.write_text(json.dumps(pack.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target


def render_domain_prompt_header(pack: DomainPack, workspace_name: str = "") -> str:
    """Render the pack's structured LLM prompt preamble for a workspace."""
    ws_label = (workspace_name or "").strip() or "Workspace"
    tpl = pack.prompt_template.strip()
    if not tpl:
        return f"Workspace: {ws_label}"
    try:
        return tpl.format(workspace_name=ws_label)
    except (KeyError, ValueError):
        return tpl
