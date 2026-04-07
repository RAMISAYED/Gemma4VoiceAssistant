@echo off
setlocal

set "APP_DIR=%~dp0"
set "PYTHONW_EXE=%APP_DIR%\.venv\Scripts\pythonw.exe"
set "SCRIPT_PATH=%APP_DIR%zaki_gui.pyw"

start "" "%PYTHONW_EXE%" "%SCRIPT_PATH%"
