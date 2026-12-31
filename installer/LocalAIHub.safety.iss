// Safe ownership, process, autostart and data-cleanup helpers shared by the
// Local AI Hub uninstaller and the isolated Inno behaviour test stub.
//
// Rules:
// - Never force-stop processes by image name. The app's own instance.json and
//   its byte-range lock are probed read-only to detect a live/uncertain owner;
//   the user is asked to exit or a silent uninstall aborts with a non-zero
//   exit code. Process state, lock occupancy and ownership are rechecked right
//   before lock/data cleanup so a late restart or unverifiable state preserves
//   user data.
// - An uninstall clean-up only acts on this installation's scope and on a data
//   directory carrying a marker matching this installation's registry token.
// - Data clean-up is a non-recursive allow-list of app state files at their
//   actual project locations. Generic user-plausible files (for example a
//   root settings.json), user models/GGUF, works, feedback attachments,
//   runtimes, unknown files, reparse points and symlink targets are never
//   deleted.
// - Every ancestor of a normalised data path must be a normal directory (no
//   reparse point/junction, no unverifiable access failure). A path beneath a
//   parent junction is treated as not owned and left untouched.
// - Autostart is removed only when the Run value points exactly to this
//   installation's LocalAIHub.exe.

const
  OWNER_MARKER_NAME = '.local-ai-hub-installer-owner';
  OWNER_REG_VALUE = 'DataDirOwnerToken';
  RUN_KEY_PATH = 'Software\Microsoft\Windows\CurrentVersion\Run';
  RUN_VALUE_NAME = 'LocalAIHub';
  PROCESS_QUERY_LIMITED_INFORMATION = $1000;
  STILL_ACTIVE_EXIT_CODE = 259;
  ERROR_INVALID_PARAMETER_CODE = 87;
  ERROR_FILE_NOT_FOUND_CODE = 2;
  ERROR_PATH_NOT_FOUND_CODE = 3;
  ERROR_LOCK_VIOLATION_CODE = 33;
  FILE_ATTRIBUTE_DIRECTORY_FLAG = $10;
  FILE_ATTRIBUTE_REPARSE_FLAG = $400;
  INVALID_FILE_ATTRIBUTES_VALUE = $FFFFFFFF;
  INVALID_HANDLE_VALUE = $FFFFFFFF;
  GENERIC_READ = $80000000;
  GENERIC_WRITE = $40000000;
  FILE_SHARE_READ = $1;
  FILE_SHARE_WRITE = $2;
  OPEN_EXISTING = 3;
  FILE_ATTRIBUTE_NORMAL_VALUE = $80;
  LOCKFILE_EXCLUSIVE_LOCK = 1;
  LOCKFILE_FAIL_IMMEDIATELY = 2;
  // Process query states (distinguish "exited" from "could not query").
  PROCESS_STATE_EXITED = 0;
  PROCESS_STATE_ALIVE = 1;
  PROCESS_STATE_UNKNOWN = 2;
  // Instance metadata/lock states.
  INSTANCE_STATE_NONE = 0;
  INSTANCE_STATE_EXITED = 1;
  INSTANCE_STATE_ACTIVE = 2;
  INSTANCE_STATE_UNCERTAIN = 3;
  // Byte-range lock probe results.
  LOCK_PROBE_FREE = 0;
  LOCK_PROBE_HELD = 1;
  LOCK_PROBE_MISSING = 2;
  LOCK_PROBE_UNKNOWN = 3;
  HEX_DIGITS = '0123456789ABCDEF';

type
  TLahGuid = record
    Data1: DWORD;
    Data2: WORD;
    Data3: WORD;
    Data4: array[0..7] of Byte;
  end;
  // 32 bytes: enough for OVERLAPPED on both x86 and x64; all fields zeroed.
  TOverlappedBuf = record
    Data: array[0..7] of DWORD;
  end;

