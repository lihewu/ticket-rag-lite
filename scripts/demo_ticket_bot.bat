@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
".venv\python.exe" -B -X utf8 -m ticket_bot --demo
set "code=%errorlevel%"
pause
exit /b %code%
