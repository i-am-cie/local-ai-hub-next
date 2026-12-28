# 编译核心完整性校验模块为本地原生扩展（Nuitka --module），供 PyInstaller 打包。
# 失败时默认中止；可传 -AllowFallback 继续用纯 Python 源码构建（降级方案）。
param(
    [string]$Target = "src\local_ai_hub\security\integrity.py",
    [string]$OutputDir = "src\local_ai_hub\security",
    [switch]$AllowFallback
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtualenv not found: $python"
}
$targetPath = Join-Path $root $Target
$outPath = Join-Path $root $OutputDir
if (-not (Test-Path -LiteralPath $targetPath)) {
    throw "Native target not found: $targetPath"
}
New-Item -ItemType Directory -Force -Path $outPath | Out-Null

& $python -c "import nuitka" 2>$null
if ($LASTEXITCODE -ne 0) {
    if ($AllowFallback) {
        Write-Host 'Nuitka not installed; skipping native security compilation (fallback to pure Python).'
        exit 0
    }
    throw 'Nuitka not installed in .venv; install it or rebuild with -AllowFallback.'
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()
& $python -m nuitka --module --assume-yes-for-downloads --output-dir=$outPath $targetPath
if ($LASTEXITCODE -ne 0) {
    if ($AllowFallback) {
        Write-Host 'Nuitka compilation failed; continuing with pure Python fallback.'
        exit 0
    }
    throw "Nuitka compilation failed with exit code $LASTEXITCODE"
}
$sw.Stop()
$pyd = Get-ChildItem -LiteralPath $outPath -Filter 'integrity.cp*.pyd' | Select-Object -First 1
if ($null -eq $pyd) {
    throw "Nuitka finished but no integrity.cp*.pyd was produced in $outPath"
}
# 清理 Nuitka 中间构建目录，只保留 .pyd；若旧 .pyd 通配符不同一并清理。
Get-ChildItem -LiteralPath $outPath -Filter 'integrity.cp*.pyd' | Where-Object { $_.FullName -ne $pyd.FullName } | Remove-Item -Force
$buildDir = Join-Path $outPath 'integrity.build'
if (Test-Path -LiteralPath $buildDir) { Remove-Item -Recurse -Force -LiteralPath $buildDir }
$pyi = Join-Path $outPath 'integrity.pyi'
if (Test-Path -LiteralPath $pyi) { Remove-Item -Force -LiteralPath $pyi }
Write-Host ("Native security module compiled: {0} ({1:N0} bytes, {2:N1}s)" -f $pyd.FullName, $pyd.Length, $sw.Elapsed.TotalSeconds)