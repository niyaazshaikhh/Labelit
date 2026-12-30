"""SQLite data store facade composing focused domain repository mixins."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.db.constants import (
    DEFAULT_ELEMENT_TYPES,
    JOB_STEP_LABEL_MAP,
    JOB_STEP_ROLES,
    LINK_TYPE_LABELS,
    SCHEMA_VERSION,
    VALID_LINK_TYPES,
    VALID_STATUSES,
    utc_now_iso,
)
from app.db.files_repo import FilesMixin
from app.db.groups_links_repo import GroupsLinksMixin
from app.db.label_schema_repo import LabelSchemaMixin
from app.db.schema_migrations import SchemaMixin
from app.db.search_repo import SearchMixin
from app.db.workflows_repo import WorkflowsMixin
from app.db.workspaces_repo import WorkspacesMixin

__all__ = [
    "DataStore",
    "DEFAULT_ELEMENT_TYPES",
    "JOB_STEP_LABEL_MAP",
    "JOB_STEP_ROLES",
    "LINK_TYPE_LABELS",
    "SCHEMA_VERSION",
    "VALID_LINK_TYPES",
    "VALID_STATUSES",
    "utc_now_iso",
]


class DataStore(
    SchemaMixin,
    FilesMixin,
    GroupsLinksMixin,
    WorkspacesMixin,
    WorkflowsMixin,
    SearchMixin,
    LabelSchemaMixin,
):
    """Single-connection local SQLite store (WAL mode, foreign keys ON)."""

    def __init__(self, db_path: Path, library_root: str | Path):
        self.db_path = Path(db_path)
        self.library_root = str(library_root)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode = WAL;")
            self.conn.execute("PRAGMA synchronous = NORMAL;")
            self.conn.execute("PRAGMA foreign_keys = ON;")
            self.conn.execute("PRAGMA busy_timeout = 15000;")
            self.conn.execute("PRAGMA cache_size = -16384;")
            self.conn.execute("PRAGMA temp_store = MEMORY;")
            self._init_schema()
        except Exception:
            try:
                self.conn.close()
            except Exception:
                pass
            raise

    def set_library_root(self, library_root: str | Path) -> None:
        self.library_root = str(library_root)
        self.set_meta("library_root", self.library_root)

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO app_meta(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, utc_now_iso()),
        )
        self.conn.commit()

    def checkpoint(self) -> None:
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except sqlite3.Error:
            pass

    def close(self) -> None:
        self.checkpoint()
        self.conn.close()
