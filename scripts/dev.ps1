# 开发环境初始化：创建 .venv、安装依赖、以可编辑方式安装项目
# 用法:
#   .\scripts\dev.ps1            # 仅准备环境
#   .\scripts\dev.ps1 -Serve     # 准备环境后启动 local-ai-hub serve
[CmdletBinding()]
param(
    [switch]$Serve
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root ".venv"
$Python = Join-Path $Venv "Scripts\python.exe"

if (-not (Test-Path $Python)) {
    Write-Host "创建虚拟环境: $Venv"
    python -m venv $Venv
}

& $Python -m pip install --upgrade pip
& $Python -m pip install -r (Join-Path $Root "requirements.txt") -r (Join-Path $Root "requirements-dev.txt")
& $Python -m pip install -e $Root

if ($Serve) {
    & $Python -m local_ai_hub serve
} else {
    Write-Host "开发环境就绪。使用 .\scripts\dev.ps1 -Serve 启动服务。"
}
