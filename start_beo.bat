@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "scripts\start_beo.py" %*
) else (
    python "scripts\start_beo.py" %*
)
