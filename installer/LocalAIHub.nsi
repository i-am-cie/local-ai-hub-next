; Local AI Hub - NSIS A/B comparison installer (v0.30.3)
; Not the primary release path; used only to compare Inno Setup vs NSIS.
Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"

!define APPNAME "Local AI Hub"
!define VERSION "0.30.3"
!define APPID "LocalAIHub"
!define PUBLISHER "Local AI Hub"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\LocalAIHub"

Name "${APPNAME} ${VERSION}"
OutFile "..\dist\LocalAIHub-NSIS-Setup-${VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\Local AI Hub"
InstallDirRegKey HKCU "Software\LocalAIHub" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails nevershow
ShowUninstDetails nevershow

!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Section "Local AI Hub"
  SetOutPath "$INSTDIR"
  File /r "..\dist\LocalAIHub\*.*"

  StrCpy $0 "$LOCALAPPDATA\LocalAIHub\data"
  ${GetParameters} $1
  ${GetOptions} $1 "/DATADIR=" $2
  ${IfNot} ${Errors}
    StrCpy $0 $2
  ${EndIf}
  CreateDirectory "$0"

  WriteUninstaller "$INSTDIR\uninstall.exe"
  CreateShortCut "$SMPROGRAMS\Local AI Hub.lnk" "$INSTDIR\LocalAIHub.exe" "" "$INSTDIR\LocalAIHub.exe" 0
  CreateShortCut "$DESKTOP\Local AI Hub.lnk" "$INSTDIR\LocalAIHub.exe" "" "$INSTDIR\LocalAIHub.exe" 0

  WriteRegStr HKCU "Software\LocalAIHub" "DataDir" "$0"
  WriteRegStr HKCU "Software\LocalAIHub" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\App Paths\LocalAIHub.exe" "" "$INSTDIR\LocalAIHub.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\App Paths\LocalAIHub.exe" "Path" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\LocalAIHub.exe"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\Local AI Hub.lnk"
  Delete "$DESKTOP\Local AI Hub.lnk"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\App Paths\LocalAIHub.exe"
  DeleteRegKey HKCU "Software\LocalAIHub"
  RMDir /r "$INSTDIR"
SectionEnd