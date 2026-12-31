# Build the Windows native desktop EXE (LocalAIHub.exe) with PyInstaller.
# Usage:  .\scripts\build_desktop.ps1 [-SkipNativeSecurity] [-SkipIntegrityManifest] [-AllowNativeFallback]
# Requires the project virtualenv created from requirements-desktop.txt.
#
# v0.13.0 onedir pipeline:
#   1. Nuitka --module compiles security/integrity.py into a local .pyd (optional fallback).
#   2. PyInstaller pass 1 builds dist\LocalAIHub (LocalAIHub.exe + _internal);
#      the signed multi-file integrity manifest is generated from the onedir tree.
#   3. PyInstaller pass 2 embeds the signed manifest under _internal\local_ai_hub\data.
# The installer (scripts\build_installer.ps1) wraps dist\LocalAIHub into Setup.
# Without the private key the script falls back to a single unsigned build (forks/dev).

param(
    [switch]$SkipNativeSecurity,
    [switch]$SkipIntegrityManifest,
    [switch]$AllowNativeFallback,
    [switch]$SkipNativeCore
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtualenv not found: $python. Create it and run: pip install -r requirements-desktop.txt"
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()

if (-not $SkipNativeCore) {
    $nativeCoreScript = Join-Path $root 'scripts\build_native_core.ps1'
    $coreArgs = @('-ExecutionPolicy', 'Bypass', '-File', $nativeCoreScript)
    if ($AllowNativeFallback) {
        $coreArgs += '-AllowFallback'
    }
    & powershell @coreArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Native core compilation failed with exit code $LASTEXITCODE"
    }
} else {
    Write-Host 'Skipping native core compilation (-SkipNativeCore).'
}

if (-not $SkipNativeSecurity) {
    $nativeScript = Join-Path $root 'scripts\build_native_security.ps1'
    $nativeArgs = @('-ExecutionPolicy', 'Bypass', '-File', $nativeScript)
    if ($AllowNativeFallback) {
        $nativeArgs += '-AllowFallback'
    }
    & powershell @nativeArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Native security module compilation failed with exit code $LASTEXITCODE"
    }
} else {
    Write-Host 'Skipping Nuitka native security compilation (-SkipNativeSecurity).'
}

function Invoke-PyInstallerBuild {
    param([string]$Label)
    Write-Host "PyInstaller build: $Label"
    # Strip third-party PATH entries (Anaconda, other Qt installs) so PyInstaller
    # never collects their ICU/OpenSSL DLLs into the bundle; Windows system DLLs
    # (including System32 icuuc.dll) must stay external and resolve at runtime.
    $savedPath = $env:PATH
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot;$env:SystemRoot\System32\Wbem"
    try {
        & $python -m PyInstaller --noconfirm --clean LocalAIHub.spec
        if ($LASTEXITCODE -ne 0) {
            throw "PyInstaller failed with exit code $LASTEXITCODE ($Label)"
        }
    } finally {
        $env:PATH = $savedPath
    }
}

$dataDir = Join-Path $root 'src\local_ai_hub\data'
$manifestPath = Join-Path $dataDir 'integrity_manifest.json'
$manifestSigPath = Join-Path $dataDir 'integrity_manifest.json.sig'
$privateKey = Join-Path $root 'secrets\release_ed25519.key'
$hasPrivateKey = (Test-Path -LiteralPath $privateKey) -or -not [string]::IsNullOrWhiteSpace($env:LAH_RELEASE_PRIVATE_KEY)

