# 快速自检：设置 PYTHONPATH=src 后调用 `python -m local_ai_hub doctor`
# 用法:
#   .\scripts\doctor.ps1            # 人类可读输出
#   .\scripts\doctor.ps1 --json    # JSON 输出（透传参数）
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = (Join-Path $Root "src")

$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (Test-Path $VenvPython) {
    $Python = $VenvPython
} else {
    $Python = "python"
}

& $Python -m local_ai_hub doctor @args
