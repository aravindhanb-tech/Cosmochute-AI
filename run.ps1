$ErrorActionPreference = "Stop"
# Python 3.12 virtual environment (.venv) holds every backend package; fall back to the global python if it is missing
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
Start-Process $py -ArgumentList "app.py" -WorkingDirectory $PSScriptRoot
Start-Process npm -ArgumentList "run dev" -WorkingDirectory (Join-Path $PSScriptRoot "frontend")
Write-Host "Agentic OS Backend -> http://127.0.0.1:8010"
Write-Host "Mission Control UI -> http://localhost:3000"
