"""Single-source ActionRegistry uniting icons, labels, tooltips, and live shortcuts.

Menus, corner strips, toolbars, status bar hints, Command Palette, and Shortcuts
Dialog can all resolve metadata through ``ACTION_BY_ID`` / ``format_tooltip()``
so icons, labels, ``&&`` escaping, and shortcut hints never drift out of sync.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.ui.shortcuts import SHORTCUT_BY_ID, effective_shortcut


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """Canonical metadata descriptor for a user-facing application action."""

    action_id: str
    label: str
    icon: str
    group: str
    tooltip: str = ""
    scope: str = "global"

    def menu_label(self) -> str:
        """Return label with literal '&' escaped as '&&' for Qt menus/buttons."""
        return self.label.replace("&", "&&")

    def shortcut_text(self, overrides: dict[str, str] | None = None) -> str:
        """Resolve live shortcut string directly from shortcuts registry."""
        return effective_shortcut(self.action_id, overrides)

    def full_tooltip(self, overrides: dict[str, str] | None = None) -> str:
        """Build a concise tooltip including the active shortcut when assigned."""
        base = (self.tooltip or self.label).strip()
        sc = self.shortcut_text(overrides)
        return f"{base} ({sc})" if sc else base


ACTION_SPECS: tuple[ActionSpec, ...] = (
    # ---------------- Global / Shell ----------------
    ActionSpec("command_palette", "Command Palette…", "terminal", "Tools", "Open command palette"),
    ActionSpec("quick_open", "Quick Open…", "search", "Go", "Jump to a file or workspace"),
    ActionSpec("toggle_left_panel", "Show Folders Panel", "panel-left", "View", "Toggle Explorer navigation panel"),
    ActionSpec("open_settings", "Settings & Backups…", "settings", "Tools", "Configure folders, backups, and preferences"),
    ActionSpec("save_prompt", "Repeat Last Export", "save", "File", "Save or repeat workspace prompt export"),
    ActionSpec("find_search", "Search All Files", "search", "Go", "Search tracked files, notes, and tags"),
    ActionSpec("go_folder", "Go to Folder", "folder-open", "Go", "Focus folder path bar"),
    ActionSpec("refresh_folder", "Refresh", "refresh-cw", "View", "Refresh current folder and statuses"),
    ActionSpec("go_back", "Back", "arrow-left", "Go", "Navigate back"),
    ActionSpec("go_forward", "Forward", "arrow-right", "Go", "Navigate forward"),
    ActionSpec("go_up", "Up One Folder", "arrow-up", "Go", "Open parent folder"),
    ActionSpec("fullscreen", "Full Screen", "maximize-2", "View", "Toggle full-screen window"),
    ActionSpec("exit_app", "Exit", "log-out", "File", "Save state and close Labelit"),
    ActionSpec("undo", "Undo", "undo-2", "Edit", "Undo last action"),
    ActionSpec("redo", "Redo", "redo-2", "Edit", "Redo last undone action"),
    ActionSpec("duplicate", "Duplicate", "copy", "Edit", "Duplicate selected mark or item"),
    ActionSpec("delete", "Delete", "trash", "Edit", "Delete selected mark or item"),
    ActionSpec("zoom_in", "Zoom In", "zoom-in", "View", "Context-aware zoom in"),
    ActionSpec("zoom_out", "Zoom Out", "zoom-out", "View", "Context-aware zoom out"),
    ActionSpec("zoom_fit", "Zoom Reset / Fit", "minimize-2", "View", "Reset zoom or fit to view"),
    # ---------------- Workflow Canvas ----------------
    ActionSpec("wf_tool_select", "Select", "mouse-pointer-2", "Workflow", "Box or click select & move", scope="workflow"),
    ActionSpec("wf_tool_pan", "Pan", "hand", "Workflow", "Drag to pan canvas", scope="workflow"),
    ActionSpec("wf_search", "Search Canvas", "search", "Workflow", "Find nodes, labels, and notes", scope="workflow"),
    ActionSpec("wf_toggle_minimap", "Minimap", "layout-grid", "Workflow", "Toggle navigation minimap", scope="workflow"),
    ActionSpec("wf_auto_arrange", "Auto-Arrange", "workflow", "Workflow", "Tidy layout left to right", scope="workflow"),
    ActionSpec("wf_fit_view", "Fit View", "maximize-2", "Workflow", "Zoom to fit all canvas items", scope="workflow"),
    ActionSpec("wf_group_sel", "Group Selected", "layers", "Workflow", "Wrap selected items in a group frame", scope="workflow"),
    ActionSpec("wf_copy", "Copy", "copy", "Workflow", "Copy selected nodes & connections", scope="workflow"),
    ActionSpec("wf_paste", "Paste", "clipboard-paste", "Workflow", "Paste nodes or files", scope="workflow"),
    ActionSpec("wf_duplicate", "Duplicate", "copy-plus", "Workflow", "Duplicate selection", scope="workflow"),
    ActionSpec("wf_select_all", "Select All", "square-check", "Workflow", "Select all nodes & groups", scope="workflow"),
    ActionSpec("wf_delete", "Delete", "trash", "Workflow", "Remove selected items from canvas", scope="workflow"),
    ActionSpec("wf_undo", "Undo", "undo-2", "Workflow", "Undo last canvas edit", scope="workflow"),
    ActionSpec("wf_redo", "Redo", "redo-2", "Workflow", "Redo undone canvas edit", scope="workflow"),
)

ACTION_BY_ID: dict[str, ActionSpec] = {spec.action_id: spec for spec in ACTION_SPECS}


def get_action_spec(action_id: str) -> ActionSpec | None:
    return ACTION_BY_ID.get(action_id)


def actions_by_group(group: str) -> list[ActionSpec]:
    return [s for s in ACTION_SPECS if s.group == group]


def format_tooltip(action_id: str, overrides: dict[str, str] | None = None) -> str:
    spec = ACTION_BY_ID.get(action_id)
    if spec is not None:
        return spec.full_tooltip(overrides)
    sdef = SHORTCUT_BY_ID.get(action_id)
    if sdef is None:
        return ""
    sc = effective_shortcut(action_id, overrides)
    return f"{sdef.label} ({sc})" if sc else sdef.label


def validate_action_registry() -> list[str]:
    """Return any drift issues (missing SVG icon or unregistered shortcut ID)."""
    from app.ui.icons import ICONS_DIR

    available_svgs = {p.stem for p in ICONS_DIR.glob("*.svg")}
    issues: list[str] = []
    for spec in ACTION_SPECS:
        if spec.icon not in available_svgs:
            issues.append(f"{spec.action_id}: missing Lucide icon {spec.icon!r}")
        if spec.action_id not in SHORTCUT_BY_ID:
            issues.append(f"{spec.action_id}: missing from DEFAULT_SHORTCUTS")
    return issues
