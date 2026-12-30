"""Phase 9 Design System & Zero-Anomaly Guardrails.

Verifies:
1. Single-source ``action_registry.py`` has valid Lucide icons, shortcut parity,
   and proper ``&&`` menu escaping.
2. Dark Modern and Light themes expose identical token key sets.
3. Zero forbidden Qt runtime warnings (stylesheet parse errors, QPainter nesting,
   broken QObject::connect) across startup, theme toggle, view switching, and close.
4. No stray double-braces ``}}`` inside non-f-string QSS stylesheet literals.
"""

from __future__ import annotations

import ast
from pathlib import Path

from PySide6.QtCore import qInstallMessageHandler
from PySide6.QtWidgets import QApplication

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.action_registry import (
    ACTION_BY_ID,
    ACTION_SPECS,
    format_tooltip,
    validate_action_registry,
)
from app.ui.main_window import MainWindow
from app.ui.theme import theme_colors

FORBIDDEN_QT_WARNINGS = (
    "Could not parse stylesheet",
    "QPainter::begin",
    "QPainter::translate",
    "QObject::connect",
    "QWidget::setTabOrder",
)


def test_action_registry_integrity_and_shortcut_sync() -> None:
    issues = validate_action_registry()
    assert not issues, f"ActionRegistry drift detected: {issues}"
    assert len(ACTION_SPECS) == len(ACTION_BY_ID)

    # Ampersands escaped cleanly for Qt menus/buttons
    assert ACTION_BY_ID["open_settings"].menu_label() == "Settings && Backups…"

    # Live shortcut overrides flow immediately into tooltips (impossible to drift)
    tip_default = format_tooltip("command_palette")
    assert "Ctrl+Shift+P" in tip_default
    tip_custom = format_tooltip("command_palette", {"command_palette": "Ctrl+K"})
    assert "Ctrl+K" in tip_custom and "Ctrl+Shift+P" not in tip_custom


def test_dark_and_light_theme_tokens_match_exactly() -> None:
    dark = theme_colors("dark")
    light = theme_colors("light")
    only_dark = sorted(set(dark) - set(light))
    only_light = sorted(set(light) - set(dark))
    assert not only_dark, f"Tokens missing in Light theme: {only_dark}"
    assert not only_light, f"Tokens missing in Dark theme: {only_light}"


def test_no_stray_double_braces_in_plain_qss_literals() -> None:
    ui_dir = Path(__file__).resolve().parents[1] / "app" / "ui"
    bad: list[str] = []
    for py_file in sorted(ui_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=py_file.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                s = node.value
                if "}}" in s and ("QWidget" in s or "QScrollArea" in s or "QPushButton" in s or "background:" in s or "color:" in s):
                    # Skip strings that are clearly format templates containing single braces
                    if "{}" not in s and "{0}" not in s and "{" not in s.replace("}}", "").replace("{{", ""):
                        bad.append(f"{py_file.name}:{node.lineno}")
    assert not bad, f"Stray '}}}}' in non-f-string QSS literal(s): {bad}"


def test_zero_qt_warnings_across_startup_theme_toggle_and_views(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    captured: list[str] = []
    prev_handler = qInstallMessageHandler(lambda _mode, _ctx, msg: captured.append(str(msg)))
    try:
        lib = tmp_path / "lib"
        lib.mkdir()
        (lib / "demo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        paths = ensure_data_layout(tmp_path / "data")
        cfg = AppConfig(
            library_root=str(lib),
            backup_dir=str(tmp_path / "bk"),
            export_dir=str(tmp_path / "out"),
            last_folder=str(lib),
            auto_backup_on_close=False,
            first_run_guide_shown=True,
        )
        store = DataStore(paths["db_path"], lib)
        win = MainWindow(cfg, paths, store)
        try:
            win.resize(1280, 760)
            win.show()
            app.processEvents()

            # Switch Dark -> Light -> Dark and cycle main center views
            win._set_theme("light")
            app.processEvents()
            win._set_theme("dark")
            app.processEvents()
            for idx in (1, 2, 3, 0):
                win._switch_center_view(idx)
                app.processEvents()
        finally:
            win.close()
            app.processEvents()
    finally:
        qInstallMessageHandler(prev_handler)

    hits = [m for m in captured if any(bad in m for bad in FORBIDDEN_QT_WARNINGS)]
    assert not hits, f"Forbidden Qt runtime warning(s) detected:\n" + "\n".join(hits)
