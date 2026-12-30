"""The Labelit name uses a small, bundled display font."""

from functools import cache
from pathlib import Path

from PySide6.QtGui import QFontDatabase


@cache
def load_wordmark_font() -> bool:
    """Register the font for this process on first use in About or a PDF."""
    path = Path(__file__).resolve().parent / "assets" / "LabelitFold-Bold.ttf"
    font_id = QFontDatabase.addApplicationFont(str(path))
    return font_id >= 0 and "Labelit Fold" in QFontDatabase.applicationFontFamilies(font_id)
