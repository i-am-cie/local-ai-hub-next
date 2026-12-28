# 构建分发包到 dist/
# 用法:
#   .\scripts\build_dist.ps1        # 优先走 python -m build（sdist + wheel）
#   .\scripts\build_dist.ps1 -Wheel  # 仅用 pip wheel 输出 wheel
[CmdletBinding()]
param(
    [switch]$Wheel
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (Test-Path $VenvPython) {
    $Python = $VenvPython
} else {
    $Python = "python"
}

$Dist = Join-Path $Root "dist"
New-Item -ItemType Directory -Force -Path $Dist | Out-Null

if ($Wheel) {
    & $Python -m pip wheel . --no-deps -w $Dist
} else {
    & $Python -m pip install --upgrade build
    & $Python -m build --outdir $Dist
}

Write-Host "构建产物已输出到: $Dist"
