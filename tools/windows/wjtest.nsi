; wjtest's Windows setup program. Built by tools/windows/build.py, which
; stages the files and runs: makensis -DVERSION=<v> -DSTAGE=<folder> -DOUT=<setup.exe> wjtest.nsi
;
; For one user, no administrator: %LOCALAPPDATA%\Programs\wjtest, holding its own Python
; (python\), the wjtest command (bin\wjtest.exe, put first on the user's PATH) and setup\helper.py,
; which does the careful parts (PATH, stopping what runs, login entries). wjtest's data
; (%LOCALAPPDATA%\wjtest, %APPDATA%\wjtest) is never in the install folder; the uninstaller
; deletes it only when asked.
;
; Silent:  setup.exe /S [/SERVICE=1|0] [/D=<folder>]     uninstall.exe /S (keeps the data)
;   /SERVICE  start wjtest at login (wjtest service install) or not; without it, as it was set
;             up before, else yes (the page's default)

Unicode true
ManifestDPIAware true
SetCompressor /SOLID lzma
RequestExecutionLevel user

!include MUI2.nsh
!include LogicLib.nsh
!include FileFunc.nsh
!include nsDialogs.nsh

!ifndef VERSION
  !error "VERSION is set by build.py"
!endif

!define APP "wjtest"
!define PUBLISHER "wheresjames"
!define URL "https://github.com/wheresjames/wjtest"
!define UNINST "Software\Microsoft\Windows\CurrentVersion\Uninstall\wjtest"
!define PY "$INSTDIR\python\python.exe"
!define PYW "$INSTDIR\python\pythonw.exe"
!define HELPER '"$INSTDIR\python\python.exe" -I "$INSTDIR\setup\helper.py"'

Name "${APP}"
Caption "${APP} ${VERSION} setup"
UninstallCaption "Uninstall ${APP}"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\wjtest"
BrandingText "${APP} ${VERSION}"
ShowInstDetails show
ShowUninstDetails show
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${APP}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "CompanyName" "${PUBLISHER}"
VIAddVersionKey "FileDescription" "${APP} setup"
VIAddVersionKey "LegalCopyright" "MIT licence"

Var Service        ; 1: start at login
Var ServiceBox
Var WasRunning     ; what the upgrade stopped (helper stop's lines)
Var WasInstalled   ; 1: an upgrade

!define MUI_ICON "${STAGE}\wjtest.ico"
!define MUI_UNICON "${STAGE}\wjtest.ico"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_NOAUTOCLOSE
!define MUI_UNFINISHPAGE_NOAUTOCLOSE
!define MUI_WELCOMEFINISHPAGE_BITMAP "${STAGE}\side.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "${STAGE}\side.bmp"
!define MUI_WELCOMEPAGE_TEXT "This installs wjtest ${VERSION} for the current user, in the user's own folder: no administrator is needed.$\r$\n$\r$\nIt brings its own Python and the tray's Qt, and adds the wjtest command.$\r$\n$\r$\nIf wjtest is already installed, it is upgraded; its settings, machines and VMs stay."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${STAGE}\LICENSE.txt"
Page custom OptionsPage OptionsLeave
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "wjtest is installed"
!define MUI_FINISHPAGE_TEXT "Open wjtest from the Start menu, or type wjtest in a new terminal window.$\r$\n$\r$\nVMs and containers need more: the page before says what's missing."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Open wjtest"
!define MUI_FINISHPAGE_RUN_FUNCTION OpenUI
!define MUI_FINISHPAGE_LINK "wjtest on Windows"
!define MUI_FINISHPAGE_LINK_LOCATION "${URL}/blob/master/docs/windows.md"
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

; ---- the options page -------------------------------------------------------------------------

Function .onInit
  StrCpy $Service ""
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/SERVICE=" $1
  ${IfNot} ${Errors}
    StrCpy $Service $1
  ${EndIf}
FunctionEnd

Function OptionsPage
  !insertmacro MUI_HEADER_TEXT "Starting wjtest" "Whether wjtest starts at login"
  nsDialogs::Create 1018
  Pop $0
  ${NSD_CreateLabel} 0 0 100% 48u "wjtest runs in the background (wjtestd), with an icon in the taskbar corner that shows what it's doing and opens its page.$\r$\n$\r$\nWithout this, the wjtest command or the Start menu entry starts it when it's needed."
  Pop $0
  ${NSD_CreateCheckbox} 0 58u 100% 12u "Start wjtest when I log in, with its tray icon"
  Pop $ServiceBox
  ${If} $Service == "0"
    ${NSD_Uncheck} $ServiceBox
  ${Else}
    ${NSD_Check} $ServiceBox
  ${EndIf}
  nsDialogs::Show
FunctionEnd

Function OptionsLeave
  ${NSD_GetState} $ServiceBox $0
  ${If} $0 == ${BST_CHECKED}
    StrCpy $Service "1"
  ${Else}
    StrCpy $Service "0"
  ${EndIf}
FunctionEnd

Function OpenUI
  ; Not as this setup program's child: a plain start, as from the Start menu.
  Exec '"${PYW}" -m wjtest ui'
FunctionEnd

; ---- installing -------------------------------------------------------------------------------

Section "wjtest" SecMain
  SetOutPath "$INSTDIR"
  StrCpy $WasRunning ""
  StrCpy $WasInstalled "0"

  ; An upgrade: nothing may run while its files are replaced. A test, a build or a lease
  ; refuses (stopping wjtestd would stop them); otherwise wjtestd, the tray and the widget stop
  ; here and start again at the end.
  ${If} ${FileExists} "${PY}"
    StrCpy $WasInstalled "1"
    DetailPrint "Upgrading the wjtest in $INSTDIR"
    nsExec::ExecToStack '${HELPER} busy'
    Pop $0
    Pop $1
    ${If} $0 == "1"
      MessageBox MB_ICONEXCLAMATION|MB_OK "wjtest is busy:$\r$\n$\r$\n$1$\r$\nInstall again once it's done, or stop it first (wjtest daemon stop: what runs stops too)." /SD IDOK
      SetErrorLevel 3
      Abort "wjtest is busy: nothing was changed"
    ${EndIf}
    DetailPrint "Stopping wjtest for the upgrade"
    nsExec::ExecToStack '${HELPER} stop'
    Pop $0
    Pop $WasRunning
    ; Old files go: an upgrade leaves nothing of the version before.
    ClearErrors
    SetDetailsPrint textonly
    RMDir /r "$INSTDIR\python"
    SetDetailsPrint both
    ${If} ${FileExists} "${PY}"
      MessageBox MB_ICONSTOP|MB_OK "wjtest's old files are in use, so they can't be replaced. Close wjtest's windows and run this again." /SD IDOK
      SetErrorLevel 4
      Abort "wjtest's files are in use"
    ${EndIf}
  ${EndIf}

  DetailPrint "Copying wjtest and its Python"
  SetDetailsPrint textonly
  File /r "${STAGE}\python"
  SetDetailsPrint both
  SetOutPath "$INSTDIR\bin"
  File "${STAGE}\bin\wjtest.exe"
  SetOutPath "$INSTDIR\setup"
  File "${STAGE}\setup\helper.py"
  SetOutPath "$INSTDIR"
  File "${STAGE}\wjtest.ico"
  File "${STAGE}\LICENSE.txt"
  File "${STAGE}\THIRD-PARTY.txt"
  WriteUninstaller "$INSTDIR\uninstall.exe"

  ; Apps & features, for this user.
  WriteRegStr HKCU "${UNINST}" "DisplayName" "${APP}"
  WriteRegStr HKCU "${UNINST}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "${UNINST}" "URLInfoAbout" "${URL}"
  WriteRegStr HKCU "${UNINST}" "DisplayIcon" "$INSTDIR\wjtest.ico"
  WriteRegStr HKCU "${UNINST}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKCU "${UNINST}" "EstimatedSize" $0

  ; The Start menu entry opens the page (wjtest ui starts wjtestd when it isn't running).
  CreateShortcut "$SMPROGRAMS\wjtest.lnk" "${PYW}" "-m wjtest ui" "$INSTDIR\wjtest.ico" 0 SW_SHOWNORMAL "" "Open wjtest's page"

  DetailPrint "Adding $INSTDIR\bin to the PATH"
  nsExec::ExecToLog '${HELPER} path add "$INSTDIR\bin"'
  Pop $0
  nsExec::ExecToStack '${HELPER} others'
  Pop $0
  Pop $1
  ${If} $1 != ""
    DetailPrint "Another wjtest is on the PATH too: $1"
    DetailPrint "  New terminal windows run this one ($INSTDIR\bin comes first)."
  ${EndIf}

  ; Starting at login: as asked; silently, as an earlier install had it, else yes.
  ${If} $Service == ""
    StrCpy $Service "1"
    ${If} $WasInstalled == "1"
      nsExec::ExecToStack '${HELPER} hooked'
      Pop $0
      Pop $1
      ${If} $0 != "0"
        StrCpy $Service "0"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $Service == "1"
    DetailPrint "Starting wjtest, and at each login (wjtest service install)"
    nsExec::ExecToLog '"${PY}" -m wjtest service install'
    Pop $0
    ${If} $0 != "0"
      DetailPrint "Starting wjtest at login didn't work (above): 'wjtest service install' tries again."
    ${EndIf}
  ${Else}
    nsExec::ExecToStack '${HELPER} hooked'
    Pop $0
    Pop $1
    ${If} $0 == "0"
      DetailPrint "wjtest no longer starts at login (wjtest service uninstall)"
      nsExec::ExecToLog '"${PY}" -m wjtest service uninstall'
      Pop $0
    ${EndIf}
    ; Started again if the upgrade stopped it.
    ${If} $WasRunning != ""
      DetailPrint "Starting wjtest again"
      nsExec::ExecToLog '"${PY}" -m wjtest daemon start'
      Pop $0
    ${EndIf}
  ${EndIf}

  DetailPrint ""
  DetailPrint "What this computer has for wjtest (wjtest doctor):"
  nsExec::ExecToLog '${HELPER} doctor'
  Pop $0
SectionEnd

; ---- uninstalling -----------------------------------------------------------------------------

Section "Uninstall"
  ${If} ${FileExists} "${PY}"
    nsExec::ExecToStack '${HELPER} node'
    Pop $0
    Pop $1
    ${If} $0 == "0"
      MessageBox MB_ICONSTOP|MB_OK "This computer is set up as a wjtest node. Run 'wjtest node uninstall' as an administrator first, then uninstall wjtest." /SD IDOK
      SetErrorLevel 3
      Abort "a wjtest node is set up here"
    ${EndIf}
    nsExec::ExecToStack '${HELPER} busy'
    Pop $0
    Pop $1
    ${If} $0 == "1"
      MessageBox MB_ICONEXCLAMATION|MB_YESNO|MB_DEFBUTTON2 "wjtest is busy:$\r$\n$\r$\n$1$\r$\nStop it and uninstall anyway?" /SD IDNO IDYES anyway
        SetErrorLevel 3
        Abort "wjtest is busy: nothing was removed"
      anyway:
    ${EndIf}
    DetailPrint "Stopping wjtest"
    nsExec::ExecToLog '${HELPER} stop'
    Pop $0
    DetailPrint "Removing what started it at login"
    nsExec::ExecToLog '${HELPER} unhook'
    Pop $0
    nsExec::ExecToLog '${HELPER} path remove "$INSTDIR\bin"'
    Pop $0
    nsExec::ExecToStack '${HELPER} sizes'
    Pop $0
    Pop $1
  ${Else}
    StrCpy $1 ""
  ${EndIf}

  DetailPrint "Removing $INSTDIR"
  SetDetailsPrint textonly
  RMDir /r "$INSTDIR\python"
  SetDetailsPrint both
  RMDir /r "$INSTDIR\bin"
  RMDir /r "$INSTDIR\setup"
  Delete "$INSTDIR\wjtest.ico"
  Delete "$INSTDIR\LICENSE.txt"
  Delete "$INSTDIR\THIRD-PARTY.txt"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\wjtest.lnk"
  DeleteRegKey HKCU "${UNINST}"

  ; The user's data: kept, unless they say otherwise (silently: kept).
  ${If} $1 != ""
    MessageBox MB_ICONQUESTION|MB_YESNO|MB_DEFBUTTON2 "wjtest is uninstalled. Delete its data as well?$\r$\n$\r$\n$1$\r$\nNo keeps it: installing wjtest again finds it." /SD IDNO IDNO keep
      DetailPrint "Deleting wjtest's data"
      SetDetailsPrint textonly
      RMDir /r "$LOCALAPPDATA\wjtest"
      RMDir /r "$APPDATA\wjtest"
      SetDetailsPrint both
    keep:
  ${EndIf}
SectionEnd
