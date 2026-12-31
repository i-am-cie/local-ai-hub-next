# TEST-ONLY isolated installer-safety regression runner.
#
# Safety contract:
# - Accepts NO path arguments. Each run creates one brand-new unique directory
#   under the OS temp directory and refuses to reuse an existing directory.
# - Compiles the TEST-ONLY stub with installed Inno Setup 6, then runs it with
#   CreateAppDir=no / Uninstallable=no / CreateUninstallRegKey=no; no files,
#   shortcuts, services or registry keys are installed.
# - All fixtures, junction targets, helper state files and TEMP/TMP live inside
#   the new run directory. Junction targets are verified to stay inside it.
# - Uses the project's .venv Python only to hold the real single-instance byte
#   lock inside isolated fixture directories; no user profile/app data is read
#   or written. No process is force-killed; helper processes exit via stop file
#   or timeout.

param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($args.Count -gt 0) {
    throw 'This test entry accepts no path arguments; it always creates a fresh isolated temporary run directory.'
}

$scriptDir = $PSScriptRoot
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $scriptDir '..\..')).Path
$stubIss = Join-Path $scriptDir 'LocalAIHubInstallerSafetyStub.iss'
$helper = Join-Path $scriptDir 'lock_holder_helper.py'
$python = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $stubIss -PathType Leaf)) { throw "stub iss missing: $stubIss" }
if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) { throw "helper missing: $helper" }
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "project .venv python missing: $python" }

$isccCandidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
) | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) }
$iscc = $isccCandidates | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 ISCC.exe not found; refusing to install anything' }

