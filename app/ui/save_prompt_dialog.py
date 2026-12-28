"""Single Save Prompt dialog with References and portable Resources modes."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from app.services.prompt_export import (
    ExportCancelledError,
    PromptExportResult,
    _build_rendered_image_cache,
    execute_workspace_prompt_plan,
    format_bytes,
)
from app.ui.icons import lucide_icon


def _looks_inside_git_outside_output(folder: Path) -> bool:
    """True when `folder` appears to sit inside a Git working tree outside an `output/` folder."""
    try:
        resolved = folder.resolve()
    except OSError:
        resolved = folder
    parts_lower = [p.lower() for p in resolved.parts]
    if "output" in parts_lower:
        return False
    cur = resolved
    while True:
        if (cur / ".git").exists():
            return True
        if cur.parent == cur:
            break
        cur = cur.parent
    return False


class _PromptExportWorker(QThread):
    """Runs pure-filesystem export & SHA-256 verification off the UI thread."""

    progress = Signal(int, int, str)  # done_bytes, total_bytes, status_text
    completed = Signal(object)  # PromptExportResult
    cancelled = Signal()
    failed = Signal(str)

    def __init__(
        self,
        plan: dict[str, Any],
        output_dir: Path,
        bundle_name: str,
        include_resources: bool,
        include_report_pdf: bool,
        include_labels_jsonl: bool,
        pre_rendered_images: dict[str, Any],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._plan = plan
        self._output_dir = output_dir
        self._bundle_name = bundle_name
        self._include_resources = include_resources
        self._include_report_pdf = include_report_pdf
        self._include_labels_jsonl = include_labels_jsonl
        self._pre_rendered = pre_rendered_images
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            res = execute_workspace_prompt_plan(
                self._plan,
                self._output_dir,
                bundle_name=self._bundle_name,
                include_resources=self._include_resources,
                include_report_pdf=self._include_report_pdf,
                include_labels_jsonl=self._include_labels_jsonl,
                defer_pdf_render=self._include_report_pdf,
                progress_callback=lambda d, t, msg: self.progress.emit(int(d), int(t), msg),
                cancel_check=self._cancel_event.is_set,
                pre_rendered_images=self._pre_rendered,
            )
            self.completed.emit(res)
        except ExportCancelledError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class SavePromptDialog(QDialog):
    """One window for Save Prompt: name, remembered save location + Browse, and 2 modes."""

    def __init__(
        self,
        plan: dict[str, Any],
        default_name: str,
        initial_dir: str,
        parent: QWidget | None = None,
        *,
        fixed_mode: str | None = None,  # "references" | "resources" | None (legacy radio)
    ):
        super().__init__(parent)
        self._plan = plan
        self._fixed_mode = fixed_mode if fixed_mode in ("references", "resources") else None
        if self._fixed_mode == "resources":
            title_txt = "Export with Resources"
        elif self._fixed_mode == "references":
            title_txt = "Export with References"
        else:
            title_txt = "Save Prompt"
        self.setWindowTitle(title_txt)
        self.setMinimumWidth(520)
        self.setModal(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # Name
        lay.addWidget(QLabel("<b>Name</b>"))
        self.name_edit = QLineEdit(default_name)
        self.name_edit.setPlaceholderText("Prompt folder name")
        lay.addWidget(self.name_edit)

        # Save location + Browse
        lay.addWidget(QLabel("<b>Save location</b>"))
        loc_row = QHBoxLayout()
        loc_row.setSpacing(6)
        self.dir_edit = QLineEdit(initial_dir)
        self.dir_edit.setPlaceholderText("Choose folder where the prompt folder will be saved")
        self.browse_btn = QPushButton("Browse…")
        self.browse_btn.setIcon(lucide_icon("folder-open", size=14))
        self.browse_btn.clicked.connect(self._browse_dir)
        loc_row.addWidget(self.dir_edit, 1)
        loc_row.addWidget(self.browse_btn)
        lay.addLayout(loc_row)

        self.git_warn_label = QLabel("")
        self.git_warn_label.setWordWrap(True)
        self.git_warn_label.setStyleSheet("color: #E5B567; font-size: 8.5pt;")
        self.git_warn_label.setVisible(False)
        lay.addWidget(self.git_warn_label)

        # Two choices (hidden when opened via a dedicated Export button)
        mode_hdr = QLabel("<b>Choose how to save</b>")
        self.radio_refs = QRadioButton("Save with References")
        self.radio_refs.setChecked(self._fixed_mode != "resources")
        refs_desc = QLabel(
            "Saves <code>prompt.md</code> with the original file paths and an <code>images/</code> folder "
            "for pasted and marked screenshots. No design files are copied."
        )
        refs_desc.setWordWrap(True)
        refs_desc.setStyleSheet("color: #A0A0A0; font-size: 8.5pt; margin-left: 22px;")

        self.radio_res = QRadioButton("Save with Resources")
        self.radio_res.setChecked(self._fixed_mode == "resources")
        res_desc = QLabel(
            "Also copies every file the prompt uses into a <code>resources/</code> folder. "
            "All saved files use relative paths only (no original paths), so the whole folder can be moved."
        )
        res_desc.setWordWrap(True)
        res_desc.setStyleSheet("color: #A0A0A0; font-size: 8.5pt; margin-left: 22px;")

        show_mode_picker = self._fixed_mode is None
        for w in (mode_hdr, self.radio_refs, refs_desc, self.radio_res, res_desc):
            w.setVisible(show_mode_picker)
        lay.addWidget(mode_hdr)
        lay.addWidget(self.radio_refs)
        lay.addWidget(refs_desc)
        if show_mode_picker:
            lay.addSpacing(4)
        lay.addWidget(self.radio_res)
        lay.addWidget(res_desc)

        # Phase 4 extra bundle outputs (checked by default)
        lay.addSpacing(4)
        lay.addWidget(QLabel("<b>Also include</b>"))
        self.chk_report_pdf = QCheckBox("report.pdf — readable report with previews && numbered legends")
        self.chk_report_pdf.setChecked(True)
        self.chk_labels_jsonl = QCheckBox("labels.jsonl — structured training data (schema v0.2)")
        self.chk_labels_jsonl.setChecked(True)
        lay.addWidget(self.chk_report_pdf)
        lay.addWidget(self.chk_labels_jsonl)

        # Live size / missing summary
        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet(
            "border: 1px solid #3A3A3A; border-radius: 5px; padding: 8px 10px; font-size: 9pt;"
        )
        lay.addWidget(self.summary_label)

        hint = QLabel("Originals are never modified. Earlier output folders are never overwritten.")
        hint.setStyleSheet("color: #8E8E8E; font-size: 8pt;")
        lay.addWidget(hint)

        # Buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton(title_txt)
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setDefault(True)
        btn_icon = "folder-output" if self._fixed_mode == "resources" else "file-text"
        self.save_btn.setIcon(lucide_icon(btn_icon if self._fixed_mode else "save", size=14, color="#FFFFFF"))
        self.save_btn.clicked.connect(self._on_save_clicked)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.save_btn)
        lay.addLayout(btn_row)

        self.radio_refs.toggled.connect(self._update_summary)
        self.radio_res.toggled.connect(self._update_summary)
        self.dir_edit.textChanged.connect(self._update_git_warning)
        self._update_summary()
        self._update_git_warning()

    def _browse_dir(self) -> None:
        start = self.dir_edit.text().strip() or str(Path.home())
        if not Path(start).is_dir():
            start = str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose Save Location", start)
        if chosen:
            self.dir_edit.setText(chosen)

    def _update_git_warning(self) -> None:
        raw = self.dir_edit.text().strip()
        if raw and _looks_inside_git_outside_output(Path(raw)):
            self.git_warn_label.setText(
                "Note: this folder is inside a Git repo outside output/. Never commit saved prompt output to Git."
            )
            self.git_warn_label.setVisible(True)
        else:
            self.git_warn_label.setVisible(False)

    def _update_summary(self) -> None:
        plan = self._plan
        existing_files = [r for r in plan["resource_map"].values() if r["exists"]]
        missing_files = plan["missing_files"]
        existing_shots = [s for s in plan["shot_items"] if s["exists"]]
        missing_shots = plan["missing_screenshots"]
        dups = plan["duplicate_names"]

        lines: list[str] = []
        if self.radio_res.isChecked():
            lines.append(
                f"<b>Total size to copy: {format_bytes(plan['total_bytes'])}</b><br>"
                f"{len(existing_files)} file(s) ({format_bytes(plan['total_design_bytes'])}) "
                f"+ {len(existing_shots)} screenshot(s) ({format_bytes(plan['total_screenshot_bytes'])})"
            )
            if dups:
                preview = ", ".join(dups[:3])
                if len(dups) > 3:
                    preview += f", +{len(dups) - 3} more"
                lines.append(f"Duplicate filenames will be kept separate: {preview}")
        else:
            lines.append(
                f"<b>References only (no design files copied)</b><br>"
                f"{len(plan['file_recs'])} workspace file(s) (paths only) "
                f"· {len(existing_shots)} screenshot(s) ({format_bytes(plan['total_screenshot_bytes'])})"
            )

        if missing_files:
            names = ", ".join(m["name"] for m in missing_files[:4])
            if len(missing_files) > 4:
                names += f", +{len(missing_files) - 4} more"
            lines.append(f"<span style='color:#E06C75;'>Missing file(s) ({len(missing_files)}): {names}</span>")
        if missing_shots:
            lines.append(
                f"<span style='color:#E06C75;'>Missing screenshot(s): {len(missing_shots)}</span>"
            )
        self.summary_label.setText("<br>".join(lines))

    def _on_save_clicked(self) -> None:
        raw_dir = self.dir_edit.text().strip()
        if not raw_dir:
            QMessageBox.warning(self, "Save Location Required", "Choose a folder to save the prompt into.")
            return
        self.accept()

    def bundle_name(self) -> str:
        return self.name_edit.text().strip() or self._plan["ws_name"]

    def save_dir(self) -> Path:
        return Path(self.dir_edit.text().strip())

    def include_resources(self) -> bool:
        return self.radio_res.isChecked()

    def include_report_pdf(self) -> bool:
        return self.chk_report_pdf.isChecked()

    def include_labels_jsonl(self) -> bool:
        return self.chk_labels_jsonl.isChecked()


def run_prompt_export_with_progress(
    parent: QWidget,
    plan: dict[str, Any],
    output_dir: Path,
    bundle_name: str,
    include_resources: bool,
    *,
    include_report_pdf: bool = True,
    include_labels_jsonl: bool = True,
) -> tuple[str, PromptExportResult | str | None]:
    """Run export with progress dialog + Cancel.

    Returns ("ok", PromptExportResult), ("cancelled", None), or ("error", message).
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QProgressDialog

    from app.services.bundle_export import (
        build_report_html_and_resources,
        render_report_pdf,
        verify_export_bundle,
    )

    pre_rendered = _build_rendered_image_cache(plan)

    if not include_resources:
        try:
            res = execute_workspace_prompt_plan(
                plan,
                output_dir,
                bundle_name=bundle_name,
                include_resources=False,
                include_report_pdf=include_report_pdf,
                include_labels_jsonl=include_labels_jsonl,
                pre_rendered_images=pre_rendered,
            )
            return "ok", res
        except Exception as exc:
            return "error", str(exc)

    total_kb = max(1, (int(plan["total_bytes"]) + 1023) // 1024)
    prog = QProgressDialog("Preparing files to copy…", "Cancel", 0, total_kb, parent)
    prog.setWindowTitle("Saving Prompt with Resources")
    prog.setWindowModality(Qt.WindowModality.WindowModal)
    prog.setMinimumDuration(0)
    prog.setMinimumWidth(420)
    prog.setAutoClose(False)
    prog.setAutoReset(False)
    prog.setValue(0)

    worker = _PromptExportWorker(
        plan,
        output_dir,
        bundle_name,
        True,
        include_report_pdf,
        include_labels_jsonl,
        pre_rendered,
        parent=parent,
    )
    outcome: dict[str, Any] = {"status": "", "payload": None}

    def _on_progress(done_b: int, total_b: int, text: str) -> None:
        tkb = max(1, (total_b + 1023) // 1024)
        dkb = min(tkb, (done_b + 1023) // 1024)
        prog.setMaximum(tkb)
        prog.setValue(dkb)
        prog.setLabelText(f"{text}\n{format_bytes(done_b)} / {format_bytes(total_b)}")

    def _on_done(res: PromptExportResult) -> None:
        outcome["status"] = "ok"
        outcome["payload"] = res
        prog.accept()

    def _on_cancel() -> None:
        outcome["status"] = "cancelled"
        prog.accept()

    def _on_error(msg: str) -> None:
        outcome["status"] = "error"
        outcome["payload"] = msg
        prog.accept()

    worker.progress.connect(_on_progress)
    worker.completed.connect(_on_done)
    worker.cancelled.connect(_on_cancel)
    worker.failed.connect(_on_error)
    prog.canceled.connect(worker.cancel)

    worker.start()
    prog.exec()
    worker.wait()

    # If PDF rendering was deferred to the GUI thread (Resources mode), render & verify now
    if outcome["status"] == "ok" and isinstance(outcome["payload"], PromptExportResult):
        res: PromptExportResult = outcome["payload"]
        vdata = res.verification or {}
        pdf_ctx = vdata.get("_pdf_context")
        if pdf_ctx is not None:
            try:
                html_text, img_res = build_report_html_and_resources(
                    plan,
                    res.bundle_dir,
                    bundle_name=pdf_ctx["effective_name"],
                    include_resources=True,
                    copied_file_rel=pdf_ctx["copied_file_rel"],
                    shot_entries=pdf_ctx["shot_entries"],
                    shot_rel_map=pdf_ctx["shot_rel_map"],
                    file_mark_exports=pdf_ctx["file_mark_exports"],
                    now_dt=pdf_ctx["now_dt"],
                )
                res.report_path = render_report_pdf(res.bundle_dir / "report.pdf", html_text, img_res)
                res.verification = verify_export_bundle(
                    res.bundle_dir,
                    include_resources=True,
                    include_report_pdf=include_report_pdf,
                    include_labels_jsonl=include_labels_jsonl,
                    copied_files=res.copied_files,
                    shot_entries=vdata.get("_shot_entries", []),
                    file_mark_exports=vdata.get("_file_mark_exports", {}),
                    missing_files=res.missing_files,
                    missing_screenshots=res.missing_screenshots,
                    failed_files=res.failed_files,
                    forbidden_abs_paths=vdata.get("_forbidden_abs_paths", []),
                    report_html_text=html_text,
                )
            except Exception as exc:
                return "error", f"Could not generate report.pdf: {exc}"

    return outcome["status"] or "cancelled", outcome["payload"]
