"""Windows File Explorer navigation data: virtual CLSID icons, Quick Access pins, WSL."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QImage, QPixmap

from app.services.win_icons import (
    WindowsIconService,
    _com_image_list_get_icon,
    _scale_icon_qimage,
)

CLSID_HOME = "shell:::{f874310e-b6b7-47dc-bc84-b9e6b38f5903}"
CLSID_GALLERY = "shell:::{e88865ea-0e1c-4e20-9aa6-edcd0212c87c}"
CLSID_THIS_PC = "shell:::{20D04FE0-3AEA-1069-A2D8-08002B30309D}"
CLSID_NETWORK = "shell:::{F02C1A0D-BE21-4350-88B0-7367FC96EF3C}"
CLSID_LINUX = "shell:::{B2B4A4D1-2754-4140-A2EB-9A76D9D7CDC6}"
CLSID_QUICK_ACCESS = "shell:::{679f85cb-0220-4080-b29b-5540cc05aab6}"

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _extract_icon_from_resource(spec: str, size: int = 20) -> QIcon:
    """Load a native Windows icon from a `'dll_path,index'` registry DefaultIcon string."""
    if sys.platform != "win32" or not spec:
        return QIcon()
    raw = os.path.expandvars(spec.strip().strip('"'))
    if "," in raw:
        path_part, idx_part = raw.rsplit(",", 1)
        path_part = path_part.strip().strip('"')
        try:
            idx = int(idx_part.strip())
        except ValueError:
            idx = 0
    else:
        path_part = raw
        idx = 0
    if not path_part or not Path(path_part).is_file():
        return QIcon()

    shell32 = ctypes.windll.shell32
    user32 = ctypes.windll.user32
    large = (wintypes.HICON * 1)()
    small = (wintypes.HICON * 1)()
    try:
        shell32.ExtractIconExW(wintypes.LPCWSTR(path_part), idx, large, small, 1)
        chosen = large[0] if (size >= 24 and large[0]) else (small[0] or large[0])
        if not chosen:
            # Windows stub EXEs like wsl.exe sometimes store icon at index 0
            shell32.ExtractIconExW(wintypes.LPCWSTR(path_part), 0, large, small, 1)
            chosen = large[0] if (size >= 24 and large[0]) else (small[0] or large[0])
        if not chosen:
            return QIcon()
        qimg = QImage.fromHICON(chosen)
        if large[0]:
            user32.DestroyIcon(large[0])
        if small[0]:
            user32.DestroyIcon(small[0])
        if qimg.isNull():
            return QIcon()
        return QIcon(_scale_icon_qimage(qimg.convertToFormat(QImage.Format.Format_ARGB32), max(16, size)))
    except Exception:
        return QIcon()


def get_virtual_shell_icon(clsid_or_path: str, size: int = 20) -> QIcon:
    """Extract the real Windows shell icon for a virtual Explorer item (Home/Gallery/This PC/etc.)."""
    if sys.platform != "win32":
        return QIcon()
    # Fast, reliable path: HKCR\CLSID\{...}\DefaultIcon via ExtractIconExW
    if clsid_or_path.lower().startswith("shell:::"):
        import winreg

        guid = clsid_or_path[len("shell:::") :]
        for reg_key in (f"CLSID\\{guid}\\DefaultIcon", f"WOW6432Node\\CLSID\\{guid}\\DefaultIcon"):
            try:
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, reg_key) as k:
                    val, _ = winreg.QueryValueEx(k, "")
                    ic = _extract_icon_from_resource(str(val), size=size)
                    if not ic.isNull():
                        return ic
            except OSError:
                continue
    return QIcon()


def get_drive_icon(drive_kind: str, drive_path: str = "", size: int = 20) -> QIcon:
    """Return the native Windows icon for a local, network, or removable drive."""
    if sys.platform != "win32":
        return QIcon()
    if drive_kind == "local" and drive_path.upper().startswith("C:"):
        res = "%SystemRoot%\\System32\\imageres.dll,-36"  # OS drive icon
    elif drive_kind == "network":
        res = "%SystemRoot%\\System32\\imageres.dll,-33"  # Mapped network drive
    elif drive_kind == "removable":
        res = "%SystemRoot%\\System32\\imageres.dll,-30"  # Removable drive
    else:
        res = "%SystemRoot%\\System32\\imageres.dll,-32"  # Fixed drive
    return _extract_icon_from_resource(res, size=size)


def is_network_or_unc_path(path_str: str, network_roots: set[str] | None = None) -> bool:
    """Return True for UNC/WSL paths or paths on mapped network drive roots."""
    raw = str(path_str or "").strip()
    if not raw:
        return False
    if raw.startswith("\\\\") or raw.startswith("//"):
        return True
    if network_roots:
        norm = os.path.normcase(os.path.normpath(raw))
        if len(norm) >= 2 and norm[1] == ":":
            root = norm[:2] + "\\"
            return root in network_roots
    return False


_PROTECTED_ROOT_NAMES = frozenset(
    {
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "perflogs",
        "system volume information",
        "$recycle.bin",
        "recovery",
        "boot",
        "config.msi",
        "msocache",
        "onedrivetemp",
    }
)


def is_drive_root(path_str: str | Path) -> bool:
    """Return True if path_str is a filesystem root such as C:\\ or \\\\server\\share\\."""
    raw = str(path_str or "").strip()
    if not raw:
        return False
    p = Path(os.path.normpath(raw))
    return p.parent == p


def is_protected_system_path(path_str: str | Path) -> bool:
    """Return True for drive roots and Windows system/protected root directories."""
    raw = str(path_str or "").strip()
    if not raw:
        return False
    norm = os.path.normpath(raw)
    p = Path(norm)
    if p.parent == p:
        return True
    parts = [pt.rstrip("\\/").lower() for pt in p.parts if pt.rstrip("\\/")]
    if not parts:
        return True
    # Direct child of drive root (e.g. C:\Windows, C:\Program Files, C:\PerfLogs)
    if len(parts) == 2 and len(parts[0]) == 2 and parts[0][1] == ":":
        if parts[1] in _PROTECTED_ROOT_NAMES:
            return True
    # Special hidden system folders anywhere directly under a root
    last = parts[-1]
    if last in ("$recycle.bin", "system volume information"):
        return True
    return False


_NET_ROOTS_CACHE: tuple[float, set[str]] | None = None
_NET_ROOTS_TTL_S = 5.0


def get_network_drive_roots(*, force_refresh: bool = False) -> set[str]:
    """Return lowercase normalized drive roots (e.g. {'w:\\', 'x:\\'}) that are DRIVE_REMOTE.

    Cached briefly (5s) so panes/dialogs opening together don't re-probe all 26 drive letters.
    """
    global _NET_ROOTS_CACHE
    now = time.monotonic()
    if not force_refresh and _NET_ROOTS_CACHE is not None:
        ts, cached = _NET_ROOTS_CACHE
        if (now - ts) < _NET_ROOTS_TTL_S:
            return set(cached)
    roots: set[str] = set()
    if sys.platform != "win32":
        _NET_ROOTS_CACHE = (now, roots)
        return set(roots)
    try:
        kernel32 = ctypes.windll.kernel32
        mask = kernel32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if kernel32.GetDriveTypeW(wintypes.LPCWSTR(root)) == 4:  # DRIVE_REMOTE
                    roots.add(os.path.normcase(root))
    except Exception:
        pass
    _NET_ROOTS_CACHE = (now, roots)
    return set(roots)


def _run_cancellable(
    cmd: list[str],
    *,
    timeout: float = 10.0,
    cancel_event: threading.Event | None = None,
) -> bytes | None:
    """Run a subprocess with polling cancel support so shutdown never orphans or hangs."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_CREATE_NO_WINDOW,
        )
    except OSError:
        return None
    deadline = time.monotonic() + max(0.2, float(timeout))
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                try:
                    proc.communicate(timeout=0.5)
                except Exception:
                    pass
                return None
            if time.monotonic() >= deadline:
                proc.kill()
                try:
                    proc.communicate(timeout=0.5)
                except Exception:
                    pass
                return None
            try:
                stdout, _stderr = proc.communicate(timeout=0.08)
                return stdout if proc.returncode == 0 else stdout
            except subprocess.TimeoutExpired:
                continue
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        return None


