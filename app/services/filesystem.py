"""Read-only filesystem helpers, portable relative path mapping, and app openers."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

CDR_EXTENSIONS = {".cdr"}
RASTER_PREVIEW_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff"}
SVG_EXTENSIONS = {".svg"}
PDF_EXTENSIONS = {".pdf"}
DESIGN_EXTENSIONS = {".cdr", ".pdf", ".ai", ".eps", ".svg", ".psd"}


def normalize_for_compare(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def to_stored_path(file_path: str | Path, library_root: str | Path) -> tuple[str, str]:
    """Convert an absolute file path to (path_kind, stored_path).

    If file_path resides inside library_root (case-insensitive on Windows),
    returns ('library_relative', 'posix/relative/path.cdr').
    Otherwise returns ('external_absolute', 'posix-or-native-abs-path').
    """
    abs_file = Path(os.path.abspath(str(file_path)))
    abs_root = Path(os.path.abspath(str(library_root)))
    try:
        rel = os.path.relpath(str(abs_file), str(abs_root))
        # On Windows different drives raise ValueError; escaping root starts with '..'
        if rel == "." or rel.startswith(".." + os.sep) or rel == "..":
            return "external_absolute", str(abs_file)
        # Double-check case-insensitive prefix match
        rel_posix = Path(rel).as_posix()
        return "library_relative", rel_posix
    except ValueError:
        return "external_absolute", str(abs_file)


def resolve_stored_path(path_kind: str, stored_path: str, library_root: str | Path) -> Path:
    """Resolve a stored DB path back to a filesystem Path using library_root."""
    if path_kind == "library_relative":
        return Path(library_root).joinpath(*stored_path.split("/"))
    return Path(stored_path)


def compute_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hex digest strictly read-only."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    for unit in ("KB", "MB", "GB", "TB"):
        num_bytes /= 1024.0
        if num_bytes < 1024.0 or unit == "TB":
            return f"{num_bytes:.1f} {unit}"
    return f"{num_bytes:.1f} TB"


def find_coreldraw_exe() -> Path | None:
    """Locate CorelDRAW 2022 executable on Windows."""
    candidates = [
        Path(r"C:\Program Files\Corel\CorelDRAW Graphics Suite 2022\Programs64\CorelDRW.exe"),
        Path(r"C:\Program Files\Corel\CorelDRAW Graphics Suite 2021\Programs64\CorelDRW.exe"),
        Path(r"C:\Program Files\Corel\CorelDRAW Graphics Suite\Programs64\CorelDRW.exe"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def open_in_default_app(path: Path) -> tuple[bool, str]:
    """Open file using the OS default application."""
    if not path.exists():
        return False, f"File not found: {path}"
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True, f"Opened {path.name}"
    except OSError as exc:
        return False, f"Could not open file: {exc}"


def open_in_coreldraw(path: Path) -> tuple[bool, str]:
    """Launch CorelDRAW with the selected file (non-blocking)."""
    if not path.exists():
        return False, f"File not found: {path}"
    exe = find_coreldraw_exe()
    if exe is None:
        return False, "CorelDRAW executable not found in standard Program Files location."
    try:
        subprocess.Popen([str(exe), str(path)])
        return True, f"Launching CorelDRAW for {path.name}"
    except OSError as exc:
        return False, f"Could not launch CorelDRAW: {exc}"