function GetFileAttributesW(lpFileName: String): DWORD; external 'GetFileAttributesW@kernel32.dll stdcall';
function OpenProcess(dwDesiredAccess: DWORD; bInheritHandle: BOOL; dwProcessId: DWORD): THandle; external 'OpenProcess@kernel32.dll stdcall';
function GetExitCodeProcess(hProcess: THandle; var lpExitCode: DWORD): BOOL; external 'GetExitCodeProcess@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): BOOL; external 'CloseHandle@kernel32.dll stdcall';
procedure ExitProcess(uExitCode: DWORD); external 'ExitProcess@kernel32.dll stdcall';
function GetLastError(): DWORD; external 'GetLastError@kernel32.dll stdcall';
function UuidCreate(var Guid: TLahGuid): Longint; external 'UuidCreate@rpcrt4.dll stdcall';
function CreateFileW(lpFileName: String; dwDesiredAccess, dwShareMode, lpSecurityAttributes, dwCreationDisposition, dwFlagsAndAttributes, hTemplateFile: DWORD): THandle; external 'CreateFileW@kernel32.dll stdcall';
function LockFileEx(hFile: THandle; dwFlags, dwReserved, nNumberOfBytesToLockLow, nNumberOfBytesToLockHigh: DWORD; var lpOverlapped: TOverlappedBuf): BOOL; external 'LockFileEx@kernel32.dll stdcall';
function UnlockFileEx(hFile: THandle; dwReserved, nNumberOfBytesToUnlockLow, nNumberOfBytesToUnlockHigh: DWORD; var lpOverlapped: TOverlappedBuf): BOOL; external 'UnlockFileEx@kernel32.dll stdcall';

function OwnerMarkerPath(const DataDir: string): string;
begin
  Result := AddBackslash(DataDir) + OWNER_MARKER_NAME;
end;

function PathIsReparsePoint(const Path: string): Boolean;
var
  Attrs: DWORD;
begin
  Result := False;
  if Trim(Path) = '' then
    Exit;
  Attrs := GetFileAttributesW(Path);
  Result := (Attrs <> INVALID_FILE_ATTRIBUTES_VALUE) and ((Attrs and FILE_ATTRIBUTE_REPARSE_FLAG) <> 0);
end;

function IsRegularFile(const Path: string): Boolean;
var
  Attrs: DWORD;
begin
  Result := False;
  if Trim(Path) = '' then
    Exit;
  Attrs := GetFileAttributesW(Path);
  Result := (Attrs <> INVALID_FILE_ATTRIBUTES_VALUE)
    and ((Attrs and FILE_ATTRIBUTE_DIRECTORY_FLAG) = 0)
    and ((Attrs and FILE_ATTRIBUTE_REPARSE_FLAG) = 0);
end;

function IsNormalDirectory(const Path: string): Boolean;
var
  Attrs: DWORD;
begin
  Result := False;
  if Trim(Path) = '' then
    Exit;
  Attrs := GetFileAttributesW(Path);
  Result := (Attrs <> INVALID_FILE_ATTRIBUTES_VALUE)
    and ((Attrs and FILE_ATTRIBUTE_DIRECTORY_FLAG) <> 0)
    and ((Attrs and FILE_ATTRIBUTE_REPARSE_FLAG) = 0);
end;

function NormalizeDirPath(const Path: string): string;
var
  P: string;
  I: Integer;
begin
  P := Trim(Path);
  if P = '' then
  begin
    Result := '';
    Exit;
  end;
  P := ExpandFileName(P);
  for I := 1 to Length(P) do
    if P[I] = '/' then
      P[I] := '\';
  Result := RemoveBackslashUnlessRoot(P);
end;

// Walk every existing prefix of the parent path. If any ancestor is a reparse
// point, a non-directory, or cannot be queried (access denied/IO error), the
// path is not safe. Missing intermediate ancestors are acceptable for a fresh
// install: Windows will create normal directories there, and WriteOwnerMarker
// re-validates after installation before writing any marker.
function ParentPathIsSafe(const P: string): Boolean;
var
  Cur: string;
  I, L, SegStart: Integer;
  Attrs, Err: DWORD;
