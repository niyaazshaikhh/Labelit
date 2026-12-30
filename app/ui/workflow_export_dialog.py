"""Shared-style dialog for exporting a Workflow Canvas bundle (PNG, PDF, prompt.md, labels.jsonl)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QWidget,
)

from app.services.prompt_export import format_bytes
from app.ui.dialog_base import StyledDialog, make_action_button
from app.ui.theme import resolve_theme, theme_colors


class ExportWorkflowDialog(StyledDialog):
    """Lets the user choose bundle name, output folder, and References vs Resources mode."""

    def __init__(
        self,
        *,
        default_name: str,
        default_dir: str,
        file_count: int,
        total_bytes: int,
        missing_count: int = 0,
        offline_count: int = 0,
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Export Workflow",
            "Exports workflow.png, workflow.pdf, prompt.md, and labels.jsonl (never overwrites earlier exports)",
            "folder-output",
            parent=parent,
        )
        self.missing_count = int(missing_count)
        self.offline_count = int(offline_count)
        form = QFormLayout()
        form.setSpacing(8)

        self.name_edit = QLineEdit(default_name or "Workflow")
        self.name_edit.setPlaceholderText("Bundle name…")
        form.addRow("Name", self.name_edit)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self.dir_edit = QLineEdit(default_dir or "")
        self.dir_edit.setPlaceholderText("Output folder…")
        dir_row.addWidget(self.dir_edit, 1)
        browse_btn = make_action_button("Browse…", "folder-open")
        browse_btn.clicked.connect(self._browse)
        dir_row.addWidget(browse_btn)
        form.addRow("Save to", dir_row)
        self.body_layout.addLayout(form)

        self.rb_refs = QRadioButton("References — keep original file paths (no files copied)")
        self.rb_refs.setChecked(True)
        size_txt = format_bytes(total_bytes)
        self.rb_res = QRadioButton(
            f"Resources — copy {file_count} file(s) ({size_txt}) into resources/ (portable, relative paths only)"
        )
        self.body_layout.addWidget(self.rb_refs)
        self.body_layout.addWidget(self.rb_res)

        safety_lbl = QLabel("Copy-only · Never overwrites")
        safety_lbl.setToolTip("Original files are never modified, and earlier exports are never overwritten.")
        safety_lbl.setObjectName("dlgSubtitle")
        safety_lbl.setWordWrap(True)
        self.body_layout.addWidget(safety_lbl)

        self.missing_warn_lbl: QLabel | None = None
        if self.missing_count > 0:
            self.missing_warn_lbl = QLabel(
                f"Missing: {self.missing_count} referenced file(s) not found on disk — skipped and listed in verification."
            )
            self.missing_warn_lbl.setObjectName("dlgDanger")
            self.missing_warn_lbl.setWordWrap(True)
            self.body_layout.addWidget(self.missing_warn_lbl)

        self.offline_warn_lbl: QLabel | None = None
        if self.offline_count > 0:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance()
            eff = "light" if (isinstance(app, QApplication) and app.palette().window().color().lightness() > 140) else "dark"
            c = theme_colors(resolve_theme("light" if eff == "light" else "dark_modern"))
            self.offline_warn_lbl = QLabel(
                f"Offline SMB: {self.offline_count} network file(s) unreachable (drive may be disconnected) — skipped cleanly."
            )
            self.offline_warn_lbl.setWordWrap(True)
            self.offline_warn_lbl.setStyleSheet(
                f"background: {c['wf_banner_found_bg']}; color: {c['wf_banner_found_fg']}; "
                f"border: 1px solid {c['wf_banner_found_border']}; border-radius: 6px; padding: 6px 8px; font-size: 8.2pt;"
            )
            self.body_layout.addWidget(self.offline_warn_lbl)

        cancel_btn = make_action_button("Cancel", "x")
        cancel_btn.clicked.connect(self.reject)
        self.export_btn = make_action_button("Export Workflow", "check", primary=True, default=True)
        self.export_btn.clicked.connect(self.accept)
        self.footer_layout.addStretch(1)
        self.footer_layout.addWidget(cancel_btn)
        self.footer_layout.addWidget(self.export_btn)
        extra_h = (36 if self.missing_count > 0 else 0) + (42 if self.offline_count > 0 else 0)
        self.set_preferred_size(560, 310 + extra_h)

    def _browse(self) -> None:
        picked = QFileDialog.getExistingDirectory(self, "Choose Workflow Export Folder", self.dir_edit.text())
        if picked:
            self.dir_edit.setText(picked)

    def values(self) -> tuple[str, Path, bool]:
        return (
            self.name_edit.text().strip() or "Workflow",
            Path(self.dir_edit.text().strip()),
            self.rb_res.isChecked(),
        )
