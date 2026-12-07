; Inno Setup script of the Wirefly desktop app for Windows (x64).
;   iscc /DMyAppVersion=0.5.0 /DSourceDir=..\..\dist\Wirefly desktop\windows\wirefly.iss
; Output: dist\Wirefly-Setup-x64.exe. A per-user install: no administrator rights needed.

#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\Wirefly"
#endif

[Setup]
AppId={{6C1E0B4A-3F59-4E8B-9D2A-B1E7C0D5A8F3}
AppName=Wirefly
AppVersion={#MyAppVersion}
AppVerName=Wirefly {#MyAppVersion}
AppPublisher=Wirefly
AppPublisherURL=https://wirefly-dev.github.io/wirefly/
AppSupportURL=https://github.com/wirefly-dev/wirefly/issues
DefaultDirName={localappdata}\Programs\Wirefly
DefaultGroupName=Wirefly
DisableProgramGroupPage=yes
; Wirefly was BlueNode until 0.6 (same AppId): an upgrade stays in BlueNode's folder, but its shortcuts are
; Wirefly's, not in a "BlueNode" Start menu folder (removed below with the other files of BlueNode)
UsePreviousGroup=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=Wirefly-Setup-x64
SetupIconFile=wirefly.ico
UninstallDisplayIcon={app}\Wirefly.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; an upgrade while Wirefly runs: ask to close it (the app holds this mutex), never half-replace the folder;
; BlueNodeDesktop is the mutex of BlueNode, its name until 0.6
AppMutex=WireflyDesktop,BlueNodeDesktop
CloseApplications=yes
RestartApplications=no
LicenseFile=..\..\LICENSE

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; what BlueNode (Wirefly's name until 0.6) installed and an upgrade would leave behind, starting the old app
Type: files; Name: "{app}\BlueNode.exe"
Type: filesandordirs; Name: "{userprograms}\BlueNode"
Type: files; Name: "{autodesktop}\BlueNode.lnk"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Wirefly"; Filename: "{app}\Wirefly.exe"
Name: "{group}\Uninstall Wirefly"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Wirefly"; Filename: "{app}\Wirefly.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Wirefly.exe"; Description: "{cm:LaunchProgram,Wirefly}"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2Key = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function HasWebView2(): Boolean;
var
  Version: String;
begin
  Result :=
    (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version)
      and (Version <> '') and (Version <> '0.0.0.0'))
    or (RegQueryStringValue(HKLM, WebView2Key, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0'))
    or (RegQueryStringValue(HKCU, WebView2Key, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0'));
end;

function InitializeSetup(): Boolean;
var
  Code: Integer;
begin
  Result := True;
  if not HasWebView2() then
  begin
    if WizardSilent() then
      Log('WebView2 runtime not found: Wirefly needs it to show its window')
    else if MsgBox('Wirefly needs the Microsoft Edge WebView2 Runtime, which this computer does not seem to have.' + #13#10#13#10 +
                   'Open its download page now? You can install Wirefly anyway and add WebView2 afterwards.',
                   mbConfirmation, MB_YESNO) = IDYES then
      ShellExec('open', 'https://go.microsoft.com/fwlink/p/?LinkId=2124703', '', '', SW_SHOWNORMAL, ewNoWait, Code);
  end;
end;