# One fresh unique temp run directory per invocation; never reuse/overwrite.
$tempBase = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath()).TrimEnd('\') + '\'
$runDir = Join-Path $tempBase ('lah-installer-safety-' + [System.Guid]::NewGuid().ToString('N'))
if (Test-Path -LiteralPath $runDir) { throw "refusing to reuse existing directory: $runDir" }
New-Item -ItemType Directory -Path $runDir -ErrorAction Stop | Out-Null
$runDir = [System.IO.Path]::GetFullPath($runDir)
if (-not $runDir.StartsWith($tempBase, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "run directory escaped temp base: $runDir"
}
$runPrefix = $runDir.TrimEnd('\') + '\'
function Assert-InRun([string]$Path) {
    $full = [System.IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith($runPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "refusing path outside fresh run dir: $full"
    }
    return $full
}

$markerFile = Join-Path $runDir '.lah-isolated-run'
[System.IO.File]::WriteAllText($markerFile,
    "created_at=$((Get-Date).ToString('o'))`nrunner_pid=$PID`n", (New-Object System.Text.UTF8Encoding($false)))

$fixtures = Join-Path $runDir 'fixtures'
$tmp = Join-Path $runDir 'tmp'
New-Item -ItemType Directory -Path $fixtures, $tmp -ErrorAction Stop | Out-Null

function Write-Fixture([string]$Path, [string]$Content) {
    $safe = Assert-InRun $Path
    $dir = Split-Path -Parent $safe
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    [System.IO.File]::WriteAllText($safe, $Content, (New-Object System.Text.UTF8Encoding($false)))
}

function Start-IsolatedHolder([string]$Name, [string]$DataDir, [int]$TimeoutSec) {
    $dataSafe = Assert-InRun $DataDir
    $ready = Assert-InRun (Join-Path $runDir "holder-$Name.ready")
    $stop = Assert-InRun (Join-Path $runDir "holder-$Name.stop")
    $errLog = Assert-InRun (Join-Path $runDir "holder-$Name.err.log")
    $outLog = Assert-InRun (Join-Path $runDir "holder-$Name.out.log")
    $p = Start-Process -FilePath $python -PassThru -WindowStyle Hidden `
        -RedirectStandardError $errLog -RedirectStandardOutput $outLog `
        -ArgumentList @($helper, '--run-root', $runDir, '--data-dir', $dataSafe,
            '--ready', $ready, '--stop', $stop, '--timeout', [string]$TimeoutSec)
    $readyOk = $false
    for ($i = 0; $i -lt 150; $i++) {
        if (Test-Path -LiteralPath $ready) { $readyOk = $true; break }
        if ($p.HasExited) { break }
        Start-Sleep -Milliseconds 100
    }
    if (-not $readyOk) {
        $errText = if (Test-Path -LiteralPath $errLog) { Get-Content -LiteralPath $errLog -Raw } else { '' }
        throw "holder $Name did not become ready; err=$errText"
    }
    $readyText = (Get-Content -LiteralPath $ready -Raw).Trim()
    if (-not $readyText.StartsWith('ready')) { throw "holder $Name bad ready file: $readyText" }
    return @{
        name = $Name; process = $p; ready = $ready; stop = $stop; data_dir = $dataSafe;
        stopped = $false; exited = $false; exit_code = $null; pid = $p.Id
    }
}

function Stop-AllHolders {
    param([System.Collections.ArrayList]$Holders)
    foreach ($h in $Holders) {
        if (-not $h.stopped) {
            [System.IO.File]::WriteAllText($h.stop, 'stop', (New-Object System.Text.UTF8Encoding($false)))
            $ok = $h.process.WaitForExit(15000)
            $h.stopped = $true
            $h.exited = $ok
            if ($ok) { $h.exit_code = $h.process.ExitCode }
        }
    }
}

$holders = New-Object System.Collections.ArrayList
$runSummary = $null
$junctionParentFixture = [ordered]@{ ok = $false }
try {
    # 1) Compile the TEST-ONLY stub fresh into this run directory.
    $stubBase = 'LocalAIHubInstallerSafetyStub-TEST-ONLY'
    $compileLog = Assert-InRun (Join-Path $runDir 'stub-compile.log')
    & $iscc "/O$runDir" "/F$stubBase" $stubIss *> $compileLog
    if ($LASTEXITCODE -ne 0) { throw "stub compile failed (exit $LASTEXITCODE); see $compileLog" }
    $stubExe = Assert-InRun (Join-Path $runDir "$stubBase.exe")
    if (-not (Test-Path -LiteralPath $stubExe -PathType Leaf)) { throw "stub exe missing after compile: $stubExe" }

    # 2) Real exited PID and (non-elevated) access-denied PID fixtures.
    $deadProc = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\hostname.exe') -PassThru -WindowStyle Hidden
    if (-not $deadProc.WaitForExit(10000)) { throw 'hostname.exe did not exit within 10s; not killing it' }
    $deadPid = $deadProc.Id
    $deadProc.Dispose()
    if ($deadPid -le 0) { throw 'failed to obtain exited PID fixture' }
    [System.IO.File]::WriteAllText((Assert-InRun (Join-Path $runDir 'dead-pid.txt')), [string]$deadPid, [System.Text.Encoding]::ASCII)

    $probeCode = @'
import ctypes
k = ctypes.WinDLL('kernel32', use_last_error=True)
k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
k.OpenProcess.restype = ctypes.c_void_p
k.CloseHandle.argtypes = [ctypes.c_void_p]
k.CloseHandle.restype = ctypes.c_int
h = k.OpenProcess(0x1000, 0, 4)
err = ctypes.get_last_error()
if h:
    k.CloseHandle(h)
print('4' if (not h and err == 5) else '')
'@
    $deniedPid = (& $python -c $probeCode | Out-String).Trim()
    [System.IO.File]::WriteAllText((Assert-InRun (Join-Path $runDir 'denied-pid.txt')), $deniedPid, [System.Text.Encoding]::ASCII)

    # 3) Static isolated fixtures.
    $mixed = Join-Path $fixtures 'owned-mixed'
    Write-Fixture (Join-Path $mixed '.local-ai-hub-installer-owner') 'tok-mixed-001'
    $rootKnown = @(
        '.legacy-migration.json', '.health_check_probe', 'local_overrides.json',
        'scan_cache.json', 'remote_catalog.json', 'feedback.db', 'feedback.db-wal',
        'feedback.db-shm', 'feedback_config.json', 'feedback_outbox.json',
        'feedback_account.json', 'feedback_llm.json', 'feedback_triage.json',
        'app_update_state.json', 'security-status.json'
    )
    foreach ($n in $rootKnown) { Write-Fixture (Join-Path $mixed $n) ("KNOWN-$n") }
    $rootPreserved = @(
        'local_ai_hub.db', 'local_ai_hub.db-wal', 'local_ai_hub.db-shm', 'benchmarks.json',
        'onboarding.json', 'onboarding_plan.json', 'endpoints.json', 'ai_3d_config.json',
        'comfyui_owned.json', 'workbench_choice.json', 'open_webui.json', 'community_cache.json',
        'skill_state.json', 'discovery_cache.json', 'last_plan.json', 'last_scan.json'
    )
    foreach ($n in $rootPreserved) { Write-Fixture (Join-Path $mixed $n) ("PRESERVE-$n") }
    Write-Fixture (Join-Path $mixed 'settings.json') '{"root_setting_keep":true}'
    Write-Fixture (Join-Path $mixed 'notes.txt') 'USER-NOTE-KEEP'
    Write-Fixture (Join-Path $mixed 'model.gguf') 'MIXED-GGUF-KEEP'
    Write-Fixture (Join-Path $mixed 'outputs\result.bin') 'OUTPUT-KEEP'
    Write-Fixture (Join-Path $mixed 'works\ep1\script.json') '{"ep":"keep"}'
    Write-Fixture (Join-Path $mixed 'unknown\keep.dat') 'UNKNOWN-KEEP'
    Write-Fixture (Join-Path $mixed 'logs\app.log') 'LOG-KEEP'
    Write-Fixture (Join-Path $mixed 'feedback_attachments\att.png') 'ATT-KEEP'
    $lifeKnown = @(
        '.legacy-migration.json', 'settings.json', 'local_ai_hub.db', 'local_ai_hub.db-wal',
        'local_ai_hub.db-shm', 'skill_state.json', 'discovery_cache.json', 'last_plan.json',
        'last_scan.json', 'last-clean-exit.json', 'open_webui.json', 'community_cache.json',
        'community_ai.json', 'community_ai_cache.json', 'onboarding.json', 'onboarding_plan.json',
        'endpoints.json', 'ai_3d_config.json', 'comfyui_owned.json', 'workbench_choice.json'
    )
    foreach ($n in $lifeKnown) { Write-Fixture (Join-Path $mixed "lifecycle\$n") ("LIFE-$n") }
    Write-Fixture (Join-Path $mixed 'lifecycle\local_overrides.json') '{"life_keep":true}'
    Write-Fixture (Join-Path $mixed 'lifecycle\scan_cache.json') 'LIFE-SCAN-KEEP'
    Write-Fixture (Join-Path $mixed 'lifecycle\remote_catalog.json') 'LIFE-CATALOG-KEEP'
    Write-Fixture (Join-Path $mixed 'lifecycle\keep.txt') 'LIFE-KEEP'
    Write-Fixture (Join-Path $mixed 'lifecycle\work\job.bin') 'JOB'
    Write-Fixture (Join-Path $mixed 'lifecycle\environments\rt.bin') 'RT'
    Write-Fixture (Join-Path $mixed 'lifecycle\benchmarks.json\child.dat') 'DIR-KEEP'

    $clean = Join-Path $fixtures 'owned-clean'
    Write-Fixture (Join-Path $clean '.local-ai-hub-installer-owner') 'tok-clean-001'
    Write-Fixture (Join-Path $clean 'local_overrides.json') '{"clean":1}'
    Write-Fixture (Join-Path $clean 'scan_cache.json') '{"clean_cache":1}'
    Write-Fixture (Join-Path $clean 'lifecycle\settings.json') '{"clean_life":1}'
    Write-Fixture (Join-Path $clean 'lifecycle\local_ai_hub.db') 'CLEAN-DB'

    $wt = Join-Path $fixtures 'wrong-token'
    Write-Fixture (Join-Path $wt '.local-ai-hub-installer-owner') 'tok-OWN-001'
    Write-Fixture (Join-Path $wt 'scan_cache.json') 'WT-CACHE'
    Write-Fixture (Join-Path $wt 'settings.json') '{"wt":1}'
    Write-Fixture (Join-Path $wt 'model.gguf') 'WT-GGUF-KEEP'
    Write-Fixture (Join-Path $wt 'outputs\out.bin') 'WT-OUT'

    $unowned = Join-Path $fixtures 'unowned'
    Write-Fixture (Join-Path $unowned 'scan_cache.json') 'UN-CACHE'
    Write-Fixture (Join-Path $unowned 'local_ai_hub.db') 'UN-DB'
    Write-Fixture (Join-Path $unowned 'settings.json') '{"unowned":1}'
    Write-Fixture (Join-Path $unowned 'model.gguf') 'UN-GGUF-KEEP'
    Write-Fixture (Join-Path $unowned 'outputs\out.bin') 'UN-OUT'

    $markerDir = Join-Path $fixtures 'marker-is-dir\.local-ai-hub-installer-owner'
    Write-Fixture (Join-Path $markerDir 'child.txt') 'MARKER-DIR-CHILD'
    Write-Fixture (Join-Path $fixtures 'marker-is-dir\scan_cache.json') 'MD-CACHE'

    $bomDir = Join-Path $fixtures 'bom-owned'
    New-Item -ItemType Directory -Force -Path $bomDir | Out-Null
    $bomMarker = Assert-InRun (Join-Path $bomDir '.local-ai-hub-installer-owner')
    $bomBytes = [byte[]](0xEF, 0xBB, 0xBF) + [System.Text.Encoding]::UTF8.GetBytes("tok-bom-001`r`n")
    [System.IO.File]::WriteAllBytes($bomMarker, $bomBytes)
    Write-Fixture (Join-Path $bomDir 'scan_cache.json') '{"bom":true}'
    Write-Fixture (Join-Path $bomDir 'model.gguf') 'BOM-GGUF-KEEP'

    $locksOwned = Join-Path $fixtures 'locks-owned'
    Write-Fixture (Join-Path $locksOwned '.local-ai-hub-installer-owner') 'tok-lock-001'
    Write-Fixture (Join-Path $locksOwned 'local_ai_hub.instance.lock') 'LOCK-BYTES'
    Write-Fixture (Join-Path $locksOwned 'instance.json') ('{"pid": ' + $deadPid + '}')
    Write-Fixture (Join-Path $locksOwned 'scan_cache.json') '{"locks":1}'
    Write-Fixture (Join-Path $locksOwned 'model.gguf') 'LOCK-GGUF-KEEP'

    $locksUnowned = Join-Path $fixtures 'locks-unowned'
    Write-Fixture (Join-Path $locksUnowned 'local_ai_hub.instance.lock') 'LOCK-BYTES'
    Write-Fixture (Join-Path $locksUnowned 'instance.json') ('{"pid": ' + $deadPid + '}')
    Write-Fixture (Join-Path $locksUnowned 'scan_cache.json') '{"locks_u":1}'

    $heldLive = Join-Path $fixtures 'locks-held-live'
    Write-Fixture (Join-Path $heldLive '.local-ai-hub-installer-owner') 'tok-held-live'
    Write-Fixture (Join-Path $heldLive 'scan_cache.json') 'HELD-LIVE-CACHE'
    Write-Fixture (Join-Path $heldLive 'model.gguf') 'HELD-LIVE-GGUF-KEEP'
    Write-Fixture (Join-Path $heldLive 'outputs\out.bin') 'HELD-LIVE-OUT'

    $heldStale = Join-Path $fixtures 'locks-held-stale-meta'
    Write-Fixture (Join-Path $heldStale '.local-ai-hub-installer-owner') 'tok-held-stale'
    Write-Fixture (Join-Path $heldStale 'scan_cache.json') 'HELD-STALE-CACHE'
    Write-Fixture (Join-Path $heldStale 'model.gguf') 'HELD-STALE-GGUF-KEEP'

    $ro = Join-Path $fixtures 'readonly-case'
    Write-Fixture (Join-Path $ro '.local-ai-hub-installer-owner') 'tok-ro-001'
    Write-Fixture (Join-Path $ro 'scan_cache.json') '{"ro":true}'
    Write-Fixture (Join-Path $ro 'model.gguf') 'RO-GGUF-KEEP'
    Write-Fixture (Join-Path $ro 'outputs\a.bin') 'RO-OUT'
    Write-Fixture (Join-Path $ro 'local_ai_hub.instance.lock') 'RO-LOCK'

    $upgrade = Join-Path $fixtures 'upgrade-existing'
    Write-Fixture (Join-Path $upgrade '.local-ai-hub-installer-owner') 'lah-owner-existing-0001'
    Write-Fixture (Join-Path $upgrade 'local_overrides.json') '{"existing":true}'
    Write-Fixture (Join-Path $upgrade 'lifecycle\settings.json') '{"lus":1}'
    Write-Fixture (Join-Path $upgrade 'lifecycle\local_ai_hub.db') 'UP-DB'
    Write-Fixture (Join-Path $upgrade 'model.gguf') 'UPGRADE-GGUF-KEEP'
    Write-Fixture (Join-Path $upgrade 'outputs\keep.bin') 'UP-OUT'
    Write-Fixture (Join-Path $upgrade 'unknown\keep.dat') 'UP-UNKNOWN'

    $upgradeStale = Join-Path $fixtures 'upgrade-stale-dead'
    Write-Fixture (Join-Path $upgradeStale '.local-ai-hub-installer-owner') 'lah-owner-existing-0001'
    Write-Fixture (Join-Path $upgradeStale 'local_ai_hub.instance.lock') 'STALE-LOCK'
    Write-Fixture (Join-Path $upgradeStale 'instance.json') ('{"pid": ' + $deadPid + '}')
    Write-Fixture (Join-Path $upgradeStale 'scan_cache.json') 'UPGRADE-STALE-CACHE'
    Write-Fixture (Join-Path $upgradeStale 'model.gguf') 'UPGRADE-STALE-GGUF-KEEP'
    Write-Fixture (Join-Path $upgradeStale 'outputs\keep.bin') 'UPGRADE-STALE-OUT'

    foreach ($pair in @(@('multi-instance-a', 'SIBLING-A-GGUF-KEEP'), @('multi-instance-b', 'SIBLING-B-GGUF-KEEP'))) {
        $d = Join-Path $fixtures $pair[0]
        Write-Fixture (Join-Path $d '.local-ai-hub-installer-owner') 'tok-shared-001'
        Write-Fixture (Join-Path $d 'scan_cache.json') ("CACHE-" + $pair[0])
        Write-Fixture (Join-Path $d 'settings.json') '{"sibling":true}'
        Write-Fixture (Join-Path $d 'model.gguf') $pair[1]
    }

    # 4) Real NTFS junction fixtures; every target stays inside this run dir.
    $junctionInfo = [ordered]@{}
    function New-SafeJunction([string]$LinkPath, [string]$TargetPath, [string]$Name) {
        $linkSafe = Assert-InRun $LinkPath
        $targetSafe = Assert-InRun $TargetPath
        if (-not (Test-Path -LiteralPath $targetSafe -PathType Container)) {
            New-Item -ItemType Directory -Force -Path $targetSafe | Out-Null
        }
        New-Item -ItemType Junction -Path $linkSafe -Target $targetSafe | Out-Null
        $item = Get-Item -LiteralPath $linkSafe -Force
        $targetText = (@($item.Target) | ForEach-Object { [string]$_ }) -join ';'
        $resolvedTarget = [System.IO.Path]::GetFullPath($targetText)
        if (-not $resolvedTarget.StartsWith($runPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "junction $Name target escaped run dir: $resolvedTarget"
        }
        if ([string]$item.LinkType -ne 'Junction') { throw "junction $Name not created as NTFS junction: $($item.LinkType)" }
        $junctionInfo[$Name] = [ordered]@{
            ok = $true; link = $linkSafe; target = $resolvedTarget;
            link_type = [string]$item.LinkType; attributes = [string]$item.Attributes
        }
    }

    $jr = Join-Path $fixtures 'junction-root'
    $jrTarget = Join-Path $jr 'target'
    Write-Fixture (Join-Path $jrTarget '.local-ai-hub-installer-owner') 'tok-jroot-001'
    Write-Fixture (Join-Path $jrTarget 'scan_cache.json') 'JROOT-CACHE'
    Write-Fixture (Join-Path $jrTarget 'settings.json') '{"jroot":true}'
    Write-Fixture (Join-Path $jrTarget 'model.gguf') 'JROOT-GGUF-KEEP'
    New-SafeJunction (Join-Path $jr 'data-link') $jrTarget 'root'

    $jl = Join-Path $fixtures 'junction-lifecycle'
    $jlData = Join-Path $jl 'data'
    $jlTarget = Join-Path $jl 'target-lifecycle'
    Write-Fixture (Join-Path $jlData '.local-ai-hub-installer-owner') 'tok-jlife-001'
    Write-Fixture (Join-Path $jlData 'scan_cache.json') 'JLIFE-CACHE'
    Write-Fixture (Join-Path $jlData 'settings.json') '{"jlife-root-preserve":true}'
    Write-Fixture (Join-Path $jlTarget 'settings.json') '{"jtarget":true}'
    Write-Fixture (Join-Path $jlTarget 'local_ai_hub.db') 'J-DB'
    Write-Fixture (Join-Path $jlTarget 'keep.txt') 'J-KEEP'
    New-SafeJunction (Join-Path $jlData 'lifecycle') $jlTarget 'lifecycle'

    $jp = Join-Path $fixtures 'junction-parent'
    $jpTarget = Join-Path $jp 'target'
    $jpChild = Join-Path $jpTarget 'child'
    Write-Fixture (Join-Path $jpChild '.local-ai-hub-installer-owner') 'tok-jparent-001'
    Write-Fixture (Join-Path $jpChild 'scan_cache.json') 'JPARENT-CACHE'
    Write-Fixture (Join-Path $jpChild 'settings.json') '{"jparent":true}'
    Write-Fixture (Join-Path $jpChild 'model.gguf') 'JPARENT-GGUF-KEEP'
    Write-Fixture (Join-Path $jpChild 'outputs\a.bin') 'JPARENT-OUT'
    Write-Fixture (Join-Path $jpChild 'local_ai_hub.instance.lock') 'JPARENT-LOCK'
    $jpLink = Join-Path $jp 'link'
    New-SafeJunction $jpLink $jpTarget 'parent'

    # Verify the fixture shape through the parent junction using .NET (the Inno
    # script API itself refuses/unverifiably fails traversal through a junction,
    # which is an additional safety layer; the on-disk leaf is still normal).
    $jpLeafViaLink = Join-Path $jpLink 'child'
    $jpLeafItem = Get-Item -LiteralPath $jpLeafViaLink -Force
    $jpLeafIsNormal = $jpLeafItem.PSIsContainer -and (($jpLeafItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)
    $jpMarkerViaLink = [System.IO.File]::ReadAllText((Assert-InRun (Join-Path $jpLeafViaLink '.local-ai-hub-installer-owner'))).Trim()
    if (-not $jpLeafIsNormal) { throw 'parent-junction fixture leaf is not a normal directory through the link' }
    if ($jpMarkerViaLink -ne 'tok-jparent-001') { throw 'parent-junction fixture marker did not match through the link' }
    $junctionParentFixture = [ordered]@{
        ok = $true
        link = $jpLink
        leaf_via_link = $jpLeafViaLink
        leaf_is_normal_directory_through_link = $true
        marker_matches_through_link = $true
        samples_present_through_link = @(
            'scan_cache.json', 'settings.json', 'model.gguf', 'outputs\a.bin', 'local_ai_hub.instance.lock'
        ) | ForEach-Object { Test-Path -LiteralPath (Join-Path $jpLeafViaLink $_) -PathType Leaf }
        inno_api_leaf_attrs = 'checked_by_stub_IsSafeDataDir_false'
    }

    # 5) Env for the stub's restart-after-confirm helper.
    [System.IO.File]::WriteAllText((Assert-InRun (Join-Path $runDir 'stub-env.txt')),
        "PYTHON=$python`r`nHELPER=$helper`r`n", (New-Object System.Text.UTF8Encoding($false)))

    # 6) Start real held-lock helper fixtures before the stub runs.
    $holders.Add((Start-IsolatedHolder 'held-live' $heldLive 60)) | Out-Null
    $holders.Add((Start-IsolatedHolder 'held-stale' $heldStale 60)) | Out-Null
    # Overwrite stale fixture metadata with a dead PID while its byte lock is held.
    Write-Fixture (Join-Path $heldStale 'instance.json') ('{"pid": ' + $deadPid + '}')

    # 7) Run the TEST-ONLY stub; it returns False before any install phase.
    $stubLog = Assert-InRun (Join-Path $runDir 'stub-inno-setup.log')
    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = $stubExe
    $psi.Arguments = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG="' + $stubLog + '"'
    $psi.UseShellExecute = $false
    $psi.WorkingDirectory = $runDir
    $psi.Environment['TEMP'] = $tmp
    $psi.Environment['TMP'] = $tmp
    $psi.Environment['PYTHONDONTWRITEBYTECODE'] = '1'
    $stubProc = [System.Diagnostics.Process]::Start($psi)
    if (-not $stubProc.WaitForExit(120000)) { throw 'stub timed out after 120s' }
    $stubExit = $stubProc.ExitCode

    # 8) Stop persistent holders cleanly via stop file and wait; never force kill.
    Stop-AllHolders $holders

    $resultFile = Assert-InRun (Join-Path $runDir 'stub-results.txt')
    if (-not (Test-Path -LiteralPath $resultFile)) { throw "stub results not written; exit=$stubExit" }
    $lines = Get-Content -LiteralPath $resultFile
    $passCount = @($lines | Where-Object { $_ -like 'PASS | *' }).Count
    $failCount = @($lines | Where-Object { $_ -like 'FAIL | *' }).Count
    $declaredPass = ($lines | Where-Object { $_ -like 'TOTAL_PASS=*' } | Select-Object -First 1)
    $declaredFail = ($lines | Where-Object { $_ -like 'TOTAL_FAIL=*' } | Select-Object -First 1)
    $declaredPassNum = if ($declaredPass) { [int]($declaredPass -replace '^TOTAL_PASS=', '') } else { -1 }
    $declaredFailNum = if ($declaredFail) { [int]($declaredFail -replace '^TOTAL_FAIL=', '') } else { -1 }

    $restartReady = Join-Path $fixtures 'restart-helper.ready'
    $restartStop = Join-Path $fixtures 'restart-helper.stop'
    [System.IO.File]::WriteAllText($restartStop, 'stop', (New-Object System.Text.UTF8Encoding($false)))
    $restartPidText = ''
    if (Test-Path -LiteralPath $restartReady) { $restartPidText = (Get-Content -LiteralPath $restartReady -Raw).Trim() }
    $restartPid = 0
    if ($restartPidText -match 'pid=(\d+)') { $restartPid = [int]$Matches[1] }
    $restartAlive = $false
    if ($restartPid -gt 0) {
        for ($i = 0; $i -lt 80; $i++) {
            $p = Get-Process -Id $restartPid -ErrorAction SilentlyContinue
            if (-not $p) { break }
            Start-Sleep -Milliseconds 100
        }
        $restartAlive = [bool](Get-Process -Id $restartPid -ErrorAction SilentlyContinue)
    }

    $holderSummaries = @()
    foreach ($h in $holders) {
        $holderSummaries += [ordered]@{
            name = $h.name; pid = $h.pid; data_dir = $h.data_dir;
            stopped_by_file = $h.stopped; exited = $h.exited; exit_code = $h.exit_code
        }
    }

    $summary = [ordered]@{
        generated_at = (Get-Date).ToString('o')
        test_only = $true
        isolated_run_dir = $runDir
        run_marker = $markerFile
        stub_exe = $stubExe
        stub_exe_sha256 = (Get-FileHash -LiteralPath $stubExe -Algorithm SHA256).Hash
        stub_exe_bytes = (Get-Item -LiteralPath $stubExe).Length
        stub_exit_code = $stubExit
        dead_pid_used = $deadPid
        denied_pid_used = if ($deniedPid) { [int]$deniedPid } else { 0 }
        total_pass = $passCount
        total_fail = $failCount
        declared_pass = $declaredPass
        declared_fail = $declaredFail
        all_passed = ($failCount -eq 0 -and $passCount -gt 0 -and $declaredPassNum -eq $passCount -and $declaredFailNum -eq 0)
        junction_setup = $junctionInfo
        junction_parent_fixture = $junctionParentFixture
        holders = $holderSummaries
        restart_helper = [ordered]@{ pid = $restartPid; alive_after_stop = $restartAlive }
        results = $lines
    }
    $summaryPath = Assert-InRun (Join-Path $runDir 'stub-summary.json')
    $summary | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $summaryPath -Encoding UTF8
    $runSummary = $summary
    Write-Output ('RUN_DIR=' + $runDir)
    Write-Output ('SUMMARY=' + $summaryPath)
    $summary | ConvertTo-Json -Depth 3
    if (-not $summary.all_passed) { exit 1 }
}
finally {
    try { Stop-AllHolders $holders } catch { Write-Warning $_ }
    try {
        $rReady = Join-Path $fixtures 'restart-helper.ready'
        $rStop = Join-Path $fixtures 'restart-helper.stop'
        if (Test-Path -LiteralPath $rReady) {
            [System.IO.File]::WriteAllText($rStop, 'stop', (New-Object System.Text.UTF8Encoding($false)))
            $txt = (Get-Content -LiteralPath $rReady -Raw).Trim()
            if ($txt -match 'pid=(\d+)') {
                $rpid = [int]$Matches[1]
                for ($j = 0; $j -lt 100; $j++) {
                    if (-not (Get-Process -Id $rpid -ErrorAction SilentlyContinue)) { break }
                    Start-Sleep -Milliseconds 100
                }
            }
        }
    } catch { Write-Warning $_ }
}
