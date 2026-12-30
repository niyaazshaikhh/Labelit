"""Single Save Prompt dialog with References and portable Resources modes."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QWidget,
)

from app.services.prompt_export import (
    ExportCancelledError,
    PromptExportResult,
    _build_rendered_image_cache,
    execute_workspace_prompt_plan,
    format_bytes,
)
from app.services.win_nav import (
    get_network_drive_roots,
    is_network_or_unc_path,
    validate_windows_folder_name,
)
from app.ui.dialog_base import (
    StyledDialog,
    StyledProgressDialog,
    field_label,
    make_action_button,
    make_section,
)
from app.ui.theme import theme_colors

_UNWINDING_WORKERS: list[_PromptExportWorker] = []


def _release_unwinding_worker(worker: _PromptExportWorker) -> None:
    try:
        _UNWINDING_WORKERS.remove(worker)
    except ValueError:
        pass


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


class SavePromptDialog(StyledDialog):
    """One window for Export: name, remembered save location + Browse, and optional mode."""

    def __init__(
        self,
        plan: dict[str, Any],
        default_name: str,
        initial_dir: str,
        parent: QWidget | None = None,
        *,
        fixed_mode: str | None = None,  # "references" | "resources" | None (legacy radio)
    ):
        self._plan = plan
        self._fixed_mode = fixed_mode if fixed_mode in ("references", "resources") else None
        if self._fixed_mode == "resources":
            title_txt = "Export with Resources"
            subtitle_txt = "Portable copies · Relative paths only · Never overwrites"
            hdr_icon = "folder-output"
        elif self._fixed_mode == "references":
            title_txt = "Export with References"
            subtitle_txt = "Paths only · Originals are never modified or overwritten"
            hdr_icon = "file-text"
        else:
            title_txt = "Save Prompt"
            subtitle_txt = "Originals are never modified or overwritten"
            hdr_icon = "save"
        super().__init__(title_txt, subtitle_txt, hdr_icon, parent=parent)
        self.setModal(True)
        self._net_roots: set[str] = {os.path.normcase(r) for r in get_network_drive_roots()}

        # Section 1: Output
        sec_out, out_l = make_section("folder-output", "Output")
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.name_edit = QLineEdit(default_name)
        self.name_edit.setPlaceholderText("Prompt folder name")
        form.addRow(field_label("tag", "Name", "Folder name created inside your save location"), self.name_edit)

        self.name_error_lbl = QLabel("")
        self.name_error_lbl.setObjectName("dlgDanger")
        self.name_error_lbl.setWordWrap(True)
        self.name_error_lbl.setVisible(False)
        form.addRow("", self.name_error_lbl)

        loc_row = QHBoxLayout()
        loc_row.setSpacing(6)
        self.dir_edit = QLineEdit(initial_dir)
        self.dir_edit.setPlaceholderText("Choose folder where the prompt folder will be saved")
        self.browse_btn = make_action_button("Browse…", "folder-open", tooltip="Choose save folder")
        self.browse_btn.clicked.connect(self._browse_dir)
        loc_row.addWidget(self.dir_edit, 1)
        loc_row.addWidget(self.browse_btn)
        form.addRow(field_label("folder", "Location", "Remembered between exports"), loc_row)

        self.dir_error_lbl = QLabel("")
        self.dir_error_lbl.setObjectName("dlgDanger")
        self.dir_error_lbl.setWordWrap(True)
        self.dir_error_lbl.setVisible(False)
        form.addRow("", self.dir_error_lbl)
        out_l.addLayout(form)

        self.git_warn_label = QLabel("")
        self.git_warn_label.setObjectName("dlgWarn")
        self.git_warn_label.setWordWrap(True)
        self.git_warn_label.setVisible(False)
        out_l.addWidget(self.git_warn_label)
        self.body_layout.addWidget(sec_out)

        # Optional mode chooser (hidden when opened via a dedicated Export button)
        sec_mode, mode_l = make_section("layers", "Mode")
        self.radio_refs = QRadioButton("Save with References (paths only)")
        self.radio_refs.setChecked(self._fixed_mode != "resources")
        refs_desc = QLabel(
            "Saves prompt.md with original file paths and images/ for screenshots. No design files are copied."
        )
        refs_desc.setObjectName("dlgMuted")
        refs_desc.setWordWrap(True)
        refs_desc.setContentsMargins(22, 0, 0, 4)

        self.radio_res = QRadioButton("Save with Resources (portable copy)")
        self.radio_res.setChecked(self._fixed_mode == "resources")
        res_desc = QLabel(
            "Copies every file into resources/ with relative paths only so the whole folder can be moved."
        )
        res_desc.setObjectName("dlgMuted")
        res_desc.setWordWrap(True)
        res_desc.setContentsMargins(22, 0, 0, 0)
        mode_l.addWidget(self.radio_refs)
        mode_l.addWidget(refs_desc)
        mode_l.addWidget(self.radio_res)
        mode_l.addWidget(res_desc)
        sec_mode.setVisible(self._fixed_mode is None)
        self.body_layout.addWidget(sec_mode)

        # Section 2: Include
        sec_inc, inc_l = make_section("layers", "Include")
        self.chk_report_pdf = QCheckBox("report.pdf — readable report with previews && numbered legends")
        self.chk_report_pdf.setChecked(True)
        self.chk_labels_jsonl = QCheckBox("labels.jsonl — structured training data (schema v0.2)")
        self.chk_labels_jsonl.setChecked(True)
        inc_l.addWidget(self.chk_report_pdf)
        inc_l.addWidget(self.chk_labels_jsonl)
        self.body_layout.addWidget(sec_inc)

        # Summary strip
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("dlgSummary")
        self.summary_label.setWordWrap(True)
        self.body_layout.addWidget(self.summary_label)

        # Footer
        self.set_footer_hint("Safe export · Never overwrites", "circle-check", self._palette_colors()["saved_fg"])
        self.footer_layout.addStretch(1)
        self.cancel_btn = make_action_button("Cancel", "x")
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = make_action_button(title_txt, hdr_icon, primary=True, default=True)
        self.save_btn.clicked.connect(self._on_save_clicked)
        self.footer_layout.addWidget(self.cancel_btn)
        self.footer_layout.addWidget(self.save_btn)
        self.set_preferred_size(620, None)

        self.radio_refs.toggled.connect(self._update_summary)
        self.radio_res.toggled.connect(self._update_summary)
        self.name_edit.textChanged.connect(lambda _t: self._set_field_error(self.name_edit, self.name_error_lbl, ""))
        self.dir_edit.textChanged.connect(self._on_dir_text_changed)
        self._update_summary()
        self._update_git_warning()

    def _palette_colors(self) -> dict[str, str]:
        is_light = self.palette().window().color().lightness() >= 128
        return theme_colors("light" if is_light else "dark")

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "summary_label"):
            self._update_summary()

    def _set_field_error(self, edit: QLineEdit, lbl: QLabel, msg: str) -> None:
        c = self._palette_colors()
        if msg:
            lbl.setText(msg)
            lbl.setStyleSheet(f"color: {c['dlg_danger']}; font-size: 8pt; font-weight: 600;")
            lbl.setVisible(True)
            edit.setStyleSheet(f"border: 1px solid {c['dlg_danger']};")
        else:
            lbl.setText("")
            lbl.setVisible(False)
            edit.setStyleSheet("")

    def _on_dir_text_changed(self, _text: str) -> None:
        self._set_field_error(self.dir_edit, self.dir_error_lbl, "")
        self._update_git_warning()

    def _browse_dir(self) -> None:
        start = self.dir_edit.text().strip() or str(Path.home())
        if is_network_or_unc_path(start, self._net_roots) or not Path(start).is_dir():
            start = str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose Save Location", start)
        if chosen:
            self.dir_edit.setText(chosen)

    def _update_git_warning(self) -> None:
        raw = self.dir_edit.text().strip()
        if not raw or is_network_or_unc_path(raw, self._net_roots):
            self.git_warn_label.setVisible(False)
            return
        folder = Path(raw)
        if _looks_inside_git_outside_output(folder):
            self.git_warn_label.setText(
                "Note: this folder is inside a Git repo outside output/. Never commit saved prompt output to Git."
            )
            self.git_warn_label.setVisible(True)
        elif not folder.exists() and not folder.parent.exists():
            self.git_warn_label.setText(
                "Note: this location and its parent folder do not exist yet — they will be created on export."
            )
            self.git_warn_label.setVisible(True)
        else:
            self.git_warn_label.setVisible(False)

    def _update_summary(self) -> None:
        plan = self._plan
        c = self._palette_colors()
        existing_files = [r for r in plan["resource_map"].values() if r["exists"]]
        raw_missing_files = list(plan.get("missing_files") or [])
        offline_files: list[dict[str, Any]] = list(plan.get("offline_files") or [])
        seen_offline = {str(m.get("id") or m.get("name") or "") for m in offline_files}
        missing_files: list[dict[str, Any]] = []
        for m in raw_missing_files:
            m_path = str(m.get("path") or m.get("abs_path") or m.get("resolved_path") or "")
            if m.get("kind") == "offline" or is_network_or_unc_path(m_path, self._net_roots):
                key = str(m.get("id") or m.get("name") or "")
                if key not in seen_offline:
                    seen_offline.add(key)
                    offline_files.append(m)
            else:
                missing_files.append(m)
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

        if offline_files:
            names = ", ".join(m["name"] for m in offline_files[:4])
            if len(offline_files) > 4:
                names += f", +{len(offline_files) - 4} more"
            lines.append(
                f"<span style='color:{c['dlg_warn_fg']};'>Offline SMB file(s) ({len(offline_files)}): {names}</span>"
            )
        if missing_files:
            names = ", ".join(m["name"] for m in missing_files[:4])
            if len(missing_files) > 4:
                names += f", +{len(missing_files) - 4} more"
            lines.append(
                f"<span style='color:{c['dlg_danger']};'>Missing file(s) ({len(missing_files)}): {names}</span>"
            )
        if missing_shots:
            lines.append(
                f"<span style='color:{c['dlg_danger']};'>Missing screenshot(s): {len(missing_shots)}</span>"
            )
        self.summary_label.setText("<br>".join(lines))

    def _on_save_clicked(self) -> None:
        self._set_field_error(self.name_edit, self.name_error_lbl, "")
        self._set_field_error(self.dir_edit, self.dir_error_lbl, "")
        ok = True

        raw_name = self.name_edit.text()
        if raw_name.strip():
            valid_name, name_err = validate_windows_folder_name(raw_name)
            if not valid_name:
                self._set_field_error(self.name_edit, self.name_error_lbl, name_err)
                self.name_edit.setFocus()
                ok = False
        else:
            fallback = str(self._plan.get("ws_name") or "")
            if fallback.strip():
                valid_fb, fb_err = validate_windows_folder_name(fallback)
                if not valid_fb:
                    self._set_field_error(self.name_edit, self.name_error_lbl, fb_err)
                    self.name_edit.setFocus()
                    ok = False

        raw_dir = self.dir_edit.text().strip()
        if not raw_dir:
            self._set_field_error(
                self.dir_edit, self.dir_error_lbl, "Choose a folder to save the export into."
            )
            if ok:
                self.dir_edit.setFocus()
            ok = False

        if not ok:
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
    prog = StyledProgressDialog(
        "Exporting with Resources",
        "Preparing files to copy…",
        maximum=total_kb,
        parent=parent,
    )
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

    def _on_cancel_click() -> None:
        outcome["status"] = "cancelled"
        worker.cancel()

    worker.progress.connect(_on_progress)
    worker.completed.connect(_on_done)
    worker.cancelled.connect(_on_cancel)
    worker.failed.connect(_on_error)
    prog.canceled.connect(_on_cancel_click)

    worker.start()
    prog.exec()
    if not worker.wait(5000):
        worker.cancel()
        if not outcome["status"]:
            outcome["status"] = "cancelled"
        worker.setParent(None)
        _UNWINDING_WORKERS.append(worker)
        worker.finished.connect(lambda w=worker: _release_unwinding_worker(w))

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
