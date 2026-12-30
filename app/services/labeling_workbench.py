"""Domain-agnostic labeling presets (Ctrl+1..9) and multi-format annotation spans.

Supports unified, non-destructive annotations across PDFs (page markers),
code/text (line spans), and audio/video (timestamp markers), plus portable
one-click macro presets scoped per Domain Pack.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

VALID_SPAN_KINDS = ("pdf_page", "text_span", "media_timestamp")


# ---------------------------------------------------------------------------
# Multi-format Annotation Spans
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AnnotationSpan:
    """Unified locator for PDF page, code/text line span, or media timestamp notes."""

    kind: str  # "pdf_page" | "text_span" | "media_timestamp"
    anchor: dict[str, Any]
    label: str = ""
    tag: str = ""
    note: str = ""
    color: str = ""
    id: str = ""
    created_at: str = ""

    def formatted_anchor(self) -> str:
        return format_annotation_anchor(self.kind, self.anchor)

    def to_llm_line(self) -> str:
        return annotation_to_llm_line(self.kind, self.anchor, label=self.label, tag=self.tag, note=self.note)


def _format_ms(ms: int) -> str:
    total_s = max(0, int(ms) // 1000)
    hours, rem = divmod(total_s, 3600)
    mins, secs = divmod(rem, 60)
    if hours:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def make_pdf_annotation(
    page: int,
    *,
    label: str = "",
    tag: str = "",
    note: str = "",
    color: str = "",
) -> AnnotationSpan:
    p = int(page)
    if p < 1:
        raise ValueError("PDF page number must be >= 1.")
    return AnnotationSpan(
        kind="pdf_page",
        anchor={"page": p},
        label=label.strip(),
        tag=tag.strip(),
        note=note.strip(),
        color=color.strip(),
    )


def make_text_span_annotation(
    start_line: int,
    end_line: int | None = None,
    *,
    label: str = "",
    tag: str = "",
    note: str = "",
    color: str = "",
) -> AnnotationSpan:
    s = int(start_line)
    e = s if end_line is None else int(end_line)
    if s < 1 or e < s:
        raise ValueError("Text span requires 1 <= start_line <= end_line.")
    return AnnotationSpan(
        kind="text_span",
        anchor={"start_line": s, "end_line": e},
        label=label.strip(),
        tag=tag.strip(),
        note=note.strip(),
        color=color.strip(),
    )


def make_timestamp_annotation(
    start_ms: int,
    end_ms: int | None = None,
    *,
    label: str = "",
    tag: str = "",
    note: str = "",
    color: str = "",
) -> AnnotationSpan:
    s = int(start_ms)
    if s < 0:
        raise ValueError("Timestamp start_ms must be >= 0.")
    anchor: dict[str, Any] = {"start_ms": s}
    if end_ms is not None:
        e = int(end_ms)
        if e < s:
            raise ValueError("Timestamp end_ms must be >= start_ms.")
        anchor["end_ms"] = e
    return AnnotationSpan(
        kind="media_timestamp",
        anchor=anchor,
        label=label.strip(),
        tag=tag.strip(),
        note=note.strip(),
        color=color.strip(),
    )


def format_annotation_anchor(kind: str, anchor: dict[str, Any]) -> str:
    if kind == "pdf_page":
        return f"p.{int(anchor.get('page', 1))}"
    if kind == "text_span":
        s = int(anchor.get("start_line", 1))
        e = int(anchor.get("end_line", s))
        return f"L{s}" if e == s else f"L{s}–L{e}"
    if kind == "media_timestamp":
        s = int(anchor.get("start_ms", 0))
        end = anchor.get("end_ms")
        if end is None or int(end) == s:
            return _format_ms(s)
        return f"{_format_ms(s)}–{_format_ms(int(end))}"
    return ""


def annotation_to_llm_line(
    kind: str,
    anchor: dict[str, Any],
    *,
    label: str = "",
    tag: str = "",
    note: str = "",
) -> str:
    loc = format_annotation_anchor(kind, anchor)
    parts = [f"[{loc}]" if loc else f"[{kind}]"]
    if tag:
        parts.append(f"#{tag}")
    if label:
        parts.append(label)
    if note:
        parts.append(f"— {note}")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# One-Click Label Presets / Macro Stamps (Ctrl+1..9)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LabelPreset:
    """Quick macro stamp applying status, tags, and field overrides in one click/key."""

    slot: int  # 1..9
    name: str
    status: str = ""
    tags: tuple[str, ...] = ()
    fields: dict[str, Any] = field(default_factory=dict)
    domain_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": int(self.slot),
            "name": self.name,
            "status": self.status,
            "tags": list(self.tags),
            "fields": dict(self.fields),
            "domain_id": self.domain_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LabelPreset:
        slot = int(data.get("slot", 0))
        if not 1 <= slot <= 9:
            raise ValueError(f"Preset slot must be 1..9, got {slot}")
        name = str(data.get("name") or f"Preset {slot}").strip()
        raw_tags = data.get("tags") or []
        tags = tuple(str(t).strip() for t in raw_tags if str(t).strip())
        fields = dict(data.get("fields") or {}) if isinstance(data.get("fields"), dict) else {}
        return cls(
            slot=slot,
            name=name,
            status=str(data.get("status") or "").strip(),
            tags=tags,
            fields=fields,
            domain_id=str(data.get("domain_id") or "").strip(),
        )


def default_presets_for_domain(domain_id: str = "graphic_packaging") -> list[LabelPreset]:
    did = (domain_id or "graphic_packaging").strip()
    if did == "software_qa":
        return [
            LabelPreset(1, "Critical Bug", status="in_progress", tags=("bug", "critical"), fields={"product": "Critical"}, domain_id=did),
            LabelPreset(2, "Regression", status="in_progress", tags=("regression",), fields={"design_type": "Regression"}, domain_id=did),
            LabelPreset(3, "Verified Fixed", status="done", tags=("verified",), fields={"approval_status": "Verified"}, domain_id=did),
        ]
    if did == "ui_ux_product":
        return [
            LabelPreset(1, "Needs Critique", status="in_progress", tags=("review",), fields={"approval_status": "Critique"}, domain_id=did),
            LabelPreset(2, "Changes Asked", status="in_progress", tags=("revise",), fields={"approval_status": "Changes asked"}, domain_id=did),
            LabelPreset(3, "Approved", status="done", tags=("approved",), fields={"approval_status": "Approved"}, domain_id=did),
        ]
    return [
        LabelPreset(1, "In Progress", status="in_progress", tags=(), fields={"approval_status": "Draft"}, domain_id=did),
        LabelPreset(2, "Changes Asked", status="in_progress", tags=("revision",), fields={"approval_status": "Changes asked"}, domain_id=did),
        LabelPreset(3, "Approved", status="done", tags=("approved",), fields={"approval_status": "Approved"}, domain_id=did),
    ]


def load_label_presets(path: Path, *, domain_id: str = "graphic_packaging") -> dict[int, LabelPreset]:
    """Load saved presets keyed by slot (1..9), falling back to domain defaults."""
    target = Path(path)
    if target.is_file():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                out: dict[int, LabelPreset] = {}
                for item in raw:
                    if isinstance(item, dict):
                        p = LabelPreset.from_dict(item)
                        out[p.slot] = p
                if out:
                    return out
        except Exception as exc:
            _log.warning("Failed reading label presets %s: %s", target, exc)
    return {p.slot: p for p in default_presets_for_domain(domain_id)}


def save_label_presets(presets: list[LabelPreset] | dict[int, LabelPreset], path: Path) -> Path:
    items = list(presets.values()) if isinstance(presets, dict) else list(presets)
    items.sort(key=lambda p: p.slot)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps([p.to_dict() for p in items], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target
