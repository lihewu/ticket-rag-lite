@echo off
cd /d "%~dp0.."
".venv\python.exe" -m src.rag_api %*
