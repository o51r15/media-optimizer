; Inno Setup script. Built by scripts/build-installer.ps1, which passes AppVersion.
#ifndef AppVersion
  #error Run scripts\build-installer.ps1
#endif
#define AppName "Media Optimizer"
#define Exe "python\python.exe"
#define TrayExe "python\pythonw.exe"
#define CliArgs "-m mediaopt "
#define TrayArgs "-m mediaopt tray "
; Legacy PyInstaller executable names, so upgrades over <=0.1.7.14 close and replace them cleanly.
#define LegacyExe "MediaOptimizer.exe"
#define LegacyTrayExe "MediaOptimizerTray.exe"
; A separate copy for trying the setup out, beside an installed app: ISCC /DTest. It needs no administrator, so it
; has no service, and its data folder and address come from MEDIAOPT_DATA_DIR and MEDIAOPT_PORT.
#ifdef Test
  #define Id "{{0B1D2C7A-93F5-4B0E-8E0C-7A9B6D1C55E2}"
  #define Rights "lowest"
  #define DataDir "{%MEDIAOPT_DATA_DIR}"
  #define OutputName "MediaOptimizer-test-setup"
#else
  #define Id "{{6D0B6C5E-4B7E-4C0B-9C55-0C6E2E9A7F31}"
  #define Rights "admin"
  #define DataDir "{commonappdata}\MediaOptimizer"
  #define OutputName "MediaOptimizer-" + AppVersion + "-setup"
#endif

