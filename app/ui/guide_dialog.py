"""Short, plain-English first-run guide dialog."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QWidget

from app.ui.dialog_base import StyledDialog, make_action_button, make_section


class QuickGuideDialog(StyledDialog):
    """Four-step quick start shown once on first run and available under Help."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            "Quick Start Guide",
            "Your original files are never changed · Everything stays offline",
            "book-open",
            parent=parent,
        )

        steps = [
            ("folder-open", "1. Browse", "Open folders in Files, switch between List and Thumbnails, and press Space for Quick Preview."),
            ("tag", "2. Label", "Click a file or workspace to add status, brand, and notes — everything autosaves."),
            ("layers", "3. Workspaces, Jobs & Workflows", "Drop files or paste screenshots (Ctrl+V) into a workspace, group sets as a Job, or map steps on the Workflow Canvas."),
            ("link", "4. Link with @", "Type @ inside a note to link active workspace items, other workspaces, or recent files. Hover to peek, Ctrl+Click or click to open."),
        ]
        for ic_name, heading, desc in steps:
            sec, sl = make_section(ic_name, heading)
            lbl = QLabel(desc)
            lbl.setWordWrap(True)
            lbl.setObjectName("dlgMuted")
            sl.addWidget(lbl)
            self.body_layout.addWidget(sec)

        self.set_footer_hint("Space Preview · Ctrl+Shift+P Commands · Ctrl+P Quick Open · F5 Refresh", "keyboard")
        self.footer_layout.addStretch(1)
        self.ok_btn = make_action_button("Got It", "check", primary=True, default=True)
        self.ok_btn.clicked.connect(self.accept)
        self.footer_layout.addWidget(self.ok_btn)
        self.set_preferred_size(580, None)
