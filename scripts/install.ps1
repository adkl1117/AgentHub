# AgentHub 安装脚本（Windows PowerShell）
# 用法：在 D:\AgentHub 目录运行   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# 只做：建虚拟环境、装依赖、建数据目录、复制 skill。不会改动三个工具的配置文件。
param(
    [string]$Root = (Resolve-Path "$PSScriptRoot\..").Path,
    [string]$Python = "python",
    [switch]$SkipSkills
)
$ErrorActionPreference = "Stop"
Write-Host "AgentHub 安装目录：$Root"
if ($Root.Substring(0, 1).ToUpper() -eq "C") {
    Write-Warning "当前在 C 盘。按约定应放在 D 盘，例如 D:\AgentHub。继续请按回车，取消请 Ctrl+C。"
    Read-Host | Out-Null
}

# pip 缓存也放在 D 盘，避免写进 C 盘
$env:PIP_CACHE_DIR = Join-Path $Root ".cache\pip"
New-Item -ItemType Directory -Force -Path (Join-Path $Root "data"), (Join-Path $Root "logs"), $env:PIP_CACHE_DIR | Out-Null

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
        "$env:USERPROFILE\.codex\skills",             # Codex（猜测）
        "$env:USERPROFILE\.gemini\antigravity\skills" # Antigravity（猜测）
    )
    foreach ($t in $targets) {
        New-Item -ItemType Directory -Force -Path $t | Out-Null
        foreach ($sk in $skills) {
            Copy-Item -Recurse -Force $sk.FullName $t
            Write-Host "已复制 skill 到 $t\$($sk.Name)"
        }
    }
}

Write-Host "`n检查三个命令行是否可用："
foreach ($c in "claude", "codex", "agy") {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd) { Write-Host "  [有] $c -> $($cmd.Source)" } else { Write-Warning "  [无] $c 不在 PATH 里，调用它会失败" }
}
if (-not $env:DEEPSEEK_API_KEY) { Write-Warning "未设置 DEEPSEEK_API_KEY，codex-deepseek 将不可用" }

Write-Host "`n完成。下一步："
Write-Host "  1. 双击 start.bat 启动服务，浏览器打开 http://127.0.0.1:8765/"
Write-Host "  2. 按 config\snippets 里的说明把 AgentHub 加进三个工具"
