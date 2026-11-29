# 一次性安装：Claude 桌面版聊天接入 AgentHub + Antigravity 桥接 sidecar，然后重启 AgentHub。
# 改动前先把原文件备份到 <数据目录>\.cache\config-backup-<时间>。在代码目录里运行。
$ErrorActionPreference = 'Stop'
$home_ = if ($env:AGENTHUB_HOME) { $env:AGENTHUB_HOME } else { 'D:\AgentHub' }   # 数据目录
$code  = Split-Path -Parent $PSScriptRoot   # 代码目录（.venv 和 config\snippets 在这里）
$bk = Join-Path $home_ (".cache\config-backup-" + (Get-Date -Format yyyyMMdd-HHmmss))
New-Item -ItemType Directory -Force $bk | Out-Null

# 1) Claude 桌面版聊天：claude_desktop_config.json 里加 mcpServers.agenthub（其余设置不动）
$cfg = Get-ChildItem "$env:LOCALAPPDATA\Claude-Data" -Filter claude_desktop_config.json -Recurse -Depth 2 |
       Select-Object -First 1 -ExpandProperty FullName
if (-not $cfg) { $cfg = Join-Path $env:APPDATA 'Claude\claude_desktop_config.json' }
if (Test-Path $cfg) {
    Copy-Item $cfg (Join-Path $bk 'claude_desktop_config.json')
    $j = Get-Content $cfg -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
} else {
    New-Item -ItemType Directory -Force (Split-Path $cfg) | Out-Null
    $j = [ordered]@{}
}
if (-not $j.ContainsKey('mcpServers')) { $j['mcpServers'] = [ordered]@{} }
$j['mcpServers']['agenthub'] = [ordered]@{
    command = "$code\.venv\Scripts\python.exe"
    args    = @('-m', 'agenthub.stdio_proxy')
    env     = [ordered]@{ PYTHONPATH = $code }
}
$j | ConvertTo-Json -Depth 50 | Set-Content $cfg -Encoding utf8NoBOM
Write-Host "已写入 $cfg"

# 2) Antigravity 桥接 sidecar
$sd = Join-Path $env:USERPROFILE '.gemini\config\sidecars\agenthub-bridge'
if (Test-Path "$sd\sidecar.json") { Copy-Item "$sd\sidecar.json" (Join-Path $bk 'agenthub-bridge.sidecar.json') }
New-Item -ItemType Directory -Force $sd | Out-Null
# 模板里的 {CODE} / {HOME} 换成本机路径（JSON 里反斜杠要写成两个）
$esc = { param($s) $s.Replace('\', '\\') }
(Get-Content "$code\config\snippets\antigravity-bridge.sidecar.json" -Raw -Encoding utf8).
    Replace('{CODE}', (& $esc $code)).Replace('{HOME}', (& $esc $home_)) |
    Set-Content "$sd\sidecar.json" -Encoding utf8NoBOM
$null = Get-Content "$sd\sidecar.json" -Raw -Encoding utf8 | ConvertFrom-Json   # 不是合法 JSON 就在这里报错
Write-Host "已写入 $sd\sidecar.json"

# 3) 重启 AgentHub，让新代码生效
Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match '-m agenthub(\s|$)' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
Start-Process -FilePath "$code\start.bat" -WorkingDirectory $code
Write-Host "AgentHub 已重启。备份在 $bk"
Write-Host "接下来：1) 完全退出 Claude 桌面版（托盘也退）再打开；2) 在 Antigravity 的 Automations 面板启用 'AgentHub 桥接'。"