begin
  Result := False;
  L := Length(P);
  if (L < 3) or (P[2] <> ':') or (P[3] <> '\') then
    Exit;
  if Copy(P, 1, 2) = '\\' then
    Exit;
  Cur := Copy(P, 1, 3);
  Attrs := GetFileAttributesW(Cur);
  if Attrs = INVALID_FILE_ATTRIBUTES_VALUE then
    Exit;
  if ((Attrs and FILE_ATTRIBUTE_DIRECTORY_FLAG) = 0)
    or ((Attrs and FILE_ATTRIBUTE_REPARSE_FLAG) <> 0) then
    Exit;
  SegStart := 4;
  I := 4;
  while I <= L do
  begin
    if P[I] = '\' then
    begin
      if (I > SegStart) and (I < L) then
      begin
        Cur := Copy(P, 1, I - 1);
        Attrs := GetFileAttributesW(Cur);
        if Attrs = INVALID_FILE_ATTRIBUTES_VALUE then
        begin
          Err := GetLastError();
          // A missing ancestor means the remaining path cannot exist yet;
          // anything else (notably access denied) cannot be confirmed.
          if (Err = ERROR_FILE_NOT_FOUND_CODE) or (Err = ERROR_PATH_NOT_FOUND_CODE) then
          begin
            Result := True;
            Exit;
          end;
          Exit;
        end;
        if ((Attrs and FILE_ATTRIBUTE_DIRECTORY_FLAG) = 0)
          or ((Attrs and FILE_ATTRIBUTE_REPARSE_FLAG) <> 0) then
          Exit;
      end;
      SegStart := I + 1;
    end;
    Inc(I);
  end;
  Result := True;
end;

function IsSafeDataDir(const Path: string): Boolean;
var
  P: string;
  Attrs, Err: DWORD;
begin
  Result := False;
  P := NormalizeDirPath(Path);
  if P = '' then
    Exit;
  // Refuse drive roots and UNC roots; clean-up is only for a real child folder.
  if Length(P) <= 3 then
    Exit;
  if Copy(P, 1, 2) = '\\' then
    Exit;
  if not ParentPathIsSafe(P) then
    Exit;
  // Reject an existing target that is not a normal directory. A non-existing
  // target is allowed only when the filesystem says it is truly absent (new
  // install path); access errors are treated as unverifiable.
  Attrs := GetFileAttributesW(P);
  if Attrs = INVALID_FILE_ATTRIBUTES_VALUE then
  begin
    Err := GetLastError();
    if (Err <> ERROR_FILE_NOT_FOUND_CODE) and (Err <> ERROR_PATH_NOT_FOUND_CODE) then
      Exit;
  end
  else
  begin
    if ((Attrs and FILE_ATTRIBUTE_DIRECTORY_FLAG) = 0)
      or ((Attrs and FILE_ATTRIBUTE_REPARSE_FLAG) <> 0) then
      Exit;
  end;
  Result := True;
end;

function DirectoryEmpty(const Path: string): Boolean;
var
  FindRec: TFindRec;
  Mask: string;
begin
  Result := False;
  if not IsNormalDirectory(Path) then
    Exit;
  Mask := AddBackslash(Path) + '*';
  if not FindFirst(Mask, FindRec) then
    Exit;
  try
    repeat
      if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
        Exit;
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
  Result := True;
end;

function ReadTextFile(const Path: string; var Text: string): Boolean;
var
  Raw: AnsiString;
begin
  Text := '';
  Result := False;
  if not IsRegularFile(Path) then
    Exit;
  if not LoadStringFromFile(Path, Raw) then
    Exit;
  // Strip a UTF-8 BOM written by TStringList/editors before comparing tokens.
  if (Length(Raw) >= 3) and (Ord(Raw[1]) = $EF) and (Ord(Raw[2]) = $BB) and (Ord(Raw[3]) = $BF) then
    Raw := Copy(Raw, 4, Length(Raw) - 3);
  Text := String(Raw);
  Result := True;
end;

function ReadMarkerToken(const DataDir: string): string;
var
  Text: string;
begin
  Result := '';
  if ReadTextFile(OwnerMarkerPath(DataDir), Text) then
    Result := Trim(Text);
end;

function MarkerMatchesToken(const DataDir, Token: string): Boolean;
var
  T: string;
begin
  Result := False;
  T := Trim(Token);
  if T = '' then
    Exit;
  Result := ReadMarkerToken(DataDir) = T;
end;

function WriteOwnerMarker(const DataDir, Token: string): Boolean;
var
  Lines: TStringList;
  Path: string;
begin
  Result := False;
  if (not IsSafeDataDir(DataDir)) or (Trim(Token) = '') then
    Exit;
  if not IsNormalDirectory(DataDir) then
    Exit;
  Path := OwnerMarkerPath(DataDir);
  if FileExists(Path) or DirExists(Path) then
    Exit;
  Lines := TStringList.Create;
  try
    Lines.Add(Trim(Token));
    Lines.SaveToFile(Path);
  finally
    Lines.Free;
  end;
  Result := IsRegularFile(Path) and MarkerMatchesToken(DataDir, Token);
end;

function IsOwnedDataDir(const DataDir, Token: string): Boolean;
begin
  Result := IsSafeDataDir(DataDir)
    and IsNormalDirectory(DataDir)
    and MarkerMatchesToken(DataDir, Token);
end;

function HexValue(V: DWORD; Digits: Integer): string;
var
  I: Integer;
begin
  Result := '';
  for I := Digits - 1 downto 0 do
    Result := Result + HEX_DIGITS[((V shr (I * 4)) and 15) + 1];
end;

function ByteHex(B: Byte): string;
begin
  Result := HexValue(B, 2);
end;

// New ownership token: system-generated unique GUID, never timestamp-based.
// Returns '' if the OS GUID source fails so the installer refuses to claim a
// data directory rather than writing an unverifiable token.
function GenerateOwnerToken(): string;
var
  G: TLahGuid;
  R: Longint;
  I: Integer;
begin
  Result := '';
  R := UuidCreate(G);
  if R <> 0 then
    Exit;
  Result := 'lah-owner-' + HexValue(G.Data1, 8) + '-' + HexValue(G.Data2, 4)
    + '-' + HexValue(G.Data3, 4) + '-';
  for I := 0 to 1 do
    Result := Result + ByteHex(G.Data4[I]);
  Result := Result + '-';
  for I := 2 to 7 do
    Result := Result + ByteHex(G.Data4[I]);
end;

function ParseInstancePid(const Text: string): DWORD;
var
  P, Q, I, L: Integer;
  Digits: string;
begin
  Result := 0;
  P := Pos('"pid"', Text);
  if P = 0 then
    Exit;
  Q := Pos(':', Copy(Text, P, MaxInt));
  if Q = 0 then
    Exit;
  I := P + Q;
  L := Length(Text);
  while (I <= L) and ((Text[I] = ' ') or (Text[I] = #9) or (Text[I] = #13) or (Text[I] = #10)) do
    Inc(I);
  Digits := '';
  while (I <= L) and (Text[I] >= '0') and (Text[I] <= '9') do
  begin
    Digits := Digits + Text[I];
    Inc(I);
  end;
  if Digits = '' then
    Exit;
  Result := StrToIntDef(Digits, 0);
end;

// Map OpenProcess failure to a state. ERROR_INVALID_PARAMETER is the observed
// code for a non-existent/exited PID; access denied (5) or any other error is
// UNCERTAIN, never "exited".
function ClassifyOpenProcessError(Err: DWORD): Integer;
begin
  if Err = ERROR_INVALID_PARAMETER_CODE then
    Result := PROCESS_STATE_EXITED
  else
    Result := PROCESS_STATE_UNKNOWN;
end;

// Map GetExitCodeProcess result to a state. Query failure is UNCERTAIN.
function ClassifyProcessExit(QueryOk: Boolean; Code: DWORD): Integer;
begin
  if not QueryOk then
    Result := PROCESS_STATE_UNKNOWN
  else if Code = STILL_ACTIVE_EXIT_CODE then
    Result := PROCESS_STATE_ALIVE
  else
    Result := PROCESS_STATE_EXITED;
end;

function QueryProcessState(Pid: DWORD): Integer;
var
  H: THandle;
  Code, Err: DWORD;
  Ok: Boolean;
begin
  Result := PROCESS_STATE_UNKNOWN;
  if Pid = 0 then
    Exit;
  H := OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, Pid);
  if H = 0 then
  begin
    Err := GetLastError();
    Result := ClassifyOpenProcessError(Err);
    Exit;
  end;
  Code := 0;
  Ok := GetExitCodeProcess(H, Code);
  Result := ClassifyProcessExit(Ok, Code);
  CloseHandle(H);
end;

function IsProcessAlive(Pid: DWORD): Boolean;
begin
  Result := QueryProcessState(Pid) = PROCESS_STATE_ALIVE;
end;

// Probe the app's own lock file without modifying it: try a non-blocking
// exclusive byte-range lock on byte 0. FREE means no live holder holds the
// byte lock (stale lock file); HELD means a live process holds it; UNKNOWN
// means the file could not be opened/probed safely and must be preserved.
function ProbeLockOccupancy(const LockPath: string): Integer;
var
  H: THandle;
  Ov: TOverlappedBuf;
  I, Err: DWORD;
  Ok: Boolean;
begin
  Result := LOCK_PROBE_UNKNOWN;
  if not IsRegularFile(LockPath) then
    Exit;
  H := CreateFileW(LockPath, GENERIC_READ or GENERIC_WRITE,
    FILE_SHARE_READ or FILE_SHARE_WRITE, 0, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL_VALUE, 0);
  if H = INVALID_HANDLE_VALUE then
  begin
    Err := GetLastError();
    if (Err = ERROR_FILE_NOT_FOUND_CODE) or (Err = ERROR_PATH_NOT_FOUND_CODE) then
      Result := LOCK_PROBE_MISSING
    else
      Result := LOCK_PROBE_UNKNOWN;
    Exit;
  end;
  for I := 0 to 7 do
    Ov.Data[I] := 0;
  Ok := LockFileEx(H, LOCKFILE_FAIL_IMMEDIATELY or LOCKFILE_EXCLUSIVE_LOCK, 0, 1, 0, Ov);
  if Ok then
  begin
    Result := LOCK_PROBE_FREE;
    UnlockFileEx(H, 0, 1, 0, Ov);
  end
  else
  begin
    Err := GetLastError();
    if Err = ERROR_LOCK_VIOLATION_CODE then
      Result := LOCK_PROBE_HELD
    else
      Result := LOCK_PROBE_UNKNOWN;
  end;
  CloseHandle(H);
end;

function PathEntryPresent(const Path: string): Boolean;
begin
  Result := FileExists(Path) or DirExists(Path) or PathIsReparsePoint(Path);
end;

// Determine whether this data directory has a confirmed live/uncertain
// instance. Metadata is read only; the lock file is opened and byte-probed
// read-only. Unknown/access-denied process queries, unreadable/malformed
// metadata, lock-path anomalies and contradictions (dead PID but held byte
// lock) are UNCERTAIN and block clean-up.
function GetInstanceState(const DataDir: string): Integer;
var
  MetaPath, LockPath, Text: string;
  Pid: DWORD;
  ProcState, LockProbe: Integer;
  MetaPresent, LockPresent: Boolean;
begin
  MetaPath := AddBackslash(DataDir) + 'instance.json';
  LockPath := AddBackslash(DataDir) + 'local_ai_hub.instance.lock';
  MetaPresent := PathEntryPresent(MetaPath);
  LockPresent := PathEntryPresent(LockPath);
  if not MetaPresent then
  begin
    if LockPresent then
      Result := INSTANCE_STATE_UNCERTAIN
    else
      Result := INSTANCE_STATE_NONE;
    Exit;
  end;
  if not IsRegularFile(MetaPath) then
  begin
    Result := INSTANCE_STATE_UNCERTAIN;
    Exit;
  end;
  if not ReadTextFile(MetaPath, Text) then
  begin
    Result := INSTANCE_STATE_UNCERTAIN;
    Exit;
  end;
  Pid := ParseInstancePid(Text);
  if Pid = 0 then
  begin
    Result := INSTANCE_STATE_UNCERTAIN;
    Exit;
  end;
  ProcState := QueryProcessState(Pid);
  if ProcState = PROCESS_STATE_ALIVE then
  begin
    Result := INSTANCE_STATE_ACTIVE;
    Exit;
  end;
  if ProcState <> PROCESS_STATE_EXITED then
  begin
    Result := INSTANCE_STATE_UNCERTAIN;
    Exit;
  end;
  // Process confirmed exited. If the lock path still exists, verify its byte
  // range is free; a held byte lock or unreadable lock path means another
  // holder/uncertain state, so preserve everything.
  if not LockPresent then
  begin
    Result := INSTANCE_STATE_EXITED;
    Exit;
  end;
  if not IsRegularFile(LockPath) then
  begin
    Result := INSTANCE_STATE_UNCERTAIN;
    Exit;
  end;
  LockProbe := ProbeLockOccupancy(LockPath);
  if (LockProbe = LOCK_PROBE_FREE) or (LockProbe = LOCK_PROBE_MISSING) then
    Result := INSTANCE_STATE_EXITED
  else
    Result := INSTANCE_STATE_UNCERTAIN;
end;

function InstanceBlocksCleanup(const DataDir: string): Boolean;
var
  State: Integer;
begin
  State := GetInstanceState(DataDir);
  Result := (State = INSTANCE_STATE_ACTIVE) or (State = INSTANCE_STATE_UNCERTAIN);
end;

function HasLiveInstance(const DataDir: string): Boolean;
begin
  Result := GetInstanceState(DataDir) = INSTANCE_STATE_ACTIVE;
end;

function HasLiveOrUncertainInstance(const DataDir: string): Boolean;
begin
  Result := InstanceBlocksCleanup(DataDir);
end;

function IsOwnedRunCommand(const Command, AppExe: string): Boolean;
var
  C, E: string;
begin
  C := Trim(Command);
  E := ExpandFileName(AppExe);
  Result := (CompareText(C, '"' + E + '" --minimized') = 0)
    or (CompareText(C, '"' + E + '"') = 0);
end;

function DeleteOwnedFile(const Dir, Name: string): Boolean;
var
  Path: string;
begin
  Result := False;
  Path := AddBackslash(Dir) + Name;
  if IsRegularFile(Path) then
    Result := DeleteFile(Path);
end;

function CleanupOwnedLockFiles(const DataDir, Token: string): Integer;
begin
  Result := 0;
  if not IsOwnedDataDir(DataDir, Token) then
    Exit;
  if InstanceBlocksCleanup(DataDir) then
    Exit;
  // Recheck ownership and instance/lock occupancy immediately before each
  // removal. Delete the lock file first; after that, a late restart is caught
  // by the second recheck and its fresh instance.json is preserved.
  if IsOwnedDataDir(DataDir, Token) and (not InstanceBlocksCleanup(DataDir)) then
  begin
    if DeleteOwnedFile(DataDir, 'local_ai_hub.instance.lock') then
      Inc(Result);
  end;
  if IsOwnedDataDir(DataDir, Token) and (not InstanceBlocksCleanup(DataDir)) then
  begin
    if DeleteOwnedFile(DataDir, 'instance.json') then
      Inc(Result);
  end;
end;

// Recheck path safety, parent-directory normality, ownership and live/uncertain
// instance state immediately before each allow-list file deletion.
function DeleteOwnedIfSafe(const DataDir, Token, Dir, Name: string; var Count: Integer): Boolean;
begin
  Result := False;
  if not IsNormalDirectory(Dir) then
    Exit;
  if not IsOwnedDataDir(DataDir, Token) then
    Exit;
  if InstanceBlocksCleanup(DataDir) then
    Exit;
  if DeleteOwnedFile(Dir, Name) then
  begin
    Inc(Count);
    Result := True;
  end;
end;

function CleanupOwnedDataFiles(const DataDir, Token: string): Integer;
var
  Count: Integer;
  LifeDir: string;
begin
  Result := 0;
  if not IsOwnedDataDir(DataDir, Token) then
    Exit;
  if InstanceBlocksCleanup(DataDir) then
    Exit;
  Count := 0;

  // Root-level app state that is actually written at the data-dir root.
  // Generic or lifecycle-only names (e.g. root settings.json, root
  // local_ai_hub.db, onboarding/endpoints/workbench files) are NOT deleted
  // here; they belong to lifecycle/ or are left for manual review.
  DeleteOwnedIfSafe(DataDir, Token, DataDir, '.legacy-migration.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, '.health_check_probe', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'local_overrides.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'scan_cache.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'remote_catalog.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'feedback.db', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'feedback.db-wal', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'feedback.db-shm', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'feedback_config.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'feedback_outbox.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'feedback_account.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'feedback_llm.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'feedback_triage.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'app_update_state.json', Count);
  DeleteOwnedIfSafe(DataDir, Token, DataDir, 'security-status.json', Count);

  // Known lifecycle state/cache files only; subdirectories (drama, outputs,
  // environments, work, logs, skills, etc.) are deliberately never recursed.
  LifeDir := AddBackslash(DataDir) + 'lifecycle';
  if IsNormalDirectory(LifeDir) then
  begin
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, '.legacy-migration.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'settings.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'local_ai_hub.db', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'local_ai_hub.db-wal', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'local_ai_hub.db-shm', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'skill_state.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'discovery_cache.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'last_plan.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'last_scan.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'last-clean-exit.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'open_webui.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'community_cache.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'community_ai.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'community_ai_cache.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'onboarding.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'onboarding_plan.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'benchmarks.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'endpoints.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'ai_3d_config.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'comfyui_owned.json', Count);
    DeleteOwnedIfSafe(DataDir, Token, LifeDir, 'workbench_choice.json', Count);
    if (not InstanceBlocksCleanup(DataDir)) and IsNormalDirectory(LifeDir) and DirectoryEmpty(LifeDir) then
      RemoveDir(LifeDir);
  end;

  if IsOwnedDataDir(DataDir, Token) and (not InstanceBlocksCleanup(DataDir))
    and MarkerMatchesToken(DataDir, Token) then
  begin
    if DeleteOwnedFile(DataDir, OWNER_MARKER_NAME) then
      Inc(Count);
  end;
  if (not InstanceBlocksCleanup(DataDir)) and IsNormalDirectory(DataDir) and DirectoryEmpty(DataDir) then
    RemoveDir(DataDir);
  Result := Count;
end;
