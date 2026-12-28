"""Windows 11 File Explorer-style left navigation pane.

Sections (matching Windows Explorer):
1. Home          (real Windows icon; opens library root offline)
2. Gallery       (real Windows icon; opens Pictures folder offline)
3. Quick Access  (live pinned folders read from Windows Shell, kept up to date)
4. This PC       (local/mapped drives and devices only, lazy expandable)
5. Network       (mapped SMB shares/drives)
6. Linux         (shown only if WSL distros are installed, lazy expandable)

Right-click any folder to Pin / Unpin to Windows Quick Access or open in File Explorer.
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QMenu,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services.filesystem import open_in_default_app
from app.services.win_icons import WindowsIconService, is_hidden_or_system
from app.services.win_nav import (
    CLSID_GALLERY,
    CLSID_HOME,
    CLSID_LINUX,
    CLSID_NETWORK,
    CLSID_THIS_PC,
    fetch_quick_access_pinned,
    fetch_wsl_distros,
    get_drive_icon,
    get_local_and_mapped_drives,
    get_virtual_shell_icon,
    pin_folder_to_quick_access,
    unpin_folder_from_quick_access,
)
from app.ui.icons import lucide_icon

_ROLE_PATH = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_ROLE_LOADED = Qt.ItemDataRole.UserRole + 2

_PLACEHOLDER_KIND = "__placeholder__"


class _NavLoadSignals(QObject):
    loaded = Signal(list, list)  # (pinned_folders, wsl_distros)


class _NavLoadTask(QRunnable):
    def __init__(self, signals: _NavLoadSignals):
        super().__init__()
        self.signals = signals

    def run(self) -> None:
        pinned = fetch_quick_access_pinned()
        distros = fetch_wsl_distros()
        self.signals.loaded.emit(pinned, distros)


class _PinOpSignals(QObject):
    done = Signal(bool, str)


class _PinOpTask(QRunnable):
    def __init__(self, path: Path, pin: bool, signals: _PinOpSignals):
        super().__init__()
        self.path = path
        self.pin = pin
        self.signals = signals

    def run(self) -> None:
        ok, msg = (
            pin_folder_to_quick_access(self.path)
            if self.pin
            else unpin_folder_from_quick_access(self.path)
        )
        self.signals.done.emit(ok, msg)


class ExplorerNavPane(QWidget):
    """Native Windows File Explorer-like navigation tree."""

    folder_selected = Signal(str)
    status_message = Signal(str)

    def __init__(
        self,
        win_icons: WindowsIconService,
        library_root: str,
        *,
        show_hidden_items: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.win_icons = win_icons
        self.library_root = library_root
        self._show_hidden_items = bool(show_hidden_items)
        self._pinned: list[dict[str, str]] = []
        self._pinned_keys: set[str] = set()
        self._wsl_distros: list[str] = []
        self._current_path: str = ""
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._load_signals = _NavLoadSignals(self)
        self._load_signals.loaded.connect(self._on_async_loaded)
        self._pin_signals = _PinOpSignals(self)
        self._pin_signals.done.connect(self._on_pin_op_done)
        self.win_icons.path_icon_ready.connect(self._on_path_icon_ready)
        self._items_by_path: dict[str, list[QTreeWidgetItem]] = {}

        # Load native virtual icons once (fast registry + ExtractIconExW)
        self._ic_home = get_virtual_shell_icon(CLSID_HOME, 20)
        self._ic_gallery = get_virtual_shell_icon(CLSID_GALLERY, 20)
        self._ic_this_pc = get_virtual_shell_icon(CLSID_THIS_PC, 20)
        self._ic_network = get_virtual_shell_icon(CLSID_NETWORK, 20)
        self._ic_linux = get_virtual_shell_icon(CLSID_LINUX, 20)
        self._ic_folder = self.win_icons.generic_folder_icon(20)

        self._build_ui()
        self._rebuild_tree()
        self.refresh_windows_lists()

        # Keep Quick Access list in sync when folders are pinned/unpinned in Windows
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(10_000)
        self._refresh_timer.timeout.connect(self.refresh_windows_lists)
        self._refresh_timer.start()

    def set_library_root(self, library_root: str) -> None:
        self.library_root = library_root

    def set_show_hidden_items(self, show: bool) -> None:
        self._show_hidden_items = bool(show)

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIconSize(QSize(18, 18))
        self.tree.setIndentation(14)
        self.tree.setAnimated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        lay.addWidget(self.tree, 1)

    def refresh_windows_lists(self) -> None:
        """Asynchronously refresh Windows Quick Access pinned folders and WSL distros."""
        self._pool.start(_NavLoadTask(self._load_signals))

    def _on_async_loaded(self, pinned: list[dict], distros: list[str]) -> None:
        deduped: list[dict] = []
        seen: set[str] = set()
        for d in pinned:
            raw_path = str(d.get("path") or "").strip()
            if not raw_path:
                continue
            key = os.path.normcase(os.path.normpath(raw_path)).rstrip("\\/")
            if key in seen:
                continue
            seen.add(key)
            deduped.append(
                {
                    "name": str(d.get("name") or Path(raw_path).name),
                    "path": raw_path,
                    "pinned": bool(d.get("pinned", True)),
                }
            )
        new_sig = [
            (os.path.normcase(os.path.normpath(d["path"])).rstrip("\\/"), bool(d["pinned"]))
            for d in deduped
        ]
        old_sig = [
            (os.path.normcase(os.path.normpath(d["path"])).rstrip("\\/"), bool(d.get("pinned", True)))
            for d in self._pinned
        ]
        if new_sig != old_sig or distros != self._wsl_distros:
            self._pinned = deduped
            self._pinned_keys = {
                os.path.normcase(os.path.normpath(d["path"])).rstrip("\\/")
                for d in deduped
                if d.get("pinned", True)
            }
            self._wsl_distros = list(distros)
            self._rebuild_tree()

    def _register_item_path(self, item: QTreeWidgetItem, path_str: str) -> None:
        key = os.path.normcase(os.path.normpath(path_str))
        self._items_by_path.setdefault(key, []).append(item)

    def _on_path_icon_ready(self, path_str: str, icon: QIcon) -> None:
        key = os.path.normcase(os.path.normpath(path_str))
        for item in self._items_by_path.get(key, []):
            try:
                item.setIcon(0, icon)
            except RuntimeError:
                pass

    def _add_placeholder(self, parent: QTreeWidgetItem) -> None:
        ph = QTreeWidgetItem(parent, [""])
        ph.setData(0, _ROLE_KIND, _PLACEHOLDER_KIND)
        ph.setFlags(Qt.ItemFlag.NoItemFlags)

    def _make_folder_item(
        self,
        parent: QTreeWidgetItem | QTreeWidget,
        label: str,
        path_str: str,
        *,
        kind: str = "folder",
        icon: QIcon | None = None,
        expandable: bool = True,
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent, [label])
        item.setData(0, _ROLE_PATH, path_str)
        item.setData(0, _ROLE_KIND, kind)
        item.setData(0, _ROLE_LOADED, False)
        item.setToolTip(0, path_str)
        if icon is not None and not icon.isNull():
            item.setIcon(0, icon)
        else:
            item.setIcon(0, self.win_icons.folder_icon_for_path(Path(path_str), size=20))
        self._register_item_path(item, path_str)
        if expandable:
            self._add_placeholder(item)
        return item

    def _rebuild_tree(self) -> None:
        # Preserve expanded state of top-level nodes
        was_pc_exp = True
        was_net_exp = False
        was_linux_exp = False
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            k = top.data(0, _ROLE_KIND)
            if k == "this_pc":
                was_pc_exp = top.isExpanded()
            elif k == "network":
                was_net_exp = top.isExpanded()
            elif k == "linux":
                was_linux_exp = top.isExpanded()

        self.tree.blockSignals(True)
        self.tree.clear()
        self._items_by_path.clear()

        # 1. Home
        home_item = QTreeWidgetItem(self.tree, ["Home"])
        home_item.setData(0, _ROLE_KIND, "home")
        home_item.setData(0, _ROLE_PATH, self.library_root)
        home_item.setToolTip(0, f"Home — opens library root ({self.library_root})")
        home_item.setIcon(0, self._ic_home if not self._ic_home.isNull() else self._ic_folder)

        # 2. Gallery
        pics = str(Path.home() / "Pictures")
        gal_item = QTreeWidgetItem(self.tree, ["Gallery"])
        gal_item.setData(0, _ROLE_KIND, "gallery")
        gal_item.setData(0, _ROLE_PATH, pics)
        gal_item.setToolTip(0, f"Gallery — opens Pictures ({pics})")
        gal_item.setIcon(0, self._ic_gallery if not self._ic_gallery.isNull() else self._ic_folder)

        # 3. Quick Access folders (pinned + frequent from Windows Explorer, no duplicates)
        qa_seen: set[str] = set()
        for p in self._pinned:
            label = p["name"]
            path_str = p["path"]
            pkey = os.path.normcase(os.path.normpath(path_str)).rstrip("\\/")
            if pkey in qa_seen:
                continue
            qa_seen.add(pkey)
            is_pin = bool(p.get("pinned", True))
            it = self._make_folder_item(
                self.tree,
                label,
                path_str,
                kind="pinned" if is_pin else "quick_access",
                expandable=True,
            )
            it.setIcon(0, self.win_icons.folder_icon_for_path(Path(path_str), size=20))
            it.setToolTip(
                0,
                f"{path_str}  (Pinned to Quick Access)" if is_pin else f"{path_str}  (Quick Access)",
            )

        # Visual separator row (non-selectable thin divider)
        sep = QTreeWidgetItem(self.tree, ["────────────────"])
        sep.setFlags(Qt.ItemFlag.NoItemFlags)
        sep.setData(0, _ROLE_KIND, "sep")
        sep.setForeground(0, self.palette().mid().color())

        # 4. This PC (drives and devices only — matches Windows 11 File Explorer)
        pc_item = QTreeWidgetItem(self.tree, ["This PC"])
        pc_item.setData(0, _ROLE_KIND, "this_pc")
        pc_item.setIcon(0, self._ic_this_pc if not self._ic_this_pc.isNull() else self._ic_folder)
        drives = get_local_and_mapped_drives()
        for drv in drives:
            d_ic = get_drive_icon(drv["kind"], drv["path"], size=20)
            self._make_folder_item(
                pc_item,
                drv["name"],
                drv["path"],
                kind="drive",
                icon=d_ic,
                expandable=True,
            )
        pc_item.setExpanded(was_pc_exp)

        # 5. Network (mapped SMB shares/hosts)
        net_item = QTreeWidgetItem(self.tree, ["Network"])
        net_item.setData(0, _ROLE_KIND, "network")
        net_item.setIcon(0, self._ic_network if not self._ic_network.isNull() else self._ic_folder)
        net_item.setToolTip(0, "Mapped network drives and SMB shares")
        net_drives = [d for d in drives if d["kind"] == "network"]
        if net_drives:
            for drv in net_drives:
                d_ic = get_drive_icon("network", drv["path"], size=20)
                self._make_folder_item(
                    net_item,
                    drv["remote"] or drv["name"],
                    drv["path"],
                    kind="network_share",
                    icon=d_ic,
                    expandable=True,
                )
        else:
            empty_net = QTreeWidgetItem(net_item, ["(No mapped network drives)"])
            empty_net.setFlags(Qt.ItemFlag.NoItemFlags)
        net_item.setExpanded(was_net_exp)

        # 6. Linux (only if WSL distros are installed)
        if self._wsl_distros:
            linux_item = QTreeWidgetItem(self.tree, ["Linux"])
            linux_item.setData(0, _ROLE_KIND, "linux")
            linux_item.setIcon(0, self._ic_linux if not self._ic_linux.isNull() else self._ic_folder)
            linux_item.setToolTip(0, "Windows Subsystem for Linux (WSL)")
            for distro in self._wsl_distros:
                wsl_path = f"\\\\wsl.localhost\\{distro}"
                self._make_folder_item(
                    linux_item,
                    distro,
                    wsl_path,
                    kind="wsl_distro",
                    icon=self._ic_linux if not self._ic_linux.isNull() else self._ic_folder,
                    expandable=True,
                )
            linux_item.setExpanded(was_linux_exp)

        self.tree.blockSignals(False)
        if self._current_path:
            self.sync_to_path(self._current_path)

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        if item.data(0, _ROLE_LOADED):
            return
        kind = item.data(0, _ROLE_KIND)
        if kind not in ("pinned", "quick_access", "user_folder", "drive", "network_share", "wsl_distro", "folder"):
            return
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        item.setData(0, _ROLE_LOADED, True)
        # Clear placeholder
        while item.childCount():
            item.removeChild(item.child(0))
        try:
            with os.scandir(path_str) as it:
                subdirs = []
                for entry in it:
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if not self._show_hidden_items and is_hidden_or_system(entry.name, st):
                            continue
                        subdirs.append((entry.name, entry.path))
                    except OSError:
                        continue
            subdirs.sort(key=lambda pair: pair[0].lower())
            for name, full_path in subdirs[:300]:
                self._make_folder_item(
                    item,
                    name,
                    full_path,
                    kind="folder",
                    icon=self._ic_folder,
                    expandable=True,
                )
        except OSError as exc:
            err = QTreeWidgetItem(item, [f"(Unavailable)"])
            err.setToolTip(0, str(exc))
            err.setFlags(Qt.ItemFlag.NoItemFlags)

    def _on_item_clicked(self, item: QTreeWidgetItem) -> None:
        kind = item.data(0, _ROLE_KIND)
        if kind in (_PLACEHOLDER_KIND, "sep", "this_pc", "network", "linux"):
            return
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if not path_str:
            return
        if kind == "home":
            target = self.library_root if Path(self.library_root).is_dir() else str(Path.home())
            self.folder_selected.emit(target)
            return
        if kind == "gallery":
            if Path(path_str).is_dir():
                self.folder_selected.emit(path_str)
            else:
                self.status_message.emit("Pictures folder was not found.")
            return
        if Path(path_str).is_dir():
            self.folder_selected.emit(path_str)
        else:
            self.status_message.emit(f"Folder unavailable: {path_str}")

    def sync_to_path(self, path_str: str) -> None:
        """Highlight a matching node in the nav pane if already visible (never stalls SMB)."""
        self._current_path = path_str
        key = os.path.normcase(os.path.normpath(path_str)).rstrip("\\/")
        # _items_by_path stores keys normalized with normpath (keep fallback match)
        matches = self._items_by_path.get(os.path.normcase(os.path.normpath(path_str)))
        if matches:
            self.tree.blockSignals(True)
            self.tree.setCurrentItem(matches[0])
            self.tree.blockSignals(False)

    def _is_pinned(self, path_str: str) -> bool:
        return os.path.normcase(os.path.normpath(path_str)).rstrip("\\/") in self._pinned_keys

    def _on_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is None:
            return
        kind = item.data(0, _ROLE_KIND)
        path_str = str(item.data(0, _ROLE_PATH) or "")
        if kind in (_PLACEHOLDER_KIND, "sep", "this_pc", "network", "linux") or not path_str:
            return
        p = Path(path_str)
        menu = QMenu(self)
        pinned = self._is_pinned(path_str)
        if pinned:
            a_pin = menu.addAction(lucide_icon("x", size=14), "Unpin from Quick Access")
        else:
            a_pin = menu.addAction(lucide_icon("plus", size=14), "Pin to Quick Access")
        a_open = menu.addAction(lucide_icon("external-link", size=14), "Open in File Explorer")
        a_refresh = menu.addAction(lucide_icon("refresh-cw", size=14), "Refresh Pinned List")
        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen is a_pin:
            self._pool.start(_PinOpTask(p, not pinned, self._pin_signals))
        elif chosen is a_open:
            open_in_default_app(p)
        elif chosen is a_refresh:
            self.refresh_windows_lists()

    def _on_pin_op_done(self, ok: bool, msg: str) -> None:
        self.status_message.emit(msg)
        if ok:
            QTimer.singleShot(300, self.refresh_windows_lists)
