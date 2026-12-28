"""Short, plain-English first-run guide dialog."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)


class QuickGuideDialog(QDialog):
    """Four-step quick start shown once on first run and available under Guide/Help."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Quick Start Guide")
        self.resize(470, 320)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        title = QLabel("Welcome to Labelit")
        title.setObjectName("titleLabel")
        lay.addWidget(title)

        body = QLabel(
            "<b>Your original files are never changed.</b> Everything stays offline on this PC.<br><br>"
            "<b>1. Browse</b> — Open folders in <i>Files</i>. Switch between <i>List</i> and <i>Thumbnails</i>.<br><br>"
            "<b>2. Label</b> — Click a file to set its status, client/brand, and note. Changes autosave. "
            "Open <i>More details</i> when you want product, type, production, or tags.<br><br>"
            "<b>3. Group as a Job</b> — Use <i>+ Job</i> on the left to collect design, Dai, Punch, Sheet, "
            "and confirmed files from any folders into one set.<br><br>"
            "<b>4. Link with @</b> — Type <b>@</b> inside a note to link another labeled file. "
            "Hover to peek at its thumbnail and note, click to open it, and press <i>← Back</i> to return.<br><br>"
            "<b>Shortcuts:</b> <code>Ctrl+K</code> Command List · <code>Ctrl+F</code> Search All · "
            "<code>Ctrl+Z</code> Undo · <code>F5</code> Refresh"
        )
        body.setWordWrap(True)
        lay.addWidget(body, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        btns.accepted.connect(self.accept)
        lay.addWidget(btns)
