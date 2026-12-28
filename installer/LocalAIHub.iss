; Local AI Hub - Inno Setup installer script (v0.13.0+)
; Build: iscc /DAppVersion=0.13.0 /DSourceDir=... /DOutputDir=... installer\LocalAIHub.iss
; Installs the PyInstaller onedir bundle (LocalAIHub.exe + _internal) and registers
; Start Menu / Desktop shortcuts, Add/Remove Programs, App Paths and DataDir.

#ifndef AppVersion
  #define AppVersion "0.13.0"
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
var
  DataDirPage: TInputDirWizardPage;
  DeleteUserData: Boolean;
  DataDirToDelete: string;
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

function RegistryDataDir: string;
var
  Value: string;
begin
  Result := '';
  if RegQueryStringValue(HKCU, 'Software\LocalAIHub', 'DataDir', Value) and (Trim(Value) <> '') then
  begin
    Result := Value;
    Exit;
  end;
  if RegQueryStringValue(HKLM, 'Software\LocalAIHub', 'DataDir', Value) and (Trim(Value) <> '') then
    Result := Value;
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

procedure StopRunningApp;
var
  ResultCode: Integer;
begin
  // Tray apps stay alive after the window closes; end them before uninstalling
  // so no file handles or lock files remain.
  Exec('taskkill.exe', '/F /IM LocalAIHub.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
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
  ExePath, SecurityData: string;
  ResultCode: Integer;
begin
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
  end;
end;

procedure RemoveAutostartEntry;
begin
  // Remove the per-user (and any machine-wide) autostart Run entry written by the app.
  RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'LocalAIHub');
  RegDeleteValue(HKLM, 'Software\Microsoft\Windows\CurrentVersion\Run', 'LocalAIHub');
end;

function InitializeUninstall: Boolean;
var
  Answer: Integer;
  RegValue: string;
begin
  Result := True;
  DataDirToDelete := '';
  DeleteUserData := False;
  StopRunningApp;
  RemoveAutostartEntry;
  if RegQueryStringValue(HKCU, 'Software\LocalAIHub', 'DataDir', RegValue) and (Trim(RegValue) <> '') then
    DataDirToDelete := ExpandFileName(RegValue)
  else if RegQueryStringValue(HKLM, 'Software\LocalAIHub', 'DataDir', RegValue) and (Trim(RegValue) <> '') then
    DataDirToDelete := ExpandFileName(RegValue)
  else
    DataDirToDelete := ExpandConstant('{localappdata}\LocalAIHub\data');

  if ParamValue('DELETEDATA', '') = '1' then
  begin
    DeleteUserData := True;
    DataDirToDelete := RegistryDataDir;
    if Trim(DataDirToDelete) = '' then
      DataDirToDelete := ExpandConstant('{localappdata}\LocalAIHub\data');
    Exit;
  end;
  if not UninstallSilent then
  begin
    Answer := MsgBox('是否同时删除用户数据目录？' + #13#10 + DataDirToDelete + #13#10#13#10 +
      '默认保留用户数据（设置、模型目录配置、漫剧项目等）；选择“否”将保留。',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2);
    DeleteUserData := Answer = IDYES;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  LockFile: string;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    CleanupLegacyShortcuts;
    DeleteFile(ExpandConstant('{autoprograms}\Local AI Hub\Uninstall Local AI Hub.lnk'));
    // Always remove the empty single-instance lock file; keep the rest of the
    // data directory unless the user explicitly chose to delete it.
    if Trim(DataDirToDelete) <> '' then
    begin
      LockFile := AddBackslash(DataDirToDelete) + 'local_ai_hub.instance.lock';
      if FileExists(LockFile) then
        DeleteFile(LockFile);
    end;
    if DeleteUserData and (Trim(DataDirToDelete) <> '') then
      DelTree(DataDirToDelete, True, True, True);
  end;
end;