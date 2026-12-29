"""Windows File Explorer navigation data: virtual CLSID icons, Quick Access pins, WSL."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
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


def fetch_quick_access_pinned() -> list[dict[str, Any]]:
    """Read real Quick Access folders (pinned + frequent) from Windows File Explorer.

    Matches Windows 11 Explorer's top navigation section without duplicating paths.
    Each entry includes `name`, `path`, and `pinned` (`True` when explicitly pinned).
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
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_CREATE_NO_WINDOW,
        )
        raw = (r.stdout or "").strip()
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
            results.append(
                {
                    "name": str(d.get("name") or Path(raw_path).name),
                    "path": raw_path,
                    "pinned": bool(d.get("pinned", True)),
                }
            )
        return results
    except Exception:
        return []


def fetch_wsl_distros() -> list[str]:
    """Return installed WSL distro names without waking WSL VMs."""
    if sys.platform != "win32":
        return []
    try:
        r = subprocess.run(
            ["wsl.exe", "-l", "-q"],
            capture_output=True,
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        if r.returncode != 0 or not r.stdout:
            return []
        # wsl.exe outputs UTF-16LE on Windows
        text = r.stdout.decode("utf-16-le", errors="ignore").replace("\x00", "")
        if not text.strip():
            text = r.stdout.decode("utf-8", errors="ignore")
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
