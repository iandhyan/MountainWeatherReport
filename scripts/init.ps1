# Set the app up on Windows:  .\scripts\init.ps1 [--dev] [--no-ingest] [--yes] [--supabase] [--start]
# Finds a Python 3.11+ and hands over to scripts\init.py (which does all the work and is the same on every platform).
# If PowerShell refuses to run it:  powershell -ExecutionPolicy Bypass -File .\scripts\init.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$check = "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
# the `py` launcher first (it picks installed versions), then plain python
$candidates = @(@("py", "-3.13"), @("py", "-3.12"), @("py", "-3.11"), @("python3"), @("python"))
foreach ($c in $candidates) {
    if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
    $extra = @($c | Select-Object -Skip 1)
    & $c[0] @extra -c $check 2>$null
    if ($LASTEXITCODE -eq 0) {
        & $c[0] @extra scripts\init.py @args
        exit $LASTEXITCODE
    }
}
Write-Host "Python 3.11 or newer is required and was not found." -ForegroundColor Red
Write-Host "Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') and run this again."
exit 1