def fetch_quick_access_pinned(
    *,
    cancel_event: threading.Event | None = None,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    """Read real Quick Access folders (pinned + frequent) from Windows File Explorer.

    Matches Windows 11 Explorer's top navigation section without duplicating paths.
    Each entry includes `name`, `path`, `pinned` (`True` when explicitly pinned), and `exists`.
    """
    if sys.platform != "win32":
        return []
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$sa=New-Object -ComObject Shell.Application;"
        f"$qa=$sa.NameSpace('{CLSID_QUICK_ACCESS}');"
        "$out=@();"
        "if($qa){foreach($it in $qa.Items()){"
        "if($it.IsFolder -and $it.Path){"
        "$p=$false;try{$p=[bool]$it.ExtendedProperty('System.Home.IsPinned')}catch{};"
        "$out+=[PSCustomObject]@{name=$it.Name;path=$it.Path;pinned=$p}"
        "}}};"
        "$out|ConvertTo-Json -Compress"
    )
    try:
        raw_bytes = _run_cancellable(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            timeout=timeout,
            cancel_event=cancel_event,
        )
        if raw_bytes is None:
            return []
        raw = raw_bytes.decode("utf-8", errors="replace").strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        seen: set[str] = set()
        results: list[dict[str, Any]] = []
        for d in data:
            raw_path = str(d.get("path") or "").strip()
            if not raw_path:
                continue
            key = os.path.normcase(os.path.normpath(raw_path)).rstrip("\\/")
            if key in seen:
                continue
            seen.add(key)
            # Only stat local paths here; avoid stalling Quick Access refresh on offline SMB
            if is_network_or_unc_path(raw_path):
                exists = True
            else:
                try:
                    exists = os.path.isdir(raw_path)
                except OSError:
                    exists = False
            results.append(
                {
                    "name": str(d.get("name") or Path(raw_path).name),
                    "path": raw_path,
                    "pinned": bool(d.get("pinned", True)),
                    "exists": exists,
                }
            )
        return results
    except Exception:
        return []


