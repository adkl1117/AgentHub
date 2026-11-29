@echo off
rem Start AgentHub from this code folder. Data, logs and local config live in AGENTHUB_HOME
rem (default D:\AgentHub). Keep this file ASCII-only: cmd misparses UTF-8 lines.
set "AGENTHUB_CODE=%~dp0"
if "%AGENTHUB_CODE:~-1%"=="\" set "AGENTHUB_CODE=%AGENTHUB_CODE:~0,-1%"
if not defined AGENTHUB_HOME set "AGENTHUB_HOME=D:\AgentHub"
if not defined AGENTHUB_PORT set "AGENTHUB_PORT=8765"
set "PYTHONUTF8=1"
set "URL=http://127.0.0.1:%AGENTHUB_PORT%/"

rem Already running: just open the console instead of starting a second server.
netstat -ano | findstr LISTENING | findstr /c:"127.0.0.1:%AGENTHUB_PORT% " >nul
if not errorlevel 1 (
  echo AgentHub is already running: opening %URL%
  start "" "%URL%"
  exit /b 0
)

if not exist "%AGENTHUB_CODE%\.venv\Scripts\python.exe" (
  echo Not installed yet. Run: powershell -ExecutionPolicy Bypass -File scripts\install.ps1
  pause
  exit /b 1
)
rem bin\claude.cmd and bin\codex.cmd are only used when no standalone CLI is on PATH.
set "PATH=%PATH%;%AGENTHUB_CODE%\bin"
cd /d "%AGENTHUB_CODE%"
start "" /b cmd /c "timeout /t 3 >nul & start %URL%"
"%AGENTHUB_CODE%\.venv\Scripts\python.exe" -m agenthub
pause
