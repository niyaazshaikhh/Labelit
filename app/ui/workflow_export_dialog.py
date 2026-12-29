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
        parent: QWidget | None = None,
    ):
        super().__init__(
            "Export Workflow",
            "Exports workflow.png, workflow.pdf, prompt.md, and labels.jsonl (never overwrites earlier exports)",
            "folder-output",
            parent=parent,
        )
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

        if missing_count > 0:
            warn = QLabel(f"Note: {missing_count} referenced file(s) are missing on disk and will be listed in verification.")
            warn.setObjectName("dlgDanger")
            warn.setWordWrap(True)
            self.body_layout.addWidget(warn)

        cancel_btn = make_action_button("Cancel", "x")
        cancel_btn.clicked.connect(self.reject)
        self.export_btn = make_action_button("Export Workflow", "check", primary=True, default=True)
        self.export_btn.clicked.connect(self.accept)
        self.footer_layout.addStretch(1)
        self.footer_layout.addWidget(cancel_btn)
        self.footer_layout.addWidget(self.export_btn)
        self.set_preferred_size(560, 290)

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
