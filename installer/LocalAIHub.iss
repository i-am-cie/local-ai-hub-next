; Local AI Hub - Inno Setup installer script (v0.31.0)
; Build: iscc /DAppVersion=0.31.0 /DSourceDir=... /DOutputDir=... installer\LocalAIHub.iss
; Installs the PyInstaller onedir bundle (LocalAIHub.exe + _internal) and registers
; Start Menu / Desktop shortcuts, Add/Remove Programs, App Paths and DataDir.

#ifndef AppVersion
  #define AppVersion "0.31.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\LocalAIHub"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif
#ifndef ProjectRoot
  #define ProjectRoot ".."
#endif

[Setup]
AppId={{8E4C6A31-4B6E-4D7E-9C2A-0F3B5D7A9E11}
AppName=Local AI Hub
AppVersion={#AppVersion}
AppVerName=Local AI Hub {#AppVersion}
AppPublisher=Local AI Hub
AppPublisherURL=https://github.com/i-am-cie/local-ai-hub-next
AppSupportURL=https://github.com/i-am-cie/local-ai-hub-next/issues
AppUpdatesURL=https://github.com/i-am-cie/local-ai-hub-next/releases
DefaultDirName={autopf}\Local AI Hub
DefaultGroupName=Local AI Hub
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=LocalAIHub-Setup-{#AppVersion}
SetupIconFile={#ProjectRoot}\src\local_ai_hub\assets\app.ico
UninstallDisplayName=Local AI Hub
UninstallDisplayIcon={app}\LocalAIHub.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes
UsePreviousTasks=yes
UsePreviousGroup=yes
AllowNoIcons=yes
VersionInfoVersion={#AppVersion}.0
VersionInfoProductVersion={#AppVersion}
VersionInfoProductName=Local AI Hub
VersionInfoDescription=Local AI Hub Setup
#ifdef SignTool
SignTool={#SignTool}
#endif

[Languages]
Name: "default"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加图标："
Name: "startmenuicon"; Description: "创建开始菜单快捷方式"; GroupDescription: "附加图标："

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; AGPL-3.0-only compliance files: license text, third-party notices, and source offer.
Source: "{#ProjectRoot}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ProjectRoot}\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#ProjectRoot}\SOURCE.txt"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{code:GetDataDir}"; Flags: uninsneveruninstall

[Icons]
Name: "{autoprograms}\Local AI Hub\Local AI Hub"; Filename: "{app}\LocalAIHub.exe"; WorkingDir: "{app}"; IconFilename: "{app}\LocalAIHub.exe"; Tasks: startmenuicon
Name: "{autoprograms}\Local AI Hub\Uninstall Local AI Hub"; Filename: "{uninstallexe}"; Tasks: startmenuicon
Name: "{autodesktop}\Local AI Hub"; Filename: "{app}\LocalAIHub.exe"; WorkingDir: "{app}"; IconFilename: "{app}\LocalAIHub.exe"; Tasks: desktopicon

[Registry]
; Per-user DataDir (default) / machine-wide DataDir for all-users installs.
Root: HKCU; Subkey: "Software\LocalAIHub"; ValueType: string; ValueName: "DataDir"; ValueData: "{code:GetDataDir}"; Flags: uninsdeletekey; Check: not IsAdminInstallMode
Root: HKLM; Subkey: "Software\LocalAIHub"; ValueType: string; ValueName: "DataDir"; ValueData: "{code:GetDataDir}"; Flags: uninsdeletekey; Check: IsAdminInstallMode
; App Paths so Run dialog / shell can locate LocalAIHub.exe.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\LocalAIHub.exe"; ValueType: string; ValueName: ""; ValueData: "{app}\LocalAIHub.exe"; Flags: uninsdeletekey; Check: not IsAdminInstallMode
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\LocalAIHub.exe"; ValueType: string; ValueName: "Path"; ValueData: "{app}"; Flags: uninsdeletevalue; Check: not IsAdminInstallMode
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\LocalAIHub.exe"; ValueType: string; ValueName: ""; ValueData: "{app}\LocalAIHub.exe"; Flags: uninsdeletekey; Check: IsAdminInstallMode
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\LocalAIHub.exe"; ValueType: string; ValueName: "Path"; ValueData: "{app}"; Flags: uninsdeletevalue; Check: IsAdminInstallMode

[Run]
Filename: "{app}\LocalAIHub.exe"; Description: "Launch Local AI Hub"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: dirifempty; Name: "{app}\_internal"
Type: dirifempty; Name: "{app}"
Type: files; Name: "{autoprograms}\Local AI Hub\卸载 Local AI Hub.lnk"
Type: files; Name: "{autoprograms}\Local AI Hub\Uninstall Local AI Hub.lnk"
Type: dirifempty; Name: "{autoprograms}\Local AI Hub"

[Code]
#include "LocalAIHub.safety.iss"

var
  DataDirPage: TInputDirWizardPage;
  DeleteUserData: Boolean;
  RequestedDeleteData: Boolean;
  DataDirToDelete: string;
  DataDirOwnedByThisInstall: Boolean;
  DataDirOwnerToken: string;
  DataDirPromptShown: Boolean;

function StripQuotes(const S: string): string;
begin
  Result := S;
  if (Length(Result) >= 2) and (Result[1] = '"') and (Result[Length(Result)] = '"') then
    Result := Copy(Result, 2, Length(Result) - 2);
end;

function ParamValue(const Name, Default: string): string;
var
  I: Integer;
  P: string;
begin
  Result := Default;
  for I := 1 to ParamCount do
  begin
    P := ParamStr(I);
    if CompareText(Copy(P, 1, Length(Name) + 2), '/' + Name + '=') = 0 then
      Result := StripQuotes(Copy(P, Length(Name) + 3, MaxInt))
    else if CompareText(Copy(P, 1, Length(Name) + 3), '--' + Name + '=') = 0 then
      Result := StripQuotes(Copy(P, Length(Name) + 4, MaxInt));
  end;
end;

function InstallScopeRoot: Integer;
begin
  // Keep per-user and all-users installations in separate scopes so an
  // uninstaller never reads or modifies the other installation's data.
  if IsAdminInstallMode then
    Result := HKLM
  else
    Result := HKCU;
end;

function RegistryDataDir: string;
var
  Value: string;
begin
  Result := '';
  if RegQueryStringValue(InstallScopeRoot, 'Software\LocalAIHub', 'DataDir', Value) and (Trim(Value) <> '') then
    Result := AddBackslash(ExpandFileName(Value));
end;

function DefaultDataDir: string;
var
  Value: string;
begin
  Value := ParamValue('DATADIR', '');
  if Trim(Value) <> '' then
  begin
    Result := AddBackslash(ExpandFileName(Value));
    Exit;
  end;
  Value := RegistryDataDir;
  if Trim(Value) <> '' then
  begin
    Result := AddBackslash(ExpandFileName(Value));
    Exit;
  end;
  Result := AddBackslash(ExpandConstant('{localappdata}\LocalAIHub\data'));
end;

function GetDataDir(Param: string): string;
begin
  if Assigned(DataDirPage) and (Trim(DataDirPage.Values[0]) <> '') then
    Result := ExpandFileName(DataDirPage.Values[0])
  else
    Result := ExpandFileName(DefaultDataDir);
end;

function AnyFile(const Mask: string): Boolean;
var
  FindRec: TFindRec;
begin
  Result := False;
  if FindFirst(Mask, FindRec) then
  begin
    Result := True;
    FindClose(FindRec);
  end;
end;

function RuntimeMissing: string;
var
  AppDir, Internal: string;
  Missing: TStringList;
begin
  Missing := TStringList.Create;
  try
    AppDir := ExpandConstant('{app}');
    Internal := AppDir + '\_internal';
    if not FileExists(AppDir + '\LocalAIHub.exe') then
      Missing.Add('LocalAIHub.exe');
    if not AnyFile(Internal + '\python3*.dll') then
      Missing.Add('Python 运行时 (python3*.dll)');
    if not (FileExists(Internal + '\PySide6\Qt6Core.dll') or FileExists(Internal + '\pyside6\Qt6Core.dll')) then
      Missing.Add('Qt 运行时 (Qt6Core.dll)');
    if not (AnyFile(Internal + '\vcruntime140*.dll') or FileExists(ExpandConstant('{sys}\vcruntime140.dll'))) then
      Missing.Add('VC++ 运行库 (vcruntime140.dll)');
    if not FileExists(Internal + '\local_ai_hub\data\integrity_manifest.json') then
      Missing.Add('完整性清单 (integrity_manifest.json)');
    if not FileExists(Internal + '\local_ai_hub\data\integrity_manifest.json.sig') then
      Missing.Add('完整性清单签名 (integrity_manifest.json.sig)');
    if not FileExists(AppDir + '\LICENSE') then
      Missing.Add('许可证文件 (LICENSE)');
    if not FileExists(AppDir + '\THIRD_PARTY_NOTICES.md') then
      Missing.Add('第三方声明 (THIRD_PARTY_NOTICES.md)');
    if not FileExists(AppDir + '\SOURCE.txt') then
      Missing.Add('源码说明 (SOURCE.txt)');
    Result := Missing.Text;
  finally
    Missing.Free;
  end;
end;

procedure InitializeWizard;
begin
  DataDirToDelete := '';
  DeleteUserData := False;
  RequestedDeleteData := False;
  DataDirOwnedByThisInstall := False;
  DataDirOwnerToken := '';
  DataDirPromptShown := False;
  DataDirPage := CreateInputDirPage(wpSelectTasks, '数据目录',
    '选择 Local AI Hub 的数据存放位置',
    '模型、缓存、设置与漫剧项目会保存在数据目录；默认沿用已有数据目录以保留旧数据。' + #13#10 +
    '可改到空间充足的其他磁盘（例如 D:\AItools\LocalAIHubData）。',
    False, '新建文件夹');
  DataDirPage.Add('数据目录：');
  DataDirPage.Values[0] := DefaultDataDir;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if (PageID = DataDirPage.ID) and WizardSilent then
    Result := True;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Chosen, OldDefault: string;
begin
  Result := True;
  if (CurPageID = DataDirPage.ID) and (not DataDirPromptShown) then
  begin
    Chosen := ExpandFileName(DataDirPage.Values[0]);
    OldDefault := ExpandFileName(ExpandConstant('{localappdata}\LocalAIHub\data'));
    if (CompareText(RemoveBackslashUnlessRoot(Chosen), RemoveBackslashUnlessRoot(OldDefault)) <> 0)
       and DirExists(OldDefault) and (not WizardSilent) then
    begin
      DataDirPromptShown := True;
      if MsgBox('检测到旧数据目录：' + #13#10 + OldDefault + #13#10#13#10 +
        '安装不会删除旧数据；首次启动会把设置、生命周期数据与漫剧项目复制到新目录（不覆盖已有文件）。' + #13#10 +
        '确定使用新数据目录继续吗？', mbConfirmation, MB_YESNO or MB_DEFBUTTON1) = IDNO then
      begin
        Result := False;
        Exit;
      end;
    end;
  end;
end;

procedure CleanupLeftoverTempFiles;
var
  AppDir: string;
  FindRec: TFindRec;
begin
  AppDir := ExpandConstant('{app}');
  if FindFirst(AppDir + '\is-*.tmp', FindRec) then
  begin
    repeat
      DeleteFile(AppDir + '\' + FindRec.Name);
    until not FindNext(FindRec);
    FindClose(FindRec);
  end;
end;

procedure RemoveOwnedAutostartEntry(RootKey: Integer);
var
  Value: string;
  AppExe: string;
begin
  AppExe := ExpandConstant('{app}\LocalAIHub.exe');
  if not RegQueryStringValue(RootKey, RUN_KEY_PATH, RUN_VALUE_NAME, Value) then
    Exit;
  if IsOwnedRunCommand(Value, AppExe) then
  begin
    if not RegDeleteValue(RootKey, RUN_KEY_PATH, RUN_VALUE_NAME) then
      Log('无法移除本安装自己的开机启动项，请手动检查：' + Value);
  end
  else
    Log('保留不属于本安装的开机启动项：' + Value);
end;

procedure RemoveOwnedAutostartEntries;
begin
  // The app writes a per-user Run value; never remove another installation's
  // same-name value (different executable path). Machine scope is only touched
  // by an all-users uninstaller.
  RemoveOwnedAutostartEntry(HKCU);
  if IsAdminInstallMode then
    RemoveOwnedAutostartEntry(HKLM);
end;

procedure CleanupLegacyShortcuts;
begin
  // 旧版本（≤v0.20.2）安装/卸载都不会清理这个中文名卸载快捷方式，这里显式清掉。
  DeleteFile(ExpandConstant('{autoprograms}\Local AI Hub\卸载 Local AI Hub.lnk'));
end;

procedure FixQuietUninstallString;
var
  RootKey: Integer;
  UninstallKey, UninstExe: string;
begin
  // Inno 默认写 /SILENT；静默卸载统一用 /VERYSILENT /SUPPRESSMSGBOXES /NORESTART。
  if IsAdminInstallMode then
    RootKey := HKLM
  else
    RootKey := HKCU;
  UninstallKey := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E4C6A31-4B6E-4D7E-9C2A-0F3B5D7A9E11}_is1';
  UninstExe := ExpandConstant('{uninstallexe}');
  RegWriteStringValue(RootKey, UninstallKey, 'QuietUninstallString',
    '"' + UninstExe + '" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Missing: string;
  ExePath, SecurityData, DataDir, RegToken: string;
  ResultCode: Integer;
  DataDirExists, DataDirEmpty, DataDirReparse: Boolean;
begin
  if CurStep = ssInstall then
  begin
    // Record ownership only for a fresh/empty data dir or an existing fresh
    // install whose marker matches this scope's token. A pre-existing mixed
    // user directory is never claimed.
    DataDir := ExpandFileName(GetDataDir(''));
    DataDirExists := DirExists(DataDir);
    DataDirReparse := PathIsReparsePoint(DataDir);
    DataDirEmpty := False;
    if DataDirExists and (not DataDirReparse) then
      DataDirEmpty := DirectoryEmpty(DataDir);
    DataDirOwnedByThisInstall := False;
    DataDirOwnerToken := '';
    RegToken := '';
    if RegQueryStringValue(InstallScopeRoot, 'Software\LocalAIHub', OWNER_REG_VALUE, RegToken) then
      RegToken := Trim(RegToken)
    else
      RegToken := '';
    if IsSafeDataDir(DataDir) and (not DataDirReparse) then
    begin
      if ((not DataDirExists) or DataDirEmpty) then
      begin
        DataDirOwnerToken := GenerateOwnerToken;
        // If the OS GUID source failed, do not claim ownership of any directory.
        DataDirOwnedByThisInstall := Trim(DataDirOwnerToken) <> '';
      end
      else if (RegToken <> '') and MarkerMatchesToken(DataDir, RegToken) then
      begin
        DataDirOwnerToken := RegToken;
        DataDirOwnedByThisInstall := True;
      end;
    end;
  end;
  if CurStep = ssPostInstall then
  begin
    CleanupLeftoverTempFiles;
    CleanupLegacyShortcuts;
    FixQuietUninstallString;
    Missing := RuntimeMissing;
    if Missing <> '' then
    begin
      MsgBox('安装文件校验失败，缺少以下运行文件：' + #13#10 + Missing + #13#10 +
        '请重新下载完整安装包，或检查杀毒软件是否误删了文件。', mbError, MB_OK);
      Abort;
    end;
    ExePath := ExpandConstant('{app}\LocalAIHub.exe');
    SecurityData := ExpandConstant('{tmp}\lah-setup-security');
    if not Exec(ExePath, '--security-status --data-dir "' + SecurityData + '"', '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    begin
      MsgBox('安装后完整性 / 依赖自检失败（退出码 ' + IntToStr(ResultCode) + '）。' + #13#10 +
        '请重新下载官方安装包后重试；当前文件可能不完整或被篡改。', mbError, MB_OK);
      Abort;
    end;
    // Persist a per-install data-dir ownership marker only after the installed
    // payload and security self-check succeeded. If marker persistence fails,
    // clear ownership instead of claiming an unmarked directory.
    DataDir := ExpandFileName(GetDataDir(''));
    if DataDirOwnedByThisInstall and (Trim(DataDirOwnerToken) <> '') then
    begin
      if not FileExists(OwnerMarkerPath(DataDir)) and not WriteOwnerMarker(DataDir, DataDirOwnerToken) then
      begin
        DataDirOwnedByThisInstall := False;
        DataDirOwnerToken := '';
      end
      else if not MarkerMatchesToken(DataDir, DataDirOwnerToken) then
      begin
        DataDirOwnedByThisInstall := False;
        DataDirOwnerToken := '';
      end;
      if DataDirOwnedByThisInstall then
        RegWriteStringValue(InstallScopeRoot, 'Software\LocalAIHub', OWNER_REG_VALUE, DataDirOwnerToken)
      else
        RegDeleteValue(InstallScopeRoot, 'Software\LocalAIHub', OWNER_REG_VALUE);
    end
    else
      RegDeleteValue(InstallScopeRoot, 'Software\LocalAIHub', OWNER_REG_VALUE);
  end;
end;

function InitializeUninstall: Boolean;
var
  Token: string;
begin
  Result := True;
  // Read-only initialization: no files, registry values, autostart entries or
  // processes are touched before the user confirms the uninstall.
  DataDirToDelete := '';
  DeleteUserData := False;
  RequestedDeleteData := ParamValue('DELETEDATA', '') = '1';
  DataDirOwnerToken := '';
  DataDirOwnedByThisInstall := False;

  DataDirToDelete := RegistryDataDir;
  if Trim(DataDirToDelete) = '' then
    DataDirToDelete := AddBackslash(ExpandFileName(ExpandConstant('{localappdata}\LocalAIHub\data')))
  else
    DataDirToDelete := AddBackslash(ExpandFileName(DataDirToDelete));

  Token := '';
  if RegQueryStringValue(InstallScopeRoot, 'Software\LocalAIHub', OWNER_REG_VALUE, Token) then
    Token := Trim(Token)
  else
    Token := '';
  DataDirOwnerToken := Token;
  DataDirOwnedByThisInstall := IsOwnedDataDir(DataDirToDelete, Token);

  if HasLiveOrUncertainInstance(DataDirToDelete) then
  begin
    if UninstallSilent then
    begin
      Log('Local AI Hub 正在运行，或单实例锁/进程状态无法确认已退出，已中止卸载；请先退出应用后重试。数据目录：' + DataDirToDelete);
      ExitProcess(5);
    end;
    MsgBox('检测到 Local AI Hub 正在运行，或本安装数据目录的单实例锁/进程状态无法确认（例如权限不足、元数据损坏或锁仍被占用）。' + #13#10 +
      '请先从系统托盘退出 Local AI Hub，再重新运行卸载。' + #13#10 +
      '若确认应用已退出仍看到此提示，请手动检查数据目录下的 instance.json 与 local_ai_hub.instance.lock 后重试。' + #13#10 +
      '卸载程序不会按进程名强制结束程序，也不会影响其他位置的同名实例。',
      mbError, MB_OK);
    Result := False;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Answer: Integer;
  FreshOwned: Boolean;
begin
  if CurUninstallStep = usUninstall then
  begin
    // Runs only after the user confirmed the uninstall in the standard
    // prompt. Cancelling that prompt has no side effects.
    DeleteUserData := RequestedDeleteData;
    if (not UninstallSilent) and (not RequestedDeleteData) then
    begin
      Answer := MsgBox('卸载将保留所有模型、作品和你放入的其他文件。' + #13#10#13#10 +
        '是否同时清理本安装确认拥有的应用配置/缓存？' + #13#10 +
        '只会清理本次安装创建、带归属标记的数据目录中的已知应用状态文件；' + #13#10 +
        '不会递归删除目录，也不会删除模型/GGUF、作品、其他文件或链接目标。' + #13#10#13#10 +
        '选择“否”（默认）将保留全部数据。',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2);
      DeleteUserData := Answer = IDYES;
    end;
  end;
  if CurUninstallStep = usPostUninstall then
  begin
    CleanupLegacyShortcuts;
    DeleteFile(ExpandConstant('{autoprograms}\Local AI Hub\Uninstall Local AI Hub.lnk'));
    RemoveOwnedAutostartEntries;
    // Recheck ownership, path safety, process state and lock occupancy after
    // the user's confirmation. A late restart or a path that changed into a
    // parent-junction layout must preserve all locks/data.
    FreshOwned := IsOwnedDataDir(DataDirToDelete, DataDirOwnerToken);
    if FreshOwned then
    begin
      if InstanceBlocksCleanup(DataDirToDelete) then
      begin
        Log('卸载确认后检测到实例重新运行或退出状态/锁占用无法确认，已跳过清理并保留全部数据：' + DataDirToDelete);
        SuppressibleMsgBox('检测到 Local AI Hub 可能已重新运行，或单实例锁/进程状态无法确认，已跳过清理并保留全部数据：' + #13#10 +
          DataDirToDelete + #13#10#13#10 +
          '请先退出应用，再重新运行卸载。卸载程序不会强制结束任何进程。',
          mbInformation, MB_OK, IDOK);
      end
      else
      begin
        if CleanupOwnedLockFiles(DataDirToDelete, DataDirOwnerToken) > 0 then
          Log('已清理本安装自己的单实例锁文件：' + DataDirToDelete);
        if DeleteUserData then
        begin
          if InstanceBlocksCleanup(DataDirToDelete) then
          begin
            Log('清理锁后检测到实例重新运行或状态无法确认，已跳过数据清理并保留全部数据：' + DataDirToDelete);
            SuppressibleMsgBox('清理过程中检测到 Local AI Hub 可能已重新运行，或状态无法确认，已跳过数据清理并保留全部数据：' + #13#10 +
              DataDirToDelete + #13#10#13#10 +
              '请先退出应用，再重新运行卸载。',
              mbInformation, MB_OK, IDOK);
          end
          else
          begin
            CleanupOwnedDataFiles(DataDirToDelete, DataDirOwnerToken);
            Log('已清理本安装确认拥有的应用状态文件；数据目录：' + DataDirToDelete);
            if not DirectoryEmpty(DataDirToDelete) then
              SuppressibleMsgBox('已清理本安装确认拥有的应用配置/缓存状态文件。' + #13#10 +
                '数据目录中仍有模型、作品、日志、运行时或其他文件未被递归删除，已原样保留：' + #13#10 +
                DataDirToDelete + #13#10#13#10 +
                '如确认不再需要，请退出应用后手动检查并删除该目录中不再需要的文件。',
                mbInformation, MB_OK, IDOK);
          end;
        end;
      end;
    end
    else
    begin
      Log('未清理数据目录：无法确认该目录归本次安装可靠所有（含父级联接或归属标记变化），已全部保留：' + DataDirToDelete);
      if DeleteUserData then
        SuppressibleMsgBox('未清理数据目录：无法确认该目录由本次安装可靠拥有或其中混有其他文件，已全部保留。' + #13#10 +
          DataDirToDelete + #13#10#13#10 +
          '卸载不会递归删除目录。请先确认其中不再需要模型、作品、你放入的其他文件及链接目标；' + #13#10 +
          '如需清理，请退出应用后手动检查并删除该目录中你自己的文件。',
          mbInformation, MB_OK, IDOK);
    end;
  end;
end;