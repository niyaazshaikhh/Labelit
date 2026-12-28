"""Local offline error logger + in-app recovery dialog with a one-click 'Go Home' action."""

from __future__ import annotations

import sys
import traceback
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Callable

from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

_MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 MB cap
_showing_dialog = False
_prev_excepthook = sys.excepthook


def error_log_path(data_root: Path) -> Path:
    log_dir = data_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "app_errors.log"


def record_error(
    data_root: Path,
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb: TracebackType | None,
) -> Path:
    """Append a timestamped traceback to the local error log (offline only)."""
    log_file = error_log_path(data_root)
    try:
        if log_file.is_file() and log_file.stat().st_size > _MAX_LOG_BYTES:
            prev = log_file.with_name("app_errors.prev.log")
            if prev.exists():
                prev.unlink(missing_ok=True)
            log_file.rename(prev)
    except OSError:
        pass

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    entry = f"\n=== {stamp} ===\n{tb_text}\n"
    try:
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(entry)
    except OSError:
        pass
    return log_file


def show_error_dialog(
    parent: QWidget | None,
    exc_value: BaseException,
    tb_text: str,
    log_file: Path,
    on_go_home: Callable[[], None] | None = None,
) -> None:
    """Display a calm in-app error dialog with Go Home, Copy Details, and Close."""
    global _showing_dialog
    if _showing_dialog or QApplication.instance() is None:
        return
    _showing_dialog = True
    try:
        box = QMessageBox(parent)
        box.setWindowTitle("Unexpected Error")
        box.setIcon(QMessageBox.Icon.Critical)
        box.setText(
            f"Something unexpected happened:\n\n{type(exc_value).__name__}: {exc_value}\n\n"
            f"Details were saved locally to:\n{log_file}"
        )
        box.setDetailedText(tb_text)
        home_btn = box.addButton("Go Home", QMessageBox.ButtonRole.AcceptRole) if on_go_home else None
        copy_btn = box.addButton("Copy Details", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is copy_btn:
            QApplication.clipboard().setText(tb_text)
        elif home_btn is not None and clicked is home_btn and on_go_home is not None:
            try:
                on_go_home()
            except Exception:
                pass
    finally:
        _showing_dialog = False


def install_error_handler(
    data_root: Path,
    parent: QWidget | None = None,
    on_go_home: Callable[[], None] | None = None,
) -> None:
    """Hook sys.excepthook to log locally and offer 'Go Home' recovery."""

    def _hook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: TracebackType | None,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            _prev_excepthook(exc_type, exc_value, exc_tb)
            return
        log_file = record_error(data_root, exc_type, exc_value, exc_tb)
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            sys.stderr.write(tb_text)
        except Exception:
            pass
        show_error_dialog(parent, exc_value, tb_text, log_file, on_go_home=on_go_home)

    sys.excepthook = _hook


def uninstall_error_handler() -> None:
    sys.excepthook = _prev_excepthook
