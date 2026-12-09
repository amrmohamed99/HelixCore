; Extract privately under Local AppData instead of the caller's TEMP. Keep the
; workspace beside the downloaded EXE, and discard only this launch's payload.
!include "FileFunc.nsh"

!ifndef APP_VERSION
  !error "Use build_portable.ps1 to supply the version and verified payload."
!endif
!ifndef APP_PAYLOAD
  !error "Missing APP_PAYLOAD."
!endif
!ifndef APP_OUTPUT
  !error "Missing APP_OUTPUT."
!endif
!ifndef MAX_EXTRACT_ROOT
  !error "Missing calculated extraction root length limit."
!endif

Name "Helix Core"
OutFile "${APP_OUTPUT}"
Icon "frontend\resources\icon.ico"
Unicode True
RequestExecutionLevel user
AutoCloseWindow true
ShowInstDetails nevershow
SetCompressor /SOLID lzma
SetCompressorDictSize 64
SetOverwrite on
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey /LANG=1033 "ProductName" "Helix Core"
VIAddVersionKey /LANG=1033 "FileDescription" "Helix Core Portable"
VIAddVersionKey /LANG=1033 "FileVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=1033 "LegalCopyright" "Copyright (c) 2026 Amr Mohamed"

Var ExtractRoot
Var ExitStatus

Page instfiles

Section
  SetShellVarContext current
  ; Shell-resolved private profile storage; never use the shared TEMP root.
  StrCpy $0 "$LOCALAPPDATA\HelixCorePortable"
  StrCmp $LOCALAPPDATA "" extraction_failed
  ClearErrors
  CreateDirectory "$0"
  IfErrors extraction_failed
  GetTempFileName $1 "$0"
  IfErrors extraction_failed
  StrCmp $1 "" extraction_failed
  Delete "$1"
  StrLen $2 "$1"
  IntCmp $2 ${MAX_EXTRACT_ROOT} create_payload create_payload extraction_failed

create_payload:
  ; Win32 must create a new directory. Never extract into, or clean up, an
  ; existing directory if another process raced the temp-name reservation.
  System::Call 'Kernel32::CreateDirectoryW(w "$1", p 0)i.r0'
  StrCmp $0 0 extraction_failed
  StrCpy $ExtractRoot "$1"
  ClearErrors
  SetOutPath "$ExtractRoot"
  IfErrors extraction_failed
  File /r "${APP_PAYLOAD}\*.*"
  IfErrors extraction_failed
  IfFileExists "$ExtractRoot\Helix Core.exe" 0 extraction_failed
  IfFileExists "$ExtractRoot\resources\backend\backend.exe" 0 extraction_failed

  System::Call 'Kernel32::SetEnvironmentVariable(t "PORTABLE_EXECUTABLE_DIR", t "$EXEDIR")i.r0'
  StrCmp $0 0 extraction_failed
  System::Call 'Kernel32::SetEnvironmentVariable(t "PORTABLE_EXECUTABLE_FILE", t "$EXEPATH")i.r0'
  StrCmp $0 0 extraction_failed
  ${GetParameters} $0
  ClearErrors
  ExecWait '"$ExtractRoot\Helix Core.exe" $0' $ExitStatus
  IfErrors extraction_failed
  Goto cleanup

extraction_failed:
  StrCpy $ExitStatus 1
  MessageBox MB_OK|MB_ICONSTOP "Helix Core could not prepare or start its portable files. Check free space and write access in Local AppData. If the profile path is unusually long, use a shorter Windows profile path. Your workspace was not changed." /SD IDOK

cleanup:
  SetOutPath "$EXEDIR"
  StrCmp $ExtractRoot "" done
  RMDir /r "$ExtractRoot"
done:
  SetErrorLevel $ExitStatus
SectionEnd
