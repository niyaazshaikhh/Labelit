"""Workflow Canvas Phase 7 helpers: Minimap, Search Bar, and Left-to-Right Auto-Arrange.

Pure PySide6 (LGPL-3.0, zero extra dependencies). Never touches real files.
"""

from __future__ import annotations

from collections import defaultdict, deque
import math
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.icons import lucide_icon, lucide_pixmap
from app.ui.theme import theme_colors
from app.ui.workflow_nodes import GroupFrameItem, STEP_SPECS, StepNodeItem, StickyNodeItem

# ----------------------------------------------------------------------
# Left-to-Right Auto-Arrange (cycle-aware layered layout + clear groups)
# ----------------------------------------------------------------------


def _node_size(node: Any) -> tuple[float, float]:
    if hasattr(node, "card_size"):
        return node.card_size()
    return 216.0, 74.0


def compute_left_to_right_layout(
    nodes_by_id: dict[str, Any],
    edges: list[Any],
    groups_by_id: dict[str, GroupFrameItem],
    *,
    col_gap: float = 112.0,
    row_gap: float = 34.0,
    group_pad_x: float = 28.0,
    group_pad_top: float = 42.0,
    group_pad_bottom: float = 24.0,
    group_gap_y: float = 38.0,
    origin_x: float = 0.0,
    origin_y: float = 0.0,
) -> tuple[dict[str, tuple[float, float]], dict[str, tuple[float, float, float, float]]]:
    """Compute tidy left-to-right node & group bounds keeping rework loops and groups clear.

    Returns:
        node_positions: {node_id: (x, y)}
        group_bounds:   {group_id: (x, y, width, height)}
    """
    if not nodes_by_id:
        return {}, {}

    # Separate sticky notes so remarks sit cleanly below the main production flow
    flow_ids = [nid for nid, n in nodes_by_id.items() if not isinstance(n, StickyNodeItem)]
    sticky_ids = [nid for nid, n in nodes_by_id.items() if isinstance(n, StickyNodeItem)]
    if not flow_ids:
        flow_ids = list(nodes_by_id.keys())
        sticky_ids = []

    flow_set = set(flow_ids)
    # Deterministic tie-breaking keeps layouts repeatable
    flow_ids.sort(key=lambda nid: (round(float(nodes_by_id[nid].pos().x()), 1), round(float(nodes_by_id[nid].pos().y()), 1), nid))

    # Build group membership lookup (primary group per node for clustering)
    node_group: dict[str, str] = {}
    for gid in sorted(groups_by_id.keys()):
        g = groups_by_id[gid]
        for mid in g.member_ids():
            if mid in flow_set and mid not in node_group:
                node_group[mid] = gid

    # Detect forward DAG edges vs backward rework edges using DFS cycle breaking
    raw_out: dict[str, list[str]] = defaultdict(list)
    for e in sorted(edges, key=lambda ed: ed.edge_id):
        s, t = str(e.source_node_id), str(e.target_node_id)
        if s in flow_set and t in flow_set and s != t:
            raw_out[s].append(t)

    # Start roots from nodes with in-degree 0 or left-most Design steps
    indeg_raw: dict[str, int] = {nid: 0 for nid in flow_ids}
    for s, tgts in raw_out.items():
        for t in tgts:
            indeg_raw[t] += 1

    roots = sorted(
        flow_ids,
        key=lambda nid: (
            0 if indeg_raw[nid] == 0 else 1,
            0 if (isinstance(nodes_by_id[nid], StepNodeItem) and nodes_by_id[nid].step_kind == "design") else 1,
            nodes_by_id[nid].pos().x(),
            nid,
        ),
    )

    state: dict[str, int] = {nid: 0 for nid in flow_ids}  # 0=unvisited, 1=visiting, 2=done
    fwd_out: dict[str, list[str]] = defaultdict(list)
    fwd_in: dict[str, list[str]] = defaultdict(list)

    def _dfs_iter(start: str) -> None:
        stack: list[tuple[str, int]] = [(start, 0)]
        state[start] = 1
        while stack:
            u, idx = stack[-1]
            nbrs = raw_out.get(u, [])
            if idx >= len(nbrs):
                state[u] = 2
                stack.pop()
                continue
            stack[-1] = (u, idx + 1)
            v = nbrs[idx]
            if state[v] == 1:
                # Cycle edge = rework loop; keep out of DAG ranking so it arches backward cleanly
                continue
            fwd_out[u].append(v)
            fwd_in[v].append(u)
            if state[v] == 0:
                state[v] = 1
                stack.append((v, 0))

    for r in roots:
        if state[r] == 0:
            _dfs_iter(r)

    # Longest-path layering (Kahn topological order)
    indeg: dict[str, int] = {nid: len(fwd_in[nid]) for nid in flow_ids}
    q = deque([nid for nid in flow_ids if indeg[nid] == 0])
    rank: dict[str, int] = {nid: 0 for nid in flow_ids}
    topo: list[str] = []
    while q:
        u = q.popleft()
        topo.append(u)
        for v in fwd_out.get(u, []):
            if rank[u] + 1 > rank[v]:
                rank[v] = rank[u] + 1
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)

    # Any disconnected nodes without edges sit neatly in a bottom strip rather than polluting rank 0
    connected_set = {
        nid for nid in flow_ids if fwd_out.get(nid) or fwd_in.get(nid) or nid in node_group
    }
    connected_ids = [nid for nid in flow_ids if nid in connected_set]
    isolated_ids = [nid for nid in flow_ids if nid not in connected_set]
    if not connected_ids:
        connected_ids = list(flow_ids)
        isolated_ids = []

    cols_map: dict[int, list[str]] = defaultdict(list)
    for nid in connected_ids:
        cols_map[rank[nid]].append(nid)

    sorted_ranks = sorted(cols_map.keys())
    cols: list[list[str]] = [cols_map[r] for r in sorted_ranks]

    # Initial deterministic order inside each column (grouped together by group_id, then old Y)
    for col in cols:
        col.sort(key=lambda nid: (node_group.get(nid, "~"), nodes_by_id[nid].pos().y(), nid))

    # 2 passes of barycenter ordering to minimize arrow crossings while preserving group clustering
    for _ in range(2):
        pos_in_col: dict[str, float] = {}
        for col in cols:
            for i, nid in enumerate(col):
                pos_in_col[nid] = float(i)
        for ci in range(1, len(cols)):
            col = cols[ci]
            # Average barycenter per group so grouped nodes stay adjacent
            grp_scores: dict[str, list[float]] = defaultdict(list)
            raw_scores: dict[str, float] = {}
            for i, nid in enumerate(col):
                preds = [p for p in fwd_in.get(nid, []) if p in pos_in_col]
                sc = (sum(pos_in_col[p] for p in preds) / len(preds)) if preds else float(i)
                raw_scores[nid] = sc
                if nid in node_group:
                    grp_scores[node_group[nid]].append(sc)
            grp_avg = {gid: sum(vs) / len(vs) for gid, vs in grp_scores.items()}
            col.sort(
                key=lambda nid: (
                    grp_avg[node_group[nid]] if nid in node_group else raw_scores[nid],
                    node_group.get(nid, "~"),
                    raw_scores[nid],
                    nid,
                )
            )
            for i, nid in enumerate(col):
                pos_in_col[nid] = float(i)

    # Place columns left-to-right; reserve vertical padding whenever crossing into/out of a group
    node_positions: dict[str, tuple[float, float]] = {}
    cur_x = float(origin_x)
    max_bottom = float(origin_y)
    for col in cols:
        col_w = max(_node_size(nodes_by_id[nid])[0] for nid in col)
        cur_y = float(origin_y)
        prev_grp: str | None = None
        for idx, nid in enumerate(col):
            w, h = _node_size(nodes_by_id[nid])
            g_id = node_group.get(nid)
            if idx > 0:
                if g_id != prev_grp:
                    extra = 0.0
                    if prev_grp is not None:
                        extra += group_pad_bottom
                    if g_id is not None:
                        extra += group_pad_top
                    cur_y += max(row_gap, group_gap_y) + extra
                else:
                    cur_y += row_gap
            elif g_id is not None:
                cur_y += group_pad_top
            node_positions[nid] = (cur_x, cur_y)
            cur_y += h
            prev_grp = g_id
        if prev_grp is not None:
            cur_y += group_pad_bottom
        max_bottom = max(max_bottom, cur_y)
        cur_x += col_w + col_gap

    # Arrange disconnected file/step nodes neatly in a wrapped grid below the connected flow
    if isolated_ids:
        iso_cols = max(3, min(8, int(math.ceil(math.sqrt(len(isolated_ids))))))
        iso_x = float(origin_x)
        iso_y = max_bottom + 54.0
        row_h = 0.0
        for idx, nid in enumerate(isolated_ids):
            w, h = _node_size(nodes_by_id[nid])
            c_idx = idx % iso_cols
            if idx > 0 and c_idx == 0:
                iso_x = float(origin_x)
                iso_y += row_h + row_gap
                row_h = 0.0
            node_positions[nid] = (iso_x, iso_y)
            iso_x += w + 40.0
            row_h = max(row_h, h)
        max_bottom = max(max_bottom, iso_y + row_h)

    # Arrange sticky notes in a tidy row below everything else
    if sticky_ids:
        sx = float(origin_x)
        sy = max_bottom + 50.0
        row_h = 0.0
        max_row_w = max(920.0, cur_x - origin_x)
        for nid in sorted(sticky_ids, key=lambda i: (nodes_by_id[i].pos().x(), i)):
            w, h = _node_size(nodes_by_id[nid])
            if sx > origin_x and (sx + w - origin_x) > max_row_w:
                sx = float(origin_x)
                sy += row_h + 26.0
                row_h = 0.0
            node_positions[nid] = (sx, sy)
            sx += w + 32.0
            row_h = max(row_h, h)

    # Recompute padded group frames tightly around arranged members
    group_bounds: dict[str, tuple[float, float, float, float]] = {}
    for gid in sorted(groups_by_id.keys()):
        g = groups_by_id[gid]
        members = [mid for mid in g.member_ids() if mid in node_positions]
        if not members:
            gx, gy = float(g.pos().x()), float(g.pos().y())
            gw, gh = g.size()
            group_bounds[gid] = (gx, gy, gw, gh)
            continue
        min_x = min(node_positions[mid][0] for mid in members) - group_pad_x
        min_y = min(node_positions[mid][1] for mid in members) - group_pad_top
        max_x = max(node_positions[mid][0] + _node_size(nodes_by_id[mid])[0] for mid in members) + group_pad_x
        max_y = max(node_positions[mid][1] + _node_size(nodes_by_id[mid])[1] for mid in members) + group_pad_bottom
        group_bounds[gid] = (min_x, min_y, max(160.0, max_x - min_x), max(120.0, max_y - min_y))

    # Resolve any vertical overlap between distinct groups sharing X span (shift lower group + its members)
    ordered_gids = sorted(group_bounds.keys(), key=lambda gid: (group_bounds[gid][1], group_bounds[gid][0], gid))
    for i in range(len(ordered_gids)):
        g1 = ordered_gids[i]
        x1, y1, w1, h1 = group_bounds[g1]
        r1 = QRectF(x1, y1, w1, h1).adjusted(-6.0, -6.0, 6.0, 6.0)
        for j in range(i + 1, len(ordered_gids)):
            g2 = ordered_gids[j]
            x2, y2, w2, h2 = group_bounds[g2]
            r2 = QRectF(x2, y2, w2, h2)
            if r1.intersects(r2):
                shift_y = (y1 + h1 + 24.0) - y2
                if shift_y > 0.5:
                    group_bounds[g2] = (x2, y2 + shift_y, w2, h2)
                    for mid in groups_by_id[g2].member_ids():
                        if mid in node_positions and node_group.get(mid) == g2:
                            mx, my = node_positions[mid]
                            node_positions[mid] = (mx, my + shift_y)

    return node_positions, group_bounds


