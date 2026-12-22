@echo off
cd /d "%~dp0"
chcp 65001 >nul
".venv\python.exe" -B -X utf8 -m tools.auto_preview
if errorlevel 1 pause
