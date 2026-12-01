# Windows PowerShell runner for the capcheck exercise (Python 3.12, stdlib only).
# Usage:  ./scripts/run_checks.ps1            # pipeline + full test suite
#         ./scripts/run_checks.ps1 -TestsOnly
param(
    [switch]$TestsOnly,
    [int]$KMax = 8,
    [int]$EnumKMax = 4
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONPATH = $Root

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) {
    $candidate = 'D:\python\python3.12.0\python.exe'
    if (Test-Path $candidate) { $python = $candidate } else { throw 'Python 3.12 not found on PATH' }
}
Write-Host "Using Python: $python"
& $python --version

if (-not $TestsOnly) {
    Write-Host ""
    Write-Host "=== Running analysis pipeline (run_demo.py) ===" -ForegroundColor Cyan
    & $python run_demo.py --k-max $KMax --enum-k-max $EnumKMax
    if ($LASTEXITCODE -ne 0) { throw "pipeline failed with exit code $LASTEXITCODE" }
}

Write-Host ""
Write-Host "=== Running unittest suite ===" -ForegroundColor Cyan
& $python -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "tests failed with exit code $LASTEXITCODE" }

Write-Host ""
Write-Host "All checks passed." -ForegroundColor Green
