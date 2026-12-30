"""Theme engine defaulting to VS Code 'Dark Modern' (#1F1F1F / #181818 / #0078D4)."""

from __future__ import annotations

import os
import re
from typing import Literal

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

ThemeMode = Literal["dark_modern", "system", "light", "dark"]
VALID_THEMES = ("dark_modern", "system", "light", "dark")


def _detect_windows_dark() -> bool | None:
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return val == 0
    except OSError:
        return None


def resolve_theme(mode: str) -> Literal["light", "dark"]:
    """Resolve theme setting to effective ('light'|'dark'). Default is VS Code Dark Modern."""
    normalized = (mode or "dark_modern").lower()
    if normalized == "light":
        return "light"
    if normalized in ("dark_modern", "dark"):
        return "dark"
    try:
        hints = QGuiApplication.styleHints()
        if hints is not None:
            scheme = hints.colorScheme()
            if scheme == Qt.ColorScheme.Dark:
                return "dark"
            if scheme == Qt.ColorScheme.Light:
                return "light"
    except Exception:
        pass
    win_dark = _detect_windows_dark()
    if win_dark is not None:
        return "dark" if win_dark else "light"
    return "dark"


_LIGHT = {
    "bg": "#F4F6F9",
    "surface": "#FFFFFF",
    "side": "#F3F3F3",
    "alt": "#F8FAFC",
    "input_bg": "#FFFFFF",
    "text": "#1E293B",
    "text_strong": "#0F172A",
    "muted": "#64748B",
    "border": "#CBD5E1",
    "border_soft": "#E2E8F0",
    "hover_bg": "#E8EEF5",
    "hover_border": "#0078D4",
    "pressed_bg": "#DCE6F2",
    "sel_bg": "#CCE5FF",
    "sel_text": "#0F172A",
    "primary": "#0078D4",
    "primary_hover": "#106EBE",
    "badge_ok_bg": "#DCFCE7",
    "badge_ok_fg": "#166534",
    "badge_ok_border": "#86EFAC",
    "saved_fg": "#15803D",
    "unsaved_fg": "#B45309",
    "link_fg": "#0066CC",
    "chip_bg": "#E8F1FB",
    "chip_fg": "#0F3D66",
    "chip_border": "#B6D4F2",
    "tooltip_bg": "#FFFFFF",
    "tooltip_fg": "#0F172A",
    "tooltip_border": "#94A3B8",
    "scroll_track": "#F4F6F9",
    "scroll_thumb": "#C1C1C1",
    "scroll_thumb_hover": "#A6A6A6",
    "scroll_thumb_active": "#8C8C8C",
    "dlg_icon_bg": "#E8F1FB",
    "dlg_summary_bg": "#EEF5FC",
    "dlg_summary_fg": "#0F3D66",
    "dlg_summary_border": "#B6D4F2",
    "dlg_warn_bg": "#FEF3C7",
    "dlg_warn_fg": "#92400E",
    "dlg_warn_border": "#F59E0B",
    "dlg_danger": "#DC2626",
    "dlg_danger_hover": "#B91C1C",
    "dlg_danger_bg": "#FEE2E2",
    "dlg_danger_border": "#FCA5A5",
    "dlg_close_hover": "#E2E8F0",
    "dlg_btn_bg": "#FFFFFF",
    "dlg_btn_hover": "#EEF2F6",
    "dlg_btn_border": "#CBD5E1",
    "nav_hover_bg": "#E8EEF5",
    "nav_active_bg": "#E3EFFA",
    "nav_active_accent": "#0078D4",
    "nav_focus_ring": "#0078D4",
    "nav_active_focused_bg": "#CCE5FF",
    "nav_active_focused_fg": "#0F172A",
    "nav_guide": "#D8DEE6",
    "nav_divider": "#CBD5E1",
    "nav_pin_fg": "#94A3B8",
    "nav_pin_hover_fg": "#334155",
    "nav_disabled_fg": "#94A3B8",
    "browser_bg": "#F8FAFC",
    "browser_card_hover": "#E8EEF5",
    "browser_card_sel": "#CCE5FF",
    "browser_card_sel_unfocused": "#E3EFFA",
    "browser_card_sel_border": "#0078D4",
    "browser_focus_ring": "#0078D4",
    "browser_thumb_bg": "#EEF2F6",
    "browser_thumb_border": "#CBD5E1",
    "browser_text": "#1E293B",
    "browser_text_sel": "#0F172A",
    "browser_disabled_fg": "#94A3B8",
    "browser_in_ws_dot": "#B45309",
    "browser_done_dot": "#15803D",
    "ws_rail_bg": "#F3F3F3",
    "ws_rail_item_hover": "#E8EEF5",
    "ws_rail_item_active": "#CCE5FF",
    "ws_rail_item_active_border": "#0078D4",
    "ws_toggle_bg": "transparent",
    "ws_toggle_hover": "#E8EEF5",
    "ws_toggle_active_bg": "#E2E8F0",
    "ws_toggle_border": "#CBD5E1",
    "ws_card_bg": "#FFFFFF",
    "ws_card_hover": "#F1F5F9",
    "ws_card_sel": "#CCE5FF",
    "ws_card_sel_border": "#0078D4",
    "ws_card_focus_ring": "#0078D4",
    "ws_thumb_bg": "#EEF2F6",
    "ws_thumb_border": "#CBD5E1",
    "ws_remove_bg": "rgba(255, 255, 255, 0.85)",
    "ws_remove_hover_bg": "rgba(220, 38, 38, 0.88)",
    "ws_remove_fg": "#334155",
    "ws_empty_hint_fg": "#64748B",
    "ws_drop_border": "#B6D4F2",
    "insp_bg": "#F3F3F3",
    "insp_divider": "#D6DADF",
    "insp_input_bg": "#FFFFFF",
    "insp_input_border": "#CBD5E1",
    "insp_input_hover_border": "#94A3B8",
    "insp_input_focus_border": "#0078D4",
    "insp_combo_drop_bg": "transparent",
    "insp_combo_drop_hover_bg": "#E2E8F0",
    "insp_combo_chevron_fg": "#475569",
    "insp_btn_disabled_bg": "#E2E8F0",
    "insp_btn_disabled_fg": "#94A3B8",
    "insp_btn_disabled_border": "#CBD5E1",
    "insp_pill_bg": "#E2E8F0",
    "insp_pill_fg": "#334155",
    "insp_pill_border": "#CBD5E1",
    "insp_chip_bg": "#E6F2FB",
    "insp_chip_fg": "#0369A1",
    "insp_chip_border": "#BAE6FD",
    "insp_summary_fg": "#475569",
    "wf_accent": "#0066CC",
    "wf_canvas_bg": "#F8FAFC",
    "wf_grid_minor": "#CBD5E1",
    "wf_grid_major": "#94A3B8",
    "wf_origin_axis": "#0078D4",
    "wf_drop_border": "#0078D4",
    "wf_drop_fill": "#0078D4",
    "wf_wire_default": "#64748B",
    "wf_wire_rework": "#B45309",
    "wf_wire_hover": "#0078D4",
    "wf_wire_selected": "#0078D4",
    "wf_wire_preview": "#0078D4",
    "wf_port_fill": "#F8FAFC",
    "wf_port_border": "#64748B",
    "wf_port_highlight": "#0078D4",
    "wf_port_snap": "#FFFFFF",
    "wf_node_bg": "#FFFFFF",
    "wf_node_tile_bg": "#EEF2F6",
    "wf_node_tile_border": "#E2E8F0",
    "wf_node_border": "#CBD5E1",
    "wf_node_hover_border": "#0078D4",
    "wf_node_sel_border": "#0078D4",
    "wf_node_shadow": "#000000",
    "wf_node_badge_ring": "#FFFFFF",
    "wf_node_badge_text": "#FFFFFF",
    "wf_edge_pill_bg": "#FFFFFF",
    "wf_edge_pill_border": "#94A3B8",
    "wf_edge_pill_fg": "#0F172A",
    "wf_sticky_bg": "#FEF9C3",
    "wf_sticky_border": "#CA8A04",
    "wf_sticky_fg": "#3B3112",
    "wf_group_fill": "#0078D4",
    "wf_group_border": "#0078D4",
    "wf_status_done": "#16A34A",
    "wf_status_in_progress": "#CA8A04",
    "wf_status_missing": "#DC2626",
    "wf_status_relocated": "#C2610C",
    "wf_status_unlabeled": "#CBD5E1",
    "wf_swatch_border": "#CBD5E1",
    "wf_banner_found_bg": "rgba(217, 119, 6, 28)",
    "wf_banner_found_fg": "#9A4A06",
    "wf_banner_found_border": "#D97706",
    "wf_banner_missing_bg": "rgba(220, 38, 38, 22)",
    "wf_banner_missing_fg": "#B91C1C",
    "wf_banner_missing_border": "#DC2626",
    "wf_minimap_bg": "#FFFFFF",
    "wf_minimap_canvas_bg": "#F1F5F9",
    "wf_minimap_frame": "#CBD5E1",
    "wf_minimap_edge": "#94A3B8",
    "wf_minimap_rework": "#B45309",
    "wf_minimap_node_unlabeled": "#64748B",
    "wf_minimap_view_fill": "#0078D4",
    "wf_minimap_view_border": "#0078D4",
    "wf_search_bg": "#FFFFFF",
    "wf_search_border": "#0078D4",
    "wf_search_accent": "#0066CC",
    "wf_search_text": "#1E1E1E",
    "wf_search_muted": "#64748B",
    "wf_mention_bg": "#FFFFFF",
    "wf_mention_border": "#CBD5E1",
    "wf_overlay_bg": "rgba(255, 255, 255, 230)",
    "wf_popup_bg": "#FFFFFF",
    "wf_save_ok": "#16A34A",
    "wf_save_saving": "#B45309",
    "wf_save_error_bg": "#FEE2E2",
    "wf_save_error_fg": "#B91C1C",
    "wf_save_error_border": "#DC2626",
    "ed_canvas_bg": "#E9EDF2",
    "ed_canvas_empty_fg": "#64748B",
    "ed_border": "#D0D7DE",
    "ed_toolbar_bg": "#F3F4F6",
    "ed_options_bg": "#F3F4F6",
    "ed_side_bg": "#F3F4F6",
    "ed_icon_muted": "#475569",
    "ed_text": "#1E1E1E",
    "ed_text_muted": "#64748B",
    "ed_text_hidden": "#94A3B8",
    "ed_active_tool_bg": "#E0EFFB",
    "ed_active_tool_border": "#0078D4",
    "ed_active_tool_fg": "#005A9E",
    "ed_handle_bg": "#FFFFFF",
    "ed_handle_border": "#0078D4",
    "ed_sel_accent": "#0078D4",
    "ed_crop_dim": "#000000",
    "ed_crop_border": "#0078D4",
    "ed_mark_row_hover": "#E2E8F0",
    "ed_mark_row_sel": "#CCE4F7",
    "ed_badge_group": "#0066CC",
    "ed_badge_lock": "#B45309",
    "ed_badge_hide": "#64748B",
    "ed_count_pill_fg": "#334155",
    "ed_text_bg_default": "#FFFFFF",
    "ed_control_bg": "#FFFFFF",
    "ed_control_border": "#CBD5E1",
    "ed_control_focus": "#0078D4",
    "ed_line_preview_fg": "#1E1E1E",
    "ed_swatch_none_bg": "#F1F5F9",
    "ed_swatch_none_border": "#94A3B8",
    "ed_swatch_none_slash": "#DC2626",
    "ed_swatch_border": "#94A3B8",
    "ed_preview_backdrop": "#000000",
    "ed_preview_card_bg": "#FFFFFF",
    "ed_preview_card_border": "#CBD5E1",
    "ed_preview_pill_bg": "rgba(255, 255, 255, 235)",
    "ed_preview_pill_fg": "#1E1E1E",
    "ed_preview_status_fg": "#475569",
    "ed_preview_btn_bg": "rgba(241, 245, 249, 235)",
    "ed_preview_btn_border": "#94A3B8",
    "ed_preview_btn_hover_bg": "#C83E37",
    "ed_save_ok": "#16A34A",
    "ed_save_saving": "#B45309",
}

