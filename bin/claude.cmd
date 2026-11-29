@echo off
rem AgentHub: run the Claude Code CLI bundled with the Claude desktop app (used only when no standalone claude is on PATH)
set "CLAUDE_EXE="
for /f "delims=" %%i in ('powershell -NoProfile -Command "(Get-ChildItem \"$env:LOCALAPPDATA\Claude-Data\*\claude-code\*\*\claude.exe\" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName"') do set "CLAUDE_EXE=%%i"
if not exist "%CLAUDE_EXE%" (
  echo claude.cmd: Claude desktop app's bundled CLI not found; install Claude Code or put claude on PATH 1>&2
  exit /b 9009
)
"%CLAUDE_EXE%" %*
