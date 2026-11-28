; Kairokee installer for Windows 10/11 (Inno Setup 6). Built by tools/build_windows_app.ps1:
;   ISCC /DStage=<prepared app folder> /DVersion=<app version> /DOut=<output folder> windows\Kairokee.iss
; Installs for the current user only (no administrator password), into %LOCALAPPDATA%\Programs\Kairokee.
; Songs, models and the PyTorch downloaded on first start live in %LOCALAPPDATA%\Kairokee (shared with the
; folder version); uninstalling removes only the parts the app downloaded for itself, never the songs.

#ifndef Version
  #define Version "0"
#endif

[Setup]
AppId={{6525A962-58B7-4AEC-913F-A3D53B6B6BBF}
AppName=Kairokee
AppVersion={#Version}
AppVerName=Kairokee {#Version}
AppPublisher=Mido
DefaultDirName={localappdata}\Programs\Kairokee
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#Out}
OutputBaseFilename=Kairokee-Setup-{#Version}
SetupIconFile={#Stage}\app\static\icon.ico
UninstallDisplayIcon={app}\python\Kairokee.exe
UninstallDisplayName=Kairokee
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: desktopicon; Description: "Put a Kairokee icon on the desktop"

[InstallDelete]
; a new version replaces the program parts completely (songs and downloads are elsewhere)
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\setup"
Type: filesandordirs; Name: "{app}\tools"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Kairokee"; Filename: "{app}\python\Kairokee.exe"; Parameters: """{app}\app\desktop_app.py"""; WorkingDir: "{app}"; IconFilename: "{app}\app\static\icon.ico"; AppUserModelID: "Kairokee.App"; Comment: "Karaoke from any song"
Name: "{userdesktop}\Kairokee"; Filename: "{app}\python\Kairokee.exe"; Parameters: """{app}\app\desktop_app.py"""; WorkingDir: "{app}"; IconFilename: "{app}\app\static\icon.ico"; AppUserModelID: "Kairokee.App"; Comment: "Karaoke from any song"; Tasks: desktopicon

[Run]
Filename: "{app}\python\Kairokee.exe"; Parameters: """{app}\app\desktop_app.py"""; WorkingDir: "{app}"; Description: "Open Kairokee"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
; what the app downloaded for this PC (PyTorch: up to 3 GB) - not the songs or the AI models
Type: filesandordirs; Name: "{localappdata}\Kairokee\app-packages"
Type: filesandordirs; Name: "{localappdata}\Kairokee\app-updates"
Type: filesandordirs; Name: "{localappdata}\Kairokee\window"
Type: files; Name: "{localappdata}\Kairokee\app-state.json"
