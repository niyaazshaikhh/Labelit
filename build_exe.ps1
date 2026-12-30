<#
.SYNOPSIS
    Build the standalone Windows executable (Labelit.exe) and portable release ZIP.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\build_exe.ps1
#>
param(
    [string]$OutDir = "",
    [switch]$SkipZip
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot

$PyExe = $null
foreach ($cand in @(
    $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Labelit\.venv\Scripts\python.exe" }),
    (Join-Path $RepoRoot ".venv\Scripts\python.exe")
)) {
    if ($cand -and (Test-Path $cand)) {
        $PyExe = $cand
        break
    }
}
if (-not $PyExe) {
    throw "Labelit virtual environment not found. Run install.ps1 -IncludeDev first."
}

# Read version directly from app/__init__.py
$Version = & $PyExe -c "import sys; sys.path.insert(0, r'$RepoRoot'); from app import __version__; print(__version__)"
$Version = $Version.Trim()
Write-Host "== Building Labelit v$Version ==" -ForegroundColor Cyan

# Ensure PyInstaller is installed
& $PyExe -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv pip install --python $PyExe "pyinstaller>=6.10,<7"
    } else {
        & $PyExe -m pip install "pyinstaller>=6.10,<7"
    }
    if ($LASTEXITCODE -ne 0) { throw "Failed to install PyInstaller." }
}

$BuildRoot = if ($OutDir) { $OutDir } else { Join-Path $RepoRoot "dist" }
$WorkRoot = Join-Path $RepoRoot "build"

Push-Location $RepoRoot
try {
    & $PyExe -m PyInstaller --noconfirm --clean --distpath $BuildRoot --workpath $WorkRoot (Join-Path $RepoRoot "Labelit.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

    $ExePath = Join-Path $BuildRoot "Labelit\Labelit.exe"
    if (-not (Test-Path $ExePath)) {
        throw "Expected executable not found: $ExePath"
    }
    Write-Host "Built: $ExePath" -ForegroundColor Green

    if (-not $SkipZip) {
        $ZipName = "Labelit-v$Version-windows-x64.zip"
        $ZipPath = Join-Path $BuildRoot $ZipName
        if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
        Write-Host "Packaging portable ZIP: $ZipPath ..." -ForegroundColor Cyan
        Compress-Archive -Path (Join-Path $BuildRoot "Labelit\*") -DestinationPath $ZipPath -CompressionLevel Optimal
        $SizeMB = [math]::Round((Get-Item $ZipPath).Length / 1MB, 1)
        Write-Host "Created: $ZipPath ($SizeMB MB)" -ForegroundColor Green
    }
} finally {
    Pop-Location
}
