@echo off
setlocal
if "%~1"=="" goto usage

where py.exe >nul 2>&1
if errorlevel 1 goto use_python
py -3 "%~dp0pack_app.py" "%~f1"
goto finish

:use_python
python "%~dp0pack_app.py" "%~f1"

:finish
set "result=%errorlevel%"
pause
exit /b %result%

:usage
echo Drag the ClockLink APP HEX onto Export-clkfw.cmd.
pause
exit /b 2
