@echo off
cd /d "%~dp0.."
if exist "runtime\python.exe" (
    "runtime\python.exe" "pc\run_panel.py" %*
) else (
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3 "pc\run_panel.py" %*
    ) else (
        python "pc\run_panel.py" %*
    )
)
if errorlevel 1 pause
