# Build the Windows native desktop EXE (LocalAIHub.exe) with PyInstaller.
# Usage:  .\scripts\build_desktop.ps1
# Requires the project virtualenv created from requirements-desktop.txt.

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtualenv not found: $python. Create it and run: pip install -r requirements-desktop.txt"
}

& $python -m PyInstaller --noconfirm --clean LocalAIHub.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

$exe = Join-Path $root 'dist\LocalAIHub.exe'
if (-not (Test-Path -LiteralPath $exe)) {
    throw "Build finished but $exe was not produced"
}
$sizeMb = [math]::Round((Get-Item -LiteralPath $exe).Length / 1MB, 1)
Write-Host "Built $exe ($sizeMb MB)"