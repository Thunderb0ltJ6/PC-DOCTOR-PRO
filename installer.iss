; Inno Setup script for PC Doctor Pro 2.0 - compile with:  iscc installer.iss   (after build_exe.bat created dist\PCDoctorPro.exe)
[Setup]
; Fixed AppId: installing 2.0 over 1.0 upgrades it in place and keeps settings, history and reports (they live in %LOCALAPPDATA%, not in the program folder).
AppId={{8F3D2C1B-5A47-4E9C-9B6D-2A7C1E5F4D30}
AppName=PC Doctor Pro
AppVersion=2.1.0
AppPublisher=PC Doctor Pro
DefaultDirName={autopf}\PC Doctor Pro
DefaultGroupName=PC Doctor Pro
UsePreviousAppDir=yes
OutputDir=installer
OutputBaseFilename=PCDoctorPro-Setup-2.1.0
SetupIconFile=assets\pcdoctor.ico
UninstallDisplayIcon={app}\PCDoctorPro.exe
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Files]
Source: "dist\PCDoctorPro.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "README.md"; DestDir: "{app}"; Flags: isreadme
Source: "docs\USER_GUIDE.md"; DestDir: "{app}\docs"; Flags: ignoreversion

[Icons]
Name: "{group}\PC Doctor Pro"; Filename: "{app}\PCDoctorPro.exe"; IconFilename: "{app}\PCDoctorPro.exe"
Name: "{group}\PC Doctor Pro User Guide"; Filename: "{app}\docs\USER_GUIDE.md"
Name: "{group}\Uninstall PC Doctor Pro"; Filename: "{uninstallexe}"
Name: "{autodesktop}\PC Doctor Pro"; Filename: "{app}\PCDoctorPro.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[Run]
Filename: "{app}\PCDoctorPro.exe"; Description: "Start PC Doctor Pro"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; remove the optional scheduled scan task created by the app
Filename: "schtasks.exe"; Parameters: "/Delete /TN ""PCDoctorPro Scheduled Scan"" /F"; Flags: runhidden; RunOnceId: "RemoveScan"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    { remove the 'start with Windows' entry the app may have created }
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'PCDoctorPro');
    DataDir := ExpandConstant('{localappdata}\PCDoctorPro');
    if DirExists(DataDir) then
      { default answer is NO: reports, history and settings are kept unless the user explicitly agrees. Backups are never touched. }
      if MsgBox('Do you also want to delete your PC Doctor Pro settings, scan history and reports?' + #13#10 + #13#10 +
                'Choose No to keep them (recommended). Your backups are never deleted.',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
