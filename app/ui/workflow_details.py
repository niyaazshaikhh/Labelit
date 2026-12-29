"""Workflow Canvas Phase 8 helpers:
- WorkflowMentionNoteEdit: clickable @ references jumping straight to canvas items.
- find_relocated_file_for_record: safe read-only SHA-256 lookup for moved/renamed files.
- ProgressPill: at-a-glance status & completion bar for files and steps.

Pure PySide6 (LGPL-3.0, zero extra dependencies). Never moves, renames, or modifies real files.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QTextEdit,
    QToolTip,
    QWidget,
)

from app.services.filesystem import compute_sha256
from app.ui.icons import lucide_icon
from app.ui.theme import theme_colors

# Portable token: [[wf:<kind>:<id>|<display_title>]]
WF_REF_RE = re.compile(r"\[\[wf:(node|edge|group):([^|\]]+)\|([^\]]*)\]\]")
WF_HREF_PREFIX = "wf-ref://"


def format_wf_ref_token(kind: str, item_id: str, title: str) -> str:
    safe_t = (title or item_id[:8]).replace("]", "").replace("|", " ").strip()
    return f"[[wf:{kind}:{item_id}|{safe_t}]]"


def strip_wf_ref_tokens(text: str) -> str:
    return WF_REF_RE.sub(lambda m: f"@{m.group(3)}", text or "")


class WorkflowMentionNoteEdit(QTextEdit):
    """Plain-text note editor with clickable `@` links to any file, step, arrow, note, or group on the canvas."""

    ref_clicked = Signal(str, str)  # (kind, item_id)
    note_changed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._loading = False
        self._mention_start: int | None = None
        self._items_provider: Callable[[str], list[dict[str, str]]] | None = None
        self._title_lookup: Callable[[str, str], str | None] | None = None
        self._status_lookup: Callable[[str, str], tuple[str, str]] | None = None
        self._last_tooltip_ref: tuple[str, str] | None = None
        self._colors = theme_colors("dark")
        self._link_color = QColor(self._colors["wf_accent"])
        self._placeholder_text = "Write a note… Type @ to link a file, step, arrow, or group"

        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

        self._popup = QListWidget(self)
        self._popup.setObjectName("wfMentionPopup")
        self._popup.setWindowFlags(Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self._popup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._popup.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._popup.setIconSize(QSize(14, 14))
        self._popup.itemClicked.connect(self._on_popup_clicked)

        self.textChanged.connect(self._on_text_changed)

    def set_canvas_providers(
        self,
        items_provider: Callable[[str], list[dict[str, str]]],
        title_lookup: Callable[[str, str], str | None] | None = None,
        status_lookup: Callable[[str, str], tuple[str, str]] | None = None,
    ) -> None:
        self._items_provider = items_provider
        self._title_lookup = title_lookup
        self._status_lookup = status_lookup

    def set_link_color(self, hex_color: str) -> None:
        self._link_color = QColor(hex_color)

    def apply_theme(self, _eff: str, c: dict[str, str]) -> None:
        self._colors = c
        self._link_color = QColor(c["wf_accent"])
        self._popup.setStyleSheet(
            f"QListWidget#wfMentionPopup {{ background: {c['wf_mention_bg']}; border: 1px solid {c['wf_mention_border']}; "
            f"border-radius: 6px; padding: 2px; color: {c['text']}; font-size: 8.2pt; }}"
            f"QListWidget#wfMentionPopup::item {{ padding: 3px 6px; border-radius: 4px; }}"
            f"QListWidget#wfMentionPopup::item:hover {{ background: {c['hover_bg']}; }}"
            f"QListWidget#wfMentionPopup::item:selected {{ background: {c['sel_bg']}; color: {c['text_strong']}; }}"
        )
        self.viewport().update()

    def setPlaceholderText(self, text: str) -> None:  # noqa: N802
        self._placeholder_text = text or ""
        super().setPlaceholderText("")
        self.viewport().update()

    def placeholderText(self) -> str:  # noqa: N802
        return self._placeholder_text

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._placeholder_text and self.document().isEmpty():
            painter = QPainter(self.viewport())
            col = self.palette().placeholderText().color()
            if col.alpha() < 40:
                col = QColor(self._colors["wf_search_muted"])
            painter.setPen(col)
            rect = self.viewport().rect().adjusted(6, 5, -6, -5)
            painter.drawText(
                rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
                self._placeholder_text,
            )
            painter.end()

    def _ref_status(self, kind: str, item_id: str) -> tuple[str, str]:
        """Return cached (status, tooltip_reason) without any blocking disk or SMB probe."""
        if callable(self._status_lookup):
            try:
                st, why = self._status_lookup(kind, item_id)
                return str(st or "ok"), str(why or "")
            except Exception:
                return "ok", ""
        if callable(self._title_lookup) and self._title_lookup(kind, item_id) is None:
            return "removed", f"{kind.title()} removed from canvas"
        return "ok", ""

    def _ref_fmt(self, kind: str, item_id: str) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setAnchor(True)
        fmt.setAnchorHref(f"{WF_HREF_PREFIX}{kind}:{item_id}")
        st, why = self._ref_status(kind, item_id)
        if st in ("removed", "missing"):
            col = QColor(self._colors["wf_status_missing"])
            fmt.setForeground(col)
            fmt.setFontUnderline(True)
            fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.WaveUnderline)
            fmt.setUnderlineColor(col)
            fmt.setToolTip(why or ("Node removed from canvas" if st == "removed" else "Missing file on disk"))
        elif st == "offline":
            col = QColor(self._colors["wf_status_relocated"])
            fmt.setForeground(col)
            fmt.setFontUnderline(True)
            fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.WaveUnderline)
            fmt.setUnderlineColor(col)
            fmt.setToolTip(why or "Offline network path")
        else:
            fmt.setForeground(self._link_color)
            fmt.setFontUnderline(True)
            fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SingleUnderline)
            fmt.setUnderlineColor(self._link_color)
            fmt.setToolTip("")
        return fmt

    def _plain_fmt(self) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setAnchor(False)
        fmt.setAnchorHref("")
        fmt.setFontUnderline(False)
        fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.NoUnderline)
        fmt.setToolTip("")
        fmt.setForeground(self.palette().text().color())
        return fmt

    def close_popups(self) -> bool:
        """Hide autocomplete popup & reset active mention state."""
        was_open = self._popup.isVisible()
        self._popup.hide()
        self._mention_start = None
        if self._last_tooltip_ref is not None:
            self._last_tooltip_ref = None
            QToolTip.hideText()
        return was_open

    def load_note(self, text: str) -> None:
        """Load canonical note text silently (without emitting note_changed)."""
        self.close_popups()
        self._loading = True
        try:
            self.setPlainText(text)
        finally:
            self._loading = False

    def setPlainText(self, text: str) -> None:  # noqa: N802
        """Parse portable `[[wf:kind:id|title]]` tokens into clickable blue `@Name` anchors."""
        prev_loading = self._loading
        self._loading = True
        self.close_popups()
        try:
            raw = text or ""
            self.clear()
            cursor = self.textCursor()
            pos = 0
            for m in WF_REF_RE.finditer(raw):
                start, end = m.span()
                if start > pos:
                    cursor.setCharFormat(self._plain_fmt())
                    cursor.insertText(raw[pos:start])
                kind, iid, fallback = m.group(1), m.group(2), m.group(3)
                live = self._title_lookup(kind, iid) if callable(self._title_lookup) else None
                display = (live or fallback or iid[:8]).strip()
                cursor.setCharFormat(self._ref_fmt(kind, iid))
                cursor.insertText(f"@{display}")
                pos = end
            if pos < len(raw):
                cursor.setCharFormat(self._plain_fmt())
                cursor.insertText(raw[pos:])
            cursor.setCharFormat(self._plain_fmt())
            self.setTextCursor(cursor)
        finally:
            self._loading = prev_loading
        if not prev_loading:
            self.note_changed.emit()

    def toPlainText(self) -> str:  # noqa: N802
        """Serialize clickable anchors back to portable `[[wf:kind:id|title]]` tokens."""
        doc: QTextDocument = self.document()
        out_blocks: list[str] = []
        block = doc.begin()
        while block.isValid():
            parts: list[str] = []
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid():
                    txt = frag.text()
                    fmt = frag.charFormat()
                    href = fmt.anchorHref() if fmt.isAnchor() else ""
                    if href.startswith(WF_HREF_PREFIX):
                        payload = href[len(WF_HREF_PREFIX) :]
                        if ":" in payload:
                            kind, iid = payload.split(":", 1)
                            parts.append(format_wf_ref_token(kind, iid, txt.lstrip("@")))
                        else:
                            parts.append(txt)
                    else:
                        parts.append(txt)
                it += 1
            out_blocks.append("".join(parts))
            block = block.next()
        return "\n".join(out_blocks)

    def _on_text_changed(self) -> None:
        if self._loading:
            return
        self.note_changed.emit()
        self._update_popup()

    def _active_mention(self) -> tuple[int, str] | None:
        cur = self.textCursor()
        if cur.hasSelection():
            return None
        btxt = cur.block().text()
        col = cur.positionInBlock()
        before = btxt[:col]
        at_idx = before.rfind("@")
        if at_idx < 0:
            return None
        if at_idx > 0 and before[at_idx - 1].isalnum():
            return None
        query = before[at_idx + 1 :]
        if "\n" in query or len(query) > 40:
            return None
        return cur.block().position() + at_idx, query

    def _popup_bounds(self, global_anchor: QPoint) -> QRect:
        """Compute safe clamping rect inside top-level window intersected with screen availableGeometry."""
        top = self.window()
        win_rect = (
            QRect(top.mapToGlobal(QPoint(0, 0)), top.size())
            if top is not None and top.width() > 0 and top.height() > 0
            else QRect()
        )
        scr = QApplication.screenAt(global_anchor) or (top.screen() if top is not None else None) or QApplication.primaryScreen()
        scr_rect = scr.availableGeometry() if scr is not None else QRect()
        if not win_rect.isEmpty() and not scr_rect.isEmpty():
            inter = win_rect.intersected(scr_rect)
            return inter if inter.width() >= 160 and inter.height() >= 80 else scr_rect
        return win_rect if not win_rect.isEmpty() else scr_rect

    def _update_popup(self) -> None:
        if not callable(self._items_provider):
            self.close_popups()
            return
        info = self._active_mention()
        if info is None:
            self.close_popups()
            return
        start_pos, query = info
        matches = self._items_provider(query)
        if not matches:
            self.close_popups()
            return
        self._mention_start = start_pos
        self._popup.clear()
        for m in matches[:12]:
            it = QListWidgetItem(
                lucide_icon(m.get("icon", "file"), color=m.get("color", self._colors["text"]), size=13),
                m.get("title", ""),
            )
            it.setData(Qt.ItemDataRole.UserRole, (m["kind"], m["id"], m.get("title", "")))
            it.setToolTip(f"{m.get('kind_label', '')}: {m.get('title', '')}")
            self._popup.addItem(it)
        row_h = 24
        vis = min(self._popup.count(), 7)
        h = max(28, vis * row_h + 6)
        w = max(220, min(320, self.width()))
        cr = self.cursorRect()
        below_pt = self.viewport().mapToGlobal(QPoint(cr.x(), cr.bottom() + 4))
        above_y = self.viewport().mapToGlobal(QPoint(cr.x(), cr.top() - 4)).y() - h
        bounds = self._popup_bounds(below_pt)
        x = below_pt.x()
        y = below_pt.y()
        if not bounds.isEmpty():
            pad = 6
            # Flip left if overflowing right edge, then clamp strictly inside bounds
            if x + w > bounds.right() - pad:
                x = max(bounds.left() + pad, bounds.right() - w - pad)
            if x < bounds.left() + pad:
                x = bounds.left() + pad
            # Flip above caret if overflowing bottom edge, then clamp strictly inside bounds
            if y + h > bounds.bottom() - pad:
                y = above_y if above_y >= bounds.top() + pad else max(bounds.top() + pad, bounds.bottom() - h - pad)
            if y < bounds.top() + pad:
                y = bounds.top() + pad
        self._popup.setGeometry(x, y, w, h)
        self._popup.setCurrentRow(0)
        self._popup.show()

    def _insert_popup_item(self, item: QListWidgetItem) -> None:
        if self._mention_start is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind, iid, title = data
        self._loading = True
        try:
            cur = self.textCursor()
            cur.setPosition(self._mention_start, QTextCursor.MoveMode.MoveAnchor)
            cur.setPosition(self.textCursor().position(), QTextCursor.MoveMode.KeepAnchor)
            cur.removeSelectedText()
            cur.setCharFormat(self._ref_fmt(kind, iid))
            cur.insertText(f"@{title}")
            cur.setCharFormat(self._plain_fmt())
            cur.insertText(" ")
            self.setTextCursor(cur)
        finally:
            self._loading = False
            self._popup.hide()
            self._mention_start = None
        self.note_changed.emit()

    def _on_popup_clicked(self, item: QListWidgetItem) -> None:
        self._insert_popup_item(item)
        self.setFocus()

    def focusNextPrevChild(self, next_child: bool) -> bool:  # noqa: N802
        if self._popup.isVisible():
            return False
        return super().focusNextPrevChild(next_child)

    def event(self, ev) -> bool:  # noqa: N802
        if ev.type() == QEvent.Type.ShortcutOverride and self._popup.isVisible():
            if ev.key() in (
                Qt.Key.Key_Escape,
                Qt.Key.Key_Up,
                Qt.Key.Key_Down,
                Qt.Key.Key_Return,
                Qt.Key.Key_Enter,
                Qt.Key.Key_Tab,
            ):
                ev.accept()
                return True
        return super().event(ev)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._popup.isVisible():
            k = event.key()
            if k == Qt.Key.Key_Escape:
                self._popup.hide()
                self._mention_start = None
                event.accept()
                return
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
                cur_it = self._popup.currentItem()
                if cur_it is not None:
                    self._insert_popup_item(cur_it)
                    event.accept()
                    return
            if k == Qt.Key.Key_Down:
                self._popup.setCurrentRow(min(self._popup.count() - 1, self._popup.currentRow() + 1))
                event.accept()
                return
            if k == Qt.Key.Key_Up:
                self._popup.setCurrentRow(max(0, self._popup.currentRow() - 1))
                event.accept()
                return
        super().keyPressEvent(event)

    def _href_at(self, pos: QPoint) -> tuple[str, str] | None:
        cur = self.cursorForPosition(pos)
        href = cur.charFormat().anchorHref()
        if not href.startswith(WF_HREF_PREFIX):
            # Check char immediately before cursor (right-edge click on anchor)
            if cur.position() > 0:
                cur2 = QTextCursor(cur)
                cur2.movePosition(QTextCursor.MoveOperation.PreviousCharacter)
                href = cur2.charFormat().anchorHref()
        if href.startswith(WF_HREF_PREFIX):
            payload = href[len(WF_HREF_PREFIX) :]
            if ":" in payload:
                kind, iid = payload.split(":", 1)
                return kind, iid
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position().toPoint()
        hit = self._href_at(pos)
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor if hit is not None else Qt.CursorShape.IBeamCursor
        )
        if hit is not None:
            st, why = self._ref_status(hit[0], hit[1])
            tip = ""
            if st == "removed":
                tip = why or "Node removed from canvas"
            elif st == "missing":
                tip = why or "Missing file on disk"
            elif st == "offline":
                tip = why or "Offline network path"
            if tip:
                if self._last_tooltip_ref != hit:
                    self._last_tooltip_ref = hit
                    QToolTip.showText(self.viewport().mapToGlobal(pos), tip, self.viewport())
            elif self._last_tooltip_ref is not None:
                self._last_tooltip_ref = None
                QToolTip.hideText()
        elif self._last_tooltip_ref is not None:
            self._last_tooltip_ref = None
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._last_tooltip_ref is not None:
            self._last_tooltip_ref = None
            QToolTip.hideText()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not self.textCursor().hasSelection():
            hit = self._href_at(event.position().toPoint())
            if hit is not None:
                self.ref_clicked.emit(hit[0], hit[1])
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self.close_popups()
        super().focusOutEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.close_popups()
        super().hideEvent(event)


# ----------------------------------------------------------------------
# Safe Read-Only Moved/Renamed File Lookup (never modifies originals)
# ----------------------------------------------------------------------


def _sha256_cancellable(
    path: Path,
    *,
    cancel_event: threading.Event | None = None,
    deadline: float | None = None,
    chunk_size: int = 256 * 1024,
) -> str | None:
    """Compute SHA-256 read-only, aborting promptly on cancel_event or deadline."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            if deadline is not None and time.monotonic() >= deadline:
                return None
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def find_relocated_file_for_record(
    rec: dict[str, Any],
    search_root: str | Path,
    *,
    max_scanned_files: int = 8000,
    max_hash_bytes: int = 250 * 1024 * 1024,
    cancel_event: threading.Event | None = None,
    deadline: float | None = None,
    progress_cb: Callable[[int], None] | None = None,
) -> Path | None:
    """Scan `search_root` read-only for a renamed/moved file matching `rec`'s exact byte size & SHA-256."""
    if not rec or not search_root:
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None
    if deadline is not None and time.monotonic() >= deadline:
        return None
    root = Path(search_root)
    if not root.is_dir():
        return None
    want_size = int(rec.get("size_bytes") or 0)
    want_hash = str(rec.get("sha256") or "").strip().lower()
    if want_size <= 0 or not want_hash or want_size > max_hash_bytes:
        return None
    want_name = str(rec.get("name") or "").lower()

    scanned = 0
    stack: list[Path] = [root]
    candidates: list[Path] = []
    while stack and scanned < max_scanned_files:
        if cancel_event is not None and cancel_event.is_set():
            return None
        if deadline is not None and time.monotonic() >= deadline:
            return None
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    if cancel_event is not None and cancel_event.is_set():
                        return None
                    if deadline is not None and time.monotonic() >= deadline:
                        return None
                    scanned += 1
                    if scanned > max_scanned_files:
                        break
                    if progress_cb is not None and (scanned % 128 == 0):
                        try:
                            progress_cb(scanned)
                        except Exception:
                            pass
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            name_l = entry.name.lower()
                            if name_l not in ("$recycle.bin", "system volume information", ".git", "__pycache__"):
                                stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            if st.st_size == want_size:
                                candidates.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue

    # Check exact filename match first (instant for moved-without-rename)
    candidates.sort(key=lambda p: (0 if p.name.lower() == want_name else 1, len(str(p))))
    for cand in candidates:
        if cancel_event is not None and cancel_event.is_set():
            return None
        if deadline is not None and time.monotonic() >= deadline:
            return None
        try:
            if cancel_event is not None or deadline is not None:
                got = _sha256_cancellable(cand, cancel_event=cancel_event, deadline=deadline)
                if got is None:
                    return None
                if got.lower() == want_hash:
                    return cand
            elif compute_sha256(cand).lower() == want_hash:
                return cand
        except OSError:
            continue
    return None