# ----------------------------------------------------------------------
# Floating Hideable Minimap (click or drag to jump around large graphs)
# ----------------------------------------------------------------------


class _MinimapCanvas(QWidget):
    """Lightweight painted overview of groups, edges, nodes, and current viewport."""

    jump_requested = Signal(object)  # QPointF in scene coords

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(184, 114)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._dragging = False
        self._eff_theme = "dark"
        self._colors = theme_colors("dark")
        self._bounds = QRectF(-200, -150, 400, 300)
        self._view_rect = QRectF(-100, -75, 200, 150)
        self._node_rects: list[tuple[QRectF, QColor]] = []
        self._group_rects: list[tuple[QRectF, QColor]] = []
        self._edges: list[tuple[QPointF, QPointF, bool]] = []
        self._scale = 1.0
        self._off = QPointF(0.0, 0.0)

    def apply_theme(self, eff: str, c: dict[str, str]) -> None:
        self._eff_theme = eff
        self._colors = c
        self.update()

    def set_snapshot(
        self,
        *,
        theme_eff: str,
        bounds: QRectF,
        view_rect: QRectF,
        node_rects: list[tuple[QRectF, QColor]],
        group_rects: list[tuple[QRectF, QColor]],
        edges: list[tuple[QPointF, QPointF, bool]],
        colors: dict[str, str] | None = None,
    ) -> None:
        self._eff_theme = theme_eff
        if colors is not None:
            self._colors = colors
        self._bounds = bounds if not bounds.isEmpty() else QRectF(-200, -150, 400, 300)
        self._view_rect = view_rect
        self._node_rects = node_rects
        self._group_rects = group_rects
        self._edges = edges
        self.update()

    def _map_scene(self, pt: QPointF) -> QPointF:
        return QPointF(
            self._off.x() + (pt.x() - self._bounds.x()) * self._scale,
            self._off.y() + (pt.y() - self._bounds.y()) * self._scale,
        )

    def _map_rect(self, r: QRectF) -> QRectF:
        p0 = self._map_scene(r.topLeft())
        return QRectF(p0.x(), p0.y(), max(2.5, r.width() * self._scale), max(2.0, r.height() * self._scale))

    def _to_scene(self, pos: QPointF) -> QPointF:
        if self._scale <= 1e-6:
            return self._bounds.center()
        sx = self._bounds.x() + (pos.x() - self._off.x()) / self._scale
        sy = self._bounds.y() + (pos.y() - self._off.y()) / self._scale
        return QPointF(sx, sy)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        c = self._colors
        painter.fillRect(self.rect(), QColor(c["wf_minimap_canvas_bg"]))

        pad = 10.0
        avail_w = max(20.0, self.width() - pad * 2.0)
        avail_h = max(20.0, self.height() - pad * 2.0)
        bw = max(100.0, self._bounds.width())
        bh = max(80.0, self._bounds.height())
        self._scale = min(avail_w / bw, avail_h / bh)
        draw_w = bw * self._scale
        draw_h = bh * self._scale
        self._off = QPointF((self.width() - draw_w) / 2.0, (self.height() - draw_h) / 2.0)
        painter.setClipRect(self.rect().adjusted(1, 1, -1, -1))

        # Group frames
        for gr, col in self._group_rects:
            rr = self._map_rect(gr)
            painter.setBrush(QColor(col.red(), col.green(), col.blue(), 42))
            painter.setPen(QPen(col, 1.0, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(rr, 2.0, 2.0)

        # Edges
        for p1, p2, is_rw in self._edges:
            pen = QPen(QColor(c["wf_minimap_rework"] if is_rw else c["wf_minimap_edge"]), 1.0)
            if is_rw:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(self._map_scene(p1), self._map_scene(p2))

        # Nodes
        painter.setPen(Qt.PenStyle.NoPen)
        for nr, col in self._node_rects:
            painter.setBrush(col)
            painter.drawRoundedRect(self._map_rect(nr), 1.5, 1.5)

        # Active viewport frame
        if not self._view_rect.isEmpty():
            vr = self._map_rect(self._view_rect)
            vf = QColor(c["wf_minimap_view_fill"])
            vf.setAlpha(34)
            painter.setBrush(vf)
            painter.setPen(QPen(QColor(c["wf_minimap_view_border"]), 1.6))
            painter.drawRect(vr)
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.jump_requested.emit(self._to_scene(event.position()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging:
            self.jump_requested.emit(self._to_scene(event.position()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)


class WorkflowMinimap(QFrame):
    """Floating hideable minimap card for jumping around large workflows."""

    jump_requested = Signal(object)  # QPointF
    hide_requested = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("wfMinimap")
        self.setFixedSize(208, 148)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(7, 5, 7, 7)
        lay.setSpacing(3)

        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        self.title_lbl = QLabel("MINIMAP")
        self.title_lbl.setStyleSheet("font-size: 7pt; font-weight: 700; letter-spacing: 0.4px;")
        hdr.addWidget(self.title_lbl, 1)
        self.hide_btn = QPushButton()
        self.hide_btn.setObjectName("iconBtn")
        self.hide_btn.setFixedSize(18, 18)
        self.hide_btn.setToolTip("Hide minimap (M)")
        self.hide_btn.clicked.connect(self.hide_requested.emit)
        hdr.addWidget(self.hide_btn)
        lay.addLayout(hdr)

        self.canvas = _MinimapCanvas(self)
        self.canvas.jump_requested.connect(self.jump_requested.emit)
        lay.addWidget(self.canvas, 1)

    def apply_theme(self, eff: str, c: dict[str, str]) -> None:
        self.setStyleSheet(
            f"QFrame#wfMinimap {{ background-color: {c['wf_minimap_bg']}; border: 1px solid {c['wf_minimap_frame']}; border-radius: 7px; }}"
            f"QFrame#wfMinimap QLabel {{ background: transparent; border: none; color: {c['muted']}; }}"
        )
        self.hide_btn.setIcon(lucide_icon("x", color=c["muted"], size=11))
        self.canvas.apply_theme(eff, c)

    def set_snapshot(self, **kwargs: Any) -> None:
        self.canvas.set_snapshot(**kwargs)


# ----------------------------------------------------------------------
# Floating Search Overlay (files, steps, labels, notes, groups)
# ----------------------------------------------------------------------


class WorkflowSearchBar(QFrame):
    """Floating canvas search overlay that jumps to matching files, steps, labels, notes, or groups."""

    result_activated = Signal(str, str)  # (kind, item_id)
    closed = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("wfSearchBar")
        self.setVisible(False)
        self.setFixedWidth(368)
        self._provider = None
        self._matches: list[dict[str, str]] = []
        self._colors = theme_colors("dark")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(5)
        self.ico_lbl = QLabel()
        self.ico_lbl.setFixedSize(16, 16)
        row.addWidget(self.ico_lbl)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Find file, step, label, note, or group…")
        self.edit.setClearButtonEnabled(True)
        self.edit.textChanged.connect(self._run_search)
        self.edit.returnPressed.connect(self._activate_current)
        self.edit.installEventFilter(self)
        row.addWidget(self.edit, 1)
        self.count_lbl = QLabel("")
        self.count_lbl.setStyleSheet("font-size: 7.5pt;")
        row.addWidget(self.count_lbl)
        self.close_btn = QPushButton()
        self.close_btn.setObjectName("iconBtn")
        self.close_btn.setFixedSize(22, 22)
        self.close_btn.setToolTip("Close search (Esc)")
        self.close_btn.clicked.connect(self.close_bar)
        row.addWidget(self.close_btn)
        lay.addLayout(row)

        self.results = QListWidget()
        self.results.setMaximumHeight(230)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.itemActivated.connect(lambda _it: self._activate_current())
        self.results.itemClicked.connect(lambda _it: self._activate_current())
        lay.addWidget(self.results)

    def set_search_provider(self, fn) -> None:
        self._provider = fn

    def apply_theme(self, eff: str, c: dict[str, str]) -> None:
        self._colors = c
        self.setStyleSheet(
            f"QFrame#wfSearchBar {{ background-color: {c['wf_search_bg']}; border: 1px solid {c['wf_search_border']}; border-radius: 8px; }}"
            f"QFrame#wfSearchBar QLabel {{ background: transparent; border: none; color: {c['wf_search_muted']}; }}"
            f"QFrame#wfSearchBar QLineEdit {{ background: {c['input_bg']}; color: {c['wf_search_text']}; border: 1px solid {c['border']}; border-radius: 4px; padding: 3px 6px; }}"
            f"QFrame#wfSearchBar QLineEdit:focus {{ border-color: {c['wf_search_accent']}; }}"
            f"QFrame#wfSearchBar QListWidget {{ background: transparent; border: none; color: {c['wf_search_text']}; font-size: 8.3pt; }}"
            f"QFrame#wfSearchBar QListWidget::item {{ padding: 4px 6px; border-radius: 4px; }}"
            f"QFrame#wfSearchBar QListWidget::item:hover {{ background: {c['hover_bg']}; }}"
            f"QFrame#wfSearchBar QListWidget::item:selected {{ background: {c['sel_bg']}; color: {c['text_strong']}; }}"
            f"QFrame#wfSearchBar QListWidget::item:disabled {{ color: {c['wf_search_muted']}; background: transparent; }}"
        )
        accent = c["wf_search_accent"]
        self.ico_lbl.setPixmap(lucide_pixmap("search", color=accent, size=14))
        self.close_btn.setIcon(lucide_icon("x", color=c["wf_search_text"], size=13))
        if self.isVisible():
            self._run_search(self.edit.text())

    def open_bar(self) -> None:
        self.setVisible(True)
        self.raise_()
        self._run_search(self.edit.text())
        self.edit.setFocus()
        self.edit.selectAll()

    def close_bar(self) -> None:
        if not self.isVisible():
            return
        self.setVisible(False)
        self.closed.emit()

    def _run_search(self, query: str) -> None:
        self.results.clear()
        self._matches = []
        if callable(self._provider):
            self._matches = list(self._provider(query or ""))
        q_clean = (query or "").strip()
        for m in self._matches[:60]:
            icon_name = m.get("icon", "file")
            color = m.get("color", self._colors["wf_search_text"])
            title = m.get("title", "")
            detail = m.get("detail", "")
            kind_lbl = m.get("kind_label", "")
            txt = f"{title}" + (f"   ·   {detail}" if detail else "")
            it = QListWidgetItem(lucide_icon(icon_name, color=color, size=14), txt)
            it.setToolTip(f"{kind_lbl}: {title}" + (f"\n{detail}" if detail else ""))
            it.setData(Qt.ItemDataRole.UserRole, (m["kind"], m["id"]))
            self.results.addItem(it)
        total = len(self._matches)
        self.count_lbl.setText(f"{total}" if q_clean else f"{total} total")
        if total == 0 and q_clean:
            empty_it = QListWidgetItem(f"No matches for '{q_clean}'")
            empty_it.setFlags(Qt.ItemFlag.NoItemFlags)
            empty_it.setForeground(QColor(self._colors["wf_search_muted"]))
            self.results.addItem(empty_it)
            self.results.setVisible(True)
            self.results.setFixedHeight(32)
            self.results.setCurrentRow(-1)
        else:
            row_h = 26
            list_h = min(220, max(28, min(total, 8) * row_h + 6))
            self.results.setVisible(total > 0)
            self.results.setFixedHeight(list_h if total > 0 else 0)
            if total > 0:
                self.results.setCurrentRow(0)
        self.adjustSize()

    def _activate_current(self) -> None:
        it = self.results.currentItem()
        if it is None and self.results.count() > 0:
            it = self.results.item(0)
        if it is None or it.flags() == Qt.ItemFlag.NoItemFlags:
            return
        data = it.data(Qt.ItemDataRole.UserRole)
        if data:
            kind, item_id = data
            self.result_activated.emit(str(kind), str(item_id))

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.edit and event.type() == QEvent.Type.KeyPress:
            k = event.key()
            if k == Qt.Key.Key_Escape:
                self.close_bar()
                return True
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                cur_it = self.results.currentItem()
                if cur_it is None and self.results.count() > 0:
                    cur_it = self.results.item(0)
                if cur_it is None or cur_it.flags() == Qt.ItemFlag.NoItemFlags:
                    # Stay open gracefully on "No matches" row without clearing query
                    return True
                self._activate_current()
                return True
            if k == Qt.Key.Key_Down and self.results.count() > 0:
                nxt = self.results.currentRow() + 1
                while nxt < self.results.count() and self.results.item(nxt).flags() == Qt.ItemFlag.NoItemFlags:
                    nxt += 1
                if nxt < self.results.count():
                    self.results.setCurrentRow(nxt)
                return True
            if k == Qt.Key.Key_Up and self.results.count() > 0:
                prv = self.results.currentRow() - 1
                while prv >= 0 and self.results.item(prv).flags() == Qt.ItemFlag.NoItemFlags:
                    prv -= 1
                if prv >= 0:
                    self.results.setCurrentRow(prv)
                return True
        return super().eventFilter(obj, event)
