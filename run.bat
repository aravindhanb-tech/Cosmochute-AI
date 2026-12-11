@echo off
start "Agentic OS Backend (8010)" cmd /k python app.py
cd frontend
start "Agentic OS UI (3000)" cmd /k npm run dev
timeout /t 3 /nobreak >nul
start http://localhost:3000
