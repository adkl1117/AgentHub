@echo off
chcp 65001 >nul
set "AGENTHUB_HOME=%~dp0"
if "%AGENTHUB_HOME:~-1%"=="\" set "AGENTHUB_HOME=%AGENTHUB_HOME:~0,-1%"
if not exist "%AGENTHUB_HOME%\.venv\Scripts\python.exe" (
  echo 还没安装，请先运行 scripts\install.ps1
  pause
  exit /b 1
)
"%AGENTHUB_HOME%\.venv\Scripts\python.exe" -m agenthub
pause
