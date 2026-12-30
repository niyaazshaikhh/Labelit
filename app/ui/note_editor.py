"""Rich note editor with @-reference search popup, hover preview, click navigation, and copy note."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPixmap,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QStyledItemDelegate,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.db.mentions import REF_TOKEN_RE, extract_ref_ids, format_ref_token, note_plain_display
from app.db.store import DataStore
from app.services.thumbnails import ThumbnailService
from app.ui.icons import lucide_icon

REF_HREF_PREFIX = "labelit-ref://"


class _MentionItemDelegate(QStyledItemDelegate):
    """Paints clean mention row labels with a quiet right-aligned category cue."""

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        super().paint(painter, option, index)
        rec = index.data(Qt.ItemDataRole.UserRole) or {}
        cat = str(rec.get("category") or "")
        if not cat:
            return
        painter.save()
        f = QFont(option.font)
        f.setPointSizeF(max(6.5, f.pointSizeF() - 1.2))
        painter.setFont(f)
        fm = QFontMetrics(f)
        tw = fm.horizontalAdvance(cat) + 8
        th = max(14, fm.height() + 2)
        pr = QRect(option.rect.right() - tw - 6, option.rect.center().y() - th // 2, tw, th)
        col_map = {
            "In Workspace": QColor("#04395E"),
            "Capture": QColor("#3B2D54"),
            "Workspace": QColor("#2D3748"),
            "File": QColor("#2A2D2E"),
        }
        fg_map = {
            "In Workspace": QColor("#4FC1FF"),
            "Capture": QColor("#D8B4FE"),
            "Workspace": QColor("#93C5FD"),
            "File": QColor("#9E9E9E"),
        }
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(col_map.get(cat, QColor("#2A2D2E")))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(pr, 3, 3)
        painter.setPen(fg_map.get(cat, QColor("#9E9E9E")))
        painter.drawText(pr, int(Qt.AlignmentFlag.AlignCenter), cat)
        painter.restore()


class HoverPreviewCard(QWidget):
    """Floating popup card displaying a referenced file's thumbnail and note."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("hoverCard")
        self.setMaximumWidth(360)

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 10, 10, 10)
        row.setSpacing(10)

        self.thumb_label = QLabel()
        self.thumb_label.setFixedSize(96, 96)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.thumb_label)

        col = QVBoxLayout()
        col.setSpacing(3)
        self.title_label = QLabel()
        self.title_label.setObjectName("titleLabel")
        self.title_label.setWordWrap(True)
        self.meta_label = QLabel()
        self.meta_label.setObjectName("mutedLabel")
        self.meta_label.setWordWrap(True)
        self.note_label = QLabel()
        self.note_label.setWordWrap(True)
        col.addWidget(self.title_label)
        col.addWidget(self.meta_label)
        col.addWidget(self.note_label)
        col.addStretch(1)
        row.addLayout(col, 1)

    def populate(
        self,
        store: DataStore,
        thumbnails: ThumbnailService,
        file_id: str,
    ) -> bool:
        from app.services.win_nav import is_network_or_unc_path

        if str(file_id).startswith("wf:"):
            ws_id = str(file_id)[3:]
            ws = store.get_workspace(ws_id)
            self.thumb_label.clear()
            if ws is None:
                self.title_label.setText("Workflow removed")
                self.meta_label.setText("⚠ Reference broken")
                self.note_label.setText("This referenced workspace no longer exists.")
                self.thumb_label.setText("⚠")
                self.adjustSize()
                return True
            wf_sum = store.get_workspace_workflow_summary(ws_id, include_details=False)
            nc = int(wf_sum["node_count"])
            ec = int(wf_sum["edge_count"])
            self.title_label.setText("Workflow")
            self.meta_label.setText(
                f"{nc} node{'s' if nc != 1 else ''} · {ec} link{'s' if ec != 1 else ''}"
                if wf_sum["has_content"]
                else "Empty workflow"
            )
            self.note_label.setText("Click to open the Workflow Canvas for this workspace.")
            self.thumb_label.setPixmap(lucide_icon("workflow", color="#4FC1FF", size=34).pixmap(QSize(40, 40)))
            self.adjustSize()
            return True

        if str(file_id).startswith("ws:"):
            ws = store.get_workspace(file_id[3:])
            self.thumb_label.clear()
            if ws is None:
                self.title_label.setText("Workspace removed")
                self.meta_label.setText("⚠ Reference broken")
                self.note_label.setText("This referenced workspace no longer exists.")
                self.thumb_label.setText("⚠")
                self.adjustSize()
                return True
            cnt = int(ws.get("item_count") or 0)
            self.title_label.setText(str(ws.get("name") or "Workspace"))
            self.meta_label.setText(f"Workspace · {cnt} item{'s' if cnt != 1 else ''}")
            note_raw = (ws.get("note") or "").strip()
            self.note_label.setText(note_raw[:220] if note_raw else "Click to switch to this workspace.")
            self.thumb_label.setPixmap(lucide_icon("layers", color="#4FC1FF", size=34).pixmap(QSize(40, 40)))
            self.adjustSize()
            return True

        rec = store.get_file_record(file_id)
        if rec is None:
            # Check if it's a Workspace screenshot reference
            srec = store.get_workspace_screenshot(file_id)
            if srec is None:
                self.thumb_label.clear()
                self.title_label.setText("Missing reference")
                self.meta_label.setText("⚠ Reference removed")
                self.note_label.setText("That item is no longer in the database.")
                self.thumb_label.setText("⚠")
                self.adjustSize()
                return True
            self.title_label.setText(srec.get("title") or "Screenshot")
            img_path = Path(store.db_path).parents[1] / "media" / Path(*srec["image_relpath"].split("/"))
            if img_path.is_file():
                self.meta_label.setText("Workspace capture")
                pix = QPixmap(str(img_path)).scaled(
                    QSize(92, 92),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.thumb_label.setPixmap(pix)
            else:
                self.meta_label.setText("⚠ Image missing")
                self.thumb_label.setText("⚠")
            note_raw = (srec.get("note") or "").strip()
            self.note_label.setText(note_raw[:220] if note_raw else "(no note yet)")
            self.adjustSize()
            return True
        self.title_label.setText(rec["name"])
        path = Path(rec["resolved_path"])
        is_net = is_network_or_unc_path(str(path))
        is_missing = bool(rec.get("missing")) if is_net else (not path.is_file())
        parts = ["⚠ Missing on disk" if is_missing else (rec.get("status") or "unlabeled")]
        if rec.get("client_brand"):
            parts.append(rec["client_brand"])
        if rec.get("production_type"):
            parts.append(rec["production_type"])
        self.meta_label.setText("  ·  ".join(parts))

        note_raw = (rec.get("note") or "").strip()
        if note_raw:
            lookup = store.get_note_name_lookup(extract_ref_ids(note_raw))
            display = note_plain_display(note_raw, lookup)
            if len(display) > 220:
                display = display[:220] + "…"
            self.note_label.setText(f"{display}\n{path}")
        else:
            self.note_label.setText(str(path))

        if not is_missing and not is_net and path.is_file():
            _, pix = thumbnails.load_preview_pixmap(path, QSize(92, 92))
            self.thumb_label.setPixmap(pix)
        else:
            self.thumb_label.setText("Missing")
        self.adjustSize()
        return True

    def show_near(self, global_pos: QPoint) -> None:
        self.move(global_pos + QPoint(14, 18))
        self.show()


class RichNoteEditor(QTextEdit):
    """Note editor supporting `@` reference search, clickable UUID links, hover card, and copy."""

    note_changed = Signal()
    reference_clicked = Signal(str)  # target file_id
    copy_note_requested = Signal(str)  # target file_id

    def __init__(
        self,
        store: DataStore,
        thumbnails: ThumbnailService,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.thumbnails = thumbnails
        self._current_file_id: str | None = None
        self._workspace_id: str | None = None
        self._loading = False
        self._link_color = QColor("#4FC1FF")
        self._broken_link_color = QColor("#E09F3E")
        self._broken_links: dict[str, str] = {}
        self._mention_start: int | None = None
        self._last_hover_id: str | None = None
        self._placeholder_text: str = ""

        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setPlaceholderText("Notes autosave. Type @ to link an item in this workspace...")

        self._popup = QListWidget(self)
        self._popup.setObjectName("mentionPopup")
        self._popup.setWindowFlags(Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self._popup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._popup.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._popup.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._popup.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._popup.setUniformItemSizes(True)
        self._popup.setIconSize(QSize(16, 16))
        self._popup.setItemDelegate(_MentionItemDelegate(self._popup))
        self._popup.itemClicked.connect(self._on_popup_item_clicked)

        self._hover_card = HoverPreviewCard(self)
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(260)
        self._hover_timer.timeout.connect(self._show_hover_card)
        self._pending_hover_pos = QPoint()

        self.textChanged.connect(self._on_text_changed)

    def set_store(self, store: DataStore) -> None:
        self.store = store

    def set_current_file_id(self, file_id: str | None) -> None:
        self._current_file_id = file_id

    def set_workspace_id(self, workspace_id: str | None) -> None:
        self._workspace_id = workspace_id

    def setPlaceholderText(self, text: str) -> None:  # noqa: N802
        """Store placeholder text and draw it word-wrapped (Qt's QTextEdit clips it on line 1)."""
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
                col = QColor("#8B8B8B")
            painter.setPen(col)
            rect = self.viewport().rect().adjusted(6, 5, -6, -5)
            painter.drawText(
                rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
                self._placeholder_text,
            )
            painter.end()

    def set_link_color(self, hex_color: str) -> None:
        self._link_color = QColor(hex_color)
        # Re-render existing anchors with updated contrast
        if self._current_file_id or self.toPlainText():
            canonical = self.get_canonical_note()
            self.set_canonical_note(canonical)

    def _check_ref_status(self, target_id: str) -> tuple[bool, str]:
        """Fast non-blocking check whether a @link target is valid (never probes hung SMB!)."""
        from app.services.win_nav import is_network_or_unc_path

        tid = str(target_id or "")
        if tid.startswith("wf:"):
            ws_id = tid[3:]
            if self.store.get_workspace(ws_id) is None:
                return False, "Workspace deleted or removed"
            if not self.store.get_workspace_workflow_summary(ws_id, include_details=False)["has_content"]:
                return False, "Workflow canvas is empty"
            return True, ""
        if tid.startswith("ws:"):
            if self.store.get_workspace(tid[3:]) is None:
                return False, "Workspace deleted or removed"
            return True, ""
        srec = self.store.get_workspace_screenshot(tid)
        if srec is not None:
            img_path = Path(self.store.db_path).parents[1] / "media" / Path(*str(srec.get("image_relpath") or "").split("/"))
            if not img_path.is_file():
                return False, "Screenshot image missing"
            return True, ""
        rec = self.store.get_file_record(tid)
        if rec is None:
            return False, "Reference removed from database"
        rp = str(rec.get("resolved_path") or "")
        if not rp:
            return False, "Missing on disk"
        if is_network_or_unc_path(rp):
            if rec.get("missing"):
                return False, "Missing on disk"
            return True, ""
        if not Path(rp).is_file():
            return False, "Missing on disk"
        return True, ""

    def _ref_char_format(self, file_id: str, *, broken_reason: str = "") -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setAnchor(True)
        fmt.setAnchorHref(f"{REF_HREF_PREFIX}{file_id}")
        if broken_reason:
            fmt.setForeground(self._broken_link_color)
            fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.WaveUnderline)
            fmt.setUnderlineColor(self._broken_link_color)
            fmt.setToolTip(broken_reason)
        else:
            fmt.setForeground(self._link_color)
            fmt.setFontUnderline(True)
        return fmt

    def close_popups(self) -> None:
        self._hover_timer.stop()
        self._last_hover_id = None
        self._mention_start = None
        for w in (self._popup, self._hover_card):
            try:
                w.hide()
            except RuntimeError:
                pass

    def insert_at_trigger(self) -> None:
        """Insert '@' (auto-spacing after non-whitespace) and open autocomplete popup."""
        self.setFocus(Qt.FocusReason.ShortcutFocusReason)
        cur = self.textCursor()
        col = cur.positionInBlock()
        if col > 0:
            bt = cur.block().text()
            prev = bt[col - 1] if col - 1 < len(bt) else " "
            if not prev.isspace():
                cur.insertText(" @")
            else:
                cur.insertText("@")
        else:
            cur.insertText("@")
        self.setTextCursor(cur)
        self._update_mention_popup()

    def _plain_char_format(self) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setAnchor(False)
        fmt.setAnchorHref("")
        fmt.setFontUnderline(False)
        fmt.setForeground(self.palette().text().color())
        return fmt

    def set_canonical_note(self, text: str) -> None:
        self._loading = True
        self.close_popups()
        self._broken_links.clear()
        try:
            raw = text or ""
            lookup = self.store.get_note_name_lookup(extract_ref_ids(raw))
            ws_lookup = self.store.get_workspace_display_name_lookup(self._workspace_id)
            for fid, dname in ws_lookup.items():
                if fid in lookup:
                    lookup[fid] = dname
            self.clear()
            cursor = self.textCursor()
            pos = 0
            for match in REF_TOKEN_RE.finditer(raw):
                start, end = match.span()
                if start > pos:
                    cursor.setCharFormat(self._plain_char_format())
                    cursor.insertText(raw[pos:start])
                fid = match.group(1)
                fallback = match.group(2) or fid[:8]
                display_name = lookup.get(fid, fallback)
                ok, reason = self._check_ref_status(fid)
                if not ok:
                    self._broken_links[fid] = reason
                cursor.setCharFormat(self._ref_char_format(fid, broken_reason="" if ok else reason))
                cursor.insertText(f"@{display_name}")
                pos = end
            if pos < len(raw):
                cursor.setCharFormat(self._plain_char_format())
                cursor.insertText(raw[pos:])
            cursor.setCharFormat(self._plain_char_format())
            self.setTextCursor(cursor)
        finally:
            self._loading = False

    def get_canonical_note(self) -> str:
        """Serialize rich anchor spans back into portable `[[ref:<uuid>|<name>]]` tokens."""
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
                    if href.startswith(REF_HREF_PREFIX):
                        fid = href[len(REF_HREF_PREFIX) :]
                        fallback = txt.lstrip("@")
                        parts.append(format_ref_token(fid, fallback))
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
        self._update_mention_popup()

    def _detect_active_mention(self) -> tuple[int, str] | None:
        cursor = self.textCursor()
        if cursor.hasSelection():
            return None
        block_text = cursor.block().text()
        col = cursor.positionInBlock()
        before = block_text[:col]
        at_idx = before.rfind("@")
        if at_idx == -1:
            return None
        # Ensure '@' starts a token (beginning of line or preceded by whitespace/punctuation)
        if at_idx > 0 and before[at_idx - 1].isalnum():
            return None
        query = before[at_idx + 1 :]
        if "\n" in query or len(query) > 60:
            return None
        # Do not reopen popup inside an already-inserted anchor
        check_cur = QTextCursor(cursor)
        check_cur.setPosition(cursor.block().position() + at_idx + 1)
        if check_cur.charFormat().isAnchor() and check_cur.charFormat().anchorHref().startswith(REF_HREF_PREFIX):
            return None
        return cursor.block().position() + at_idx, query

    def _candidate_icon(self, rec: dict) -> QIcon:
        kind = rec.get("ref_kind")
        if kind == "workflow":
            return lucide_icon("workflow", color="#4FC1FF", size=14)
        if kind == "workspace":
            return lucide_icon("layers", color="#4FC1FF", size=14)
        if kind == "screenshot":
            return lucide_icon("file-image", size=14)
        ext = Path(str(rec.get("name") or "")).suffix.lower()
        win_icons = getattr(self.thumbnails, "win_icons", None)
        if win_icons is not None:
            ic = win_icons.file_type_icon(ext, size=16)
            if not ic.isNull():
                return ic
        return lucide_icon("file", size=14)

    def _position_mention_popup(self) -> None:
        count = self._popup.count()
        if count == 0:
            self._popup.hide()
            return

        # Compute exact compact row height so the popup hugs its rows cleanly.
        self._popup.ensurePolished()
        fm = self._popup.fontMetrics()
        row_h = max(24, fm.height() + 8)
        for i in range(count):
            self._popup.item(i).setSizeHint(QSize(0, row_h))
        self._popup.doItemsLayout()

        frame_w = self._popup.frameWidth()
        pad_v = 4  # matches QListWidget#mentionPopup padding: 2px 0
        frame_h = frame_w * 2 + pad_v
        max_visible_rows = 8
        total_content_h = count * row_h + frame_h
        desired_h = min(count, max_visible_rows) * row_h + frame_h

        # Measure widest row label + icon + horizontal padding (with generous margin so names don't clip).
        max_text_w = max(
            (fm.horizontalAdvance(self._popup.item(i).text()) for i in range(count)),
            default=120,
        )
        icon_and_pad = 16 + 118 + frame_w * 2
        desired_w = max(210, min(440, max_text_w + icon_and_pad))

        # Clamp strictly inside the top-level window rect (falling back to editor/screen if unshown).
        margin = 8
        win = self.window()
        win_tl = win.mapToGlobal(QPoint(0, 0))
        win_br = win.mapToGlobal(QPoint(win.width(), win.height()))
        win_left = win_tl.x() + margin
        win_top = win_tl.y() + margin
        win_right = win_br.x() - margin
        win_bottom = win_br.y() - margin
        if win_right <= win_left + 120 or win_bottom <= win_top + 40:
            scr = QApplication.screenAt(self.viewport().mapToGlobal(self.cursorRect().bottomLeft()))
            if scr is None:
                scr = QApplication.primaryScreen()
            if scr is not None:
                sg = scr.availableGeometry()
                win_left = sg.left() + margin
                win_top = sg.top() + margin
                win_right = sg.right() - margin
                win_bottom = sg.bottom() - margin

        cur_rect = self.cursorRect()
        anchor_bl = self.viewport().mapToGlobal(cur_rect.bottomLeft())
        anchor_tl = self.viewport().mapToGlobal(cur_rect.topLeft())
        gap = 3
        space_below = win_bottom - (anchor_bl.y() + gap)
        space_above = (anchor_tl.y() - gap) - win_top

        min_h = row_h + frame_h
        if space_below >= desired_h or space_below >= space_above:
            avail_h = max(min_h, space_below)
            popup_h = min(desired_h, avail_h)
            popup_y = anchor_bl.y() + gap
            if popup_y + popup_h > win_bottom:
                popup_y = max(win_top, win_bottom - popup_h)
        else:
            avail_h = max(min_h, space_above)
            popup_h = min(desired_h, avail_h)
            popup_y = max(win_top, anchor_tl.y() - gap - popup_h)

        # Allow room for vertical scrollbar only when rows actually overflow.
        needs_scroll = popup_h < total_content_h
        if needs_scroll:
            sb_w = max(16, self._popup.verticalScrollBar().sizeHint().width()) + 4
            desired_w = min(440, desired_w + sb_w)
            self._popup.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            self._popup.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        max_avail_w = max(120, win_right - win_left)
        popup_w = min(desired_w, max_avail_w)
        popup_x = anchor_bl.x()
        if popup_x + popup_w > win_right:
            popup_x = win_right - popup_w
        if popup_x < win_left:
            popup_x = win_left

        self._popup.setFixedSize(popup_w, popup_h)
        self._popup.move(popup_x, popup_y)

    def _update_mention_popup(self) -> None:
        detected = self._detect_active_mention()
        if detected is None:
            self._mention_start = None
            self._popup.hide()
            return
        start_pos, query = detected
        self._mention_start = start_pos
        matches = self.store.search_rich_reference_candidates(
            query,
            exclude_file_id=self._current_file_id,
            workspace_id=self._workspace_id,
            limit=80,
        )
        if not matches:
            self._popup.hide()
            return

        self._popup.clear()
        for rec in matches:
            label = str(rec.get("display_name") or rec["name"])
            item = QListWidgetItem(self._candidate_icon(rec), label)
            item.setData(Qt.ItemDataRole.UserRole, rec)
            self._popup.addItem(item)
        self._popup.setCurrentRow(0)
        self._position_mention_popup()
        self._popup.show()

    def _on_popup_item_clicked(self, item: QListWidgetItem) -> None:
        rec = item.data(Qt.ItemDataRole.UserRole)
        if rec:
            self.insert_reference(rec["id"], rec.get("display_name") or rec["name"])

    def insert_reference(self, file_id: str, display_name: str) -> None:
        """Replace active `@query` (or insert at cursor) with a clickable reference anchor."""
        self._loading = True
        try:
            cursor = self.textCursor()
            if self._mention_start is not None:
                cursor.setPosition(self._mention_start)
                cursor.setPosition(self.textCursor().position(), QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
            ok, reason = self._check_ref_status(file_id)
            if not ok:
                self._broken_links[file_id] = reason
            else:
                self._broken_links.pop(file_id, None)
            cursor.setCharFormat(self._ref_char_format(file_id, broken_reason="" if ok else reason))
            cursor.insertText(f"@{display_name}")
            cursor.setCharFormat(self._plain_char_format())
            cursor.insertText(" ")
            self.setTextCursor(cursor)
            self._mention_start = None
            self._popup.hide()
        finally:
            self._loading = False
        self.note_changed.emit()

    def focusNextPrevChild(self, next_child: bool) -> bool:  # noqa: N802
        if self._popup.isVisible():
            return False
        return super().focusNextPrevChild(next_child)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._popup.isVisible():
            key = event.key()
            if key == Qt.Key.Key_Down:
                row = min(self._popup.count() - 1, self._popup.currentRow() + 1)
                self._popup.setCurrentRow(row)
                return
            if key == Qt.Key.Key_Up:
                row = max(0, self._popup.currentRow() - 1)
                self._popup.setCurrentRow(row)
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
                item = self._popup.currentItem()
                if item is not None:
                    self._on_popup_item_clicked(item)
                    return
            if key == Qt.Key.Key_Escape:
                self._popup.hide()
                self._mention_start = None
                return
        super().keyPressEvent(event)
        # Keep char format plain when typing right after an inserted link
        if not self._loading and event.text() and not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if self.currentCharFormat().isAnchor():
                cur = self.textCursor()
                # If user just typed a space/punctuation, break out of anchor cleanly
                if event.text() in (" ", "\n", ",", ".", ";", ":", ")"):
                    self.setCurrentCharFormat(self._plain_char_format())

    def _anchor_file_id_at(self, viewport_pos: QPoint) -> str | None:
        href = self.anchorAt(viewport_pos)
        if href and href.startswith(REF_HREF_PREFIX):
            return href[len(REF_HREF_PREFIX) :]
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        fid = self._anchor_file_id_at(event.position().toPoint())
        if fid:
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            self.viewport().setToolTip(self._broken_links.get(fid, ""))
            self._pending_hover_pos = QCursor.pos()
            if fid != self._last_hover_id or not self._hover_card.isVisible():
                self._last_hover_id = fid
                self._hover_timer.start()
        else:
            self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
            self.viewport().setToolTip("")
            self._hover_timer.stop()
            self._last_hover_id = None
            self._hover_card.hide()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_timer.stop()
        self._last_hover_id = None
        self._hover_card.hide()
        super().leaveEvent(event)

    def _show_hover_card(self) -> None:
        if not self._last_hover_id:
            return
        if self._hover_card.populate(self.store, self.thumbnails, self._last_hover_id):
            self._hover_card.show_near(self._pending_hover_pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            fid = self._anchor_file_id_at(event.position().toPoint())
            if fid and not self.textCursor().hasSelection():
                self._hover_card.hide()
                self.reference_clicked.emit(fid)
                return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        fid = self._anchor_file_id_at(event.pos())
        menu: QMenu = self.createStandardContextMenu()
        if fid:
            menu.addSeparator()
            act_open = menu.addAction("Open Referenced File")
            act_open.triggered.connect(lambda: self.reference_clicked.emit(fid))
            act_copy = menu.addAction("Copy Referenced Note Text")
            act_copy.triggered.connect(lambda: self._copy_ref_note(fid))
        menu.exec(event.globalPos())

    def _copy_ref_note(self, file_id: str) -> None:
        rec = self.store.get_file_record(file_id)
        if not rec:
            return
        note_raw = rec.get("note") or ""
        lookup = self.store.get_note_name_lookup(extract_ref_ids(note_raw))
        QApplication.clipboard().setText(note_plain_display(note_raw, lookup))
        self.copy_note_requested.emit(file_id)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self.close_popups()
        super().focusOutEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.close_popups()
        super().hideEvent(event)
