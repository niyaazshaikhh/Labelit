# Set up Labelit

[Back to the tour](../README.md) · [User guide](USER_GUIDE.md) · [Contributing](../CONTRIBUTING.md)

## Windows download

Use the [latest release](https://github.com/niyaazshaikhh/Labelit/releases/latest) on Windows 10 or 11 x64. Download the Windows ZIP, extract the whole folder and open `Labelit.exe`. Keep the files beside the executable together. The ZIP includes the runtime.

## Source installation

Install Git and Python 3.11 or newer. Open PowerShell and run the commands below. The installer needs an internet connection to download dependencies. Labelit runs offline afterwards.

```powershell
git clone https://github.com/niyaazshaikhh/Labelit.git
cd Labelit
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -CreateShortcut
```

Omit `-CreateShortcut` to skip the desktop shortcut. The installer creates a virtual environment at `%LOCALAPPDATA%\Labelit\.venv`. Start the app with the shortcut or `run.bat`. To see startup errors, use the console launcher.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -Console
```

### Manual environment

From the repository root, run these commands instead of the installer if you manage your own Python setup.

```powershell
python -m venv "$env:LOCALAPPDATA\Labelit\.venv"
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m pip install -r requirements.txt
& "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe" -m app.main
```

## Set your folders

Open **Tools → Settings & Backups** with **Ctrl+,**. Choose your library root, backup destination and export folder. Keep backups outside the project. If you move the library, preserve the paths under its root and select the new root.

[Storage, backups and recovery](USER_GUIDE.md#12-backups-restore--moving-pcs) · [Troubleshooting](USER_GUIDE.md#13-troubleshooting-faq)

## Build a Windows ZIP

From the repository root, run the build script.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build_exe.ps1
```

The executable and versioned Windows ZIP appear under `dist\`. See the [verification commands](../CONTRIBUTING.md#development-setup) before distributing a build.

## Documentation assets

The examples use synthetic files. To refresh the local star chart, sign in to GitHub CLI with read access to Labelit and run `python scripts/star_history.py` from the repository root. Commit the updated `docs/visuals/stars.csv` and `stars.svg` together. Each entry records the total for a UTC date. Running it again on the same date replaces that day's count. The chart shows recorded snapshots only.

## Libraries and licenses

| Component | Role | License |
| --- | --- | --- |
| Python | Runtime | PSF License |
| PySide6 | Desktop UI and rendering | LGPLv3 |
| Pillow | Image validation and thumbnails | MIT-CMU |
| [Lucide](../app/assets/icons/lucide/LICENSE) | Interface icons | ISC |
| SQLite | Local storage | Public domain |
| pytest | Test suite | MIT |
