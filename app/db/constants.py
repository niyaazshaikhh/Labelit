"""Shared database schema constants and timestamp helpers."""

from __future__ import annotations

from datetime import datetime, timezone

SCHEMA_VERSION = "2"

DEFAULT_ELEMENT_TYPES = (
    "logo",
    "brand name",
    "price",
    "size",
    "barcode",
    "body text",
    "safe margin",
    "emboss area",
    "foil area",
)

VALID_STATUSES = ("unlabeled", "in_progress", "done")
VALID_LINK_TYPES = (
    "same_job",
    "same_brand_set",
    "revision_of",
    "dai_punch_sheet_of",
    "approved_version_of",
    "inspired_by",
    "custom",
)
LINK_TYPE_LABELS = {
    "same_job": "Same job",
    "same_brand_set": "Same brand / set",
    "revision_of": "Revision of",
    "dai_punch_sheet_of": "Dai / Punch / Sheet of",
    "approved_version_of": "Approved version of",
    "inspired_by": "Inspired by",
    "custom": "Custom",
}
JOB_STEP_ROLES = (
    ("", "Unassigned"),
    ("design", "Design"),
    ("dai", "Dai"),
    ("punch", "Punch"),
    ("sheet", "Sheet"),
    ("confirmed", "Confirmed"),
)
JOB_STEP_LABEL_MAP = dict(JOB_STEP_ROLES)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

