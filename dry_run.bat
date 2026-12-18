@echo off
cd /d "%~dp0"
chcp 65001 >nul
".venv\python.exe" -B -X utf8 main.py --check
".venv\python.exe" -B -X utf8 main.py --demo
pause
