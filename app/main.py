"""Entry point for Labelit."""

from __future__ import annotations

import ctypes
import sqlite3
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from app.config import AppConfig, ensure_data_layout
from app.db.store import DataStore
from app.ui.error_handler import install_error_handler, record_error, uninstall_error_handler
from app.ui.icons import app_window_icon
from app.ui.main_window import MainWindow

WINDOWS_APP_ID = "Labelit.App.1"


def _set_windows_app_id() -> None:
    """Ensure Windows taskbar uses our custom app icon instead of Python's generic icon."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)
        except Exception:
            pass


def _show_startup_db_error(data_paths: dict[str, Path], backup_dir: str, exc: BaseException) -> None:
    """Log startup DB error locally and show a calm recovery dialog without overwriting the DB."""
    log_file = record_error(data_paths["root"], type(exc), exc, exc.__traceback__)
    box = QMessageBox()
    box.setWindowTitle("Labelit — Database Error")
    box.setIcon(QMessageBox.Icon.Critical)
    box.setText(
        "Labelit could not open your database.\n\n"
        f"{type(exc).__name__}: {exc}\n\n"
        "Your existing database file was NOT modified or overwritten.\n"
        "You can restore a recent snapshot from your backup folder:\n"
        f"{backup_dir}\n\n"
        f"Error log: {log_file}"
    )
    open_bk = box.addButton("Open Backup Folder", QMessageBox.ButtonRole.ActionRole)
    open_data = box.addButton("Open Data Folder", QMessageBox.ButtonRole.ActionRole)
    box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    clicked = box.clickedButton()
    try:
        import os

        if clicked is open_bk and Path(backup_dir).exists():
            os.startfile(backup_dir)
        elif clicked is open_data and data_paths["root"].exists():
            os.startfile(str(data_paths["root"]))
    except OSError:
        pass


def main() -> int:
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("Labelit")
    app.setOrganizationName("Labelit")
    app.setWindowIcon(app_window_icon())

    data_paths = ensure_data_layout()
    marker = data_paths["session_marker"]
    recovered_from_crash = marker.exists()
    config = AppConfig.load(data_paths["root"])

    install_error_handler(data_paths["root"])
    try:
        store = DataStore(data_paths["db_path"], config.library_root)
    except (sqlite3.DatabaseError, OSError) as exc:
        uninstall_error_handler()
        _show_startup_db_error(data_paths, config.backup_dir, exc)
        return 1

    try:
        marker.write_text("active", encoding="utf-8")
    except OSError:
        pass

    window = MainWindow(
        config,
        data_paths,
        store,
        recovered_from_crash=recovered_from_crash,
    )
    install_error_handler(
        data_paths["root"],
        parent=window,
        on_go_home=window.go_home_layout,
    )
    window.show()
    try:
        exit_code = app.exec()
    finally:
        uninstall_error_handler()
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
    return exit_code


if __name__ == "__main__":
    # Allow running as `python app/main.py` or `python -m app.main`
    root_dir = Path(__file__).resolve().parents[1]
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))
    raise SystemExit(main())