# Exact VS Code "Dark Modern" palette
_DARK = {
    "bg": "#1F1F1F",
    "surface": "#1F1F1F",
    "side": "#181818",
    "alt": "#1B1B1B",
    "input_bg": "#252526",
    "text": "#CCCCCC",
    "text_strong": "#FFFFFF",
    "muted": "#8B8B8B",
    "border": "#2B2B2B",
    "border_soft": "#2B2B2B",
    "hover_bg": "#2A2D2E",
    "hover_border": "#0078D4",
    "pressed_bg": "#323233",
    "sel_bg": "#04395E",
    "sel_text": "#FFFFFF",
    "primary": "#0078D4",
    "scroll_track": "#181818",
    "scroll_thumb": "#424242",
    "scroll_thumb_hover": "#5A5A5A",
    "scroll_thumb_active": "#6E6E6E",
    "primary_hover": "#1A86DB",
    "badge_ok_bg": "#1E2D24",
    "badge_ok_fg": "#73C991",
    "badge_ok_border": "#2B4A38",
    "saved_fg": "#73C991",
    "unsaved_fg": "#CCA700",
    "link_fg": "#4DAAFC",
    "chip_bg": "#252526",
    "chip_fg": "#CCCCCC",
    "chip_border": "#3C3C3C",
    "tooltip_bg": "#252526",
    "tooltip_fg": "#CCCCCC",
    "tooltip_border": "#3C3C3C",
    "dlg_icon_bg": "#162636",
    "dlg_summary_bg": "#1A242E",
    "dlg_summary_fg": "#DCEAF7",
    "dlg_summary_border": "#264866",
    "dlg_warn_bg": "#2E2514",
    "dlg_warn_fg": "#E5B567",
    "dlg_warn_border": "#6B5023",
    "dlg_danger": "#C83E37",
    "dlg_danger_hover": "#DC4C45",
    "dlg_danger_bg": "#331D1D",
    "dlg_danger_border": "#7A2D2A",
    "dlg_close_hover": "#323233",
    "dlg_btn_bg": "#2A2D2E",
    "dlg_btn_hover": "#34383A",
    "dlg_btn_border": "#3C3C3C",
    "nav_hover_bg": "#2A2D2E",
    "nav_active_bg": "#1B2A38",
    "nav_active_accent": "#0078D4",
    "nav_focus_ring": "#0078D4",
    "nav_active_focused_bg": "#04395E",
    "nav_active_focused_fg": "#FFFFFF",
    "nav_guide": "#333333",
    "nav_divider": "#2B2B2B",
    "nav_pin_fg": "#6E7681",
    "nav_pin_hover_fg": "#CCCCCC",
    "nav_disabled_fg": "#5A5A5A",
    "browser_bg": "#1F1F1F",
    "browser_card_hover": "#2A2D2E",
    "browser_card_sel": "#04395E",
    "browser_card_sel_unfocused": "#1B2A38",
    "browser_card_sel_border": "#0078D4",
    "browser_focus_ring": "#0078D4",
    "browser_thumb_bg": "#141414",
    "browser_thumb_border": "#2D2D2D",
    "browser_text": "#CCCCCC",
    "browser_text_sel": "#FFFFFF",
    "browser_disabled_fg": "#555555",
    "browser_in_ws_dot": "#CCA700",
    "browser_done_dot": "#73C991",
    "ws_rail_bg": "#181818",
    "ws_rail_item_hover": "#2A2D2E",
    "ws_rail_item_active": "#04395E",
    "ws_rail_item_active_border": "#0078D4",
    "ws_toggle_bg": "transparent",
    "ws_toggle_hover": "#2A2D2E",
    "ws_toggle_active_bg": "#2D2D30",
    "ws_toggle_border": "#3E3E42",
    "ws_card_bg": "#1F1F1F",
    "ws_card_hover": "#26282A",
    "ws_card_sel": "#04395E",
    "ws_card_sel_border": "#0078D4",
    "ws_card_focus_ring": "#0078D4",
    "ws_thumb_bg": "#141414",
    "ws_thumb_border": "#2D2D2D",
    "ws_remove_bg": "rgba(24, 24, 24, 0.72)",
    "ws_remove_hover_bg": "rgba(200, 62, 55, 0.88)",
    "ws_remove_fg": "#CCCCCC",
    "ws_empty_hint_fg": "#8B8B8B",
    "ws_drop_border": "#3A3D41",
    "insp_bg": "#181818",
    "insp_divider": "#2D2D30",
    "insp_input_bg": "#252526",
    "insp_input_border": "#3C3C3C",
    "insp_input_hover_border": "#505050",
    "insp_input_focus_border": "#0078D4",
    "insp_combo_drop_bg": "transparent",
    "insp_combo_drop_hover_bg": "#323236",
    "insp_combo_chevron_fg": "#9E9E9E",
    "insp_btn_disabled_bg": "#252526",
    "insp_btn_disabled_fg": "#6E6E6E",
    "insp_btn_disabled_border": "#333337",
    "insp_pill_bg": "#2A2D2E",
    "insp_pill_fg": "#CCCCCC",
    "insp_pill_border": "#3E3E42",
    "insp_chip_bg": "#04395E",
    "insp_chip_fg": "#E6F2FB",
    "insp_chip_border": "#0078D4",
    "insp_summary_fg": "#9E9E9E",
    "wf_accent": "#4FC1FF",
    "wf_canvas_bg": "#1F1F1F",
    "wf_grid_minor": "#32353B",
    "wf_grid_major": "#434852",
    "wf_origin_axis": "#0078D4",
    "wf_drop_border": "#0078D4",
    "wf_drop_fill": "#0078D4",
    "wf_wire_default": "#8A909B",
    "wf_wire_rework": "#E5B567",
    "wf_wire_hover": "#4FC1FF",
    "wf_wire_selected": "#0078D4",
    "wf_wire_preview": "#4FC1FF",
    "wf_port_fill": "#1F1F1F",
    "wf_port_border": "#8A909B",
    "wf_port_highlight": "#0078D4",
    "wf_port_snap": "#4FC1FF",
    "wf_node_bg": "#252526",
    "wf_node_tile_bg": "#181818",
    "wf_node_tile_border": "#2F2F31",
    "wf_node_border": "#3C3C3C",
    "wf_node_hover_border": "#4FC1FF",
    "wf_node_sel_border": "#0078D4",
    "wf_node_shadow": "#000000",
    "wf_node_badge_ring": "#181818",
    "wf_node_badge_text": "#FFFFFF",
    "wf_edge_pill_bg": "#181818",
    "wf_edge_pill_border": "#4A4D52",
    "wf_edge_pill_fg": "#F1F5F9",
    "wf_sticky_bg": "#2B2516",
    "wf_sticky_border": "#CCA700",
    "wf_sticky_fg": "#E5DEC8",
    "wf_group_fill": "#0078D4",
    "wf_group_border": "#4FC1FF",
    "wf_status_done": "#73C991",
    "wf_status_in_progress": "#CCA700",
    "wf_status_missing": "#F14C4C",
    "wf_status_relocated": "#E2934A",
    "wf_status_unlabeled": "#3C3C3C",
    "wf_swatch_border": "#3C3C3C",
    "wf_banner_found_bg": "rgba(226, 147, 74, 34)",
    "wf_banner_found_fg": "#F2B06B",
    "wf_banner_found_border": "#E2934A",
    "wf_banner_missing_bg": "rgba(241, 76, 76, 30)",
    "wf_banner_missing_fg": "#F48771",
    "wf_banner_missing_border": "#F14C4C",
    "wf_minimap_bg": "#1E1F22",
    "wf_minimap_canvas_bg": "#161618",
    "wf_minimap_frame": "#2B2B2B",
    "wf_minimap_edge": "#6A707B",
    "wf_minimap_rework": "#E5B567",
    "wf_minimap_node_unlabeled": "#6B7280",
    "wf_minimap_view_fill": "#0078D4",
    "wf_minimap_view_border": "#4FC1FF",
    "wf_search_bg": "#1E1F22",
    "wf_search_border": "#0078D4",
    "wf_search_accent": "#4FC1FF",
    "wf_search_text": "#CCCCCC",
    "wf_search_muted": "#8B8B8B",
    "wf_mention_bg": "#1E1F22",
    "wf_mention_border": "#3C3C3C",
    "wf_overlay_bg": "rgba(24, 24, 24, 215)",
    "wf_popup_bg": "#1E1F22",
    "wf_save_ok": "#73C991",
    "wf_save_saving": "#CCA700",
    "wf_save_error_bg": "#331D1D",
    "wf_save_error_fg": "#F48771",
    "wf_save_error_border": "#F14C4C",
    "ed_canvas_bg": "#181818",
    "ed_canvas_empty_fg": "#8B8B8B",
    "ed_border": "#2B2B2B",
    "ed_toolbar_bg": "#181818",
    "ed_options_bg": "#181818",
    "ed_side_bg": "#181818",
    "ed_icon_muted": "#8B8B8B",
    "ed_text": "#CCCCCC",
    "ed_text_muted": "#8B8B8B",
    "ed_text_hidden": "#6E6E6E",
    "ed_active_tool_bg": "#04395E",
    "ed_active_tool_border": "#0078D4",
    "ed_active_tool_fg": "#FFFFFF",
    "ed_handle_bg": "#FFFFFF",
    "ed_handle_border": "#0078D4",
    "ed_sel_accent": "#0078D4",
    "ed_crop_dim": "#000000",
    "ed_crop_border": "#0078D4",
    "ed_mark_row_hover": "#2A2D2E",
    "ed_mark_row_sel": "#04395E",
    "ed_badge_group": "#4FC1FF",
    "ed_badge_lock": "#CCA700",
    "ed_badge_hide": "#8B8B8B",
    "ed_count_pill_fg": "#CCCCCC",
    "ed_text_bg_default": "#181818",
    "ed_control_bg": "#252526",
    "ed_control_border": "#3C3C3C",
    "ed_control_focus": "#0078D4",
    "ed_line_preview_fg": "#CCCCCC",
    "ed_swatch_none_bg": "#222222",
    "ed_swatch_none_border": "#888888",
    "ed_swatch_none_slash": "#E06C75",
    "ed_swatch_border": "#555555",
    "ed_preview_backdrop": "#000000",
    "ed_preview_card_bg": "#181818",
    "ed_preview_card_border": "#3C3C3C",
    "ed_preview_pill_bg": "rgba(20, 20, 24, 215)",
    "ed_preview_pill_fg": "#FFFFFF",
    "ed_preview_status_fg": "#CCCCCC",
    "ed_preview_btn_bg": "rgba(30, 30, 36, 230)",
    "ed_preview_btn_border": "#555555",
    "ed_preview_btn_hover_bg": "#C83E37",
    "ed_save_ok": "#73C991",
    "ed_save_saving": "#CCA700",
}


