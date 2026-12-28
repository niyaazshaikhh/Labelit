"""Native Windows shell icon loader (SHGetFileInfoW + SHGetImageList Jumbo/ExtraLarge).

Guarantees:
- Uses real Windows icons for drives, folders, special folders, and file types
  (e.g., CorelDRAW's icon for .cdr when no embedded preview exists).
- Extension & generic-folder lookups use `SHGFI_USEFILEATTRIBUTES` (zero disk/network I/O).
- Drive/special-folder path lookups run on a background thread pool so slow SMB
  shares never freeze the UI.
- Detects and crops/falls back when Windows packs a 48x48 icon inside a 256x256
  SHIL_JUMBO canvas so icons stay crisp at thumbnail size.
- Also provides Windows FILE_ATTRIBUTE_HIDDEN / FILE_ATTRIBUTE_SYSTEM detection.
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QFileInfo, QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import QFileIconProvider

FILE_ATTRIBUTE_HIDDEN = 0x00000002
FILE_ATTRIBUTE_SYSTEM = 0x00000004
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_NORMAL = 0x00000080

_KNOWN_SYSTEM_NAMES = frozenset(
    {
        "$recycle.bin",
        "system volume information",
        "desktop.ini",
        "thumbs.db",
        "pagefile.sys",
        "hiberfil.sys",
        "swapfile.sys",
        "recovery",
        "$windows.~bt",
        "$winreagent",
        "msocache",
    }
)


def is_hidden_or_system(name: str, st: os.stat_result | None = None) -> bool:
    """Return True if a file or folder matches Windows Hidden/System Explorer filtering."""
    lower = (name or "").lower()
    if st is not None:
        attrs = getattr(st, "st_file_attributes", None)
        if attrs is not None:
            if attrs & (FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM):
                return True
            return False
    return lower in _KNOWN_SYSTEM_NAMES


# ---------------------------------------------------------------------------
# Windows Shell / ImageList bindings (pure ctypes, zero external packages)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    SHGFI_SYSICONINDEX = 0x00004000
    SHGFI_USEFILEATTRIBUTES = 0x00000010
    SHGFI_ICON = 0x00000100
    SHGFI_LARGEICON = 0x00000000
    SHGFI_SMALLICON = 0x00000001

    SHIL_LARGE = 0       # 32x32
    SHIL_SMALL = 1       # 16x16
    SHIL_EXTRALARGE = 2  # 48x48
    SHIL_JUMBO = 4       # 256x256
    ILD_TRANSPARENT = 0x00000001

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    # IID_IImageList {46EB5926-582E-4017-9FDF-E8998DAA0950}
    _IID_IIMAGELIST = _GUID(
        0x46EB5926,
        0x582E,
        0x4017,
        (ctypes.c_ubyte * 8)(0x9F, 0xDF, 0xE8, 0x99, 0x8D, 0xAA, 0x09, 0x50),
    )

    class _SHFILEINFOW(ctypes.Structure):
        _fields_ = [
            ("hIcon", wintypes.HICON),
            ("iIcon", ctypes.c_int),
            ("dwAttributes", wintypes.DWORD),
            ("szDisplayName", wintypes.WCHAR * 260),
            ("szTypeName", wintypes.WCHAR * 80),
        ]

    _shell32 = ctypes.windll.shell32
    _user32 = ctypes.windll.user32
    _ole32 = ctypes.windll.ole32

    _shell32.SHGetFileInfoW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(_SHFILEINFOW),
        wintypes.UINT,
        wintypes.UINT,
    ]
    _shell32.SHGetFileInfoW.restype = ctypes.c_size_t

    _shell32.SHGetImageList.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _shell32.SHGetImageList.restype = ctypes.c_long

    _user32.DestroyIcon.argtypes = [wintypes.HICON]
    _user32.DestroyIcon.restype = wintypes.BOOL

    _GetIconFn = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_int,
        wintypes.UINT,
        ctypes.POINTER(wintypes.HICON),
    )
    _ReleaseFn = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)

    def _com_image_list_get_icon(shil: int, icon_index: int) -> QImage | None:
        img_list_ptr = ctypes.c_void_p()
        hr = _shell32.SHGetImageList(shil, ctypes.byref(_IID_IIMAGELIST), ctypes.byref(img_list_ptr))
        if hr != 0 or not img_list_ptr.value:
            return None
        try:
            vtable = ctypes.cast(
                ctypes.cast(img_list_ptr.value, ctypes.POINTER(ctypes.c_void_p)).contents,
                ctypes.POINTER(ctypes.c_void_p),
            )
            get_icon = _GetIconFn(vtable[10])
            release = _ReleaseFn(vtable[2])
            hicon = wintypes.HICON()
            try:
                hr2 = get_icon(img_list_ptr.value, icon_index, ILD_TRANSPARENT, ctypes.byref(hicon))
                if hr2 != 0 or not hicon.value:
                    return None
                qimg = QImage.fromHICON(hicon.value)
                _user32.DestroyIcon(hicon)
                if qimg.isNull():
                    return None
                return qimg.convertToFormat(QImage.Format.Format_ARGB32)
            finally:
                release(img_list_ptr.value)
        except Exception:
            return None

    def _alpha_content_fraction(img: QImage) -> tuple[int, int, int, int]:
        """Return (min_x, min_y, max_x, max_y) of non-transparent pixels in a sampled grid."""
        w, h = img.width(), img.height()
        step = max(1, min(w, h) // 64)
        min_x, min_y, max_x, max_y = w, h, -1, -1
        for y in range(0, h, step):
            for x in range(0, w, step):
                if (img.pixel(x, y) >> 24) & 0xFF > 12:
                    if x < min_x:
                        min_x = x
                    if y < min_y:
                        min_y = y
                    if x > max_x:
                        max_x = x
                    if y > max_y:
                        max_y = y
        return min_x, min_y, max_x, max_y

    def _extract_shell_qimage(path_str: str, attrs: int, use_file_attrs: bool, target_size: int) -> QImage | None:
        # Ensure COM is initialized on the calling thread (safe if already initialized)
        hr_com = _ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        need_uninit = hr_com in (0, 1)
        try:
            shfi = _SHFILEINFOW()
            flags = SHGFI_SYSICONINDEX | (SHGFI_USEFILEATTRIBUTES if use_file_attrs else 0)
            res = _shell32.SHGetFileInfoW(path_str, attrs, ctypes.byref(shfi), ctypes.sizeof(shfi), flags)
            if not res:
                return None
            idx = shfi.iIcon

            if target_size >= 64:
                shil_order = (SHIL_JUMBO, SHIL_EXTRALARGE, SHIL_LARGE)
            elif target_size >= 36:
                shil_order = (SHIL_EXTRALARGE, SHIL_JUMBO, SHIL_LARGE)
            elif target_size >= 20:
                shil_order = (SHIL_LARGE, SHIL_EXTRALARGE, SHIL_SMALL)
            else:
                shil_order = (SHIL_SMALL, SHIL_LARGE)

            for shil in shil_order:
                img = _com_image_list_get_icon(shil, idx)
                if img is None:
                    continue
                if shil == SHIL_JUMBO and img.width() >= 128:
                    # Windows sometimes places a 48x48 icon in the top-left of a 256x256 jumbo frame
                    min_x, min_y, max_x, max_y = _alpha_content_fraction(img)
                    if max_x >= min_x and (max_x - min_x) < 72 and (max_y - min_y) < 72:
                        # Prefer SHIL_EXTRALARGE (native 48x48) rather than huge empty canvas
                        continue
                return img

            # Last-resort SHGFI_ICON fallback
            shfi2 = _SHFILEINFOW()
            icon_flags = SHGFI_ICON | (SHGFI_SMALLICON if target_size <= 20 else SHGFI_LARGEICON)
            if use_file_attrs:
                icon_flags |= SHGFI_USEFILEATTRIBUTES
            if _shell32.SHGetFileInfoW(path_str, attrs, ctypes.byref(shfi2), ctypes.sizeof(shfi2), icon_flags) and shfi2.hIcon:
                qimg = QImage.fromHICON(shfi2.hIcon)
                _user32.DestroyIcon(shfi2.hIcon)
                if not qimg.isNull():
                    return qimg.convertToFormat(QImage.Format.Format_ARGB32)
            return None
        finally:
            if need_uninit:
                _ole32.CoUninitialize()
else:
    def _extract_shell_qimage(path_str: str, attrs: int, use_file_attrs: bool, target_size: int) -> QImage | None:
        return None


def _scale_icon_qimage(img: QImage, target_size: int) -> QPixmap:
    pix = QPixmap.fromImage(img)
    if pix.width() != target_size or pix.height() != target_size:
        pix = pix.scaled(
            QSize(target_size, target_size),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return pix


class _WinIconSignals(QObject):
    ready = Signal(str, int, QImage)  # (path_str, size, image)


class _PathIconTask(QRunnable):
    def __init__(self, path_str: str, size: int, signals: _WinIconSignals):
        super().__init__()
        self.path_str = path_str
        self.size = size
        self.signals = signals

    def run(self) -> None:
        img = _extract_shell_qimage(self.path_str, 0, False, self.size)
        if img is not None and not img.isNull():
            self.signals.ready.emit(self.path_str, self.size, img)


class WindowsIconService(QObject):
    """Cached native Windows icon loader (instant extension lookup + async path lookup)."""

    path_icon_ready = Signal(str, QIcon)  # (path_str, icon)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._provider = QFileIconProvider()
        self._ext_cache: dict[tuple[str, int], QIcon] = {}
        self._folder_cache: dict[int, QIcon] = {}
        self._path_cache: dict[tuple[str, int], QIcon] = {}
        self._pending_paths: set[tuple[str, int]] = set()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._signals = _WinIconSignals(self)
        self._signals.ready.connect(self._on_path_ready)

    def generic_folder_icon(self, size: int = 128) -> QIcon:
        """Instant native Windows folder icon (zero disk/network I/O)."""
        bucket = 16 if size <= 20 else (32 if size <= 36 else 128)
        cached = self._folder_cache.get(bucket)
        if cached is not None:
            return cached
        img = _extract_shell_qimage("folder", FILE_ATTRIBUTE_DIRECTORY, True, bucket)
        if img is not None and not img.isNull():
            icon = QIcon()
            icon.addPixmap(_scale_icon_qimage(img, 16))
            icon.addPixmap(_scale_icon_qimage(img, 32))
            icon.addPixmap(_scale_icon_qimage(img, 128))
            self._folder_cache[bucket] = icon
            return icon
        fallback = self._provider.icon(QFileIconProvider.IconType.Folder)
        self._folder_cache[bucket] = fallback
        return fallback

    def file_type_icon(self, ext: str, size: int = 128) -> QIcon:
        """Instant native Windows icon for a file extension (zero disk/network I/O)."""
        norm_ext = (ext or "").lower()
        if norm_ext and not norm_ext.startswith("."):
            norm_ext = "." + norm_ext
        bucket = 16 if size <= 20 else (32 if size <= 36 else 128)
        key = (norm_ext, bucket)
        cached = self._ext_cache.get(key)
        if cached is not None:
            return cached
        dummy_name = f"file{norm_ext}" if norm_ext else "file"
        img = _extract_shell_qimage(dummy_name, FILE_ATTRIBUTE_NORMAL, True, bucket)
        if img is not None and not img.isNull():
            icon = QIcon()
            if bucket <= 20:
                icon.addPixmap(_scale_icon_qimage(img, 16))
            elif bucket <= 36:
                icon.addPixmap(_scale_icon_qimage(img, 32))
            else:
                icon.addPixmap(_scale_icon_qimage(img, 128))
                if img.width() >= 256:
                    icon.addPixmap(_scale_icon_qimage(img, 256))
            self._ext_cache[key] = icon
            return icon
        fallback = self._provider.icon(QFileInfo(dummy_name))
        if fallback.isNull():
            fallback = self._provider.icon(QFileIconProvider.IconType.File)
        self._ext_cache[key] = fallback
        return fallback

    def file_type_pixmap(self, ext: str, size: int = 128) -> QPixmap:
        icon = self.file_type_icon(ext, size=size)
        pix = icon.pixmap(QSize(size, size))
        return pix

    def folder_icon_for_path(self, path: Path, size: int = 128) -> QIcon:
        """Return native icon for a specific folder/drive/special folder without blocking UI.

        Returns cached icon if available, otherwise queues a background Windows shell
        lookup and returns the instant native folder icon as placeholder.
        """
        p_str = os.path.normpath(str(path))
        bucket = 16 if size <= 20 else (32 if size <= 36 else 128)
        key = (p_str.lower(), bucket)
        cached = self._path_cache.get(key)
        if cached is not None:
            return cached
        if key not in self._pending_paths:
            self._pending_paths.add(key)
            self._pool.start(_PathIconTask(p_str, bucket, self._signals))
        return self.generic_folder_icon(size=bucket)

    def _on_path_ready(self, path_str: str, size: int, img: QImage) -> None:
        key = (path_str.lower(), size)
        self._pending_paths.discard(key)
        icon = QIcon(_scale_icon_qimage(img, size))
        self._path_cache[key] = icon
        self.path_icon_ready.emit(path_str, icon)
