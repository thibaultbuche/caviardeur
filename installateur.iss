; Installateur Windows (Inno Setup 6) — compiler après « pyinstaller caviardeur.spec »
; Installation par utilisateur (sans droits administrateur), hors ligne, désinstallable.
[Setup]
AppName=Caviardeur
AppVersion=1.0
AppPublisher=Caviardeur
DefaultDirName={autopf}\Caviardeur
DefaultGroupName=Caviardeur
PrivilegesRequired=lowest
OutputDir=installateur
OutputBaseFilename=Installer-Caviardeur
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=Caviardeur
WizardStyle=modern

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "icone"; Description: "Créer un raccourci sur le Bureau"

[Files]
Source: "dist\Caviardeur\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Caviardeur"; Filename: "{app}\Caviardeur.exe"
Name: "{autodesktop}\Caviardeur"; Filename: "{app}\Caviardeur.exe"; Tasks: icone

[Run]
Filename: "{app}\Caviardeur.exe"; Description: "Lancer Caviardeur"; Flags: nowait postinstall skipifsilent