# ----------------------------------------------------------------------
# Top-Bar Progress Pill (at-a-glance status bar for files & steps)
# ----------------------------------------------------------------------


class WorkflowProgressPill(QFrame):
    """Compact progress bar pill showing Done / In Progress / Missing counts live."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("wfProgressPill")
        self.setFixedHeight(24)
        self._total = 0
        self._done = 0
        self._in_prog = 0
        self._issues = 0
        self._offline = 0
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.setSpacing(6)
        self._lbl = QLabel("0/0 done")
        self._lbl.setStyleSheet("font-size: 7.5pt; font-weight: 600; background: transparent; border: none;")
        lay.addWidget(self._lbl)

    def apply_theme(self, eff: str, c: dict[str, str]) -> None:
        self._eff_theme = eff
        self._colors = c
        self.setStyleSheet(
            f"QFrame#wfProgressPill {{ background: {c['chip_bg']}; border: 1px solid {c['chip_border']}; border-radius: 12px; }}"
            f"QFrame#wfProgressPill QLabel {{ color: {c['text']}; background: transparent; border: none; }}"
        )
        self.update()

    def set_counts(
        self,
        *,
        total: int,
        done: int,
        in_progress: int,
        issues: int = 0,
        offline: int = 0,
    ) -> None:
        self._total = max(0, int(total))
        self._done = max(0, int(done))
        self._in_prog = max(0, int(in_progress))
        self._issues = max(0, int(issues))
        self._offline = max(0, int(offline))
        if self._total == 0:
            self._lbl.setText("0 items")
            self.setToolTip("No file or step nodes yet")
        else:
            pct = int(round((self._done / self._total) * 100))
            txt = f"{self._done}/{self._total} done ({pct}%)"
            if self._issues:
                txt += f" · {self._issues} !"
            if self._offline:
                txt += f" · {self._offline} offline"
            self._lbl.setText(txt)
            unlab = max(0, self._total - self._done - self._in_prog)
            tip = (
                f"Workflow progress: {self._done}/{self._total} Done ({pct}%)\n"
                f"In Progress: {self._in_prog} · Unlabeled: {unlab}"
            )
            if self._issues:
                tip += f"\nMissing / Renamed files: {self._issues}"
            if self._offline:
                tip += f"\nOffline / Unreachable network files: {self._offline}"
            self.setToolTip(tip)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._total <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        inner = self.rect().adjusted(2, self.height() - 4, -2, -2)
        bar_w = max(1, inner.width())
        done_w = bar_w * (self._done / self._total)
        prog_w = bar_w * (self._in_prog / self._total)
        if done_w > 0.5:
            painter.fillRect(QRectF(inner.x(), inner.y(), done_w, inner.height()), QColor(self._colors["wf_status_done"]))
        if prog_w > 0.5:
            painter.fillRect(QRectF(inner.x() + done_w, inner.y(), prog_w, inner.height()), QColor(self._colors["wf_status_in_progress"]))
        painter.end()
