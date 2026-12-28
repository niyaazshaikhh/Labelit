# Create or update the Desktop shortcut for Labelit
$ErrorActionPreference = "Stop"

$appDir = Split-Path -Parent $PSScriptRoot
$iconPath = Join-Path $appDir "app\assets\app_icon.ico"
$pythonW = Join-Path $env:LOCALAPPDATA "Labelit\.venv\Scripts\pythonw.exe"
$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "Labelit.lnk"

if (-not (Test-Path $pythonW)) {
    throw "pythonw.exe not found at $pythonW"
}
if (-not (Test-Path $iconPath)) {
    throw "App icon not found at $iconPath"
}

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($shortcutPath)
$sc.TargetPath = $pythonW
$sc.Arguments = "-m app.main"
$sc.WorkingDirectory = $appDir
$sc.IconLocation = "$iconPath,0"
$sc.Description = "Labelit — Offline Design File Labeling App"
$sc.Save()

Write-Output "Created shortcut: $shortcutPath"
