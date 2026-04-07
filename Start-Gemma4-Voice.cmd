@echo off
setlocal

set "APP_DIR=%~dp0"
set "OLLAMA_EXE=C:\Users\Rami\Apps\Ollama\ollama.exe"
set "EDGE_EXE=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
set "PYTHON_EXE=%APP_DIR%\.venv\Scripts\python.exe"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "if (-not (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -FilePath '%OLLAMA_EXE%' -ArgumentList 'serve' -WindowStyle Hidden }"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "if (-not (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -FilePath '%PYTHON_EXE%' -ArgumentList '""%APP_DIR%server.py""' -WindowStyle Hidden -WorkingDirectory '%APP_DIR%' }"

timeout /t 2 /nobreak >nul

if exist "%EDGE_EXE%" (
  start "" "%EDGE_EXE%" --app="http://127.0.0.1:8765"
) else (
  start "" "http://127.0.0.1:8765"
)
