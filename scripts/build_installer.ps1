# Build the Local AI Hub Windows installer (Inno Setup, onedir payload).
# Usage: .\scripts\build_installer.ps1 [-Version 0.31.0] [-SourceDir dist\LocalAIHub] [-OutputDir dist]
param(
    [string]$Version = '',
    [string]$SourceDir = '',
    [string]$OutputDir = '',
    [string]$Iscc = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$python = Join-Path $root '.venv\Scripts\python.exe'

if (-not $Version) {
    $Version = (& $python -c "import sys; sys.path.insert(0, 'src'); from local_ai_hub.config import APP_VERSION; print(APP_VERSION)").Trim()
}
if (-not $SourceDir) { $SourceDir = Join-Path $root 'dist\LocalAIHub' }
if (-not $OutputDir) { $OutputDir = Join-Path $root 'dist' }
$SourceDir = [System.IO.Path]::GetFullPath($(if ([System.IO.Path]::IsPathRooted($SourceDir)) { $SourceDir } else { Join-Path $root $SourceDir }))
$OutputDir = [System.IO.Path]::GetFullPath($(if ([System.IO.Path]::IsPathRooted($OutputDir)) { $OutputDir } else { Join-Path $root $OutputDir }))
$exe = Join-Path $SourceDir 'LocalAIHub.exe'
if (-not (Test-Path -LiteralPath $exe)) {
    throw "onedir payload not found: $exe (run scripts\build_desktop.ps1 first)"
}

# Fail-closed gate: the installer payload must ship the imageio-ffmpeg fallback
# binary and its license/third-party notice; abort before Inno Setup otherwise.
$mediaCheckScript = Join-Path $root 'scripts\check_bundle_media.py'
& $python $mediaCheckScript --onedir-root $SourceDir
if ($LASTEXITCODE -ne 0) {
    throw "Installer payload media check (imageio-ffmpeg fallback) failed with exit code $LASTEXITCODE"
}

if (-not $Iscc) {
    $candidates = @(
        (Get-Command iscc -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
    if (-not $candidates) {
        throw 'ISCC.exe not found. Install Inno Setup 6 (winget install JRSoftware.InnoSetup) or pass -Iscc.'
    }
    $Iscc = @($candidates)[0]
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()
$iss = Join-Path $root 'installer\LocalAIHub.iss'
& $Iscc "/DAppVersion=$Version" "/DProjectRoot=$root" "/DSourceDir=$SourceDir" "/DOutputDir=$OutputDir" $iss
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup compile failed with exit code $LASTEXITCODE"
}
$setup = Join-Path $OutputDir "LocalAIHub-Setup-$Version.exe"
if (-not (Test-Path -LiteralPath $setup)) {
    throw "Installer was not produced: $setup"
}
$sw.Stop()
$sizeMb = [math]::Round((Get-Item -LiteralPath $setup).Length / 1MB, 1)
Write-Host ("Built {0} ({1} MB) in {2:N1}s" -f $setup, $sizeMb, $sw.Elapsed.TotalSeconds)