; Reverb Miner Manager - Inno Setup installer
; Builds a proper Windows installer with desktop shortcut and optional tray autostart.
;
; Upgrade behavior: same AppId means this installer replaces any previously
; installed version (including older builds). Before installing it closes any
; running ReverbMinerManager.exe, removes the old scheduled task, HKCU Run value,
; old shortcuts, and clears any previous install directory.

#ifndef SourceDir
#define SourceDir "..\bin\Release\net10.0-windows\win-x64\publish"
#endif
#ifndef IconFile
#define IconFile "..\reverbminer.ico"
#endif

#define MyAppName "Reverb Miner Manager"
#define MyAppVersion "1.1.0"
#define MyAppPublisher "reverb256"
#define MyAppExeName "ReverbMinerManager.exe"
#define MyAppId "{B7E6A1D4-8F3C-4A2E-9D5B-1C6F8A2E4D70}"

[Setup]
AppId={{#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={code:GetDefaultDir}\ReverbMinerManager
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=.\output
OutputBaseFilename=ReverbMinerManager-Setup
SetupIconFile={#IconFile}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=lowest
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=yes
RestartApplications=no
AllowNoIcons=yes
AllowRootDirectory=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "startupicon"; Description: "Start minimized to tray on logon"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "ReverbMinerManager"; ValueData: """{app}\{#MyAppExeName}"" /tray"; Flags: uninsdeletevalue; Tasks: startupicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[InstallDelete]
; Clear any prior install at the same destination before copying new files.
Type: filesandordirs; Name: "{app}\*"

[Code]

function GetDefaultDir(Param: string): string;
begin
  if DirExists('D:\') then
    Result := 'D:\Tools'
  else
    Result := 'C:\Tools';
end;

function InitializeSetup: Boolean;
begin
  Result := True;
end;

{--------------------------------------------------------------
  Helper: run a console command quietly and wait for it.
--------------------------------------------------------------}
function ExecQuiet(const Command, Params: string; var ResultCode: Integer): Boolean;
begin
  Result := ShellExec('', Command, Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

{--------------------------------------------------------------
  Close any running ReverbMinerManager.exe before installing.
--------------------------------------------------------------}
procedure CloseRunningInstance;
var
  ResultCode: Integer;
begin
  ExecQuiet('taskkill.exe', '/F /IM ReverbMinerManager.exe /T', ResultCode);
end;

{--------------------------------------------------------------
  Remove the legacy scheduled task if present.
--------------------------------------------------------------}
procedure RemoveLegacyScheduledTask;
var
  ResultCode: Integer;
begin
  ExecQuiet('schtasks.exe', '/Delete /TN "ReverbMinerManager" /F', ResultCode);
end;

{--------------------------------------------------------------
  Remove the legacy HKCU Run autostart value if present.
--------------------------------------------------------------}
procedure RemoveLegacyRunValue;
var
  ResultCode: Integer;
begin
  ExecQuiet('reg.exe', 'DELETE "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /V ReverbMinerManager /F', ResultCode);
end;

{--------------------------------------------------------------
  Remove a legacy shortcut from desktop and start menu.
--------------------------------------------------------------}
procedure RemoveLegacyShortcut(const ShortcutName: string);
var
  Desktop, StartMenu: string;
begin
  Desktop := ExpandConstant('{autodesktop}');
  StartMenu := ExpandConstant('{userprograms}');
  if FileExists(Desktop + '\' + ShortcutName + '.lnk') then
    DeleteFile(Desktop + '\' + ShortcutName + '.lnk');
  if FileExists(StartMenu + '\' + ShortcutName + '.lnk') then
    DeleteFile(StartMenu + '\' + ShortcutName + '.lnk');
end;

{--------------------------------------------------------------
  Wipe a legacy install directory outside the destination.
--------------------------------------------------------------}
procedure RemoveLegacyInstallDir(const Dir: string);
begin
  if DirExists(Dir) then
    DelTree(Dir, True, True, True);
end;

{--------------------------------------------------------------
  Pre-install cleanup: deprecate any old installation.
--------------------------------------------------------------}
procedure DeprecateOldInstallation;
begin
  { 1. Stop any running copy so files can be replaced. }
  CloseRunningInstance;

  { 2. Remove legacy scheduled task and autostart entry. }
  RemoveLegacyScheduledTask;
  RemoveLegacyRunValue;

  { 3. Remove legacy shortcuts (desktop + start menu). }
  RemoveLegacyShortcut('Reverb Miner Manager');

  { 4. Wipe legacy install directories so no stale files remain. }
  RemoveLegacyInstallDir('C:\Tools\ReverbMinerManager');
  RemoveLegacyInstallDir('D:\Tools\ReverbMinerManager');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    DeprecateOldInstallation;
end;