def fetch_wsl_distros(
    *,
    cancel_event: threading.Event | None = None,
    timeout: float = 5.0,
) -> list[str]:
    """Return installed WSL distro names without waking WSL VMs."""
    if sys.platform != "win32":
        return []
    try:
        raw_bytes = _run_cancellable(
            ["wsl.exe", "-l", "-q"],
            timeout=timeout,
            cancel_event=cancel_event,
        )
        if not raw_bytes:
            return []
        # wsl.exe outputs UTF-16LE on Windows
        text = raw_bytes.decode("utf-16-le", errors="ignore").replace("\x00", "")
        if not text.strip():
            text = raw_bytes.decode("utf-8", errors="ignore")
        return [line.strip() for line in text.splitlines() if line.strip()]
    except Exception:
        return []


def format_drive_label(letter: str, dtype: int, volume_name: str = "", remote: str = "") -> str:
    """Return a clean Explorer-style drive display name with no blank label prefix."""
    ltr = (letter or "").strip().rstrip(":\\/").upper()
    vol = (volume_name or "").strip()
    rem = (remote or "").strip()
    if dtype == 3:  # DRIVE_FIXED
        return f"{vol} ({ltr}:)" if vol else f"Local Disk ({ltr}:)"
    if dtype == 2:  # DRIVE_REMOVABLE
        return f"{vol} ({ltr}:)" if vol else f"Removable Disk ({ltr}:)"
    if dtype == 4:  # DRIVE_REMOTE
        if rem:
            parts = rem.strip("\\").split("\\")
            if len(parts) >= 2:
                return f"{parts[-1]} ({parts[0]}) ({ltr}:)"
            return f"{rem} ({ltr}:)"
        return f"{vol} ({ltr}:)" if vol else f"Network Drive ({ltr}:)"
    return f"{vol} ({ltr}:)" if vol else f"Drive ({ltr}:)"


