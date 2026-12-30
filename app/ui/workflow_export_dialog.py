"""Shared-style dialog for exporting a Workflow Canvas bundle (PNG, PDF, prompt.md, labels.jsonl)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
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
from app.ui.dialog_base import StyledDialog, field_label, make_action_button, make_section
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
            "Exports workflow.png, workflow.pdf, workflow.json, prompt.md, and labels.jsonl",
            "folder-output",
            parent=parent,
        )
        self.missing_count = int(missing_count)
        self.offline_count = int(offline_count)

        sec_out, out_l = make_section("folder-output", "Output")
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.name_edit = QLineEdit(default_name or "Workflow")
        self.name_edit.setPlaceholderText("Bundle name…")
        form.addRow(field_label("tag", "Name", "Folder name created inside your output folder"), self.name_edit)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self.dir_edit = QLineEdit(default_dir or "")
        self.dir_edit.setPlaceholderText("Output folder…")
        dir_row.addWidget(self.dir_edit, 1)
        browse_btn = make_action_button("Browse…", "folder-open", tooltip="Choose output folder")
        browse_btn.clicked.connect(self._browse)
        dir_row.addWidget(browse_btn)
        form.addRow(field_label("folder", "Save to", "Where the workflow bundle folder will be saved"), dir_row)
        out_l.addLayout(form)
        self.body_layout.addWidget(sec_out)

        sec_mode, mode_l = make_section("layers", "Export Mode")
        self.rb_refs = QRadioButton("References (paths only)")
        self.rb_refs.setChecked(True)
        refs_desc = QLabel("Keeps original file paths — fast, no design files copied.")
        refs_desc.setObjectName("dlgMuted")
        refs_desc.setWordWrap(True)
        refs_desc.setContentsMargins(22, 0, 0, 4)
        size_txt = format_bytes(total_bytes)
        self.rb_res = QRadioButton(f"Resources (portable copy · {file_count} file(s), {size_txt})")
        res_desc = QLabel("Copies files into resources/ using relative paths so the bundle can be moved.")
        res_desc.setObjectName("dlgMuted")
        res_desc.setWordWrap(True)
        res_desc.setContentsMargins(22, 0, 0, 0)
        mode_l.addWidget(self.rb_refs)
        mode_l.addWidget(refs_desc)
        mode_l.addWidget(self.rb_res)
        mode_l.addWidget(res_desc)
        self.body_layout.addWidget(sec_mode)

        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        eff = "light" if (isinstance(app, QApplication) and app.palette().window().color().lightness() > 140) else "dark"
        c = theme_colors(resolve_theme("light" if eff == "light" else "dark_modern"))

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
            self.offline_warn_lbl = QLabel(
                f"Offline SMB: {self.offline_count} network file(s) unreachable (drive may be disconnected) — skipped cleanly."
            )
            self.offline_warn_lbl.setWordWrap(True)
            self.offline_warn_lbl.setStyleSheet(
                f"background: {c['wf_banner_found_bg']}; color: {c['wf_banner_found_fg']}; "
                f"border: 1px solid {c['wf_banner_found_border']}; border-radius: 6px; padding: 8px 11px; font-size: 8.6pt;"
            )
            self.body_layout.addWidget(self.offline_warn_lbl)

        self.set_footer_hint("Copy-only · Never overwrites earlier exports", "circle-check", c["saved_fg"])
        cancel_btn = make_action_button("Cancel", "x")
        cancel_btn.clicked.connect(self.reject)
        self.export_btn = make_action_button("Export Workflow", "check", primary=True, default=True)
        self.export_btn.clicked.connect(self.accept)
        self.footer_layout.addStretch(1)
        self.footer_layout.addWidget(cancel_btn)
        self.footer_layout.addWidget(self.export_btn)
        self.set_preferred_size(600, None)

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
