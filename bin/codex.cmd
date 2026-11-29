@echo off
rem AgentHub: run the Codex CLI bundled with the Codex desktop app (used only when no standalone codex is on PATH)
set "CODEX_APP="
for /f "delims=" %%i in ('powershell -NoProfile -Command "(Get-AppxPackage -Name OpenAI.Codex | Sort-Object Version -Descending | Select-Object -First 1).InstallLocation"') do set "CODEX_APP=%%i"
if not exist "%CODEX_APP%\app\resources\codex.exe" (
  echo codex.cmd: Codex desktop app not found; install it or put a standalone codex on PATH 1>&2
  exit /b 9009
)
"%CODEX_APP%\app\resources\codex.exe" %*
