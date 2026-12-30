# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Labelit standalone Windows executable (v0.2.0)."""

from pathlib import Path

block_cipher = None
REPO = Path(SPECPATH)

# Read version directly from app/__init__.py
version = "0.2.0"
for line in (REPO / "app" / "__init__.py").read_text(encoding="utf-8").splitlines():
    if line.strip().startswith("__version__"):
        version = line.split("=", 1)[1].strip().strip('"').strip("'")
        break

datas = [
    (str(REPO / "app" / "assets"), "app/assets"),
    (str(REPO / "app" / "corel_worker"), "app/corel_worker"),
    (str(REPO / "app" / "db" / "schema.sql"), "app/db"),
    (str(REPO / "app" / "domains"), "app/domains"),
]

# Keep bundle lean & fast by excluding unused heavy Qt sub-modules
excludes = [
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtTest",
    "tkinter",
    "unittest",
    "pytest",
]

hiddenimports = [
    # Lazy-imported UI dialogs & services so frozen exe opens every view cleanly
    "app.services.backup",
    "app.services.bundle_export",
    "app.services.cdr_format",
    "app.services.corel_preview",
    "app.services.domain_packs",
    "app.services.export_v2",
    "app.services.file_adapters",
    "app.services.filesystem",
    "app.services.image_render",
    "app.services.labeling_workbench",
    "app.services.prompt_export",
    "app.services.thumbnails",
    "app.services.win_icons",
    "app.services.win_nav",
    "app.services.workflow_export",
    "app.ui.command_palette",
    "app.ui.dialogs",
    "app.ui.guide_dialog",
    "app.ui.label_editor_dialog",
    "app.ui.quick_open_dialog",
    "app.ui.save_prompt_dialog",
    "app.ui.shortcuts_dialog",
    "app.ui.workflow_canvas",
    "app.ui.workflow_details",
    "app.ui.workflow_export_dialog",
    "app.ui.workflow_items",
    "app.ui.workflow_nav",
    "app.ui.workflow_nodes",
    "PIL.Image",
    "PIL.ImageDraw",
    "PIL.ImageFilter",
    "sqlite3",
]

a = Analysis(
    [str(REPO / "app" / "main.py")],
    pathex=[str(REPO)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Labelit",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(REPO / "app" / "assets" / "app_icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="Labelit",
)
