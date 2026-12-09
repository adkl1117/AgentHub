@echo off
rem AgentHub launcher: double-click to start. Keep this file ASCII-only (cmd misparses UTF-8 lines).
rem - already running -> just opens the console
rem - first run -> puts an "AgentHub" shortcut on your desktop
chcp 65001 >nul
title AgentHub
set "AGENTHUB_CODE=%~dp0"
if "%AGENTHUB_CODE:~-1%"=="\" set "AGENTHUB_CODE=%AGENTHUB_CODE:~0,-1%"
if not defined AGENTHUB_HOME set "AGENTHUB_HOME=D:\AgentHub"
if not defined AGENTHUB_PORT set "AGENTHUB_PORT=8765"
set "PYTHONUTF8=1"
set "PY=%AGENTHUB_CODE%\.venv\Scripts\python.exe"
set "URL=http://127.0.0.1:%AGENTHUB_PORT%/"

rem Already running: just open the console instead of starting a second server.
netstat -ano | findstr LISTENING | findstr /c:"127.0.0.1:%AGENTHUB_PORT% " >nul
if not errorlevel 1 (
  echo AgentHub is already running: opening %URL%
  start "" "%URL%"
  timeout /t 2 >nul
  exit /b 0
)

if not exist "%PY%" (
  echo Not installed yet. Run: powershell -ExecutionPolicy Bypass -File scripts\install.ps1
  pause
  exit /b 1
)
cd /d "%AGENTHUB_CODE%"

rem Desktop shortcut (only created once).
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=[Environment]::GetFolderPath('Desktop'); $l=Join-Path $d 'AgentHub.lnk'; if(-not (Test-Path $l)){ $s=(New-Object -ComObject WScript.Shell).CreateShortcut($l); $s.TargetPath='%AGENTHUB_CODE%\start.bat'; $s.WorkingDirectory='%AGENTHUB_CODE%'; $s.Save(); Write-Host 'Desktop shortcut created: AgentHub' }"

rem bin\claude.cmd and bin\codex.cmd are only used when no standalone CLI is on PATH.
set "PATH=%PATH%;%AGENTHUB_CODE%\bin"
start "" /b cmd /c "timeout /t 3 >nul & start %URL%"
echo Starting AgentHub. Keep this window open; close it to stop AgentHub.
"%PY%" -m agenthub
pause
