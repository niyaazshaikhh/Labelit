# Single-command verification gate for Labelit (Phases 1-10 roadmap suite)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:QT_QPA_PLATFORM = "offscreen"
$py = "$env:LOCALAPPDATA\Labelit\.venv\Scripts\python.exe"

Write-Host "Running Labelit verification gate..." -ForegroundColor Cyan
& $py -m pytest `
    tests/test_db_phase2.py `
    tests/test_event_bus_phase3.py `
    tests/test_perf_phase4.py `
    tests/test_domain_packs_phase5.py `
    tests/test_file_adapters_phase6.py `
    tests/test_workbench_phase7.py `
    tests/test_design_guardrails_phase9.py `
    tests/test_export_v2_phase10.py `
    -v

if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
Write-Host "ALL VERIFICATION GATES PASSED." -ForegroundColor Green
