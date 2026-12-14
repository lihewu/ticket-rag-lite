@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0.." || goto failed

echo [1/2] 正在增量入库并补齐缺失向量
".venv\python.exe" -m src.ingest --embed
if errorlevel 1 goto failed

echo [2/2] 正在创建并验证 SQLite 在线备份
".venv\python.exe" -m scripts.backup_kb
if errorlevel 1 goto failed

echo 同步和备份已完成。
pause
exit /b 0

:failed
echo 操作未完成，请检查上方报错后重试。
pause
exit /b 1
