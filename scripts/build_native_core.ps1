# Compile the C++17 native core extension into a CPython .pyd (no third-party deps).
#
# Output: src\local_ai_hub\_native_core<EXT_SUFFIX>.pyd (e.g. .cp314-win_amd64.pyd)
#
# Locates vcvars64.bat / cl.exe automatically, compiles with MSVC, then removes
# .obj/.exp/.lib intermediates. Any compiler/linker failure exits non-zero.
#
# Usage:  .\scripts\build_native_core.ps1
#         .\scripts\build_native_core.ps1 -AllowFallback   # warn instead of failing

param(
    [switch]$AllowFallback
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtualenv python not found: $python"
}

# --- Ask the venv python for ABI suffix, include dir and import library dir ---
$pyLines = & $python -c @"
import os, sys, sysconfig
print(sysconfig.get_config_var('EXT_SUFFIX'))
print(sysconfig.get_paths()['include'])
print(os.path.join(sys.base_prefix, 'libs'))
print('python%d%d.lib' % (sys.version_info.major, sys.version_info.minor))
"@
if ($LASTEXITCODE -ne 0) {
    throw "Failed to query Python config (exit $LASTEXITCODE)"
}
$suffix   = $pyLines[0].Trim()
$include  = $pyLines[1].Trim()
$libsDir  = $pyLines[2].Trim()
$libName  = $pyLines[3].Trim()
$pythonLib = Join-Path $libsDir $libName
if (-not (Test-Path -LiteralPath $pythonLib)) {
    throw "Python import library not found: $pythonLib"
}
if (-not (Test-Path -LiteralPath $include)) {
    throw "Python include dir not found: $include"
}

# --- Locate vcvars64.bat ---
function Resolve-Vcvars {
    $vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
    if (Test-Path -LiteralPath $vswhere) {
        $install = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
        if ($install) {
            $candidate = Join-Path $install 'VC\Auxiliary\Build\vcvars64.bat'
            if (Test-Path -LiteralPath $candidate) { return $candidate }
        }
    }
    $roots = @(
        "${env:ProgramFiles(x86)}\Microsoft Visual Studio",
        "${env:ProgramFiles}\Microsoft Visual Studio"
    )
    foreach ($vsRoot in $roots) {
        if (-not (Test-Path -LiteralPath $vsRoot)) { continue }
        $found = Get-ChildItem -Path $vsRoot -Recurse -Filter 'vcvars64.bat' -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match 'VC\\Auxiliary\\Build\\vcvars64\.bat$' } |
            Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}

$vcvars = Resolve-Vcvars
if (-not $vcvars) {
    if ($AllowFallback) {
        Write-Host 'WARNING: vcvars64.bat not found; skipping native core compilation (pure-Python fallback remains).'
        exit 0
    }
    throw 'vcvars64.bat not found; install the MSVC x64 build tools or run with -AllowFallback.'
}

$src      = Join-Path $root 'native\lah_native.cpp'
$outDir   = Join-Path $root 'src\local_ai_hub'
$objDir   = Join-Path $root 'build\native_obj'
$pyd      = Join-Path $outDir "_native_core$suffix"
if (-not (Test-Path -LiteralPath $src)) { throw "Native source not found: $src" }
New-Item -ItemType Directory -Force -Path $objDir | Out-Null
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

# --- Compile via a temp batch so vcvars64 env vars stay in the same cmd session ---
# The batch uses relative paths: its CWD inherits $root, so no non-ASCII path
# bytes ever go through cmd's codepage (the repo lives under a Chinese-named dir).
$batch = Join-Path $objDir 'compile.bat'
$srcRel = 'native\lah_native.cpp'
$pydRel = "src\local_ai_hub\_native_core$suffix"
$objRel = 'build\native_obj\_native_core.obj'
$clLine = "cl /nologo /LD /O2 /std:c++17 /EHsc /MD /W3 /DNOMINMAX /I `"$include`" /Fo`"$objRel`" /Fe`"$pydRel`" `"$srcRel`" /link `"$pythonLib`""
"@echo off`r`ncall `"$vcvars`" >nul`r`n$clLine" | Set-Content -LiteralPath $batch -Encoding ASCII

$sw = [System.Diagnostics.Stopwatch]::StartNew()
& cmd /c "`"$batch`""
$exit = $LASTEXITCODE
$sw.Stop()

# --- Clean intermediate artifacts (obj/exp/lib), keep only the .pyd ---
if (Test-Path -LiteralPath $objDir) { Remove-Item -Recurse -Force -LiteralPath $objDir }
Get-ChildItem -LiteralPath $outDir -Filter '_native_core*.exp' -ErrorAction SilentlyContinue | Remove-Item -Force
Get-ChildItem -LiteralPath $outDir -Filter '_native_core*.lib' -ErrorAction SilentlyContinue | Remove-Item -Force

if ($exit -ne 0) {
    if ($AllowFallback) {
        Write-Host "WARNING: native core compilation failed (exit $exit); pure-Python fallback remains."
        exit 0
    }
    throw "cl.exe compilation failed with exit code $exit"
}

if (-not (Test-Path -LiteralPath $pyd)) {
    throw "Compilation finished but output pyd missing: $pyd"
}

# Remove stale ABI-variant pyd files other than the one just produced.
Get-ChildItem -LiteralPath $outDir -Filter '_native_core.cp*.pyd' |
    Where-Object { $_.FullName -ne $pyd } |
    Remove-Item -Force

# Import smoke: the produced pyd must load in the project virtualenv.
& $python -c "import sys; sys.path.insert(0, 'src'); from local_ai_hub import _native_core as m; assert m.sha256_file; print('native core import ok')"
if ($LASTEXITCODE -ne 0) {
    if ($AllowFallback) {
        Remove-Item -LiteralPath $pyd -Force -ErrorAction SilentlyContinue
        Write-Host 'WARNING: native core import smoke failed; removed pyd and continuing with pure-Python fallback.'
        exit 0
    }
    throw "Native core import smoke failed (exit $LASTEXITCODE)"
}

$size = (Get-Item -LiteralPath $pyd).Length
Write-Host ("Native core compiled: {0} ({1:N0} bytes, {2:N1}s)" -f $pyd, $size, $sw.Elapsed.TotalSeconds)