if ($SkipIntegrityManifest -or -not $hasPrivateKey) {
    if (-not $SkipIntegrityManifest) {
        Write-Host 'WARN: release private key not found (secrets/release_ed25519.key / LAH_RELEASE_PRIVATE_KEY); building without refreshed integrity manifest.'
    } else {
        Write-Host 'Skipping integrity manifest generation (-SkipIntegrityManifest).'
    }
    Invoke-PyInstallerBuild 'single-pass unsigned'
    $sanitizeScript = Join-Path $root 'scripts\sanitize_build.py'
    & $python $sanitizeScript --onedir-root (Join-Path $root 'dist\LocalAIHub')
    if ($LASTEXITCODE -ne 0) {
        throw "Build output sanitization failed with exit code $LASTEXITCODE"
    }
} else {
    # Pass 1: produce dist\LocalAIHub onedir without a stale manifest.
    Remove-Item -LiteralPath $manifestPath, $manifestSigPath -Force -ErrorAction SilentlyContinue
    Invoke-PyInstallerBuild 'pass 1 (collect critical files)'
    $onedirRoot = Join-Path $root 'dist\LocalAIHub'
    if (-not (Test-Path -LiteralPath (Join-Path $onedirRoot 'LocalAIHub.exe'))) {
        throw "PyInstaller pass 1 did not produce $onedirRoot\LocalAIHub.exe"
    }
    $version = (& $python -c "import sys; sys.path.insert(0, 'src'); from local_ai_hub.config import APP_VERSION; print(APP_VERSION)").Trim()
    $buildManifest = Join-Path $root 'scripts\release_security.py'
    & $python $buildManifest build-manifest --onedir-root $onedirRoot --version $version --output $manifestPath --private-key $privateKey
    if ($LASTEXITCODE -ne 0) {
        throw "Integrity manifest generation failed with exit code $LASTEXITCODE"
    }
    # Pass 2: include the signed multi-file manifest in _internal\local_ai_hub\data.
    Invoke-PyInstallerBuild 'pass 2 (embed signed manifest)'
    # PyInstaller re-copies pip RECORD files with absolute build-machine paths
    # on every pass; strip them and fail on any residual privacy leak before
    # computing the final manifest so hashes match the shipped files.
    $sanitizeScript = Join-Path $root 'scripts\sanitize_build.py'
    & $python $sanitizeScript --onedir-root $onedirRoot
    if ($LASTEXITCODE -ne 0) {
        throw "Build output sanitization failed with exit code $LASTEXITCODE"
    }
    # Pass 2 regenerates LocalAIHub.exe and base_library.zip, so refresh the manifest
    # against the final onedir output and overwrite the embedded copy in place.
    & $python $buildManifest build-manifest --onedir-root $onedirRoot --version $version --output $manifestPath --private-key $privateKey
    if ($LASTEXITCODE -ne 0) {
        throw "Final integrity manifest generation failed with exit code $LASTEXITCODE"
    }
    $bundleData = Join-Path $onedirRoot '_internal\local_ai_hub\data'
    New-Item -ItemType Directory -Force -Path $bundleData | Out-Null
    Copy-Item -LiteralPath $manifestPath -Destination (Join-Path $bundleData 'integrity_manifest.json') -Force
    Copy-Item -LiteralPath $manifestSigPath -Destination (Join-Path $bundleData 'integrity_manifest.json.sig') -Force
}

# Fail-closed gate: the final onedir must ship the imageio-ffmpeg fallback binary
# and its license/third-party notice; abort before reporting success otherwise.
$mediaCheckScript = Join-Path $root 'scripts\check_bundle_media.py'
& $python $mediaCheckScript --onedir-root (Join-Path $root 'dist\LocalAIHub')
if ($LASTEXITCODE -ne 0) {
    throw "Bundle media check (imageio-ffmpeg fallback) failed with exit code $LASTEXITCODE"
}

$exe = Join-Path $root 'dist\LocalAIHub\LocalAIHub.exe'
if (-not (Test-Path -LiteralPath $exe)) {
    throw "Build finished but $exe was not produced"
}
$bundleSize = (Get-ChildItem -LiteralPath (Join-Path $root 'dist\LocalAIHub') -Recurse -File | Measure-Object -Property Length -Sum).Sum
$sw.Stop()
$sizeMb = [math]::Round($bundleSize / 1MB, 1)
Write-Host ("Built onedir {0} ({1} MB total) in {2:N1}s" -f $exe, $sizeMb, $sw.Elapsed.TotalSeconds)