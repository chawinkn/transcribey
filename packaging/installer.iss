; iscc /DAppVersion=<version> packaging\installer.iss, after PyInstaller
#ifndef Packing
  #define Packing "lzma2"
#endif

[Setup]
AppId={{0EB486F8-E4FD-4EEA-A91F-37C37AAC4C35}
AppName=Transcribey
AppVersion={#AppVersion}
AppPublisher=chawinkn
DefaultDirName={autopf}\Transcribey
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
AppMutex=Transcribey
DisableProgramGroupPage=yes
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\Transcribey.exe
Compression={#Packing}
SolidCompression=yes
WizardStyle=modern
OutputDir=..\dist
OutputBaseFilename=Transcribey-{#AppVersion}-windows-x64-setup

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Transcribey\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Transcribey"; Filename: "{app}\Transcribey.exe"
Name: "{autodesktop}\Transcribey"; Filename: "{app}\Transcribey.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Transcribey.exe"; Description: "{cm:LaunchProgram,Transcribey}"; Flags: nowait postinstall skipifsilent
