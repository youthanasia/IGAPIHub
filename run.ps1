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

# Listen on the network only when other computers are explicitly allowed in .env.
$listen = "127.0.0.1"
if (Select-String -Path .env -Pattern '^\s*ALLOWED_CLIENTS\s*=\s*\S' -Quiet) {
    $listen = "0.0.0.0"
    Write-Host "ALLOWED_CLIENTS is set: listening on the network (only those computers are let in)."
}

Start-Process "http://localhost:8000"
& $py -m uvicorn app.main:app --reload --host $listen --port 8000