def get_local_and_mapped_drives() -> list[dict[str, str]]:
    """Return local and mapped network drives using Windows PowerShell / Win32 API."""
    if sys.platform != "win32":
        return [{"name": "/", "path": "/", "kind": "local", "remote": ""}]
    drives: list[dict[str, str]] = []
    GetDriveTypeW = ctypes.windll.kernel32.GetDriveTypeW
    WNetGetConnectionW = ctypes.windll.mpr.WNetGetConnectionW
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(26):
        if not (bitmask & (1 << i)):
            continue
        letter = chr(ord("A") + i)
        root = f"{letter}:\\"
        dtype = GetDriveTypeW(wintypes.LPCWSTR(root))
        if dtype in (0, 1):  # unknown / no root
            continue
        remote = ""
        if dtype == 4:  # DRIVE_REMOTE
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(len(buf))
            if WNetGetConnectionW(wintypes.LPCWSTR(f"{letter}:"), buf, ctypes.byref(size)) == 0:
                remote = buf.value
        kind = "network" if dtype == 4 else ("removable" if dtype == 2 else "local")
        vol_name = ""
        # Try fast volume label for local fixed/removable drives only (avoid stalling SMB)
        if dtype in (2, 3):
            vol = ctypes.create_unicode_buffer(256)
            if ctypes.windll.kernel32.GetVolumeInformationW(
                wintypes.LPCWSTR(root), vol, 256, None, None, None, None, 0
            ):
                vol_name = vol.value
        label = format_drive_label(letter, dtype, volume_name=vol_name, remote=remote)
        drives.append({"name": label, "path": root, "kind": kind, "remote": remote})
    return drives


def get_known_user_folders() -> list[dict[str, str]]:
    """Return standard This PC user folders (Desktop, Downloads, Documents, Pictures, Music, Videos)."""
    home = Path.home()
    candidates = [
        ("Desktop", home / "Desktop"),
        ("Downloads", home / "Downloads"),
        ("Documents", home / "Documents"),
        ("Pictures", home / "Pictures"),
        ("Music", home / "Music"),
        ("Videos", home / "Videos"),
    ]
    return [{"name": n, "path": str(p)} for n, p in candidates if p.is_dir()]


def pin_folder_to_quick_access(folder_path: Path) -> tuple[bool, str]:
    """Ask Windows Shell to pin `folder_path` to Quick Access."""
    if sys.platform != "win32":
        return False, "Quick Access is only available on Windows."
    safe = str(folder_path).replace("'", "''")
    ps = (
        "$sa=New-Object -ComObject Shell.Application;"
        f"$ns=$sa.NameSpace('{safe}');"
        "if(-not $ns){Write-Output 'ERR:not_found';exit 1};"
        "$ok=$false;"
        "try{$ns.Self.InvokeVerb('pintohome');$ok=$true}catch{};"
        "if($ok){Write-Output 'OK'}else{Write-Output 'ERR:verb_failed'}"
    )
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_CREATE_NO_WINDOW,
        )
        out = (r.stdout or "").strip()
        if out == "OK":
            return True, f"Pinned '{folder_path.name}' to Quick Access."
        return False, f"Windows did not pin '{folder_path.name}' ({out or 'verb unavailable'})."
    except Exception as exc:
        return False, str(exc)


