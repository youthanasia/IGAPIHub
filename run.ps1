# Start the dashboard at http://localhost:8000. Sets itself up on first run.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = ".\.venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "First run: setting up (takes a minute)..."
    python -m venv .venv
}
# Install or update libraries whenever requirements.txt changes (e.g. after git pull).
$stamp = ".venv\requirements.installed"
if (-not (Test-Path $stamp) -or (Get-Item requirements.txt).LastWriteTime -gt (Get-Item $stamp).LastWriteTime) {
    & $py -m pip install -q --disable-pip-version-check -r requirements.txt
    New-Item -ItemType File -Force $stamp | Out-Null
}
if (-not (Test-Path .env)) { Copy-Item .env.example .env }

Start-Process "http://localhost:8000"
& $py -m uvicorn app.main:app --reload --port 8000
