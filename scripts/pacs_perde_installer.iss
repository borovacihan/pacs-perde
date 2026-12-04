#ifndef ReleaseVersion
  #define ReleaseVersion "1.0.2"
#endif
#ifndef BundleDirectory
  #define BundleDirectory "..\dist\windows\cpu\pacs_perde_backend"
#endif
#ifndef CudaManifest
  #define CudaManifest AddBackslash(SourcePath) + "..\dist\windows\cuda\pacs-perde-cuda.json"
#endif

[Setup]
AppId=PACS-Perde
AppName=PACS Perde
AppVersion={#ReleaseVersion}
AppPublisher=BRVsoftware
AppPublisherURL=https://brvsoftware.com
AppSupportURL=https://brvsoftware.com
VersionInfoCompany=BRVsoftware
VersionInfoDescription=PACS Perde Windows Setup
VersionInfoCopyright=Cihan Borova
DefaultDirName={commonpf}\PACS-Perde
DefaultGroupName=PACS Perde
DisableDirPage=yes
DisableProgramGroupPage=yes
OutputDir=..\dist\windows\installer
OutputBaseFilename=pacs-perde-setup
Compression=lzma2/fast
SolidCompression=yes
DiskSpanning=no
SetupMutex=PACS-Perde-Setup
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0
PrivilegesRequired=admin
UninstallDisplayIcon={app}\cpu\v{#ReleaseVersion}\pacs_perde_backend.exe

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#BundleDirectory}\*"; DestDir: "{app}\cpu\v{#ReleaseVersion}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\build\windows\tools\nssm.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\build\windows\tools\nssm-README.txt"; DestDir: "{app}\licenses\NSSM"; Flags: ignoreversion
#if FileExists(CudaManifest)
Source: "{#CudaManifest}"; DestDir: "{tmp}"; DestName: "pacs-perde-cuda.json"; Flags: deleteafterinstall
#endif

[UninstallDelete]
Type: filesandordirs; Name: "{app}\cuda\v{#ReleaseVersion}"
Type: dirifempty; Name: "{app}\cuda"

[Icons]
Name: "{group}\PACS Perde Dashboard"; Filename: "{code:GetDashboardUrl}"
Name: "{autodesktop}\PACS Perde Dashboard"; Filename: "{code:GetDashboardUrl}"; Tasks: desktopicon

[Run]
Filename: "{code:GetDashboardUrl}"; Description: "Open PACS Perde"; Flags: shellexec nowait postinstall skipifsilent

[Code]
const
  ServiceName = 'PACS-Perde Service';
  DataRegistryKey = 'Software\BRVsoftware\PACS-Perde';
  DirectoryAcl = 'D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1301bf;;;LS)';
  HexDigits = '0123456789abcdef';
  DefaultDashboardPort = 8000;
  DefaultOrthancUrl = 'http://127.0.0.1:8042';
  ServiceStopped = 1;
  ServiceStopPending = 3;

type
  TServiceStatus = record
    ServiceType: Cardinal;
    CurrentState: Cardinal;
    ControlsAccepted: Cardinal;
    Win32ExitCode: Cardinal;
    ServiceSpecificExitCode: Cardinal;
    CheckPoint: Cardinal;
    WaitHint: Cardinal;
  end;
  TSecurityAttributes = record
    Length: Cardinal;
    SecurityDescriptor: Cardinal;
    InheritHandle: LongInt;
  end;

var
  OrthancPage: TInputOptionWizardPage;
  ConfigPage: TInputQueryWizardPage;
  DataDirectory: String;
  ExistingService: Boolean;
  ServiceWasRunning: Boolean;
  ServiceCreated: Boolean;
  ServiceConfigured: Boolean;

function OpenSCManager(MachineName, DatabaseName: LongInt; Access: Cardinal): Cardinal;
  external 'OpenSCManagerW@advapi32.dll stdcall';
function OpenService(Manager: Cardinal; Name: String; Access: Cardinal): Cardinal;
  external 'OpenServiceW@advapi32.dll stdcall';
function QueryServiceStatus(Service: Cardinal; var Status: TServiceStatus): Boolean;
  external 'QueryServiceStatus@advapi32.dll stdcall';
function ControlService(Service: Cardinal; Control: Cardinal; var Status: TServiceStatus): Boolean;
  external 'ControlService@advapi32.dll stdcall';
function CloseServiceHandle(Service: Cardinal): Boolean;
  external 'CloseServiceHandle@advapi32.dll stdcall';
function ConvertSecurityDescriptor(Descriptor: String; Revision: Cardinal;
  var SecurityDescriptor: Cardinal; DescriptorSize: LongInt): Boolean;
  external 'ConvertStringSecurityDescriptorToSecurityDescriptorW@advapi32.dll stdcall';
function CreatePrivateDirectory(Path: String; var Attributes: TSecurityAttributes): Boolean;
  external 'CreateDirectoryW@kernel32.dll stdcall';
function GetFileAttributes(Path: String): Cardinal;
  external 'GetFileAttributesW@kernel32.dll stdcall';
function LocalFree(Memory: Cardinal): Cardinal;
  external 'LocalFree@kernel32.dll stdcall';

function WindowsError(Description: String): String;
begin
  Result := Description + ' (' + IntToStr(DLLGetLastError) + ').';
end;

function RunCommand(Filename, Arguments: String): Integer;
begin
  if not Exec(Filename, Arguments, '', SW_HIDE, ewWaitUntilTerminated, Result) then
    RaiseException('Could not run ' + ExtractFileName(Filename) + '.');
end;

procedure RunRequired(Filename, Arguments, Description: String);
var
  ExitCode: Integer;
begin
  ExitCode := RunCommand(Filename, Arguments);
  if ExitCode <> 0 then
    RaiseException(Description + ' (exit code ' + IntToStr(ExitCode) + ').');
end;

function StopServiceIfRunning: Boolean;
var
  Manager, Service: Cardinal;
  Status: TServiceStatus;
  WaitAttempts: Integer;
begin
  Result := False;
  ExistingService := False;
  Manager := OpenSCManager(0, 0, 1);
  if Manager = 0 then
    RaiseException(WindowsError('Could not connect to Windows Services'));
  try
    Service := OpenService(Manager, ServiceName, $24);
    if Service = 0 then
    begin
      if DLLGetLastError = 1060 then
        Exit;
      RaiseException(WindowsError('Could not open the PACS Perde service'));
    end;
    ExistingService := True;
    try
      if not QueryServiceStatus(Service, Status) then
        RaiseException(WindowsError('Could not read the PACS Perde service status'));
      Result := (Status.CurrentState <> ServiceStopped) and
        (Status.CurrentState <> ServiceStopPending);
      if Result and not ControlService(Service, 1, Status) then
        RaiseException(WindowsError('Could not stop the PACS Perde service'));
      WaitAttempts := 0;
      while Status.CurrentState <> ServiceStopped do
      begin
        if WaitAttempts >= 120 then
          RaiseException('The PACS Perde service did not stop within 60 seconds.');
        Sleep(500);
        WaitAttempts := WaitAttempts + 1;
        if not QueryServiceStatus(Service, Status) then
          RaiseException(WindowsError('Could not read the PACS Perde service status'));
      end;
    finally
      CloseServiceHandle(Service);
    end;
  finally
    CloseServiceHandle(Manager);
  end;
end;

function GetDataDirectory: String;
var
  AppDirectory: String;
begin
  AppDirectory := ExpandConstant('{app}');
  if FileExists(AppDirectory + '\config.json') or
     FileExists(AppDirectory + '\pacs_perde.db') or
     DirExists(AppDirectory + '\exports') then
    Result := AppDirectory
  else
    Result := ExpandConstant('{commonappdata}\PACS-Perde');
end;

procedure CreateDataDirectory;
var
  Attributes: TSecurityAttributes;
  PreviousPath: String;
begin
  if DataDirectory = ExpandConstant('{app}') then
    Exit;
  if DirExists(DataDirectory) then
  begin
    if (GetFileAttributes(DataDirectory) and $400) <> 0 then
      RaiseException('The PACS Perde data directory is a reparse point.');
    if not RegQueryStringValue(HKLM, DataRegistryKey, 'PrivateDataDirectory', PreviousPath) or
      (CompareText(PreviousPath, DataDirectory) <> 0) then
      RaiseException('Setup found an existing data directory it did not create: ' + DataDirectory);
    Exit;
  end;

  Attributes.Length := SizeOf(Attributes);
  Attributes.InheritHandle := 0;
  if not ConvertSecurityDescriptor(DirectoryAcl, 1, Attributes.SecurityDescriptor, 0) then
    RaiseException(WindowsError('Could not prepare data directory permissions'));
  try
    if not CreatePrivateDirectory(DataDirectory, Attributes) then
      RaiseException(WindowsError('Could not create the private data directory'));
    if not RegWriteStringValue(HKLM, DataRegistryKey, 'PrivateDataDirectory', DataDirectory) then
    begin
      RemoveDir(DataDirectory);
      RaiseException('Could not register the PACS Perde data directory.');
    end;
  finally
    LocalFree(Attributes.SecurityDescriptor);
  end;
end;

function GetDashboardUrl(Param: String): String;
var
  Lines: TArrayOfString;
  Line, Suffix, Digits: String;
  i, Position, Port: Integer;
begin
  Port := DefaultDashboardPort;
  if OrthancPage.SelectedValueIndex = 1 then
    Port := StrToIntDef(Trim(ConfigPage.Values[0]), Port);
  if LoadStringsFromFile(GetDataDirectory + '\config.json', Lines) then
    for i := 0 to GetArrayLength(Lines) - 1 do
    begin
      Line := Lines[i];
      Position := Pos('"PORT"', Line);
      if Position > 0 then
      begin
        Suffix := Trim(Copy(Line, Position + 6, Length(Line)));
        if Copy(Suffix, 1, 1) = ':' then
        begin
          Suffix := Trim(Copy(Suffix, 2, Length(Suffix)));
          if Copy(Suffix, 1, 1) = '"' then
            Delete(Suffix, 1, 1);
          Digits := '';
          while Length(Suffix) > 0 do
          begin
            if Pos(Suffix[1], '0123456789') = 0 then
              Break;
            Digits := Digits + Suffix[1];
            Delete(Suffix, 1, 1);
          end;
          Port := StrToIntDef(Digits, Port);
          Break;
        end;
      end;
    end;
  Result := 'http://127.0.0.1:' + IntToStr(Port) + '/dashboard/';
end;

function JsonString(Value: String): String;
var
  i, Code: Integer;
begin
  Result := '"';
  for i := 1 to Length(Value) do
  begin
    Code := Ord(Value[i]);
    if (Value[i] = '"') or (Value[i] = '\') then
      Result := Result + '\' + Value[i]
    else if Code < 32 then
      Result := Result + '\u00' + HexDigits[(Code div 16) + 1] + HexDigits[(Code mod 16) + 1]
    else
      Result := Result + Value[i];
  end;
  Result := Result + '"';
end;

procedure WriteNewConfig;
var
  ConfigPath, OrthancUrl, OrthancUser, OrthancPassword: String;
  Port: Integer;
  Lines: TArrayOfString;
begin
  ConfigPath := DataDirectory + '\config.json';
  if FileExists(ConfigPath) then
    Exit;
  Port := DefaultDashboardPort;
  OrthancUrl := DefaultOrthancUrl;
  OrthancUser := '';
  OrthancPassword := '';
  if OrthancPage.SelectedValueIndex = 1 then
  begin
    Port := StrToInt(Trim(ConfigPage.Values[0]));
    OrthancUrl := Trim(ConfigPage.Values[1]);
    OrthancUser := ConfigPage.Values[2];
    OrthancPassword := ConfigPage.Values[3];
  end;
  SetArrayLength(Lines, 7);
  Lines[0] := '{';
  Lines[1] := '  "PORT": ' + IntToStr(Port) + ',';
  Lines[2] := '  "ORTHANC_URL": ' + JsonString(OrthancUrl) + ',';
  Lines[3] := '  "ORTHANC_USER": ' + JsonString(OrthancUser) + ',';
  Lines[4] := '  "ORTHANC_PASSWORD": ' + JsonString(OrthancPassword) + ',';
  Lines[5] := '  "COMPUTE_MODE": "auto"';
  Lines[6] := '}';
  if not SaveStringsToUTF8FileWithoutBOM(ConfigPath + '.tmp', Lines, False) then
    RaiseException('Could not write the PACS Perde configuration.');
  if not RenameFile(ConfigPath + '.tmp', ConfigPath) then
  begin
    DeleteFile(ConfigPath + '.tmp');
    RaiseException('Could not save the PACS Perde configuration.');
  end;
end;

procedure InitializeWizard;
begin
  OrthancPage := CreateInputOptionPage(wpSelectDir, 'Orthanc connection',
    'Choose your Orthanc server', 'Select the Orthanc server PACS Perde should connect to.', True, False);
  OrthancPage.Add('Use Orthanc on this computer');
  OrthancPage.Add('Use a custom Orthanc server');
  OrthancPage.SelectedValueIndex := 0;

  ConfigPage := CreateInputQueryPage(OrthancPage.ID, 'PACS Perde configuration',
    'Dashboard and Orthanc connection',
    'Enter the local dashboard port and the REST API address of your existing Orthanc server.');
  ConfigPage.Add('Dashboard port', False);
  ConfigPage.Add('Orthanc URL', False);
  ConfigPage.Add('Orthanc username (optional)', False);
  ConfigPage.Add('Orthanc password (optional)', True);
  ConfigPage.Values[0] := IntToStr(DefaultDashboardPort);
  ConfigPage.Values[1] := DefaultOrthancUrl;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
var
  ConfigExists: Boolean;
begin
  Result := False;
  if (PageID <> OrthancPage.ID) and (PageID <> ConfigPage.ID) then
    Exit;
  ConfigExists := FileExists(GetDataDirectory + '\config.json');
  Result := ConfigExists or ((PageID = ConfigPage.ID) and (OrthancPage.SelectedValueIndex = 0));
end;

function NextButtonClick(PageID: Integer): Boolean;
var
  Port: Integer;
  Url: String;
begin
  Result := True;
  if PageID <> ConfigPage.ID then
    Exit;
  Port := StrToIntDef(Trim(ConfigPage.Values[0]), 0);
  Url := Lowercase(Trim(ConfigPage.Values[1]));
  if (Port < 1) or (Port > 65535) then
  begin
    MsgBox('Enter a dashboard port from 1 to 65535.', mbError, MB_OK);
    Result := False;
  end
  else if (Pos('http://', Url) <> 1) and (Pos('https://', Url) <> 1) then
  begin
    MsgBox('Enter the Orthanc REST URL beginning with http:// or https://.', mbError, MB_OK);
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  try
    DataDirectory := GetDataDirectory;
    CreateDataDirectory;
    ServiceWasRunning := StopServiceIfRunning;
  except
    Result := GetExceptionMessage;
  end;
end;

procedure SetServiceOption(Name, Value: String);
begin
  RunRequired(ExpandConstant('{app}\nssm.exe'), 'set "' + ServiceName + '" ' +
    Name + ' "' + Value + '"', 'Could not configure the PACS Perde service');
end;

procedure EnsureDataEnvironment;
var
  Key, Environment: String;
begin
  Key := 'SYSTEM\CurrentControlSet\Services\' + ServiceName + '\Parameters';
  Environment := '';
  RegQueryMultiStringValue(HKLM, Key, 'AppEnvironmentExtra', Environment);
  while Copy(Environment, Length(Environment), 1) = #0 do
    Delete(Environment, Length(Environment), 1);
  if Pos(#0 + 'PACS_DATA_DIR=', #0 + Uppercase(Environment)) = 0 then
  begin
    if Environment <> '' then
      Environment := Environment + #0;
    Environment := Environment + 'PACS_DATA_DIR=' + DataDirectory;
  end;
  if Pos(#0 + 'EASYOCR_MODULE_PATH=', #0 + Uppercase(Environment)) = 0 then
    Environment := Environment + #0 + 'EASYOCR_MODULE_PATH=' + DataDirectory + '\easyocr';
  if not RegWriteMultiStringValue(HKLM, Key, 'AppEnvironmentExtra', Environment) then
    RaiseException('Could not configure the PACS Perde service environment.');
end;

function SkipCudaSetup: Boolean;
var
  Index: Integer;
begin
  Result := True;
  for Index := 1 to ParamCount do
    if CompareText(ParamStr(Index), '/NOAUTOCUDA') = 0 then
      Exit;
  Result := False;
end;

procedure CudaSetupLog(const Line: String; const Error, FirstLine: Boolean);
begin
  Log(Line);
  if not Error and ((Pos('Downloading ', Line) = 1) or (Pos('Verifying ', Line) = 1)) then
    WizardForm.StatusLabel.Caption := Line;
end;

function PreferredBackend(CpuExe: String): String;
var
  Manifest, CudaExe, PreviousStatus: String;
  ExitCode: Integer;
begin
  Result := CpuExe;
  Manifest := ExpandConstant('{tmp}\pacs-perde-cuda.json');
  if SkipCudaSetup or not FileExists(Manifest) then
    Exit;
  PreviousStatus := WizardForm.StatusLabel.Caption;
  WizardForm.StatusLabel.Caption := 'Checking and preparing optional NVIDIA CUDA support...';
  try
    try
      if ExecAndLogOutput(CpuExe, '--provision-windows-cuda "' + Manifest + '" "' +
        ExpandConstant('{app}\cuda') + '" "' + DataDirectory + '"',
        ExpandConstant('{app}'), SW_SHOWNORMAL, ewWaitUntilTerminated, ExitCode, @CudaSetupLog) then
      begin
        CudaExe := ExpandConstant('{app}\cuda\v{#ReleaseVersion}\pacs_perde_backend.exe');
        if (ExitCode = 0) and FileExists(CudaExe) then
          Result := CudaExe
        else if ExitCode <> 2 then
          Log('Optional CUDA setup did not finish. PACS Perde will use the CPU backend.');
      end;
    except
      Log('Using the CPU backend. ' + GetExceptionMessage);
    end;
  finally
    WizardForm.StatusLabel.Caption := PreviousStatus;
  end;
end;

procedure CurStepChanged(Step: TSetupStep);
var
  ServiceExe, WrapperExe: String;
begin
  if Step <> ssPostInstall then
    Exit;
  WriteNewConfig;
  ServiceExe := PreferredBackend(ExpandConstant('{app}\cpu\v{#ReleaseVersion}\pacs_perde_backend.exe'));
  WrapperExe := ExpandConstant('{app}\nssm.exe');
  if not ExistingService then
  begin
    RunRequired(WrapperExe, 'install "' + ServiceName + '" "' + ServiceExe + '"',
      'Could not register the PACS Perde service');
    ServiceCreated := True;
    if DataDirectory <> ExpandConstant('{app}') then
      SetServiceOption('ObjectName', 'NT AUTHORITY\LocalService');
    SetServiceOption('Start', 'SERVICE_AUTO_START');
  end;
  EnsureDataEnvironment;
  SetServiceOption('Application', ServiceExe);
  SetServiceOption('AppDirectory', ExpandConstant('{app}'));
  SetServiceOption('AppStdout', DataDirectory + '\uvicorn.log');
  SetServiceOption('AppStderr', DataDirectory + '\uvicorn.log');
  SetServiceOption('AppRotateFiles', '1');
  SetServiceOption('AppRotateOnline', '1');
  SetServiceOption('AppRotateBytes', '10485760');
  if ExistingService then
    RunCommand(ExpandConstant('{sys}\netsh.exe'),
      'advfirewall firewall delete rule name="PACS-Perde Web Service"');
  if ServiceWasRunning or ServiceCreated then
    RunRequired(WrapperExe, 'start "' + ServiceName + '"', 'Could not start the PACS Perde service');
  ServiceConfigured := True;
end;

procedure DeinitializeSetup;
begin
  if not ServiceConfigured and ServiceCreated then
    RunCommand(ExpandConstant('{sys}\sc.exe'), 'delete "' + ServiceName + '"')
  else if not ServiceConfigured and ServiceWasRunning then
    RunCommand(ExpandConstant('{sys}\sc.exe'), 'start "' + ServiceName + '"');
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step <> usUninstall then
    Exit;
  StopServiceIfRunning;
  if ExistingService then
    RunRequired(ExpandConstant('{sys}\sc.exe'), 'delete "' + ServiceName + '"',
      'Could not remove the PACS Perde service');
  RunCommand(ExpandConstant('{sys}\netsh.exe'),
    'advfirewall firewall delete rule name="PACS-Perde Web Service"');
end;