_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_WINDOWS_INVALID_CHARS = set('<>:"/\\|?*')


def validate_windows_folder_name(
    name: str,
    existing_siblings: list[str] | set[str] | None = None,
    *,
    current_name: str = "",
) -> tuple[bool, str]:
    """Validate a Windows folder name against length, chars, reserved names & sibling conflicts."""
    if not name or not name.strip():
        return False, "Folder name cannot be empty."
    if name != name.rstrip(" ."):
        return False, "Folder name cannot end with a space or period."
    for ch in name:
        if ch in _WINDOWS_INVALID_CHARS or ord(ch) < 32:
            return False, 'Name cannot contain \\ / : * ? " < > |'
    stem = name.split(".", 1)[0].strip().upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        return False, f"'{stem}' is a reserved Windows device name."
    if existing_siblings:
        cand_low = name.lower()
        cur_low = (current_name or "").lower()
        for sib in existing_siblings:
            sib_low = str(sib).lower()
            if sib_low == cand_low and sib_low != cur_low:
                return False, f"A folder named '{name}' already exists here."
    return True, ""


def next_new_folder_name(parent: Path, base: str = "New Folder") -> str:
    """Choose a non-colliding folder name ('New Folder', 'New Folder (2)', ...)."""
    try:
        existing = {p.name.lower() for p in parent.iterdir()}
    except OSError:
        existing = set()
    if base.lower() not in existing:
        return base
    n = 2
    while f"{base} ({n})".lower() in existing:
        n += 1
    return f"{base} ({n})"


def send_folder_to_recycle_bin(folder_path: Path) -> tuple[bool, str]:
    """Move a folder to the Windows Recycle Bin using Shell32 SHFileOperationW (no external deps)."""
    if not folder_path.exists():
        return False, f"Folder not found: {folder_path}"
    if sys.platform != "win32":
        return False, "Windows Recycle Bin is only available on Windows."

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 0x0003
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    p_from = os.path.abspath(str(folder_path)) + "\0\0"
    op = _SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = p_from
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT
    try:
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc == 0 and not op.fAnyOperationsAborted:
            return True, f"Moved '{folder_path.name}' to Windows Recycle Bin — restore from Recycle Bin if needed."
        if op.fAnyOperationsAborted:
            return False, "Delete cancelled."
        return False, f"Could not move '{folder_path.name}' to Recycle Bin (error {rc})."
    except Exception as exc:
        return False, f"Could not move to Recycle Bin: {exc}"


def delete_path_permanently(target_path: Path) -> tuple[bool, str]:
    """Permanently delete a file or folder (caller MUST guard protected/network paths & confirm)."""
    import shutil

    try:
        if not target_path.exists():
            return False, f"Not found: {target_path}"
        if target_path.is_dir() and not target_path.is_symlink():
            shutil.rmtree(target_path)
        else:
            target_path.unlink()
        return True, f"Permanently deleted '{target_path.name}'."
    except OSError as exc:
        return False, f"Could not delete '{target_path.name}': {exc}"


def reveal_in_windows_explorer(folder_path: Path) -> tuple[bool, str]:
    """Open Windows Explorer selecting `folder_path` (or opening drive root directly)."""
    raw = str(folder_path)
    if sys.platform != "win32":
        return False, "Windows Explorer is only available on Windows."
    try:
        abs_p = os.path.abspath(raw)
        if len(abs_p) <= 3 and abs_p.endswith("\\"):
            subprocess.Popen(["explorer.exe", abs_p], creationflags=_CREATE_NO_WINDOW)
        else:
            subprocess.Popen(["explorer.exe", f"/select,{abs_p}"], creationflags=_CREATE_NO_WINDOW)
        return True, f"Revealed '{Path(abs_p).name or abs_p}' in File Explorer."
    except OSError as exc:
        return False, f"Could not open File Explorer: {exc}"