[Setup]
AppId={#Id}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Media Optimizer contributors
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired={#Rights}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
LicenseFile=..\LICENSE
OutputDir=..\build\installer
OutputBaseFilename={#OutputName}
SetupIconFile=mediaopt.ico
UninstallDisplayIcon={app}\mediaopt.ico
Compression=lzma2
SolidCompression=yes
LZMADictionarySize=65536
WizardStyle=modern
CloseApplications=no
SetupLogging=yes

[Tasks]
Name: engines; Description: "Set up HandBrakeCLI, FFmpeg and MKVToolNix if they are missing (uses system installations or downloads them with winget)"
Name: desktopicon; Description: "Create a desktop shortcut"; Flags: unchecked

[InstallDelete]
; Remove legacy PyInstaller binaries and prior runtime folders so versions never mix. User data is not here.
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{app}\{#LegacyExe}"
Type: files; Name: "{app}\{#LegacyTrayExe}"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\web"
Type: filesandordirs; Name: "{app}\bin"
Type: files; Name: "{app}\mediaopt-installed.json"
; Until 2026-12-16 these were links to the web page.
Type: files; Name: "{autoprograms}\{#AppName}.url"
Type: files; Name: "{autodesktop}\{#AppName}.url"

[Files]
Source: "..\build\dist\MediaOptimizer\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "setup-engines.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\docs\INSTALL.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\docs\OPENSUBTITLES.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\docs\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#TrayExe}"; Parameters: "-m mediaopt tray"; IconFilename: "{app}\mediaopt.ico"; Comment: "Open {#AppName} in the browser"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#TrayExe}"; Parameters: "-m mediaopt tray"; IconFilename: "{app}\mediaopt.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#TrayExe}"; Parameters: "-m mediaopt tray"; Description: "Open {#AppName} in the browser"; Flags: postinstall nowait skipifsilent runasoriginaluser

[UninstallDelete]
Type: filesandordirs; Name: "{app}\tools"

[Messages]
FinishedLabel=[name] is installed.

[Code]
const
  SignIn = 0;
  Service = 1;

var
  ModePage: TInputOptionWizardPage;
  WasOpen, PreserveStartup: Boolean;
  OldFolder: String;

function RunHidden(const FileName, Params: String): Integer;
begin
  if not Exec(FileName, Params, '', SW_HIDE, ewWaitUntilTerminated, Result) then
    Result := -1;
  Log(Format('%s %s -> %d', [FileName, Params, Result]));
end;

{ As the person who started setup, whose drives and settings these are, also if an administrator typed a password. }
function RunAsUser(const Params: String; Wait: TExecWait): Integer;
var
  FullParams: String;
begin
  FullParams := '{#TrayArgs}' + Params;
  if not ExecAsOriginalUser(ExpandConstant('{app}\{#TrayExe}'), FullParams, '', SW_SHOWNORMAL, Wait, Result) then
    Result := -1;
  Log(Format('as user: {#TrayExe} %s -> %d', [FullParams, Result]));
end;

procedure InitializeWizard();
var
  Choice: String;
begin
  OldFolder := GetPreviousData('InstallDir', '');
  if OldFolder = '' then
    RegQueryStringValue(HKA, ExpandConstant('Software\Microsoft\Windows\CurrentVersion\Uninstall\{#Id}_is1'), 'InstallLocation', OldFolder);
  if OldFolder <> '' then
    OldFolder := RemoveBackslashUnlessRoot(OldFolder);
  PreserveStartup := (OldFolder <> '') and (GetPreviousData('Mode', 'signin') = 'signin');
  ModePage := CreateInputOptionPage(wpLicense, 'How should Media Optimizer run?', 'You can change this later from its icon next to the clock.',
    'Most people want the first choice.', True, False);
  ModePage.Add('When I sign in (recommended)' + #13#10 +
    'Starts when you sign in to Windows and can open everything you can, including drives on another computer such as M:. No password is needed. It stops when you sign out.');
  ModePage.Add('As a background service' + #13#10 +
    'Also runs when nobody is signed in. It has its own Windows account, so for folders on another computer you have to give it a sign-in. The steps are in docs\INSTALL.md in the program folder.');
  Choice := ExpandConstant('{param:mode|' + GetPreviousData('Mode', 'signin') + '}');
#ifdef Test
  Choice := 'signin';
  ModePage.CheckListBox.ItemEnabled[Service] := False;
#endif
  if Choice = 'service' then
    ModePage.SelectedValueIndex := Service
  else
    ModePage.SelectedValueIndex := SignIn;
  { Each choice is a title with three lines of explanation. }
  ModePage.CheckListBox.MinItemHeight := ScaleY(78);
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'InstallDir', ExpandConstant('{app}'));
  if ModePage.SelectedValueIndex = Service then
    SetPreviousData(PreviousDataKey, 'Mode', 'service')
  else
    SetPreviousData(PreviousDataKey, 'Mode', 'signin');
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := 'How it runs:' + NewLine + Space;
  if ModePage.SelectedValueIndex = Service then
    Result := Result + 'As a background service'
  else
    Result := Result + 'When I sign in';
  if MemoTasksInfo <> '' then
    Result := Result + NewLine + NewLine + MemoTasksInfo;
end;

{ Finds the app running outside the service: embedded Python under Folder\python, or legacy PyInstaller exes under
  Folder. The service itself runs in session 0 and is left out. }
function OpenByHand(Folder: String; Close: Boolean): Boolean;
var
  PyFolder, Action: String;
begin
  PyFolder := Folder + '\python';
  StringChangeEx(Folder, '''', '''''', True);
  StringChangeEx(PyFolder, '''', '''''', True);
  Action := '';
  if Close then
    Action := '$p | Wait-Process -Timeout 20; ';
  Result := RunHidden(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), '-NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference = ''SilentlyContinue''; ' +
    '$p = @(Get-Process MediaOptimizer, MediaOptimizerTray, python, pythonw | Where-Object { $_.SessionId -ne 0 -and $_.Path -and ((Split-Path $_.Path) -eq ''' + Folder + ''' -or (Split-Path $_.Path) -eq ''' + PyFolder + ''') }); ' +
    'if ($p) { ' + Action + 'exit 3 }; exit 0"') = 3;
end;

{ Request an orderly shutdown in the interactive session (embedded Python or legacy PyInstaller tray). }
procedure CloseOpenApp(const Folder: String);
var
  Code: Integer;
begin
  if FileExists(Folder + '\{#TrayExe}') then
    ExecAsOriginalUser(Folder + '\{#TrayExe}', '{#TrayArgs}--quit', Folder, SW_HIDE, ewWaitUntilTerminated, Code)
  else if FileExists(Folder + '\{#LegacyTrayExe}') then
    ExecAsOriginalUser(Folder + '\{#LegacyTrayExe}', '--quit', Folder, SW_HIDE, ewWaitUntilTerminated, Code);
  if OpenByHand(Folder, False) then
    OpenByHand(Folder, True);
end;

function StopExistingService(const Folder: String): Integer;
begin
  if FileExists(Folder + '\{#Exe}') then
    Result := RunHidden(Folder + '\{#Exe}', '{#CliArgs}service stop')
  else if FileExists(Folder + '\{#LegacyExe}') then
    Result := RunHidden(Folder + '\{#LegacyExe}', 'service stop')
  else
    Result := 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  App: String;
begin
  Result := '';
  App := ExpandConstant('{app}');
  if (OldFolder <> '') and (CompareText(App, OldFolder) <> 0) then begin
    if OpenByHand(OldFolder, False) then begin
      CloseOpenApp(OldFolder);
      if OpenByHand(OldFolder, False) then begin
        Result := 'Close Media Optimizer in the previous folder before continuing.';
        exit;
      end;
    end;
#ifndef Test
    if StopExistingService(OldFolder) <> 0 then begin
      Result := 'Could not stop the old service. Check Services before continuing.';
      exit;
    end;
#endif
  end;
  if OpenByHand(App, False) then begin
    WasOpen := True;
    if SuppressibleMsgBox('Media Optimizer is open. It has to close for the update.' + #13#10#13#10 +
        'Close it now? A conversion that is running starts again from the beginning afterwards.', mbConfirmation, MB_YESNO, IDYES) = IDYES then
      CloseOpenApp(App);
    if OpenByHand(App, False) then begin
      Result := 'Media Optimizer is still open. Right-click its icon next to the clock and choose Quit, or close its black window, then press Back and Install. Nothing has been changed yet.';
      exit;
    end;
  end;
#ifndef Test
  if StopExistingService(App) <> 0 then
    Result := 'The running Media Optimizer service could not be stopped. Wait until it is idle, or stop it in services.msc, then try again.';
#endif
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  App: String;
begin
  if CurStep <> ssPostInstall then
    exit;
  App := ExpandConstant('{app}\{#Exe}');
  if WizardIsTaskSelected('engines') then begin
    WizardForm.StatusLabel.Caption := 'Setting up HandBrakeCLI, FFmpeg and MKVToolNix...';
    if RunHidden(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\setup-engines.ps1') +
        '" -ToolsDir "' + ExpandConstant('{app}\tools') + '"') <> 0 then
      SuppressibleMsgBox('HandBrakeCLI or FFmpeg could not be set up. The app starts, but cannot convert until they are installed. The Status page shows what is missing.',
        mbInformation, MB_OK, IDOK);
  end;
  WizardForm.StatusLabel.Caption := 'Starting Media Optimizer...';
  if ModePage.SelectedValueIndex = Service then begin
    { The data folder has to be writable for the user before their earlier settings can be moved there. }
    if RunHidden(App, '{#CliArgs}service install') <> 0 then
      RaiseException('Installing the Media Optimizer service failed. Check the Windows service account and setup log.');
    if RunAsUser('--bring-in', ewWaitUntilTerminated) <> 0 then
      SuppressibleMsgBox('The settings of "Media Optimizer (my account)" could not be brought over. They are still where they were.', mbError, MB_OK, IDOK);
    RunAsUser('--forget', ewWaitUntilTerminated);
    if RunHidden(App, '{#CliArgs}service start') <> 0 then
      SuppressibleMsgBox('The Media Optimizer service could not be started. Details are in ' +
        ExpandConstant('{#DataDir}\logs\service.log'), mbError, MB_OK, IDOK);
  end else begin
#ifndef Test
    if RunHidden(App, '{#CliArgs}mode signin') <> 0 then
      SuppressibleMsgBox('The background service could not be removed. Media Optimizer may not be able to start.', mbError, MB_OK, IDOK);
    if PreserveStartup then
      RunAsUser('--refresh-startup', ewWaitUntilTerminated)
    else
      RunAsUser('--startup', ewWaitUntilTerminated);
#endif
    RunAsUser('--quiet', ewNoWait);  { brings over the settings of the older starter first }
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID <> wpFinished then
    exit;
  if ModePage.SelectedValueIndex = Service then
    WizardForm.FinishedLabel.Caption := 'Media Optimizer runs in the background and starts with Windows.' + #13#10#13#10 +
      'For folders on another computer, give the service an account that may open them. The steps are in docs\INSTALL.md.'
  else
    WizardForm.FinishedLabel.Caption := 'Media Optimizer runs while you are signed in. Its icon is next to the clock, perhaps behind the small arrow: right-click it to pause or quit.' + #13#10#13#10 +
      'Libraries and settings from before are kept, also those of "Media Optimizer (my account)".';
end;

{ "Start with Windows" is kept per person. }
procedure ForgetStartup();
var
  People: TArrayOfString;
  I: Integer;
begin
  RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', '{#AppName}');
  if RegGetSubkeyNames(HKEY_USERS, '', People) then
    for I := 0 to GetArrayLength(People) - 1 do
      RegDeleteValue(HKEY_USERS, People[I] + '\Software\Microsoft\Windows\CurrentVersion\Run', '{#AppName}');
end;

function InitializeUninstall(): Boolean;
var
  Code: Integer;
  Window: HWND;
begin
  Result := True;
  if OpenByHand(ExpandConstant('{app}'), False) then begin
    { The tray handles WM_CLOSE by closing the worker pipe and waiting for the worker. }
#ifdef Test
    Window := FindWindowByClassName('MediaOptimizerTray' + GetEnv('MEDIAOPT_PORT'));
#else
    Window := FindWindowByClassName('MediaOptimizerTray7979');
#endif
    if Window <> 0 then begin
      PostMessage(Window, $0010, 0, 0);
      OpenByHand(ExpandConstant('{app}'), True);
    end;
  end;
  if OpenByHand(ExpandConstant('{app}'), False) then begin
    Result := False;
    SuppressibleMsgBox('Close Media Optimizer before uninstalling.', mbError, MB_OK, IDOK);
    exit;
  end;
#ifndef Test
  if FileExists(ExpandConstant('{app}\{#Exe}')) then
    Result := RunHidden(ExpandConstant('{app}\{#Exe}'), '{#CliArgs}service remove') = 0
  else if FileExists(ExpandConstant('{app}\{#LegacyExe}')) then
    Result := RunHidden(ExpandConstant('{app}\{#LegacyExe}'), 'service remove') = 0
  else begin
    Code := RunHidden(ExpandConstant('{sys}\sc.exe'), 'query MediaOptimizer');
    Result := Code = 1060;
    if Code = 0 then begin
      Code := RunHidden(ExpandConstant('{sys}\sc.exe'), 'stop MediaOptimizer');
      if (Code = 0) or (Code = 1062) or (Code = 1061) then begin
        Code := RunHidden(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
          '-NoProfile -NonInteractive -Command "$ErrorActionPreference = ''Stop''; ' +
          '(Get-Service -Name MediaOptimizer).WaitForStatus(''Stopped'', [TimeSpan]::FromSeconds(90))"');
        if Code = 0 then
          Result := RunHidden(ExpandConstant('{sys}\sc.exe'), 'delete MediaOptimizer') = 0;
      end;
    end;
  end;
  if not Result then
    SuppressibleMsgBox('The Media Optimizer service could not be stopped. Wait until it is idle, then try again.', mbError, MB_OK, IDOK);
  if Result then
    ForgetStartup();
#endif
end;

{ Only files this app made are named here, so anything else kept in the folder stays. }
procedure DeleteAppData();
var
  Data: String;
begin
  Data := ExpandConstant('{#DataDir}');
  DeleteFile(Data + '\drives.txt');
  DeleteFile(Data + '\mediaopt.db');
  DeleteFile(Data + '\mediaopt.db-wal');
  DeleteFile(Data + '\mediaopt.db-shm');
  DelTree(Data + '\backups', True, True, True);
  DelTree(Data + '\cache', True, True, True);
  DelTree(Data + '\journal', True, True, True);
  DelTree(Data + '\logs', True, True, True);
  DelTree(Data + '\work', True, True, True);
  RemoveDir(Data);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and DirExists(ExpandConstant('{#DataDir}')) then
    if SuppressibleMsgBox('Also delete the settings, history and converted files still waiting for approval?' + #13#10#13#10 +
        'Your media and the kept originals are not touched either way. Choose No to keep the settings for a later installation.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DeleteAppData();
end;
