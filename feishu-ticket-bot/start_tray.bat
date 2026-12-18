@echo off
cd /d "%~dp0"
start "" ".venv\pythonw.exe" -B -X utf8 main.py --tray