def open_windows_properties(folder_path: Path) -> tuple[bool, str]:
    """Show the native Windows Properties dialog for a drive or folder."""
    if sys.platform != "win32":
        return False, "Properties dialog is only available on Windows."
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None,
            "properties",
            wintypes.LPCWSTR(str(folder_path)),
            None,
            None,
            1,
        )
        if rc > 32:
            return True, f"Opened Properties for '{folder_path.name or folder_path}'."
        return False, f"Could not open Properties (error {rc})."
    except Exception as exc:
        return False, f"Could not open Properties: {exc}"


def same_volume_root(src_path: str | Path, dest_dir: str | Path) -> bool:
    """Return True when two Windows paths share the same drive letter or UNC share root."""
    s_drive = os.path.splitdrive(os.path.abspath(str(src_path)))[0].lower()
    d_drive = os.path.splitdrive(os.path.abspath(str(dest_dir)))[0].lower()
    return bool(s_drive and d_drive and s_drive == d_drive)


def compute_drop_effect(
    src_paths: list[str],
    dest_dir: str,
    *,
    ctrl: bool = False,
    shift: bool = False,
) -> str:
    """Windows Explorer drop-effect contract: same-drive=move (Ctrl=copy), cross-drive=copy (Shift=move)."""
    if ctrl and not shift:
        return "copy"
    if shift and not ctrl:
        return "move"
    if src_paths and all(same_volume_root(p, dest_dir) for p in src_paths):
        return "move"
    return "copy"


def is_same_or_descendant(candidate_dir: str, source_path: str) -> bool:
    """Return True if `candidate_dir` equals `source_path` or sits inside it."""
    c_norm = os.path.normcase(os.path.normpath(str(candidate_dir or ""))).rstrip("\\/")
    s_norm = os.path.normcase(os.path.normpath(str(source_path or ""))).rstrip("\\/")
    if not c_norm or not s_norm:
        return False
    return c_norm == s_norm or c_norm.startswith(s_norm + "\\")


def resolve_collision_path(dest_dir: Path, name: str) -> tuple[Path, bool]:
    """Never overwrite silently: return `(target_path, was_renamed)` using 'name (2)' suffix."""
    cand = dest_dir / name
    if not cand.exists():
        return cand, False
    stem = Path(name).stem
    suffix = Path(name).suffix
    n = 2
    while True:
        alt = dest_dir / f"{stem} ({n}){suffix}"
        if not alt.exists():
            return alt, True
        n += 1


def unpin_folder_from_quick_access(folder_path: Path) -> tuple[bool, str]:
    """Ask Windows Shell to unpin `folder_path` from Quick Access."""
    if sys.platform != "win32":
        return False, "Quick Access is only available on Windows."
    target = os.path.normcase(os.path.normpath(str(folder_path)))
    safe_target = target.replace("'", "''")
    ps = (
        "$sa=New-Object -ComObject Shell.Application;"
        f"$qa=$sa.NameSpace('{CLSID_QUICK_ACCESS}');"
        "$found=$null;"
        "if($qa){foreach($it in $qa.Items()){"
        "if($it.Path){$np=[IO.Path]::GetFullPath($it.Path).TrimEnd('\\').ToLower();"
        f"$tp='{safe_target}'.TrimEnd('\\').ToLower();"
        "if($np -eq $tp){$found=$it;break}}}}"
        "if(-not $found){Write-Output 'ERR:not_pinned';exit 1};"
        "$ok=$false;"
        "try{$found.InvokeVerb('unpinfromhome');$ok=$true}catch{};"
        "if($ok){Write-Output 'OK'}else{Write-Output 'ERR:verb_failed'}"
    )
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_CREATE_NO_WINDOW,
        )
        out = (r.stdout or "").strip()
        if out == "OK":
            return True, f"Unpinned '{folder_path.name}' from Quick Access."
        return False, f"Windows did not unpin '{folder_path.name}' ({out or 'verb unavailable'})."
    except Exception as exc:
        return False, str(exc)
