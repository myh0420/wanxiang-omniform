; 万象 OmniForm Windows 安装器（Inno Setup 6/7）
; 构建：python scripts\build_installer.py
; 默认按用户安装到 %LOCALAPPDATA%\Programs\OmniForm，不要求管理员权限。

#ifndef MyAppVersion
  #define MyAppVersion "1.3.0"
#endif

#define MyAppName "万象 OmniForm"
#define MyAppExeName "OmniForm.exe"
#define MyAppId "{{138809B5-3849-439E-83B9-3BD1216C135F}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=万象 OmniForm contributors
DefaultDirName={localappdata}\Programs\OmniForm
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=OmniForm-Setup-{#MyAppVersion}
SetupIconFile=..\src\resources\brand\logo.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
DirExistsWarning=no
UsePreviousAppDir=yes
AllowNoIcons=yes
DisableWelcomePage=no
LicenseFile=..\LICENSE

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
Source: "..\dist\OmniForm\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{#MyAppName} 命令行"; Filename: "{app}\OmniForm-cli.exe"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.omniform-locks"
Type: dirifempty; Name: "{app}"