def theme_colors(effective: Literal["light", "dark"]) -> dict[str, str]:
    return _DARK if effective == "dark" else _LIGHT


def build_palette(effective: Literal["light", "dark"]) -> QPalette:
    c = theme_colors(effective)
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(c["bg"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(c["surface"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(c["alt"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(c["tooltip_bg"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(c["tooltip_fg"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(c["input_bg"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(c["sel_bg"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(c["sel_text"]))
    pal.setColor(QPalette.ColorRole.Link, QColor(c["link_fg"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(c["muted"]))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(c["muted"]))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(c["muted"]))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor(c["muted"]))
    return pal


def _ensure_chevron_svg(color_hex: str, direction: str = "down") -> str:
    import tempfile
    from pathlib import Path

    safe = color_hex.lstrip("#").lower()
    folder = Path(tempfile.gettempdir()) / "labelit_ui_icons"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"chevron_{direction}_{safe}.svg"
    if not path.is_file():
        d_path = "m18 15-6-6-6 6" if direction == "up" else "m6 9 6 6 6-6"
        path.write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" '
            f'fill="none" stroke="{color_hex}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
            f'<path d="{d_path}"/></svg>',
            encoding="utf-8",
        )
    return path.as_posix()


def _ensure_combo_chevron_svg(color_hex: str) -> str:
    return _ensure_chevron_svg(color_hex, "down")


def build_stylesheet(effective: Literal["light", "dark"]) -> str:
    c = theme_colors(effective)
    return f"""
QMainWindow, QDialog, QWidget {{
    background-color: {c["bg"]};
    color: {c["text"]};
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 9.5pt;
}}
QWidget#sidePanel {{
    background-color: {c["side"]};
    border-right: 1px solid {c["border"]};
}}
QWidget#rightPanel {{
    background-color: {c["side"]};
    border-left: 1px solid {c["border"]};
}}
QWidget#workspacePanel {{
    background-color: {c["side"]};
    border-top: 1px solid {c["border"]};
}}
QMenuBar, QMenu {{
    background-color: {c["input_bg"]};
    color: {c["text"]};
    border: 1px solid {c["tooltip_border"]};
}}
QMenu {{
    padding: 4px;
}}
QMenu::item {{
    padding: 5px 20px 5px 12px;
    border-radius: 3px;
}}
QMenu::item:selected {{
    background-color: {c["sel_bg"]};
    color: {c["sel_text"]};
}}
QMenu::item:disabled {{
    color: {c["insp_btn_disabled_fg"]};
}}
QMenu::item:disabled:selected {{
    background-color: transparent;
    color: {c["insp_btn_disabled_fg"]};
}}
QToolButton, QPushButton {{
    background-color: {c["input_bg"]};
    border: 1px solid {c["chip_border"]};
    border-radius: 4px;
    padding: 3px 6px;
    color: {c["text"]};
}}
QPushButton#iconBtn, QToolButton#iconBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 3px;
    min-width: 24px;
    min-height: 24px;
}}
QPushButton#iconBtn:hover, QToolButton#iconBtn:hover {{
    background-color: {c["hover_bg"]};
    border-color: transparent;
}}
QPushButton#iconBtn:pressed, QToolButton#iconBtn:pressed {{
    background-color: {c["sel_bg"]};
    border-color: transparent;
}}
QPushButton#iconBtn:checked, QToolButton#iconBtn:checked {{
    background-color: {c["sel_bg"]};
    border: 1px solid {c["primary"]};
    color: {c["sel_text"]};
}}
QPushButton#iconBtn:disabled, QToolButton#iconBtn:disabled {{
    background-color: transparent;
    border-color: transparent;
    color: {c["muted"]};
}}
QPushButton#cardRemoveBtn {{
    background-color: {c["ws_remove_bg"]};
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 0px;
    min-width: 18px;
    min-height: 18px;
}}
QPushButton#cardRemoveBtn:hover {{
    background-color: {c["ws_remove_hover_bg"]};
    border-color: transparent;
}}
QToolButton#wsToggleBtn {{
    background-color: {c["ws_toggle_bg"]};
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 2px;
    min-width: 24px;
    min-height: 24px;
}}
QToolButton#wsToggleBtn:hover {{
    background-color: {c["ws_toggle_hover"]};
    border-color: {c["ws_toggle_border"]};
}}
QToolButton#wsToggleBtn:checked {{
    background-color: {c["ws_toggle_active_bg"]};
    border: 1px solid {c["ws_toggle_border"]};
}}
QToolButton#wsToggleBtn:checked:hover {{
    background-color: {c["ws_toggle_hover"]};
}}
QToolButton:hover, QPushButton:hover {{
    background-color: {c["hover_bg"]};
    border-color: {c["hover_border"]};
}}
QToolButton:pressed, QPushButton:pressed, QPushButton:checked {{
    background-color: {c["sel_bg"]};
    color: {c["sel_text"]};
    border-color: {c["hover_border"]};
}}
QToolButton:disabled, QPushButton:disabled {{
    color: {c["muted"]};
    background-color: {c["side"]};
    border-color: {c["border"]};
}}
QPushButton#primaryBtn, QPushButton#savePromptBtn {{
    background-color: {c["primary"]};
    border: 1px solid {c["primary"]};
    color: #FFFFFF;
    font-weight: 600;
    padding: 5px 12px;
}}
QPushButton#primaryBtn:hover, QPushButton#savePromptBtn:hover {{
    background-color: {c["primary_hover"]};
}}
QPushButton#corelBtn {{
    background-color: {c["input_bg"]};
    border: 1px solid {c["chip_border"]};
    color: {c["text_strong"]};
    font-weight: 600;
}}
QPushButton#corelBtn:hover {{
    border-color: {c["hover_border"]};
}}
QPushButton#smallSideBtn {{
    background-color: {c["input_bg"]};
    border: 1px solid {c["border"]};
    color: {c["text"]};
    padding: 4px 8px;
    font-size: 8.5pt;
}}
QPushButton#smallSideBtn:hover {{
    background-color: {c["hover_bg"]};
    border-color: {c["hover_border"]};
}}
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox {{
    background-color: {c["input_bg"]};
    color: {c["text_strong"]};
    border: 1px solid {c["chip_border"]};
    border-radius: 4px;
    padding: 4px 7px;
    selection-background-color: {c["sel_bg"]};
    selection-color: {c["sel_text"]};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus {{
    border-color: {c["primary"]};
}}
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QComboBox:disabled {{
    background-color: {c["side"]};
    color: {c["muted"]};
    border-color: {c["border"]};
}}
QComboBox QAbstractItemView {{
    background-color: {c["input_bg"]};
    color: {c["text"]};
    border: 1px solid {c["tooltip_border"]};
    selection-background-color: {c["sel_bg"]};
    selection-color: {c["sel_text"]};
}}
QTreeView, QListWidget, QTableWidget {{
    background-color: {c["surface"]};
    color: {c["text"]};
    border: 1px solid {c["border"]};
    border-radius: 4px;
    alternate-background-color: {c["alt"]};
    selection-background-color: {c["sel_bg"]};
    selection-color: {c["sel_text"]};
    gridline-color: {c["border"]};
}}
QTreeView {{
    background-color: {c["side"]};
    border: none;
}}
QTreeView#explorerTree {{
    background-color: {c["side"]};
    border: none;
    outline: 0;
    show-decoration-selected: 0;
}}
QTreeView#explorerTree::item {{
    background-color: transparent;
    border: none;
    padding: 0px;
}}
QTreeView#explorerTree::item:selected,
QTreeView#explorerTree::item:hover:!selected {{
    background-color: transparent;
}}
QListWidget#browserGrid {{
    background-color: {c["browser_bg"]};
    border: none;
    outline: 0;
    padding: 4px 6px 8px 6px;
}}
QListWidget#browserGrid::item {{
    background-color: transparent;
    border: none;
    padding: 0px;
}}
QListWidget#browserGrid::item:selected,
QListWidget#browserGrid::item:hover:!selected {{
    background-color: transparent;
}}
QTreeView::item:selected, QTableWidget::item:selected, QListWidget::item:selected {{
    background-color: {c["sel_bg"]};
    color: {c["sel_text"]};
}}
QTreeView::item:hover:!selected, QTableWidget::item:hover:!selected {{
    background-color: {c["hover_bg"]};
}}
QPushButton#explorerHdrBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 3px;
    padding: 0px;
    min-width: 20px;
    max-width: 20px;
    min-height: 20px;
    max-height: 20px;
}}
QPushButton#explorerHdrBtn:hover {{
    background-color: {c["hover_bg"]};
    border-color: transparent;
}}
QPushButton#explorerHdrBtn:pressed {{
    background-color: {c["sel_bg"]};
    border-color: transparent;
}}
QPushButton#explorerHdrBtn:focus {{
    border: 1px solid {c["nav_focus_ring"]};
}}
QHeaderView::section {{
    background-color: {c["side"]};
    border: none;
    border-bottom: 1px solid {c["border"]};
    border-right: 1px solid {c["border"]};
    padding: 5px 8px;
    font-weight: 600;
    color: {c["text"]};
}}
QTabWidget::pane {{
    border: none;
    border-top: 1px solid {c["border"]};
    background-color: {c["bg"]};
}}
QTabBar::tab {{
    background-color: {c["side"]};
    color: {c["muted"]};
    border: 1px solid {c["border"]};
    border-bottom: none;
    padding: 5px 12px;
    margin-right: 1px;
    font-weight: 600;
}}
QTabBar::tab:selected {{
    background-color: {c["bg"]};
    color: {c["text_strong"]};
    border-top: 2px solid {c["primary"]};
}}
QTabBar::tab:hover:!selected {{
    color: {c["text"]};
    background-color: {c["hover_bg"]};
}}
QSplitter::handle {{
    background-color: {c["border"]};
}}
QSplitter::handle:hover {{
    background-color: {c["primary"]};
}}
QGroupBox {{
    background-color: {c["side"]};
    border: 1px solid {c["border"]};
    border-radius: 5px;
    margin-top: 6px;
    padding: 7px 6px 6px 6px;
    font-weight: 600;
    color: {c["text"]};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: {c["text_strong"]};
}}
QScrollArea, QScrollArea > QWidget > QWidget {{
    background-color: transparent;
}}
QLabel {{
    background-color: transparent;
    color: {c["text"]};
}}
QLabel#sectionHdr {{
    color: {c["muted"]};
    font-size: 8.5pt;
    font-weight: 700;
    letter-spacing: 0.6px;
}}
QLabel#titleLabel {{
    font-size: 11pt;
    font-weight: 700;
    color: {c["text_strong"]};
}}
QLabel#mutedLabel {{
    color: {c["muted"]};
    font-size: 8.5pt;
}}
QLabel#previewFrame {{
    background-color: {c["bg"]};
    border: 1px solid {c["border"]};
    border-radius: 5px;
}}
QWidget#crumbBar {{
    background-color: {c["input_bg"]};
    border: 1px solid {c["chip_border"]};
    border-radius: 4px;
}}
QWidget#crumbBar:hover {{
    border-color: {c["border"]};
}}
QFrame#wsCard {{
    background-color: {c["ws_card_bg"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
}}
QFrame#wsCard:hover {{
    background-color: {c["ws_card_hover"]};
    border-color: {c["ws_toggle_border"]};
}}
QFrame#wsCardSelected {{
    background-color: {c["ws_card_sel"]};
    border: 1px solid {c["ws_card_sel_border"]};
    border-radius: 6px;
}}
QFrame#dropSlot {{
    background-color: {c["ws_card_bg"]};
    border: 1px dashed {c["ws_drop_border"]};
    border-radius: 6px;
}}
QWidget#wsSidebar {{
    background-color: {c["ws_rail_bg"]};
    border: none;
}}
QFrame#wsRailDivider {{
    background-color: {c["border"]};
    border: none;
    min-height: 1px;
    max-height: 1px;
}}
QScrollArea#wsStripScroll, QWidget#wsStripHolder {{
    background-color: transparent;
    border: none;
}}
QToolButton#wsRailActionBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0px;
    color: {c["muted"]};
}}
QToolButton#wsRailActionBtn:hover {{
    background-color: {c["ws_rail_item_hover"]};
    border-color: transparent;
    color: {c["text_strong"]};
}}
QToolButton#wsRailActionBtn:pressed {{
    background-color: {c["sel_bg"]};
    color: {c["sel_text"]};
}}
/* Inspector Phase 1 scoped tokens */
QWidget#workspaceInspector {{
    background-color: {c["insp_bg"]};
}}
QWidget#inspStickyHeader {{
    background-color: {c["insp_bg"]};
    border-bottom: 1px solid {c["insp_divider"]};
}}
QWidget#inspStickyFooter {{
    background-color: {c["insp_bg"]};
    border-top: 1px solid {c["insp_divider"]};
}}
QWidget#workspaceInspector QLineEdit,
QWidget#workspaceInspector QPlainTextEdit,
QWidget#workspaceInspector QComboBox,
QWidget#workspaceInspector QDoubleSpinBox,
QWidget#workspaceInspector QDateEdit {{
    background-color: {c["insp_input_bg"]};
    border: 1px solid {c["insp_input_border"]};
    border-radius: 4px;
    padding: 3px 7px;
    min-height: 22px;
}}
QWidget#workspaceInspector QLineEdit:hover,
QWidget#workspaceInspector QPlainTextEdit:hover,
QWidget#workspaceInspector QComboBox:hover,
QWidget#workspaceInspector QDoubleSpinBox:hover,
QWidget#workspaceInspector QDateEdit:hover {{
    border-color: {c["insp_input_hover_border"]};
}}
QWidget#workspaceInspector QLineEdit:focus,
QWidget#workspaceInspector QPlainTextEdit:focus,
QWidget#workspaceInspector QTextEdit:focus,
QWidget#workspaceInspector QComboBox:focus,
QWidget#workspaceInspector QDoubleSpinBox:focus,
QWidget#workspaceInspector QDateEdit:focus {{
    border-color: {c["insp_input_focus_border"]};
}}
QWidget#workspaceInspector QPushButton:focus,
QWidget#workspaceInspector QToolButton:focus {{
    border: 1px solid {c["insp_input_focus_border"]};
}}
QWidget#workspaceInspector QComboBox {{
    padding-right: 22px;
}}
QWidget#workspaceInspector QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 20px;
    border: none;
    border-top-right-radius: 4px;
    border-bottom-right-radius: 4px;
    background-color: {c["insp_combo_drop_bg"]};
}}
QWidget#workspaceInspector QComboBox::drop-down:hover {{
    background-color: {c["insp_combo_drop_hover_bg"]};
}}
QWidget#workspaceInspector QComboBox::down-arrow {{
    image: url("{_ensure_combo_chevron_svg(c["insp_combo_chevron_fg"])}");
    width: 11px;
    height: 11px;
}}
QWidget#workspaceInspector QComboBox::down-arrow:on {{
    image: url("{_ensure_combo_chevron_svg(c["insp_input_focus_border"])}");
}}
QWidget#workspaceInspector QPushButton#primaryBtn:disabled,
QWidget#workspaceInspector QPushButton#secondaryBtn:disabled {{
    background-color: {c["insp_btn_disabled_bg"]};
    color: {c["insp_btn_disabled_fg"]};
    border: 1px solid {c["insp_btn_disabled_border"]};
}}
QFrame#wsUndoBanner {{
    background-color: {c["sel_bg"]};
    border: 1px solid {c["primary"]};
    border-radius: 4px;
}}
QLabel#wsTempBadge {{
    background-color: {c["chip_bg"]};
    color: {c["unsaved_fg"]};
    border: 1px solid {c["chip_border"]};
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 7.5pt;
    font-weight: 700;
}}
QListWidget#wsList {{
    background-color: transparent;
    border: none;
    padding: 0px 0px 6px 0px;
    outline: 0;
}}
QListWidget#wsList::item {{
    padding: 1px 4px 1px 3px;
    border-left: 3px solid transparent;
    border-top-right-radius: 5px;
    border-bottom-right-radius: 5px;
    border-top-left-radius: 0px;
    border-bottom-left-radius: 0px;
    margin: 1px 0px;
}}
QListWidget#marksList {{
    background-color: transparent;
    border: none;
    padding: 0px;
    outline: 0;
}}
QListWidget#marksList::item {{
    padding: 1px 2px;
    border-radius: 4px;
    margin: 1px 0;
}}
QListWidget#marksList::item:selected, QListWidget#marksList::item:selected:!active {{
    background-color: {c["sel_bg"]};
    color: {c["sel_text"]};
    border: 1px solid {c["primary"]};
}}
QListWidget#marksList::item:hover:!selected {{
    background-color: {c["hover_bg"]};
}}
QListWidget#wsList::item:selected, QListWidget#wsList::item:selected:!active {{
    background-color: {c["ws_rail_item_active"]};
    color: {c["sel_text"]};
    border: none;
    border-left: 3px solid {c["ws_rail_item_active_border"]};
}}
QListWidget#wsList::item:hover:!selected {{
    background-color: {c["ws_rail_item_hover"]};
}}
QFrame#wsInitTile {{
    background-color: {c["hover_bg"]};
    border: 1px solid transparent;
    border-radius: 8px;
}}
QFrame#wsInitTile:hover {{
    background-color: {c["sel_bg"]};
    border: 1px solid {c["hover_border"]};
}}
QFrame#wsInitTileActive {{
    background-color: {c["primary"]};
    border: 1px solid transparent;
    border-radius: 8px;
}}
QFrame#wsInitTileTemp {{
    background-color: transparent;
    border: 1px dashed {c["unsaved_fg"]};
    border-radius: 8px;
}}
QFrame#wsInitTileTemp:hover {{
    background-color: {c["ws_rail_item_hover"]};
    border-color: {c["unsaved_fg"]};
}}
QFrame#wsInitTileDrop {{
    background-color: {c["sel_bg"]};
    border: 2px solid {c["primary"]};
    border-radius: 8px;
}}
QWidget#cardWidget {{
    background-color: {c["bg"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
}}
QWidget#hoverCard {{
    background-color: {c["tooltip_bg"]};
    border: 1px solid {c["tooltip_border"]};
    border-radius: 6px;
}}
QListWidget#mentionPopup {{
    background-color: {c["tooltip_bg"]};
    color: {c["text"]};
    border: 1px solid {c["tooltip_border"]};
    border-radius: 4px;
    padding: 2px 0;
    outline: 0;
}}
QListWidget#mentionPopup::item {{
    padding: 2px 6px;
    border-radius: 2px;
    margin: 0 2px;
}}
QListWidget#mentionPopup::item:selected {{
    background-color: {c["sel_bg"]};
    color: {c["sel_text"]};
}}
QListWidget#mentionPopup::item:hover:!selected {{
    background-color: {c["hover_bg"]};
}}
QLabel#offlineBadge, QWidget#offlineBadge {{
    background-color: {c["badge_ok_bg"]};
    color: {c["badge_ok_fg"]};
    border: 1px solid {c["badge_ok_border"]};
    border-radius: 8px;
    padding: 0px 6px;
    font-weight: 600;
    font-size: 7.5pt;
}}
QLabel#statusSaved {{
    color: {c["saved_fg"]};
    font-size: 8.5pt;
}}
QLabel#statusUnsaved {{
    color: {c["unsaved_fg"]};
    font-size: 8.5pt;
}}
QStatusBar {{
    background-color: {c["side"]};
    color: {c["text"]};
    border-top: 1px solid {c["border"]};
}}
QPushButton#crumbBtn {{
    border: 1px solid transparent;
    background: transparent;
    color: {c["text"]};
    padding: 2px 5px;
    border-radius: 3px;
    font-weight: 500;
}}
QPushButton#crumbBtn:hover {{
    background-color: {c["hover_bg"]};
    border-color: {c["chip_border"]};
}}
QPushButton#tagChip {{
    background-color: {c["chip_bg"]};
    color: {c["chip_fg"]};
    border: 1px solid {c["chip_border"]};
    border-radius: 10px;
    padding: 2px 8px;
    font-size: 8.5pt;
}}
QPushButton#refChip {{
    background-color: {c["chip_bg"]};
    color: {c["link_fg"]};
    border: 1px solid {c["chip_border"]};
    border-radius: 4px;
    padding: 2px 7px;
    font-size: 8.5pt;
    font-weight: 600;
}}
QToolTip {{
    background-color: {c["tooltip_bg"]};
    color: {c["tooltip_fg"]};
    border: 1px solid {c["tooltip_border"]};
    padding: 4px 6px;
}}
QCheckBox {{
    color: {c["text"]};
    spacing: 6px;
}}
QRadioButton {{
    color: {c["text"]};
    spacing: 7px;
}}
QRadioButton::indicator {{
    width: 14px;
    height: 14px;
    border-radius: 7px;
    border: 1.5px solid {c["muted"]};
    background-color: transparent;
}}
QRadioButton::indicator:hover {{
    border-color: {c["primary"]};
}}
QRadioButton::indicator:checked {{
    border: 1.5px solid {c["primary"]};
    background-color: qradialgradient(
        cx: 0.5, cy: 0.5, radius: 0.5, fx: 0.5, fy: 0.5,
        stop: 0 {c["primary"]},
        stop: 0.45 {c["primary"]},
        stop: 0.52 transparent,
        stop: 1 transparent
    );
}}
QMessageBox {{
    background-color: {c["side"]};
}}
/* ---- Shared dialog, pop-up & sub-window chrome (ONE source of truth) ---- */
QDialog#sharedDialog {{
    background-color: {c["bg"]};
    color: {c["text"]};
}}
QFrame#dlgHeader {{
    background-color: {c["side"]};
    border-bottom: 1px solid {c["border"]};
}}
QFrame#dlgFooter {{
    background-color: {c["side"]};
    border-top: 1px solid {c["border"]};
}}
QFrame#dlgSection {{
    background-color: {c["side"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
}}
QFrame#dlgSection QLabel,
QFrame#dlgSection QCheckBox,
QFrame#dlgSection QRadioButton {{
    background-color: transparent;
}}
QLabel#dlgTitle {{
    color: {c["text_strong"]};
    font-size: 12pt;
    font-weight: 700;
    background: transparent;
}}
QFrame#dlgHeader[wordmark="true"] QLabel#dlgTitle {{
    font-family: "Labelit Fold";
    font-size: 25pt;
}}
QLabel#dlgSubtitle {{
    color: {c["muted"]};
    font-size: 8.5pt;
    background: transparent;
}}
QLabel#dlgSectionTitle {{
    color: {c["text_strong"]};
    font-size: 9pt;
    font-weight: 700;
    background: transparent;
}}
QLabel#dlgMuted {{
    color: {c["muted"]};
    font-size: 8.3pt;
    background: transparent;
}}
QLabel#dlgSummary {{
    background-color: {c["dlg_summary_bg"]};
    color: {c["dlg_summary_fg"]};
    border: 1px solid {c["dlg_summary_border"]};
    border-radius: 6px;
    padding: 9px 12px;
    font-size: 8.6pt;
}}
QLabel#dlgWarn {{
    background-color: {c["dlg_warn_bg"]};
    color: {c["dlg_warn_fg"]};
    border: 1px solid {c["dlg_warn_border"]};
    border-radius: 6px;
    padding: 8px 11px;
    font-size: 8.6pt;
}}
QLabel#dlgDanger {{
    background-color: {c["dlg_danger_bg"]};
    color: {c["dlg_danger"]};
    border: 1px solid {c["dlg_danger_border"]};
    border-radius: 6px;
    padding: 8px 11px;
    font-size: 8.6pt;
}}
QDialog#sharedDialog QLineEdit,
QDialog#sharedDialog QComboBox {{
    min-height: 28px;
    padding: 3px 9px;
    border-radius: 5px;
    font-size: 8.8pt;
}}
QDialog#sharedDialog QKeySequenceEdit {{
    background: transparent;
    border: none;
    padding: 0px;
}}
QDialog#sharedDialog QKeySequenceEdit QLineEdit {{
    background-color: {c["input_bg"]};
    color: {c["text"]};
    border: 1px solid {c["dlg_btn_border"]};
    border-radius: 5px;
    min-height: 24px;
    max-height: 26px;
    padding: 1px 8px;
    font-size: 8.6pt;
}}
QDialog#sharedDialog QKeySequenceEdit QLineEdit:focus {{
    border-color: {c["primary"]};
}}
QDialog#sharedDialog QCheckBox,
QDialog#sharedDialog QRadioButton {{
    spacing: 8px;
    font-size: 8.8pt;
}}
QDialog#sharedDialog QTableWidget,
QDialog#sharedDialog QListWidget {{
    background-color: {c["surface"]};
    alternate-background-color: {c["alt"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
    gridline-color: {c["border_soft"]};
    outline: none;
    font-size: 8.8pt;
}}
QDialog#sharedDialog QTableWidget::item {{
    padding: 4px 10px;
    border-bottom: 1px solid {c["border_soft"]};
}}
QDialog#sharedDialog QListWidget::item {{
    padding: 6px 10px;
    border-radius: 4px;
}}
QDialog#sharedDialog QTableWidget::item:selected,
QDialog#sharedDialog QListWidget::item:selected {{
    background-color: {c["sel_bg"]};
    color: {c["sel_text"]};
}}
QDialog#sharedDialog QTableWidget::item:hover,
QDialog#sharedDialog QListWidget::item:hover {{
    background-color: {c["hover_bg"]};
}}
QDialog#sharedDialog QHeaderView::section {{
    background-color: {c["side"]};
    color: {c["muted"]};
    border: none;
    border-bottom: 1px solid {c["border"]};
    border-right: 1px solid {c["border_soft"]};
    padding: 6px 10px;
    font-size: 8.3pt;
    font-weight: 600;
}}
QPushButton#dlgScopeChip {{
    background-color: transparent;
    color: {c["muted"]};
    border: 1px solid {c["border"]};
    border-radius: 12px;
    padding: 3px 11px;
    font-size: 8.3pt;
    min-height: 24px;
}}
QPushButton#dlgScopeChip:hover {{
    background-color: {c["hover_bg"]};
    color: {c["text_strong"]};
    border-color: {c["muted"]};
}}
QPushButton#dlgScopeChip:checked {{
    background-color: {c["insp_chip_bg"]};
    color: {c["insp_chip_fg"]};
    border-color: {c["primary"]};
    font-weight: 600;
}}
QPushButton#dlgBtn {{
    background-color: {c["dlg_btn_bg"]};
    color: {c["text"]};
    border: 1px solid {c["dlg_btn_border"]};
    border-radius: 5px;
    padding: 5px 13px;
    font-size: 8.6pt;
    min-height: 30px;
}}
QPushButton#dlgBtn:hover {{
    background-color: {c["dlg_btn_hover"]};
    border-color: {c["muted"]};
    color: {c["text_strong"]};
}}
QPushButton#dlgBtn:disabled {{
    background-color: {c["side"]};
    color: {c["insp_btn_disabled_fg"]};
    border-color: {c["border_soft"]};
}}
QPushButton#dlgPrimaryBtn {{
    background-color: {c["primary"]};
    color: #FFFFFF;
    border: 1px solid {c["primary"]};
    border-radius: 5px;
    padding: 5px 15px;
    font-size: 8.6pt;
    font-weight: 600;
    min-height: 30px;
}}
QPushButton#dlgPrimaryBtn:hover {{
    background-color: {c["primary_hover"]};
    border-color: {c["primary_hover"]};
}}
QPushButton#dlgPrimaryBtn:disabled {{
    background-color: {c["insp_btn_disabled_bg"]};
    color: {c["insp_btn_disabled_fg"]};
    border-color: {c["insp_btn_disabled_border"]};
}}
QPushButton#dlgDangerBtn {{
    background-color: {c["dlg_danger"]};
    color: #FFFFFF;
    border: 1px solid {c["dlg_danger"]};
    border-radius: 5px;
    padding: 5px 15px;
    font-size: 8.6pt;
    font-weight: 600;
    min-height: 30px;
}}
QPushButton#dlgDangerBtn:hover {{
    background-color: {c["dlg_danger_hover"]};
    border-color: {c["dlg_danger_hover"]};
}}
QPushButton#dlgDangerBtn:disabled {{
    background-color: {c["insp_btn_disabled_bg"]};
    color: {c["insp_btn_disabled_fg"]};
    border-color: {c["insp_btn_disabled_border"]};
}}
QPushButton#dlgCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 4px;
    min-width: 26px;
    max-width: 26px;
    min-height: 26px;
    max-height: 26px;
    padding: 0px;
}}
QPushButton#dlgCloseBtn:hover {{
    background-color: {c["dlg_close_hover"]};
}}
QProgressBar {{
    background-color: {c["input_bg"]};
    color: {c["text"]};
    border: 1px solid {c["border"]};
    border-radius: 4px;
    min-height: 10px;
    max-height: 12px;
    text-align: center;
    font-size: 7.5pt;
}}
QProgressBar::chunk {{
    background-color: {c["primary"]};
    border-radius: 3px;
}}
QSpinBox, QDoubleSpinBox {{
    background-color: {c["input_bg"]};
    color: {c["text"]};
    border: 1px solid {c["dlg_btn_border"]};
    border-radius: 4px;
    padding: 3px 20px 3px 7px;
    min-height: 26px;
}}
QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {c["primary"]};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 18px;
    border-left: 1px solid {c["border"]};
    border-bottom: 1px solid {c["border"]};
    background-color: {c["dlg_btn_bg"]};
    border-top-right-radius: 3px;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 18px;
    border-left: 1px solid {c["border"]};
    background-color: {c["dlg_btn_bg"]};
    border-bottom-right-radius: 3px;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: {c["dlg_btn_hover"]};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{_ensure_chevron_svg(c["muted"], "up")}");
    width: 10px;
    height: 10px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{_ensure_chevron_svg(c["muted"], "down")}");
    width: 10px;
    height: 10px;
}}
QColorDialog {{
    background-color: {c["bg"]};
    color: {c["text"]};
}}
QColorDialog QLabel {{
    color: {c["text"]};
    background: transparent;
}}
QColorDialog QPushButton {{
    background-color: {c["dlg_btn_bg"]};
    color: {c["text"]};
    border: 1px solid {c["dlg_btn_border"]};
    border-radius: 4px;
    padding: 4px 10px;
    min-height: 24px;
}}
QColorDialog QPushButton:hover {{
    background-color: {c["dlg_btn_hover"]};
    border-color: {c["primary"]};
}}
QMenu {{
    background-color: {c["side"]};
    color: {c["text"]};
    border: 1px solid {c["dlg_btn_border"]};
    border-radius: 6px;
    padding: 4px;
}}
QMenu::item {{
    padding: 5px 18px 5px 10px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {c["sel_bg"]};
    color: {c["sel_text"]};
}}
QMenu::item:disabled {{
    color: {c["insp_btn_disabled_fg"]};
}}
QMenu::item:disabled:selected {{
    background-color: transparent;
    color: {c["insp_btn_disabled_fg"]};
}}
QMenu::separator {{
    height: 1px;
    background-color: {c["border"]};
    margin: 4px 6px;
}}
QComboBox QAbstractItemView {{
    background-color: {c["side"]};
    color: {c["text"]};
    border: 1px solid {c["dlg_btn_border"]};
    selection-background-color: {c["sel_bg"]};
    selection-color: {c["sel_text"]};
    outline: none;
    padding: 2px;
}}
QListView#completerPopup {{
    background-color: {c["side"]};
    color: {c["text"]};
    border: 1px solid {c["dlg_btn_border"]};
    border-radius: 4px;
    padding: 2px;
}}
/* VS Code-style scrollbars everywhere: plain dark track, solid handle, no dots or arrows */
QScrollBar:vertical {{
    background: {c["scroll_track"]};
    width: 11px;
    margin: 0px;
    border: none;
}}
QScrollBar::handle:vertical {{
    background: {c["scroll_thumb"]};
    min-height: 28px;
    margin: 2px;
    border-radius: 3px;
    border: none;
}}
QScrollBar::handle:vertical:hover {{
    background: {c["scroll_thumb_hover"]};
}}
QScrollBar::handle:vertical:pressed {{
    background: {c["scroll_thumb_active"]};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
    width: 0px;
    border: none;
    background: none;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    border: none;
}}
QScrollBar:horizontal {{
    background: {c["scroll_track"]};
    height: 11px;
    margin: 0px;
    border: none;
}}
QScrollBar::handle:horizontal {{
    background: {c["scroll_thumb"]};
    min-width: 28px;
    margin: 2px;
    border-radius: 3px;
    border: none;
}}
QScrollBar::handle:horizontal:hover {{
    background: {c["scroll_thumb_hover"]};
}}
QScrollBar::handle:horizontal:pressed {{
    background: {c["scroll_thumb_active"]};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
    height: 0px;
    border: none;
    background: none;
}}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    border: none;
}}
QAbstractScrollArea::corner {{
    background: {c["scroll_track"]};
    border: none;
}}
"""


def _scale_stylesheet(qss: str, scale: float) -> str:
    """Scale font sizes (pt) and spacing (px) in QSS proportionally while keeping 1px borders crisp."""
    s = max(0.75, min(1.5, float(scale)))
    if abs(s - 1.0) < 0.001:
        return qss

    def _scale_pt(m: re.Match) -> str:
        val = float(m.group(1))
        scaled = max(6.0, round(val * s, 1))
        return f"font-size: {scaled:g}pt"

    def _scale_px_prop(m: re.Match) -> str:
        prop = m.group(1)
        nums = m.group(2)
        parts = []
        for tok in nums.split():
            if tok.endswith("px"):
                v = float(tok[:-2])
                if v <= 1.0:
                    parts.append(tok)
                else:
                    parts.append(f"{max(1, int(round(v * s)))}px")
            else:
                parts.append(tok)
        return f"{prop}: {' '.join(parts)}"

    out = re.sub(r"font-size:\s*([0-9]+(?:\.[0-9]+)?)pt", _scale_pt, qss)
    out = re.sub(
        r"(padding|min-width|min-height|spacing):\s*([0-9]+px(?:\s+[0-9]+px){0,3})",
        _scale_px_prop,
        out,
    )
    return out


def apply_theme(
    app: QApplication,
    mode: str,
    ui_scale: float = 1.0,
) -> Literal["light", "dark"]:
    effective = resolve_theme(mode)
    s = max(0.75, min(1.5, float(ui_scale)))
    f = app.font()
    f.setFamily("Segoe UI")
    f.setPointSizeF(max(6.5, round(9.5 * s, 1)))
    app.setFont(f)
    app.setPalette(build_palette(effective))
    app.setStyleSheet(_scale_stylesheet(build_stylesheet(effective), s))
    return effective


APP_STYLESHEET = build_stylesheet("dark")
