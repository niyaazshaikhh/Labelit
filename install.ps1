<#
.SYNOPSIS
    One-command Windows installer for Labelit.
    Creates a local virtual environment outside the repo (default: %LOCALAPPDATA%\Labelit\.venv),
    installs all runtime dependencies, and optionally creates a Desktop shortcut.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -CreateShortcut -IncludeDev
#>
param(
    [switch]$CreateShortcut,
    [switch]$IncludeDev,
    [string]$VenvPath = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot

if (-not $VenvPath) {
    if ($env:LOCALAPPDATA) {
        $VenvPath = Join-Path $env:LOCALAPPDATA "Labelit\.venv"
    } else {
        $VenvPath = Join-Path $RepoRoot ".venv"
    }
}

Write-Host "== Labelit Setup ==" -ForegroundColor Cyan
Write-Host "Repo : $RepoRoot"
Write-Host "Venv : $VenvPath"

# Locate Python 3.11+
$PyCmd = $null
foreach ($cand in @("py -3.13", "py -3.12", "py -3.11", "py -3", "python")) {
    try {
        $parts = $cand -split " "
        $exe = $parts[0]
        $args = @()
        if ($parts.Length -gt 1) { $args = $parts[1..($parts.Length - 1)] }
        $verOut = & $exe @args -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $verOut) {
            $ver = [version]$verOut.Trim()
            if ($ver -ge [version]"3.11") {
                $PyCmd = @{ Exe = $exe; Args = $args; Version = $verOut.Trim() }
                break
            }
        }
    } catch {
        continue
    }
}

if (-not $PyCmd) {
    Write-Host "ERROR: Python 3.11+ was not found on PATH." -ForegroundColor Red
    Write-Host "Install Python 3.12 or 3.13 from https://www.python.org/downloads/ (check 'Add Python to PATH'), then re-run install.ps1."
    exit 1
}

Write-Host "Found Python $($PyCmd.Version)" -ForegroundColor Green

# Create virtual environment if missing
$VenvPython = Join-Path $VenvPath "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $VenvPath) | Out-Null
    Write-Host "Creating virtual environment..." -ForegroundColor Cyan
    & $PyCmd.Exe @($PyCmd.Args) -m venv $VenvPath
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create virtual environment at $VenvPath"
    }
}

Write-Host "Upgrading pip & installing dependencies..." -ForegroundColor Cyan
& $VenvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }

$ReqFile = Join-Path $RepoRoot "requirements.txt"
& $VenvPython -m pip install -r $ReqFile
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

if ($IncludeDev) {
    $DevReq = Join-Path $RepoRoot "requirements-dev.txt"
    & $VenvPython -m pip install -r $DevReq
    if ($LASTEXITCODE -ne 0) { throw "Development dependency installation failed." }
}

# Smoke-check core imports
Write-Host "Verifying Labelit imports..." -ForegroundColor Cyan
Push-Location $RepoRoot
try {
    & $VenvPython -c "import PySide6, PIL; from app import __version__; from app.db.store import DataStore; print('Labelit v' + __version__ + ' ready.')"
    if ($LASTEXITCODE -ne 0) { throw "Import verification failed." }
} finally {
    Pop-Location
}

if ($CreateShortcut) {
    $Desktop = [Environment]::GetFolderPath("Desktop")
    $ShortcutPath = Join-Path $Desktop "Labelit.lnk"
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = Join-Path $RepoRoot "run.bat"
    $Shortcut.WorkingDirectory = $RepoRoot
    $IconPath = Join-Path $RepoRoot "app\assets\app_icon.ico"
    if (Test-Path $IconPath) {
        $Shortcut.IconLocation = $IconPath
    }
    $Shortcut.Description = "Launch Labelit"
    $Shortcut.Save()
    Write-Host "Created Desktop shortcut: $ShortcutPath" -ForegroundColor Green
}

Write-Host ""
Write-Host "Installation complete!" -ForegroundColor Green
Write-Host "Launch with:  .\run.bat   or   powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1"
