# AgentHub 安装脚本（Windows PowerShell）
# 用法：在代码目录运行   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# 只做：在代码目录建虚拟环境、装依赖，在数据目录（AGENTHUB_HOME，默认 D:\AgentHub）建 data/logs，复制 skill。
# 不会改动三个工具的配置文件。
param(
    [string]$Root = (Resolve-Path "$PSScriptRoot\..").Path,
    [string]$DataHome = $(if ($env:AGENTHUB_HOME) { $env:AGENTHUB_HOME } else { "D:\AgentHub" }),
    [string]$Python = "",
    [switch]$SkipSkills
)
$ErrorActionPreference = "Stop"
Write-Host "AgentHub 代码目录：$Root"
Write-Host "AgentHub 数据目录：$DataHome（data、logs、config\agents.json 和 rules.json 的本机覆盖放这里）"

# 找一个真正能用的 Python 3.10+。PATH 里的 python 可能只是微软商店的占位程序（WindowsApps），要跳过。
function Test-Python([string]$exe) {
    if (-not $exe) { return $false }
    try { & $exe -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null; return ($LASTEXITCODE -eq 0) } catch { return $false }
}
if (-not $Python) {
    $candidates = @()
    foreach ($c in "py", "python", "python3") {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notlike "*\WindowsApps\*") { $candidates += $cmd.Source }
    }
    $candidates += Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "C:\Python3*\python.exe", "D:\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object FullName
    $candidates += "D:\Anaconda3\python.exe", "$env:USERPROFILE\anaconda3\python.exe", "$env:USERPROFILE\miniconda3\python.exe", "C:\ProgramData\anaconda3\python.exe"
    $Python = $candidates | Where-Object { $_ -and (Test-Path $_ -ErrorAction SilentlyContinue) } | Where-Object { Test-Python $_ } | Select-Object -First 1
    if (-not $Python) { throw "没找到 Python 3.10 以上版本。请安装 Python，或用 -Python <python.exe 的完整路径> 指定。" }
}
Write-Host "使用 Python：$Python"
if ($DataHome.Substring(0, 1).ToUpper() -eq "C") {
    Write-Warning "数据目录在 C 盘。按约定应放在 D 盘，例如 D:\AgentHub（设 AGENTHUB_HOME 或用 -DataHome）。继续请按回车，取消请 Ctrl+C。"
    Read-Host | Out-Null
}

# pip 缓存也放在 D 盘，避免写进 C 盘
$env:PIP_CACHE_DIR = Join-Path $DataHome ".cache\pip"
New-Item -ItemType Directory -Force -Path (Join-Path $DataHome "data"), (Join-Path $DataHome "logs"), $env:PIP_CACHE_DIR | Out-Null

$venv = Join-Path $Root ".venv"
if (-not (Test-Path "$venv\Scripts\python.exe")) {
    Write-Host "创建虚拟环境 $venv"
    & $Python -m venv $venv
}
& "$venv\Scripts\python.exe" -m pip install --upgrade pip
& "$venv\Scripts\python.exe" -m pip install -e "$Root[test]"

if (-not $SkipSkills) {
    $skills = Get-ChildItem -Directory (Join-Path $Root "skills")   # agenthub-protocol、agenthub-worker 等全部复制
    $targets = @(
        "$env:USERPROFILE\.claude\skills",            # Claude Code（官方位置）
        "$env:USERPROFILE\.codex\skills",             # Codex（已核对）
        "$env:USERPROFILE\.gemini\config\skills"      # Antigravity 全局（见其内置 skill agy-customizations）
    )
    foreach ($t in $targets) {
        New-Item -ItemType Directory -Force -Path $t | Out-Null
        foreach ($sk in $skills) {
            Copy-Item -Recurse -Force $sk.FullName $t
            Write-Host "已复制 skill 到 $t\$($sk.Name)"
        }
    }
}

Write-Host "`n检查三个命令行是否可用（找不到独立安装的 claude / codex 时，用 bin\ 里调用桌面版自带 CLI 的脚本）："
$env:Path = $env:Path + ";" + (Join-Path $Root "bin")
foreach ($c in "claude", "codex", "agy") {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd) { Write-Host "  [有] $c -> $($cmd.Source)" }
    elseif ($c -eq "agy") { Write-Host "  [无] agy：Windows 版 Antigravity 没有命令行，别的 agent 通过“AgentHub 桥接”调用它（见 config\snippets\antigravity.md）" }
    else { Write-Warning "  [无] $c 不在 PATH 里，调用它会失败" }
}
if (-not $env:DEEPSEEK_API_KEY) { Write-Warning "未设置 DEEPSEEK_API_KEY，codex-deepseek 将不可用" }

Write-Host "`n完成。下一步："
Write-Host "  1. 双击 start.bat 启动服务，浏览器打开 http://127.0.0.1:8765/"
Write-Host "  2. 按 config\snippets 里的说明把 AgentHub 加进三个工具"
