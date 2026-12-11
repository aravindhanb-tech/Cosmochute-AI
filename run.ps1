$ErrorActionPreference = "Stop"
Start-Process python -ArgumentList "app.py" -WorkingDirectory $PSScriptRoot
Start-Process npm -ArgumentList "run dev" -WorkingDirectory (Join-Path $PSScriptRoot "frontend")
Write-Host "Agentic OS Backend -> http://127.0.0.1:8010"
Write-Host "Mission Control UI -> http://localhost:3000"
