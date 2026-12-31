; Local AI Hub installer safety behaviour test stub (TEST-ONLY, no installation)
; Maintainable isolated regression stub for tests/installer_safety.
;
; Strictly isolated:
;   - Uninstallable=no, CreateAppDir=no, CreateUninstallRegKey=no
;   - no [Files], [Registry], [Icons], [Dirs], [Run], [UninstallDelete] entries
;   - InitializeSetup runs all checks using the SAME shared safety include,
;     writes only below its own fresh temporary run directory, then returns
;     False so Inno Setup never enters the installation phase.
;   - The runner creates a new unique temp directory, sets TEMP/TMP there, and
;     refuses external path arguments or reusing an old run directory.

[Setup]
AppId={{7E4B3C11-2A6D-4F0B-9A11-5D0A3025C0DE}
AppName=Local AI Hub Installer Safety Stub TEST-ONLY
AppVersion=0.30.5
AppPublisher=TEST-ONLY (no installation)
DefaultDirName={autopf}\LocalAIHubInstallerSafetyStub-NOT-USED
DefaultGroupName=LocalAIHubInstallerSafetyStub-NOT-USED
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=.
OutputBaseFilename=LocalAIHubInstallerSafetyStub-TEST-ONLY
Compression=none
SolidCompression=no
CreateAppDir=no
Uninstallable=no
CreateUninstallRegKey=no
UsePreviousAppDir=no
DisableDirPage=yes
DisableStartupPrompt=yes
ShowLanguageDialog=no
VersionInfoVersion=0.30.5.0
VersionInfoProductVersion=0.30.5
VersionInfoProductName=Local AI Hub Installer Safety Stub TEST-ONLY

[Code]
#include "..\..\installer\LocalAIHub.safety.iss"

function GetCurrentProcessId(): DWORD; external 'GetCurrentProcessId@kernel32.dll stdcall';

var
  StubRoot, BaseDir, PythonExe, HelperScript: string;
  Results: TStringList;
  PassCount, FailCount: Integer;

procedure MakeFile(const Path, Content: string);
var
  SL: TStringList;
begin
  ForceDirectories(ExtractFileDir(Path));
  SL := TStringList.Create;
  try
    SL.Add(Content);
    SL.SaveToFile(Path);
  finally
    SL.Free;
  end;
end;

function ReadAll(const Path: string): string;
var
  Raw: AnsiString;
begin
  Result := '';
  if FileExists(Path) and LoadStringFromFile(Path, Raw) then
    Result := String(Raw);
end;

// Raw bytes as stored on disk (including any UTF-8 BOM and CRLF), used for
// exact before/after preservation checks instead of substring matching.
function ReadRaw(const Path: string): AnsiString;
var
  Raw: AnsiString;
begin
  Result := '';
  Raw := '';
  if FileExists(Path) and LoadStringFromFile(Path, Raw) then
    Result := Raw;
end;

function FileSha256(const Path: string): string;
begin
  Result := UpperCase(Trim(GetSHA256OfFile(Path)));
end;

function Trimmed(const Path: string): string;
begin
  Result := Trim(ReadAll(Path));
end;

function ReadEnvValue(const Key: string): string;
var
  Lines: TStringList;
  I: Integer;
  Prefix, Line: string;
begin
  Result := '';
  Prefix := Key + '=';
  Lines := TStringList.Create;
  try
    if not FileExists(StubRoot + '\stub-env.txt') then
      Exit;
    Lines.LoadFromFile(StubRoot + '\stub-env.txt');
    for I := 0 to Lines.Count - 1 do
    begin
      Line := Lines[I];
      if Copy(Line, 1, Length(Prefix)) = Prefix then
        Result := Trim(Copy(Line, Length(Prefix) + 1, MaxInt));
    end;
  finally
    Lines.Free;
  end;
end;

function WaitForFile(const Path: string; Attempts: Integer): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to Attempts do
  begin
    if FileExists(Path) then
    begin
      Result := True;
      Exit;
    end;
    Sleep(100);
  end;
end;

function WaitForAbsent(const Path: string; Attempts: Integer): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to Attempts do
  begin
    if not FileExists(Path) and not DirExists(Path) then
    begin
      Result := True;
      Exit;
    end;
    Sleep(100);
  end;
end;

procedure Check(const TestName: string; Ok: Boolean; const Detail: string);
begin
  if Ok then
    Inc(PassCount)
  else
    Inc(FailCount);
  if Ok then
    Results.Add('PASS | ' + TestName + ' | ' + Detail)
  else
    Results.Add('FAIL | ' + TestName + ' | ' + Detail);
end;

function IsHexTokenChar(C: Char): Boolean;
begin
  Result := ((C >= '0') and (C <= '9')) or ((C >= 'A') and (C <= 'F')) or ((C >= 'a') and (C <= 'f'));
end;

function LooksLikeGuidToken(const T: string): Boolean;
var
  I: Integer;
begin
  Result := False;
  if Length(T) <> 46 then
    Exit;
  if Copy(T, 1, 10) <> 'lah-owner-' then
    Exit;
  if (T[19] <> '-') or (T[24] <> '-') or (T[29] <> '-') or (T[34] <> '-') then
    Exit;
  for I := 11 to 46 do
  begin
    if (I = 19) or (I = 24) or (I = 29) or (I = 34) then
    begin
      if T[I] <> '-' then
        Exit;
    end
    else if not IsHexTokenChar(T[I]) then
      Exit;
  end;
  Result := True;
end;

procedure TestTokensAndPath();
var
  D, FilePath, T1, T2, T3, T4, MissingChild: string;
  OkAll: Boolean;
  I: Integer;
begin
  D := BaseDir + '\empty-claim';
  ForceDirectories(D);
  T1 := GenerateOwnerToken();
  T2 := GenerateOwnerToken();
  T3 := GenerateOwnerToken();
  T4 := GenerateOwnerToken();
  Check('generate_owner_token_guid_shape', LooksLikeGuidToken(T1), 'token=' + T1);
  Check('generate_owner_token_unique_same_second', (T1 <> T2) and (T2 <> T3) and (T3 <> T4) and (T1 <> T4), '4 GUID tokens unique in one run');
  Check('generate_owner_token_prefix', Pos('lah-owner-', T1) = 1, 'token prefix check');
  Check('safe_dir_drive_root_refused', not IsSafeDataDir('C:\'), 'drive root must be refused');
  Check('safe_dir_unc_refused', not IsSafeDataDir('\\server\share\child'), 'UNC path refused');
  Check('safe_dir_empty_refused', not IsSafeDataDir(''), 'empty path refused');
  Check('safe_dir_normal_child_accepted', IsSafeDataDir(D), 'normal isolated child dir accepted');
  MissingChild := BaseDir + '\future-normal-parent\deep-child';
  Check('safe_dir_missing_child_under_normal_parent', IsSafeDataDir(MissingChild), 'missing target under normal existing parent accepted for fresh install');
  FilePath := BaseDir + '\not-a-dir.txt';
  MakeFile(FilePath, 'plain-file');
  Check('safe_dir_regular_file_refused', not IsSafeDataDir(FilePath), 'regular file target refused');
  Check('safe_dir_unverifiable_path_refused', not IsSafeDataDir('C:\unverifiable<>path\child'), 'non-notfound path query error refused');
  OkAll := True;
  for I := 1 to 5 do
    if Trim(GenerateOwnerToken()) = '' then
      OkAll := False;
  Check('generate_owner_token_no_timestamp_fallback', OkAll, 'GUID generation succeeds on this host');
end;

procedure TestMarkerAndOwnership();
var
  D, MissingDir, FilePath, Tok: string;
  WOk, WO2: Boolean;
begin
  D := BaseDir + '\empty-claim';
  ForceDirectories(D);
  WOk := WriteOwnerMarker(D, 'tok-empty-001');
  Check('marker_write_fresh_dir', WOk and FileExists(OwnerMarkerPath(D)), 'WriteOwnerMarker on fresh isolated dir returned ' + IntToStr(Ord(WOk)));
  Check('marker_matches_fresh_token', MarkerMatchesToken(D, 'tok-empty-001') and IsOwnedDataDir(D, 'tok-empty-001'), 'fresh marker read back through ReadTextFile BOM strip');
  Check('marker_rejects_wrong_token', (not MarkerMatchesToken(D, 'tok-wrong')) and (not IsOwnedDataDir(D, 'tok-wrong')), 'wrong token must not match');
  WO2 := WriteOwnerMarker(D, 'tok-overwrite-attempt');
  Tok := ReadMarkerToken(D);
  Check('marker_write_does_not_overwrite', (not WO2) and (Tok = 'tok-empty-001'), 'existing marker retained=' + Tok);
  MissingDir := BaseDir + '\does-not-exist';
  Check('marker_write_missing_dir_refused', not WriteOwnerMarker(MissingDir, 'tok-x'), 'missing directory must not be created/marked');
  FilePath := BaseDir + '\not-a-dir.txt';
  Check('marker_write_regular_file_refused', not WriteOwnerMarker(FilePath, 'tok-x'), 'regular file path refused');
end;

procedure TestBomMarker();
var
  D: string;
  N: Integer;
begin
  D := BaseDir + '\bom-owned';
  Check('bom_marker_matches', MarkerMatchesToken(D, 'tok-bom-001'), 'UTF-8 BOM + CRLF marker matched after ReadTextFile BOM strip');
  Check('bom_marker_is_owned', IsOwnedDataDir(D, 'tok-bom-001'), 'BOM marker ownership check true');
  Check('bom_marker_wrong_token_rejected', not MarkerMatchesToken(D, 'tok-bom-other'), 'wrong token rejected with BOM marker');
  N := CleanupOwnedDataFiles(D, 'tok-bom-001');
  Check('bom_cleanup_count', N = 2, 'expected root scan_cache.json + marker = 2, got ' + IntToStr(N));
  Check('bom_cleanup_deletes_bom_marker', (not FileExists(OwnerMarkerPath(D))) and (not FileExists(D + '\scan_cache.json')), 'BOM marker and known root scan_cache deleted');
  Check('bom_cleanup_preserves_gguf', FileExists(D + '\model.gguf') and (Trimmed(D + '\model.gguf') = 'BOM-GGUF-KEEP') and DirExists(D), 'unknown model.gguf preserved, dir remains');
end;

procedure TestMixedCleanup();
var
  D: string;
  N: Integer;
begin
  D := BaseDir + '\owned-mixed';
  N := CleanupOwnedDataFiles(D, 'tok-mixed-001');
  Check('mixed_cleanup_count', N = 36, 'expected 15 root known + 20 lifecycle known + marker = 36, got ' + IntToStr(N));
  Check('mixed_root_known_deleted',
    (not FileExists(D + '\.legacy-migration.json'))
    and (not FileExists(D + '\.health_check_probe'))
    and (not FileExists(D + '\local_overrides.json'))
    and (not FileExists(D + '\scan_cache.json'))
    and (not FileExists(D + '\remote_catalog.json'))
    and (not FileExists(D + '\feedback.db'))
    and (not FileExists(D + '\feedback.db-wal'))
    and (not FileExists(D + '\feedback.db-shm'))
    and (not FileExists(D + '\feedback_config.json'))
    and (not FileExists(D + '\feedback_outbox.json'))
    and (not FileExists(D + '\feedback_account.json'))
    and (not FileExists(D + '\feedback_llm.json'))
    and (not FileExists(D + '\feedback_triage.json'))
    and (not FileExists(D + '\app_update_state.json'))
    and (not FileExists(D + '\security-status.json')),
    '15 root allow-list files at actual root locations deleted');
  Check('mixed_lifecycle_known_deleted',
    (not FileExists(D + '\lifecycle\.legacy-migration.json'))
    and (not FileExists(D + '\lifecycle\settings.json'))
    and (not FileExists(D + '\lifecycle\local_ai_hub.db'))
    and (not FileExists(D + '\lifecycle\local_ai_hub.db-wal'))
    and (not FileExists(D + '\lifecycle\local_ai_hub.db-shm'))
    and (not FileExists(D + '\lifecycle\skill_state.json'))
    and (not FileExists(D + '\lifecycle\discovery_cache.json'))
    and (not FileExists(D + '\lifecycle\last_plan.json'))
    and (not FileExists(D + '\lifecycle\last_scan.json'))
    and (not FileExists(D + '\lifecycle\last-clean-exit.json'))
    and (not FileExists(D + '\lifecycle\open_webui.json'))
    and (not FileExists(D + '\lifecycle\community_cache.json'))
    and (not FileExists(D + '\lifecycle\community_ai.json'))
    and (not FileExists(D + '\lifecycle\community_ai_cache.json'))
    and (not FileExists(D + '\lifecycle\onboarding.json'))
    and (not FileExists(D + '\lifecycle\onboarding_plan.json'))
    and (not FileExists(D + '\lifecycle\endpoints.json'))
    and (not FileExists(D + '\lifecycle\ai_3d_config.json'))
    and (not FileExists(D + '\lifecycle\comfyui_owned.json'))
    and (not FileExists(D + '\lifecycle\workbench_choice.json')),
    '20 lifecycle allow-list files at lifecycle locations deleted');
  Check('mixed_marker_deleted', not FileExists(OwnerMarkerPath(D)), 'owner marker deleted after cleanup');
  // Generic root settings.json and lifecycle-only names accidentally placed at
  // root are intentionally left for manual review (narrowed allow-list).
  Check('mixed_preserves_root_settings_json',
    FileExists(D + '\settings.json') and (Trimmed(D + '\settings.json') = '{"root_setting_keep":true}'),
    'generic root settings.json preserved');
  Check('mixed_preserves_misplaced_root_files',
    FileExists(D + '\local_ai_hub.db') and FileExists(D + '\local_ai_hub.db-wal') and FileExists(D + '\local_ai_hub.db-shm')
    and FileExists(D + '\onboarding.json') and FileExists(D + '\onboarding_plan.json')
    and FileExists(D + '\endpoints.json') and FileExists(D + '\ai_3d_config.json')
    and FileExists(D + '\comfyui_owned.json') and FileExists(D + '\workbench_choice.json')
    and FileExists(D + '\open_webui.json') and FileExists(D + '\community_cache.json')
    and FileExists(D + '\skill_state.json') and FileExists(D + '\discovery_cache.json')
    and FileExists(D + '\last_plan.json') and FileExists(D + '\last_scan.json'),
    'root files with lifecycle-only names preserved');
  Check('mixed_preserves_lifecycle_narrowed',
    FileExists(D + '\lifecycle\local_overrides.json') and FileExists(D + '\lifecycle\scan_cache.json')
    and FileExists(D + '\lifecycle\remote_catalog.json'),
    'lifecycle local_overrides/scan_cache/remote_catalog (not actual lifecycle locations) preserved');
  Check('mixed_preserves_known_name_directory',
    DirExists(D + '\lifecycle\benchmarks.json')
    and FileExists(D + '\lifecycle\benchmarks.json\child.dat')
    and (Trimmed(D + '\lifecycle\benchmarks.json\child.dat') = 'DIR-KEEP'),
    'directory named like allow-list file preserved (IsRegularFile=false)');
  Check('mixed_preserves_gguf', FileExists(D + '\model.gguf') and (Trimmed(D + '\model.gguf') = 'MIXED-GGUF-KEEP'), 'original GGUF preserved');
  Check('mixed_preserves_outputs', FileExists(D + '\outputs\result.bin') and (Trimmed(D + '\outputs\result.bin') = 'OUTPUT-KEEP'), 'outputs preserved');
  Check('mixed_preserves_works', FileExists(D + '\works\ep1\script.json') and (Trimmed(D + '\works\ep1\script.json') = '{"ep":"keep"}'), 'works preserved');
  Check('mixed_preserves_unknown', FileExists(D + '\unknown\keep.dat') and (Trimmed(D + '\unknown\keep.dat') = 'UNKNOWN-KEEP'), 'unknown dir preserved');
  Check('mixed_preserves_logs', FileExists(D + '\logs\app.log') and (Trimmed(D + '\logs\app.log') = 'LOG-KEEP'), 'logs preserved');
  Check('mixed_preserves_attachments', FileExists(D + '\feedback_attachments\att.png') and (Trimmed(D + '\feedback_attachments\att.png') = 'ATT-KEEP'), 'feedback attachments preserved');
  Check('mixed_preserves_user_note', FileExists(D + '\notes.txt') and (Trimmed(D + '\notes.txt') = 'USER-NOTE-KEEP'), 'user note preserved');
  Check('mixed_preserves_lifecycle_unknown',
    FileExists(D + '\lifecycle\keep.txt') and (Trimmed(D + '\lifecycle\keep.txt') = 'LIFE-KEEP')
    and FileExists(D + '\lifecycle\work\job.bin') and FileExists(D + '\lifecycle\environments\rt.bin'),
    'lifecycle unknown/work/environments preserved');
  Check('mixed_data_dir_preserved', DirExists(D), 'data dir not removed because user/unknown files remain');
  Check('mixed_not_owned_after_cleanup', not IsOwnedDataDir(D, 'tok-mixed-001'), 'marker removed so ownership false');
end;

procedure TestCleanOnlyOwned();
var
  D: string;
  N: Integer;
begin
  D := BaseDir + '\owned-clean';
  N := CleanupOwnedDataFiles(D, 'tok-clean-001');
  Check('clean_cleanup_count', N = 5, 'expected 2 root + 2 lifecycle + marker = 5, got ' + IntToStr(N));
  Check('clean_empty_dirs_removed', (not DirExists(D + '\lifecycle')) and (not DirExists(D)), 'empty lifecycle and owned empty data dir removed non-recursively');
  Check('clean_marker_removed', not FileExists(OwnerMarkerPath(D)), 'marker removed');
end;

procedure TestWrongTokenAndUnowned();
var
  D: string;
  N: Integer;
begin
  D := BaseDir + '\wrong-token';
  N := CleanupOwnedDataFiles(D, 'tok-WRONG');
  Check('wrong_token_cleanup_zero', N = 0, 'cleanup count=' + IntToStr(N));
  Check('wrong_token_all_preserved',
    FileExists(OwnerMarkerPath(D)) and (Trimmed(OwnerMarkerPath(D)) = 'tok-OWN-001')
    and FileExists(D + '\scan_cache.json') and FileExists(D + '\settings.json')
    and FileExists(D + '\model.gguf') and FileExists(D + '\outputs\out.bin'),
    'marker, scan_cache, root settings, GGUF, outputs preserved');
  Check('wrong_token_old_owned_new_not', IsOwnedDataDir(D, 'tok-OWN-001') and (not IsOwnedDataDir(D, 'tok-WRONG')), 'old token owned, wrong token not');

  D := BaseDir + '\unowned';
  N := CleanupOwnedDataFiles(D, 'tok-any');
  Check('unowned_cleanup_zero', N = 0, 'unowned dir cleanup count=' + IntToStr(N));
  Check('unowned_all_preserved',
    (not FileExists(OwnerMarkerPath(D))) and FileExists(D + '\scan_cache.json')
    and FileExists(D + '\local_ai_hub.db') and FileExists(D + '\settings.json')
    and FileExists(D + '\model.gguf') and FileExists(D + '\outputs\out.bin'),
    'unowned dir files all preserved');
  Check('unowned_not_owned', not IsOwnedDataDir(D, 'tok-any'), 'no marker means not owned');

  D := BaseDir + '\marker-is-dir';
  N := CleanupOwnedDataFiles(D, 'tok-any');
  Check('marker_dir_cleanup_zero', N = 0, 'marker path is directory, cleanup count=' + IntToStr(N));
  Check('marker_dir_all_preserved',
    DirExists(OwnerMarkerPath(D)) and FileExists(OwnerMarkerPath(D) + '\child.txt') and FileExists(D + '\scan_cache.json'),
    'directory at marker path and data preserved');
end;

procedure TestRecheckOwnershipAndSiblings();
var
  A, B, D: string;
  N: Integer;
begin
  A := BaseDir + '\multi-instance-a';
  B := BaseDir + '\multi-instance-b';
  N := CleanupOwnedDataFiles(A, 'tok-shared-001');
  Check('sibling_cleanup_target_only_count', N = 2, 'A cleanup = scan_cache + marker = 2, got ' + IntToStr(N));
  Check('sibling_cleanup_target_deleted', (not FileExists(A + '\scan_cache.json')) and (not FileExists(OwnerMarkerPath(A))), 'A known file/marker deleted');
  Check('sibling_target_preserved', FileExists(A + '\model.gguf') and FileExists(A + '\settings.json'), 'A user-like files preserved');
  Check('sibling_other_install_untouched',
    FileExists(B + '\scan_cache.json') and FileExists(B + '\model.gguf')
    and FileExists(OwnerMarkerPath(B)) and (Trimmed(OwnerMarkerPath(B)) = 'tok-shared-001')
    and (Trimmed(B + '\model.gguf') = 'SIBLING-B-GGUF-KEEP'),
    'same-token sibling directory entirely untouched');

  D := BaseDir + '\ownership-flip';
  ForceDirectories(D);
  MakeFile(OwnerMarkerPath(D), 'tok-flip-A');
  MakeFile(D + '\scan_cache.json', 'FLIP-CACHE');
  MakeFile(D + '\model.gguf', 'FLIP-GGUF-KEEP');
  Check('ownership_flip_initially_owned', IsOwnedDataDir(D, 'tok-flip-A'), 'fixture owned by token A');
  MakeFile(OwnerMarkerPath(D), 'tok-flip-B');
  N := CleanupOwnedDataFiles(D, 'tok-flip-A');
  Check('ownership_flip_cleanup_zero', N = 0, 'cleanup count after marker token changed=' + IntToStr(N));
  Check('ownership_flip_preserved',
    FileExists(OwnerMarkerPath(D)) and (ReadMarkerToken(D) = 'tok-flip-B')
    and FileExists(D + '\scan_cache.json') and FileExists(D + '\model.gguf'),
    'new marker, data and model preserved after ownership change');
end;

procedure TestLockCleanup();
var
  D: string;
  N: Integer;
begin
  D := BaseDir + '\locks-owned';
  N := CleanupOwnedLockFiles(D, 'tok-lock-001');
  Check('locks_owned_count', N = 2, 'lock + instance.json expected 2, got ' + IntToStr(N));
  Check('locks_deleted', (not FileExists(D + '\local_ai_hub.instance.lock')) and (not FileExists(D + '\instance.json')), 'stale lock/meta deleted in owned dir after confirmed exit/free lock probe');
  Check('locks_preserves_data',
    FileExists(OwnerMarkerPath(D)) and FileExists(D + '\scan_cache.json') and FileExists(D + '\model.gguf'),
    'marker, scan_cache, model preserved when only lock cleanup runs');
  D := BaseDir + '\locks-unowned';
  N := CleanupOwnedLockFiles(D, 'tok-any');
  Check('locks_unowned_count_zero', N = 0, 'unowned lock cleanup count=' + IntToStr(N));
  Check('locks_unowned_preserved',
    FileExists(D + '\local_ai_hub.instance.lock') and FileExists(D + '\instance.json') and FileExists(D + '\scan_cache.json'),
    'unowned lock/meta/data preserved');
end;

procedure TestLiveHeldFixtures();
var
  D, BeforeMeta: string;
  N: Integer;
begin
  D := BaseDir + '\locks-held-live';
  BeforeMeta := ReadAll(D + '\instance.json');
  Check('held_live_state_active', GetInstanceState(D) = INSTANCE_STATE_ACTIVE, 'real held byte lock + live PID meta => ACTIVE');
  Check('held_live_live_queries', HasLiveInstance(D) and HasLiveOrUncertainInstance(D), 'HasLiveInstance and HasLiveOrUncertainInstance true');
  Check('held_live_readonly', (Pos('"pid"', ReadAll(D + '\instance.json')) > 0) and (ReadAll(D + '\instance.json') = BeforeMeta), 'live instance.json unchanged by read/probe');
  N := CleanupOwnedLockFiles(D, 'tok-held-live');
  Check('held_live_lock_cleanup_zero', N = 0, 'lock cleanup refused on active holder, count=' + IntToStr(N));
  N := CleanupOwnedDataFiles(D, 'tok-held-live');
  Check('held_live_data_cleanup_zero', N = 0, 'data cleanup refused on active holder, count=' + IntToStr(N));
  Check('held_live_preserved',
    FileExists(OwnerMarkerPath(D)) and FileExists(D + '\scan_cache.json')
    and FileExists(D + '\model.gguf') and FileExists(D + '\outputs\out.bin')
    and FileExists(D + '\local_ai_hub.instance.lock') and FileExists(D + '\instance.json')
    and (ReadAll(D + '\instance.json') = BeforeMeta),
    'all lock/data/marker files preserved while holder active');

  // Metadata says dead PID, but the real byte lock is still held by the helper:
  // must be UNCERTAIN (contradiction), never treated as exited/free.
  D := BaseDir + '\locks-held-stale-meta';
  BeforeMeta := ReadAll(D + '\instance.json');
  Check('held_stale_meta_state_uncertain', GetInstanceState(D) = INSTANCE_STATE_UNCERTAIN, 'dead PID meta + held byte lock => UNCERTAIN');
  Check('held_stale_meta_live_query', HasLiveOrUncertainInstance(D) and not HasLiveInstance(D), 'uncertain blocks cleanup, not reported as confirmed live');
  N := CleanupOwnedLockFiles(D, 'tok-held-stale');
  Check('held_stale_meta_lock_cleanup_zero', N = 0, 'lock cleanup refused for held lock with stale-dead meta, count=' + IntToStr(N));
  N := CleanupOwnedDataFiles(D, 'tok-held-stale');
  Check('held_stale_meta_data_cleanup_zero', N = 0, 'data cleanup refused for held lock with stale-dead meta, count=' + IntToStr(N));
  Check('held_stale_meta_preserved',
    (ReadAll(D + '\instance.json') = BeforeMeta)
    and FileExists(D + '\local_ai_hub.instance.lock')
    and FileExists(OwnerMarkerPath(D)) and FileExists(D + '\scan_cache.json')
    and FileExists(D + '\model.gguf'),
    'stale-dead meta, held lock, marker, data preserved unchanged');
end;

procedure TestLiveAndUncertain();
var
  D, ActiveJson, MetaPath, DeadPidText, DeniedPidText: string;
  BeforeRaw, AfterProbeRaw, AfterCleanupRaw: AnsiString;
  BeforeHash, AfterProbeHash, AfterCleanupHash: string;
  ActivePid, DeadPid, DeniedPid: DWORD;
  N: Integer;
  Ok: Boolean;
begin
  Check('process_classify_openparam87_exited', ClassifyOpenProcessError(87) = PROCESS_STATE_EXITED, 'OpenProcess ERROR_INVALID_PARAMETER => EXITED');
  Check('process_classify_openaccess5_unknown', ClassifyOpenProcessError(5) = PROCESS_STATE_UNKNOWN, 'OpenProcess access denied => UNKNOWN');
  Check('process_classify_openother_unknown', ClassifyOpenProcessError(32) = PROCESS_STATE_UNKNOWN, 'OpenProcess sharing/other error => UNKNOWN');
  Check('process_classify_exit_query_fail_unknown', ClassifyProcessExit(False, 0) = PROCESS_STATE_UNKNOWN, 'GetExitCodeProcess failure => UNKNOWN');
  Check('process_classify_exit_active', ClassifyProcessExit(True, 259) = PROCESS_STATE_ALIVE, 'exit code 259 => ALIVE');
  Check('process_classify_exit_done', ClassifyProcessExit(True, 0) = PROCESS_STATE_EXITED, 'exit code 0 => EXITED');

  ActivePid := GetCurrentProcessId();
  D := BaseDir + '\live-pid';
  ForceDirectories(D);
  MakeFile(OwnerMarkerPath(D), 'tok-live-pid');
  MakeFile(D + '\scan_cache.json', 'LIVE-CACHE-KEEP');
  MakeFile(D + '\model.gguf', 'LIVE-GGUF-KEEP');
  ActiveJson := '{"pid": ' + IntToStr(ActivePid) + ', "started_at": "2026-12-31T00:00:00+00:00"}';
  MetaPath := D + '\instance.json';
  MakeFile(MetaPath, ActiveJson);
  // Sample the file immediately after it has been written: raw bytes include
  // the UTF-8 BOM + CRLF written by TStringList.SaveToFile, and SHA-256 is
  // computed from the on-disk bytes.
  BeforeRaw := ReadRaw(MetaPath);
  BeforeHash := FileSha256(MetaPath);
  Check('live_instance_sample_valid',
    (Length(BeforeRaw) > 0)
    and (Pos(ActiveJson, ReadAll(MetaPath)) > 0)
    and (Pos(IntToStr(ActivePid), ReadAll(MetaPath)) > 0)
    and (Length(BeforeHash) = 64),
    'sample non-empty/content ok raw_bytes=' + IntToStr(Length(BeforeRaw)) + ' sha256=' + BeforeHash);
  Check('process_alive_self', QueryProcessState(ActivePid) = PROCESS_STATE_ALIVE, 'current stub PID=' + IntToStr(ActivePid));
  Check('process_alive_zero_false', not IsProcessAlive(0) and (QueryProcessState(0) = PROCESS_STATE_UNKNOWN), 'PID 0 is UNKNOWN/not alive');
  Check('live_instance_active_pid', HasLiveInstance(D) and HasLiveOrUncertainInstance(D) and (GetInstanceState(D) = INSTANCE_STATE_ACTIVE), 'active instance.json PID detected');
  // Read-only probes above must not alter a single byte (full raw byte and
  // SHA-256 equality, not substring containment).
  AfterProbeRaw := ReadRaw(MetaPath);
  AfterProbeHash := FileSha256(MetaPath);
  Check('live_instance_readonly',
    (Length(BeforeRaw) > 0) and (Length(AfterProbeRaw) > 0)
    and (Pos(ActiveJson, ReadAll(MetaPath)) > 0)
    and (Length(BeforeHash) = 64)
    and (AfterProbeHash = BeforeHash)
    and (AfterProbeRaw = BeforeRaw),
    'full raw bytes and SHA-256 equal after read-only probes raw_bytes='
    + IntToStr(Length(BeforeRaw)) + ' sha256=' + BeforeHash
    + ' sha256_after=' + AfterProbeHash
    + ' raw_equal=' + IntToStr(Ord(AfterProbeRaw = BeforeRaw)));
  N := CleanupOwnedLockFiles(D, 'tok-live-pid');
  Check('live_pid_lock_cleanup_zero', N = 0, 'lock cleanup refused while PID live');
  N := CleanupOwnedDataFiles(D, 'tok-live-pid');
  Check('live_pid_data_cleanup_zero', N = 0, 'data cleanup refused while PID live');
  // Cleanup refusal must also leave the full file bytes/SHA-256 identical.
  AfterCleanupRaw := ReadRaw(MetaPath);
  AfterCleanupHash := FileSha256(MetaPath);
  Check('live_instance_unchanged_after_cleanup_refusal',
    (Length(BeforeRaw) > 0) and (Length(AfterCleanupRaw) > 0)
    and (Pos(ActiveJson, ReadAll(MetaPath)) > 0)
    and (Length(BeforeHash) = 64)
    and (AfterCleanupHash = BeforeHash)
    and (AfterCleanupRaw = BeforeRaw),
    'full raw bytes and SHA-256 equal after cleanup refusal raw_bytes='
    + IntToStr(Length(BeforeRaw)) + ' sha256=' + BeforeHash
    + ' sha256_after=' + AfterCleanupHash
    + ' raw_equal=' + IntToStr(Ord(AfterCleanupRaw = BeforeRaw)));
  Check('live_pid_all_preserved',
    FileExists(MetaPath) and FileExists(OwnerMarkerPath(D))
    and FileExists(D + '\scan_cache.json') and FileExists(D + '\model.gguf')
    and (ReadRaw(MetaPath) = BeforeRaw)
    and (FileSha256(MetaPath) = BeforeHash)
    and (Pos(ActiveJson, ReadAll(MetaPath)) > 0),
    'live metadata (raw bytes/SHA-256), marker, data, model preserved sha256=' + BeforeHash);

  DeadPid := StrToIntDef(Trim(ReadAll(StubRoot + '\dead-pid.txt')), 0);
  Check('dead_pid_fixture_available', DeadPid > 0, 'runner supplied exited PID=' + IntToStr(DeadPid));
  Check('process_alive_dead_pid_false', QueryProcessState(DeadPid) = PROCESS_STATE_EXITED, 'real exited PID query => EXITED');
  D := BaseDir + '\dead-pid';
  ForceDirectories(D);
  MakeFile(D + '\instance.json', '{"pid": ' + IntToStr(DeadPid) + '}');
  Check('dead_instance_pid_not_live', (not HasLiveInstance(D)) and (not HasLiveOrUncertainInstance(D)) and (GetInstanceState(D) = INSTANCE_STATE_EXITED), 'dead PID without lock => EXITED, not live/uncertain');

  D := BaseDir + '\no-instance';
  ForceDirectories(D);
  Check('missing_instance_not_live_or_uncertain', (not HasLiveInstance(D)) and (not HasLiveOrUncertainInstance(D)) and (GetInstanceState(D) = INSTANCE_STATE_NONE), 'missing metadata and no lock => NONE');

  D := BaseDir + '\lock-only';
  ForceDirectories(D);
  MakeFile(OwnerMarkerPath(D), 'tok-lock-only');
  MakeFile(D + '\local_ai_hub.instance.lock', '');
  MakeFile(D + '\scan_cache.json', 'LOCKONLY-CACHE-KEEP');
  MakeFile(D + '\model.gguf', 'LOCKONLY-GGUF-KEEP');
  Check('lock_only_uncertain', (not HasLiveInstance(D)) and HasLiveOrUncertainInstance(D) and (GetInstanceState(D) = INSTANCE_STATE_UNCERTAIN), 'no valid PID but lock path exists => UNCERTAIN');
  N := CleanupOwnedLockFiles(D, 'tok-lock-only');
  Check('lock_only_lock_cleanup_zero', N = 0, 'lock-only cleanup refused, count=' + IntToStr(N));
  N := CleanupOwnedDataFiles(D, 'tok-lock-only');
  Check('lock_only_data_cleanup_zero', N = 0, 'lock-only data cleanup refused, count=' + IntToStr(N));
  Check('lock_only_preserved', FileExists(OwnerMarkerPath(D)) and FileExists(D + '\local_ai_hub.instance.lock') and FileExists(D + '\scan_cache.json') and FileExists(D + '\model.gguf'), 'lock-only marker/lock/data preserved');

  D := BaseDir + '\malformed-meta-lock';
  ForceDirectories(D);
  MakeFile(OwnerMarkerPath(D), 'tok-mal-lock');
  MakeFile(D + '\instance.json', '{"pid": "not-a-number"}');
  MakeFile(D + '\local_ai_hub.instance.lock', '');
  MakeFile(D + '\scan_cache.json', 'MAL-CACHE-KEEP');
  Check('malformed_meta_with_lock_uncertain', (not HasLiveInstance(D)) and HasLiveOrUncertainInstance(D) and (GetInstanceState(D) = INSTANCE_STATE_UNCERTAIN), 'invalid PID + lock => UNCERTAIN');
  N := CleanupOwnedDataFiles(D, 'tok-mal-lock');
  Check('malformed_meta_with_lock_cleanup_zero', N = 0, 'cleanup refused for malformed meta + lock, count=' + IntToStr(N));
  Check('malformed_meta_with_lock_preserved', FileExists(D + '\instance.json') and FileExists(D + '\local_ai_hub.instance.lock') and FileExists(D + '\scan_cache.json'), 'malformed meta, lock, data preserved');

  D := BaseDir + '\malformed-meta-no-lock';
  ForceDirectories(D);
  MakeFile(OwnerMarkerPath(D), 'tok-mal-nolock');
  MakeFile(D + '\instance.json', '{"pid": "not-a-number"}');
  MakeFile(D + '\scan_cache.json', 'MALNOLOCK-CACHE-KEEP');
  Check('malformed_meta_without_lock_uncertain', (not HasLiveInstance(D)) and HasLiveOrUncertainInstance(D) and (GetInstanceState(D) = INSTANCE_STATE_UNCERTAIN), 'invalid PID without lock is still UNCERTAIN');
  N := CleanupOwnedLockFiles(D, 'tok-mal-nolock');
  Check('malformed_meta_without_lock_cleanup_zero', N = 0, 'lock/meta cleanup refused for malformed meta, count=' + IntToStr(N));
  N := CleanupOwnedDataFiles(D, 'tok-mal-nolock');
  Check('malformed_meta_without_lock_data_cleanup_zero', N = 0, 'data cleanup refused for malformed meta, count=' + IntToStr(N));
  Check('malformed_meta_without_lock_preserved', FileExists(D + '\instance.json') and FileExists(D + '\scan_cache.json') and FileExists(OwnerMarkerPath(D)), 'malformed meta and data preserved');

  D := BaseDir + '\dead-pid-with-lock';
  ForceDirectories(D);
  MakeFile(OwnerMarkerPath(D), 'tok-dead-lock');
  MakeFile(D + '\instance.json', '{"pid": ' + IntToStr(DeadPid) + '}');
  MakeFile(D + '\local_ai_hub.instance.lock', '');
  MakeFile(D + '\scan_cache.json', 'DEADLOCK-CACHE-KEEP');
  MakeFile(D + '\model.gguf', 'DEADLOCK-GGUF-KEEP');
  Check('dead_pid_with_free_lock_exited', (not HasLiveOrUncertainInstance(D)) and (GetInstanceState(D) = INSTANCE_STATE_EXITED), 'dead PID + unheld/free lock => EXITED confirmed');
  N := CleanupOwnedLockFiles(D, 'tok-dead-lock');
  Check('dead_pid_with_free_lock_cleanup_count', N = 2, 'stale lock/meta cleanup allowed after confirmed exit, count=' + IntToStr(N));
  Check('dead_pid_with_free_lock_data_preserved', FileExists(D + '\scan_cache.json') and FileExists(D + '\model.gguf') and FileExists(OwnerMarkerPath(D)), 'lock cleanup leaves marker and data preserved');

  DeniedPid := StrToIntDef(Trim(ReadAll(StubRoot + '\denied-pid.txt')), 0);
  Check('access_denied_fixture_available', DeniedPid > 0, 'runner supplied access-denied PID=' + IntToStr(DeniedPid));
  Check('process_denied_pid_unknown', QueryProcessState(DeniedPid) = PROCESS_STATE_UNKNOWN, 'protected/access-denied PID query => UNKNOWN');
  if DeniedPid > 0 then
  begin
    D := BaseDir + '\access-denied';
    ForceDirectories(D);
    MakeFile(OwnerMarkerPath(D), 'tok-denied');
    MakeFile(D + '\instance.json', '{"pid": ' + IntToStr(DeniedPid) + '}');
    MakeFile(D + '\scan_cache.json', 'DENIED-CACHE-KEEP');
    MakeFile(D + '\model.gguf', 'DENIED-GGUF-KEEP');
    Check('access_denied_state_uncertain', GetInstanceState(D) = INSTANCE_STATE_UNCERTAIN, 'access-denied PID meta => UNCERTAIN');
    Check('access_denied_live_or_uncertain', (not HasLiveInstance(D)) and HasLiveOrUncertainInstance(D), 'uncertain blocks uninstall flow');
    N := CleanupOwnedLockFiles(D, 'tok-denied');
    Check('access_denied_lock_cleanup_zero', N = 0, 'lock cleanup refused for access-denied PID, count=' + IntToStr(N));
    N := CleanupOwnedDataFiles(D, 'tok-denied');
    Check('access_denied_data_cleanup_zero', N = 0, 'data cleanup refused for access-denied PID, count=' + IntToStr(N));
    Check('access_denied_preserved',
      FileExists(D + '\instance.json') and FileExists(D + '\scan_cache.json')
      and FileExists(D + '\model.gguf') and FileExists(OwnerMarkerPath(D)),
      'access-denied metadata/marker/data preserved');
  end
  else
  begin
    Check('access_denied_fixture_skipped', False, 'non-elevated test requires an access-denied PID (e.g. PID 4)');
  end;

  D := BaseDir + '\readonly-case';
  Check('readonly_has_live_or_uncertain', HasLiveOrUncertainInstance(D), 'lock present without PID => uncertain/needs exit');
  Check('readonly_has_live', not HasLiveInstance(D), 'live check false without instance.json');
  Check('readonly_is_owned', IsOwnedDataDir(D, 'tok-ro-001') and MarkerMatchesToken(D, 'tok-ro-001'), 'owned read-only check');
  Check('readonly_safe_and_normal', IsSafeDataDir(D) and IsNormalDirectory(D) and (not PathIsReparsePoint(D)), 'path classification read-only');
  Check('readonly_directory_not_empty', not DirectoryEmpty(D), 'non-empty detection');
  Check('readonly_regular_file_true', IsRegularFile(D + '\scan_cache.json') and (not IsRegularFile(D)), 'regular-file classification');
  Check('readonly_no_side_effects',
    FileExists(OwnerMarkerPath(D)) and (Trimmed(OwnerMarkerPath(D)) = 'tok-ro-001')
    and FileExists(D + '\scan_cache.json') and (Trimmed(D + '\scan_cache.json') = '{"ro":true}')
    and FileExists(D + '\model.gguf') and (Trimmed(D + '\model.gguf') = 'RO-GGUF-KEEP')
    and FileExists(D + '\outputs\a.bin') and FileExists(D + '\local_ai_hub.instance.lock')
    and (ReadAll(D + '\local_ai_hub.instance.lock') = 'RO-LOCK'),
    'read-only checks left marker, scan_cache, model, outputs, lock in place');
end;

procedure TestUpgradeSimulation();
var
  D, OldToken, NewToken: string;
  N: Integer;
  WOk: Boolean;
begin
  // Simulation only: existing owned dir + old token, clean exit (no lock/meta).
  D := BaseDir + '\upgrade-existing';
  OldToken := 'lah-owner-existing-0001';
  NewToken := 'lah-owner-new-9999';
  Check('upgrade_old_token_matches', MarkerMatchesToken(D, OldToken) and IsOwnedDataDir(D, OldToken), 'existing marker matches old token');
  Check('upgrade_new_token_not_owned', not MarkerMatchesToken(D, NewToken) and not IsOwnedDataDir(D, NewToken), 'new token does not match existing marker');
  Check('upgrade_clean_state_none', GetInstanceState(D) = INSTANCE_STATE_NONE, 'clean-exit upgrade fixture has no lock/instance');
  WOk := WriteOwnerMarker(D, NewToken);
  Check('upgrade_marker_not_overwritten', not WOk, 'WriteOwnerMarker refused because marker exists');
  Check('upgrade_marker_keeps_old_token', ReadMarkerToken(D) = OldToken, 'old token retained=' + ReadMarkerToken(D));
  N := CleanupOwnedLockFiles(D, OldToken);
  Check('upgrade_clean_lock_cleanup_zero', N = 0, 'no lock/meta to delete on clean exit, got ' + IntToStr(N));
  Check('upgrade_data_preserved',
    IsOwnedDataDir(D, OldToken) and FileExists(D + '\local_overrides.json')
    and FileExists(D + '\lifecycle\settings.json') and FileExists(D + '\lifecycle\local_ai_hub.db')
    and FileExists(D + '\model.gguf') and (Trimmed(D + '\model.gguf') = 'UPGRADE-GGUF-KEEP')
    and FileExists(D + '\outputs\keep.bin') and DirExists(D + '\unknown'),
    'existing data, GGUF, outputs and unknown dir preserved during simulated upgrade');

  D := BaseDir + '\upgrade-stale-dead';
  Check('upgrade_stale_dead_state_exited', GetInstanceState(D) = INSTANCE_STATE_EXITED, 'old-token dir with dead meta + free lock => EXITED');
  N := CleanupOwnedLockFiles(D, OldToken);
  Check('upgrade_stale_dead_lock_cleanup_count', N = 2, 'expected stale lock + meta = 2, got ' + IntToStr(N));
  Check('upgrade_stale_dead_preserved',
    IsOwnedDataDir(D, OldToken) and FileExists(D + '\scan_cache.json')
    and FileExists(D + '\model.gguf') and FileExists(D + '\outputs\keep.bin'),
    'upgrade stale-lock cleanup preserves marker/data/model/outputs');
end;

procedure TestAutostartMatching();
var
  AppExe, OtherExe: string;
begin
  AppExe := 'C:\Program Files\Local AI Hub\LocalAIHub.exe';
  OtherExe := 'C:\Other Path\Local AI Hub\LocalAIHub.exe';
  Check('run_exact_quoted_minimized', IsOwnedRunCommand('"' + AppExe + '" --minimized', AppExe), 'exact quoted path + --minimized matches');
  Check('run_exact_quoted_plain', IsOwnedRunCommand('"' + AppExe + '"', AppExe), 'exact quoted path matches');
  Check('run_case_insensitive', IsOwnedRunCommand('"' + LowerCase(AppExe) + '" --minimized', AppExe), 'case-insensitive path comparison');
  Check('run_extra_arg_rejected', not IsOwnedRunCommand('"' + AppExe + '" --minimized --extra', AppExe), 'extra args rejected');
  Check('run_other_path_same_exe_name_rejected', not IsOwnedRunCommand('"' + OtherExe + '" --minimized', AppExe), 'another path with same LocalAIHub.exe name rejected');
  Check('run_other_path_plain_rejected', not IsOwnedRunCommand('"' + OtherExe + '"', AppExe), 'another path plain command rejected');
  Check('run_unquoted_rejected', not IsOwnedRunCommand(AppExe + ' --minimized', AppExe), 'unquoted command rejected');
  Check('run_empty_rejected', not IsOwnedRunCommand('', AppExe), 'empty command rejected');
  Check('run_relative_rejected', not IsOwnedRunCommand('LocalAIHub.exe --minimized', AppExe), 'relative command rejected');
end;

procedure TestJunctions();
var
  D, J, Target, BeforeMeta: string;
  N, RootN: Integer;
begin
  // 1) Data dir itself is a junction.
  D := BaseDir + '\junction-root\data-link';
  Target := BaseDir + '\junction-root\target';
  Check('junction_root_is_reparse', DirExists(D) and PathIsReparsePoint(D) and (not IsNormalDirectory(D)), 'directory junction detected as reparse / not normal');
  Check('junction_root_safe_false', not IsSafeDataDir(D), 'junction root not safe data dir');
  Check('junction_root_not_owned', not IsOwnedDataDir(D, 'tok-jroot-001') and not MarkerMatchesToken(D, 'tok-jroot-001'), 'owned check refuses junction root');
  RootN := CleanupOwnedDataFiles(D, 'tok-jroot-001');
  Check('junction_root_cleanup_zero', RootN = 0, 'cleanup on junction root count=' + IntToStr(RootN));
  Check('junction_root_lock_cleanup_zero', CleanupOwnedLockFiles(D, 'tok-jroot-001') = 0, 'lock cleanup on junction root count=0');
  Check('junction_root_target_preserved',
    FileExists(Target + '\.local-ai-hub-installer-owner') and FileExists(Target + '\scan_cache.json')
    and FileExists(Target + '\settings.json') and FileExists(Target + '\model.gguf')
    and (Trimmed(Target + '\model.gguf') = 'JROOT-GGUF-KEEP'),
    'junction target marker/scan_cache/settings/GGUF preserved');
  Check('junction_root_still_reparse', PathIsReparsePoint(D) and DirExists(Target), 'junction itself not deleted');

  // 2) lifecycle child itself is a junction.
  D := BaseDir + '\junction-lifecycle\data';
  J := D + '\lifecycle';
  Target := BaseDir + '\junction-lifecycle\target-lifecycle';
  Check('junction_lifecycle_is_reparse', DirExists(J) and PathIsReparsePoint(J) and (not IsNormalDirectory(J)), 'lifecycle directory junction detected');
  Check('junction_lifecycle_regular_file_false', not IsRegularFile(J), 'junction rejected as regular file');
  N := CleanupOwnedDataFiles(D, 'tok-jlife-001');
  Check('junction_lifecycle_cleanup_count', N = 2, 'expected root scan_cache.json + marker = 2, got ' + IntToStr(N));
  Check('junction_lifecycle_root_cleaned_and_settings_kept',
    (not FileExists(D + '\scan_cache.json')) and (not FileExists(OwnerMarkerPath(D)))
    and FileExists(D + '\settings.json') and (Trimmed(D + '\settings.json') = '{"jlife-root-preserve":true}'),
    'owned root known file + marker deleted; generic root settings preserved');
  Check('junction_lifecycle_target_preserved',
    FileExists(Target + '\settings.json') and (Trimmed(Target + '\settings.json') = '{"jtarget":true}')
    and FileExists(Target + '\local_ai_hub.db') and FileExists(Target + '\keep.txt'),
    'all files inside lifecycle junction target preserved');
  Check('junction_lifecycle_link_and_dir_preserved', PathIsReparsePoint(J) and DirExists(J) and DirExists(Target) and DirExists(D), 'lifecycle junction and data dir preserved');

  // 3) Parent is a junction, leaf is a normal directory carrying the matching
  // marker and samples. The runner verifies the on-disk shape through the link
  // (leaf is a normal directory and its marker matches); the stub verifies the
  // safety logic never trusts or touches this path.
  D := BaseDir + '\junction-parent\link\child';
  J := BaseDir + '\junction-parent\link';
  Target := BaseDir + '\junction-parent\target\child';
  Check('junction_parent_link_is_reparse', DirExists(J) and PathIsReparsePoint(J), 'parent junction detected');
  Check('junction_parent_target_marker_matches', MarkerMatchesToken(Target, 'tok-jparent-001'), 'direct target leaf has matching marker token');
  Check('junction_parent_safe_dir_false', not IsSafeDataDir(D), 'IsSafeDataDir refuses path beneath parent junction');
  Check('junction_parent_not_owned', not IsOwnedDataDir(D, 'tok-jparent-001'), 'ownership refuses path beneath parent junction');
  Check('junction_parent_write_marker_refused', not WriteOwnerMarker(D, 'lah-owner-through-junction'), 'WriteOwnerMarker refuses path beneath parent junction');
  RootN := CleanupOwnedDataFiles(D, 'tok-jparent-001');
  Check('junction_parent_data_cleanup_zero', RootN = 0, 'data cleanup beneath parent junction count=' + IntToStr(RootN));
  Check('junction_parent_lock_cleanup_zero', CleanupOwnedLockFiles(D, 'tok-jparent-001') = 0, 'lock cleanup beneath parent junction count=0');
  Check('junction_parent_target_preserved',
    FileExists(Target + '\.local-ai-hub-installer-owner')
    and (Trimmed(OwnerMarkerPath(Target)) = 'tok-jparent-001')
    and FileExists(Target + '\scan_cache.json') and FileExists(Target + '\settings.json')
    and FileExists(Target + '\model.gguf') and (Trimmed(Target + '\model.gguf') = 'JPARENT-GGUF-KEEP')
    and FileExists(Target + '\outputs\a.bin') and FileExists(Target + '\local_ai_hub.instance.lock'),
    'parent-junction target marker/scan_cache/settings/model/outputs/lock all preserved');
  Check('junction_parent_link_and_target_preserved', PathIsReparsePoint(J) and DirExists(J) and DirExists(Target), 'parent junction link and target untouched');
end;

procedure TestRestartAfterConfirm();
var
  D, ReadyPath, StopPath, Params, BeforeState: string;
  ResultCode: Integer;
  Started, ReadyOk, Stopped: Boolean;
  N: Integer;
begin
  D := BaseDir + '\restart-after-confirm';
  ForceDirectories(D);
  MakeFile(OwnerMarkerPath(D), 'tok-restart-001');
  MakeFile(D + '\scan_cache.json', 'RESTART-CACHE');
  MakeFile(D + '\lifecycle\settings.json', '{"restart":true}');
  MakeFile(D + '\lifecycle\local_ai_hub.db', 'RDB');
  MakeFile(D + '\model.gguf', 'RESTART-GGUF-KEEP');
  MakeFile(D + '\outputs\a.bin', 'RESTART-OUT');
  MakeFile(D + '\local_ai_hub.instance.lock', 'STALE-LOCK');
  MakeFile(D + '\instance.json', '{"pid": ' + Trim(ReadAll(StubRoot + '\dead-pid.txt')) + '}');
  BeforeState := ReadAll(D + '\instance.json');
  Check('restart_initial_confirmed_exited', (GetInstanceState(D) = INSTANCE_STATE_EXITED) and (not HasLiveOrUncertainInstance(D)), 'initial fixture confirmed exited/free lock');
  ReadyPath := BaseDir + '\restart-helper.ready';
  StopPath := BaseDir + '\restart-helper.stop';
  Started := False;
  ReadyOk := False;
  if (PythonExe <> '') and (HelperScript <> '') and FileExists(PythonExe) and FileExists(HelperScript) then
  begin
    Params := '"' + HelperScript + '" --run-root "' + StubRoot + '" --data-dir "' + D
      + '" --ready "' + ReadyPath + '" --stop "' + StopPath + '" --timeout 20';
    Started := Exec(PythonExe, Params, StubRoot, SW_HIDE, ewNoWait, ResultCode);
    if Started then
      ReadyOk := WaitForFile(ReadyPath, 100);
  end;
  Check('restart_helper_started', Started and ReadyOk and (Pos('ready', ReadAll(ReadyPath)) > 0), 'helper acquired real byte lock in fixture; ready=' + ReadAll(ReadyPath));
  if Started and ReadyOk then
  begin
    Check('restart_after_confirm_state_active', (GetInstanceState(D) = INSTANCE_STATE_ACTIVE) and HasLiveOrUncertainInstance(D), 'late started holder detected as ACTIVE');
    N := CleanupOwnedLockFiles(D, 'tok-restart-001');
    Check('restart_lock_cleanup_zero', N = 0, 'lock cleanup refused after late restart, count=' + IntToStr(N));
    N := CleanupOwnedDataFiles(D, 'tok-restart-001');
    Check('restart_data_cleanup_zero', N = 0, 'data cleanup refused after late restart, count=' + IntToStr(N));
    Check('restart_all_preserved_while_running',
      FileExists(OwnerMarkerPath(D)) and FileExists(D + '\scan_cache.json')
      and FileExists(D + '\lifecycle\settings.json') and FileExists(D + '\lifecycle\local_ai_hub.db')
      and FileExists(D + '\model.gguf') and FileExists(D + '\outputs\a.bin')
      and FileExists(D + '\instance.json') and FileExists(D + '\local_ai_hub.instance.lock'),
      'all marker/data/lock preserved after late restart');
    SaveStringToFile(StopPath, 'stop', False);
    Stopped := WaitForAbsent(D + '\local_ai_hub.instance.lock', 100)
      and WaitForAbsent(D + '\instance.json', 100);
    Check('restart_helper_clean_exit', Stopped and (GetInstanceState(D) = INSTANCE_STATE_NONE), 'helper exited cleanly and removed its lock/meta');
    if Stopped then
    begin
      Check('restart_after_exit_not_uncertain', not HasLiveOrUncertainInstance(D), 'confirmed clean exit unblocks uninstall');
      N := CleanupOwnedLockFiles(D, 'tok-restart-001');
      Check('restart_after_exit_lock_cleanup_zero', N = 0, 'clean exit has no lock/meta left, count=' + IntToStr(N));
      N := CleanupOwnedDataFiles(D, 'tok-restart-001');
      Check('restart_after_exit_data_cleanup_allowed', N = 4, 'after clean exit cleanup deletes 1 root + 2 lifecycle + marker = 4, got ' + IntToStr(N));
      Check('restart_after_exit_known_deleted_and_user_kept',
        (not FileExists(D + '\scan_cache.json')) and (not FileExists(D + '\lifecycle\settings.json'))
        and (not FileExists(D + '\lifecycle\local_ai_hub.db')) and (not FileExists(OwnerMarkerPath(D)))
        and FileExists(D + '\model.gguf') and FileExists(D + '\outputs\a.bin'),
        'clean-exit cleanup works and preserves model/outputs');
    end;
  end
  else
  begin
    SaveStringToFile(StopPath, 'stop', False);
    Check('restart_helper_required_checks_failed', False, 'helper could not start; python=' + PythonExe + ' helper=' + HelperScript);
  end;
end;

procedure RunAllTests();
begin
  BaseDir := StubRoot + '\fixtures';
  PythonExe := ReadEnvValue('PYTHON');
  HelperScript := ReadEnvValue('HELPER');
  TestTokensAndPath();
  TestMarkerAndOwnership();
  TestBomMarker();
  TestMixedCleanup();
  TestCleanOnlyOwned();
  TestWrongTokenAndUnowned();
  TestRecheckOwnershipAndSiblings();
  TestLockCleanup();
  TestLiveHeldFixtures();
  TestLiveAndUncertain();
  TestUpgradeSimulation();
  TestAutostartMatching();
  TestJunctions();
  TestRestartAfterConfirm();
end;

function InitializeSetup(): Boolean;
begin
  StubRoot := ExtractFileDir(ExpandConstant('{srcexe}'));
  Results := TStringList.Create;
  PassCount := 0;
  FailCount := 0;
  try
    RunAllTests();
  finally
    Results.Insert(0, 'STUB_ROOT=' + StubRoot);
    Results.Add('TOTAL_PASS=' + IntToStr(PassCount));
    Results.Add('TOTAL_FAIL=' + IntToStr(FailCount));
    Results.SaveToFile(StubRoot + '\stub-results.txt');
    Results.Free;
  end;
  // Never enter installation phase: no files/shortcuts/registry installed.
  Result := False;
end;
