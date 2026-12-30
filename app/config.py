"""Configuration and portable local storage paths."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_NAME = "Labelit"


def default_data_dir() -> Path:
    """Return local fixed-drive app data root (never on mapped SMB share)."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


DEFAULT_LIBRARY_ROOT = str(Path.home() / "Documents")
DEFAULT_BACKUP_DIR = str(default_data_dir() / "backups")
DEFAULT_EXPORT_DIR = str(default_data_dir() / "exports")
DEFAULT_BACKUP_RETENTION = 10
DEFAULT_BACKUP_DAILY_DAYS = 30
_LEGACY_BACKUP_DIRS = (
    r"D:\Labelit-Backups-Legacy",
    r"D:\Labelit-Backups-Legacy-2",
)


@dataclass
class AppConfig:
    library_root: str = DEFAULT_LIBRARY_ROOT
    backup_dir: str = DEFAULT_BACKUP_DIR
    export_dir: str = DEFAULT_EXPORT_DIR
    last_prompt_export_dir: str = ""
    last_export_mode: str = "references"  # "references" or "resources"
    backup_retention: int = DEFAULT_BACKUP_RETENTION
    backup_daily_days: int = DEFAULT_BACKUP_DAILY_DAYS
    auto_backup_on_close: bool = True
    last_folder: str = ""
    view_mode: str = "list"  # "list" or "grid"
    explorer_sort_field: str = "name"  # "name" | "mtime" | "ext" | "size" | "status"
    explorer_sort_desc: bool = False
    explorer_folders_first: bool = True
    thumbnail_size: int = 128
    theme: str = "dark_modern"  # "dark_modern" (default), "system", "light", "dark"
    trackpad_swipe_nav: bool = True
    animation_mode: str = "system"  # system | on | reduced | off
    ui_zoom: float = 1.0
    explorer_thumb_scale: float = 1.0
    workspace_thumb_scale: float = 1.0
    # Remembered UI layout & onboarding
    first_run_guide_shown: bool = False
    window_width: int = 1440
    window_height: int = 860
    window_maximized: bool = False
    splitter_sizes: list[int] | None = None
    mid_splitter_sizes: list[int] | None = None
    more_details_expanded: bool = False
    ws_more_details_expanded: bool = False
    inspector_more_expanded: bool = False
    more_filters_expanded: bool = False
    active_center_tab: int = 0
    active_right_tab: int = 0
    active_workspace_id: str = ""
    ws_list_width: int = 200
    ws_list_visible: bool = True
    left_panel_visible: bool = True
    explorer_expanded_keys: list[str] = field(default_factory=list)
    explorer_qa_order: list[str] = field(default_factory=list)
    workspace_panel_visible: bool = True
    right_panel_visible: bool = True
    show_hidden_items: bool = False
    preview_height: int = 195
    editor_side_visible: bool = True
    editor_side_width: int = 256
    wf_minimap_visible: bool = True
    recent_colors: list[str] = field(default_factory=list)
    shortcut_overrides: dict[str, str] = field(default_factory=dict)

    @classmethod
    def config_path(cls, data_dir: Path) -> Path:
        return data_dir / "config.json"

    @classmethod
    def load(cls, data_dir: Path | None = None) -> "AppConfig":
        base = data_dir or default_data_dir()
        path = cls.config_path(base)
        if not path.is_file():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        known = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in raw.items() if k in known}
        if "shortcut_overrides" in filtered and not isinstance(filtered["shortcut_overrides"], dict):
            filtered["shortcut_overrides"] = {}
        if "recent_colors" in filtered and not isinstance(filtered["recent_colors"], list):
            filtered["recent_colors"] = []
        if "explorer_expanded_keys" in filtered and not isinstance(filtered["explorer_expanded_keys"], list):
            filtered["explorer_expanded_keys"] = []
        if "explorer_qa_order" in filtered and not isinstance(filtered["explorer_qa_order"], list):
            filtered["explorer_qa_order"] = []
        cfg = cls(**filtered)
        # Migrate legacy default backup paths to the Labelit backup folder
        bk_low = cfg.backup_dir.rstrip("\\/").lower()
        if any(bk_low == old.rstrip("\\/").lower() for old in _LEGACY_BACKUP_DIRS):
            cfg.backup_dir = DEFAULT_BACKUP_DIR
        return cfg

    def save(self, data_dir: Path | None = None) -> Path:
        base = data_dir or default_data_dir()
        base.mkdir(parents=True, exist_ok=True)
        path = self.config_path(base)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        tmp.replace(path)
        return path


def ensure_data_layout(data_dir: Path | None = None) -> dict[str, Path]:
    """Create and return local live directories (db, media, cache)."""
    base = data_dir or default_data_dir()
    paths = {
        "root": base,
        "db_dir": base / "db",
        "db_path": base / "db" / "labelit.sqlite",
        "media_dir": base / "media",
        "cache_dir": base / "cache",
        "thumb_cache_dir": base / "cache" / "thumbnails",
        "preview_cache_dir": base / "cache" / "previews",
        "session_marker": base / "session.active",
    }
    for key in ("root", "db_dir", "media_dir", "cache_dir", "thumb_cache_dir", "preview_cache_dir"):
        paths[key].mkdir(parents=True, exist_ok=True)
    return paths
