<#
.SYNOPSIS
    Launch Labelit using the installed virtual environment.
    If the environment does not exist yet, runs install.ps1 automatically.
#>
param(
    [switch]$Console
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot

$Candidates = @()
if ($env:LOCALAPPDATA) {
    $Candidates += (Join-Path $env:LOCALAPPDATA "Labelit\.venv\Scripts")
}
$Candidates += (Join-Path $RepoRoot ".venv\Scripts")

$PyExe = $null
foreach ($dir in $Candidates) {
    $gui = Join-Path $dir "pythonw.exe"
    $cli = Join-Path $dir "python.exe"
    if (-not $Console -and (Test-Path $gui)) {
        $PyExe = $gui
        break
    }
    if (Test-Path $cli) {
        $PyExe = $cli
        break
    }
}

if (-not $PyExe) {
    Write-Host "Labelit environment not found. Running install.ps1 first..." -ForegroundColor Yellow
    & (Join-Path $RepoRoot "install.ps1")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $DefaultDir = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Labelit\.venv\Scripts" } else { Join-Path $RepoRoot ".venv\Scripts" }
    $PyExe = if (-not $Console -and (Test-Path (Join-Path $DefaultDir "pythonw.exe"))) {
        Join-Path $DefaultDir "pythonw.exe"
    } else {
        Join-Path $DefaultDir "python.exe"
    }
}

Push-Location $RepoRoot
try {
    if ($Console) {
        & $PyExe -m app.main
    } else {
        Start-Process -FilePath $PyExe -ArgumentList "-m", "app.main" -WorkingDirectory $RepoRoot | Out-Null
    }
} finally {
    Pop-Location
}
