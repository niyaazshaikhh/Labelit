"""Central editable keyboard shortcuts registry (VS Code app-wide + CorelDRAW 2022 editor)."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QKeySequence


@dataclass(frozen=True)
class ShortcutDef:
    action_id: str
    label: str
    scope: str  # "global" or "editor"
    default_key: str
    note: str = ""


DEFAULT_SHORTCUTS: tuple[ShortcutDef, ...] = (
    # ---------------- Global (VS Code conventions) ----------------
    ShortcutDef("command_palette", "Command Palette", "global", "Ctrl+Shift+P", "VS Code default"),
    ShortcutDef("quick_open", "Quick Open (Files & Workspaces)", "global", "Ctrl+P", "VS Code default"),
    ShortcutDef("toggle_left_panel", "Toggle Left Panel", "global", "Ctrl+B", "VS Code default"),
    ShortcutDef("open_settings", "Settings", "global", "Ctrl+,", "VS Code default"),
    ShortcutDef("save_prompt", "Save Prompt", "global", "Ctrl+S", "Save current workspace prompt"),
    ShortcutDef("find_search", "Search All Files", "global", "Ctrl+F", "Open global search"),
    ShortcutDef("go_folder", "Go to Folder", "global", "Ctrl+L", "Focus folder path bar"),
    ShortcutDef("refresh_folder", "Refresh Folder", "global", "F5", "Overridden by Freehand in editor"),
    ShortcutDef("go_back", "Back", "global", "Alt+Left", "Unified history back"),
    ShortcutDef("go_forward", "Forward", "global", "Alt+Right", "Unified history forward"),
    ShortcutDef("go_up", "Up One Folder", "global", "Alt+Up", "Open parent folder"),
    ShortcutDef("fullscreen", "Toggle Full Screen", "global", "F11", ""),
    ShortcutDef("exit_app", "Exit", "global", "Ctrl+Q", ""),
    ShortcutDef("undo", "Undo", "global", "Ctrl+Z", "Label or editor mark undo"),
    ShortcutDef("redo", "Redo", "global", "Ctrl+Y", "Also Ctrl+Shift+Z in editor"),
    ShortcutDef("duplicate", "Duplicate Mark", "global", "Ctrl+D", "In screenshot editor"),
    ShortcutDef("delete", "Delete Mark", "global", "Delete", "In screenshot editor"),
    ShortcutDef("zoom_in", "Zoom In (Context-aware)", "global", "Ctrl++", "Main/numpad +/-, Ctrl+=; zooms image, thumbnails, or whole UI"),
    ShortcutDef("zoom_out", "Zoom Out (Context-aware)", "global", "Ctrl+-", "Main/numpad -; zooms image, thumbnails, or whole UI"),
    ShortcutDef("zoom_fit", "Zoom Reset / Fit", "global", "Ctrl+0", "Main/numpad 0; resets zoom or fits image"),

    # ---------------- Screenshot Editor (CorelDRAW 2022 conventions) ----------------
    ShortcutDef("ed_tool_select", "Select (Pick) Tool", "editor", "Space", "CorelDRAW toggle Pick / last tool"),
    ShortcutDef("ed_tool_pan", "Pan (Hand) Tool", "editor", "H", "CorelDRAW default"),
    ShortcutDef("ed_tool_zoom", "Zoom Tool", "editor", "Z", "CorelDRAW default"),
    ShortcutDef("ed_zoom_oneshot", "Zoom Tool (One-shot)", "editor", "F2", "CorelDRAW default"),
    ShortcutDef("ed_zoom_out", "Zoom Out", "editor", "F3", "CorelDRAW default"),
    ShortcutDef("ed_zoom_fit", "Zoom to Fit", "editor", "F4", "CorelDRAW default"),
    ShortcutDef("ed_tool_freehand", "Freehand Tool", "editor", "F5", "CorelDRAW default (scoped to editor)"),
    ShortcutDef("ed_tool_line", "Line Tool", "editor", "L", "Proposed default"),
    ShortcutDef("ed_tool_arrow", "Arrow Tool", "editor", "A", "Proposed default"),
    ShortcutDef("ed_tool_rect", "Rectangle Tool", "editor", "F6", "CorelDRAW default"),
    ShortcutDef("ed_tool_ellipse", "Ellipse Tool", "editor", "F7", "CorelDRAW default"),
    ShortcutDef("ed_tool_polygon", "Polygon Tool", "editor", "Y", "CorelDRAW default"),
    ShortcutDef("ed_tool_highlighter", "Highlighter Tool", "editor", "M", "Proposed default"),
    ShortcutDef("ed_tool_pointer", "Pointer # Tool", "editor", "N", "Proposed default"),
    ShortcutDef("ed_tool_callout", "Callout Tool", "editor", "K", "Numbered pointer + text box"),
    ShortcutDef("ed_tool_text", "Text Tool", "editor", "F8", "CorelDRAW default"),
    ShortcutDef("ed_tool_measure", "Measure Line Tool", "editor", "D", "Shows pixel distance"),
    ShortcutDef("ed_tool_blur", "Blur Tool", "editor", "B", "Proposed default"),
    ShortcutDef("ed_tool_crop", "Crop Tool", "editor", "C", "Proposed default"),
    ShortcutDef("ed_redo_alt", "Redo (CorelDRAW)", "editor", "Ctrl+Shift+Z", "CorelDRAW default"),
)

SHORTCUT_BY_ID: dict[str, ShortcutDef] = {d.action_id: d for d in DEFAULT_SHORTCUTS}


def normalize_key_seq(seq: str) -> str:
    text = (seq or "").strip()
    if not text:
        return ""
    return QKeySequence(text).toString(QKeySequence.SequenceFormat.PortableText)


def effective_shortcut(action_id: str, overrides: dict[str, str] | None = None) -> str:
    if overrides and action_id in overrides:
        return normalize_key_seq(overrides[action_id])
    sdef = SHORTCUT_BY_ID.get(action_id)
    return normalize_key_seq(sdef.default_key) if sdef else ""


def find_shortcut_conflicts(
    action_id: str,
    key_seq: str,
    overrides: dict[str, str] | None = None,
) -> list[ShortcutDef]:
    """Return conflicting ShortcutDefs in the same scope (allows intentional F5 Refresh vs Freehand)."""
    norm = normalize_key_seq(key_seq)
    if not norm:
        return []
    me = SHORTCUT_BY_ID.get(action_id)
    if me is None:
        return []
    conflicts: list[ShortcutDef] = []
    for other in DEFAULT_SHORTCUTS:
        if other.action_id == action_id:
            continue
        other_key = effective_shortcut(other.action_id, overrides)
        if not other_key or other_key.lower() != norm.lower():
            continue
        # Same scope always conflicts
        if other.scope == me.scope:
            conflicts.append(other)
            continue
        # Intentional scoped override: editor F5 Freehand overrides global F5 Refresh while editing
        pair = {me.action_id, other.action_id}
        if pair == {"refresh_folder", "ed_tool_freehand"} and norm.lower() == "f5":
            continue
        # Global chord with modifier (Ctrl/Alt) can also conflict with editor chord
        if ("ctrl+" in norm.lower() or "alt+" in norm.lower()) and pair != {"redo", "ed_redo_alt"}:
            conflicts.append(other)
    return conflicts
