; 使用 build_installer.py 传入当前版本与待安装文件路径。
#ifndef AppVersion
  #error "Run build_installer.py to supply the application version."
#endif
#ifndef SourceExe
  #error "SourceExe is required."
#endif
#ifndef ProjectDir
  #error "ProjectDir is required."
#endif
#ifndef PayloadDir
  #error "PayloadDir is required."
#endif

#ifndef InstallerAppId
  #define InstallerAppId "{{84CD9AB9-343A-4794-99F2-2F035F9314EA}"
#endif
#ifndef InstallerName
  #define InstallerName "视频采集器"
#endif
#ifndef InstallerOutputDir
  #define InstallerOutputDir ProjectDir + "\dist"
#endif
#ifndef InstallerOutputName
  #define InstallerOutputName "VideoCollector-Setup-v" + AppVersion
#endif
#define AppName InstallerName
#define AppExeName "VideoCollector.exe"

[Setup]
; AppId 固定，后续版本安装到同一位置并保留用户设置。
AppId={#InstallerAppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} v{#AppVersion}
AppPublisher=汀鹭鸿
#ifdef ValidationBuild
DefaultDirName={#ValidationInstallDir}
#else
DefaultDirName={localappdata}\Programs\VideoCollector
#endif
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
DisableDirPage=no
DisableProgramGroupPage=yes
DisableWelcomePage=no
#ifdef ValidationBuild
UsePreviousAppDir=no
#else
UsePreviousAppDir=yes
#endif
UsePreviousTasks=yes
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#AppExeName}
SetupIconFile={#ProjectDir}\assets\video-collector.ico
WizardStyle=modern
LicenseFile={#PayloadDir}\安装协议.txt
InfoBeforeFile={#PayloadDir}\使用说明.txt
OutputDir={#InstallerOutputDir}
OutputBaseFilename={#InstallerOutputName}
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersion}
VersionInfoDescription={#AppName}安装程序
Compression=lzma2/fast
SolidCompression=yes
#ifdef ValidationBuild
CloseApplications=no
#else
CloseApplications=yes
#endif
CloseApplicationsFilter=VideoCollector.exe
RestartApplications=no
Uninstallable=yes

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Messages]
WizardLicense=非商业使用许可与免责声明
LicenseLabel=请阅读本软件的使用范围及免责声明。
LicenseLabel3=本软件及获取的视频仅供个人学习、研究，禁止商用。请重点阅读责任限制、第三方许可及历史许可条款。
LicenseAccepted=我已阅读并同意上述许可及免责声明(&A)
LicenseNotAccepted=我不同意(&D)

#ifndef ValidationBuild
[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: unchecked
#endif

[Files]
; 只打包发行文件；用户的设置、Cookie、更新与下载内容由应用自行管理。
Source: "{#SourceExe}"; DestDir: "{app}"; DestName: "{#AppExeName}"; Flags: ignoreversion
#ifdef RuntimeDir
Source: "{#RuntimeDir}\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif
Source: "{#PayloadDir}\LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\使用说明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\免责声明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\安装协议.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\第三方许可说明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs

#ifndef ValidationBuild
[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; AppUserModelID: "VideoCollector.Desktop"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon; AppUserModelID: "VideoCollector.Desktop"

[Run]
Filename: "{app}\{#AppExeName}"; Description: "启动{#AppName}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent
#endif

; 不递归删除安装目录，卸载仅移除上面登记的程序文件和快捷方式。

#if Defined(RuntimeDir) && (AppVersion == "1.3.1" || AppVersion == "1.3.2" || AppVersion == "1.3.3" || AppVersion == "1.3.4" || AppVersion == "1.3.5" || AppVersion == "1.4.0")
[Code]
function RuntimeAttributes(FileName: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';

procedure RemoveRetiredRuntimeFile(const RelativeName, ExpectedHash: String);
var
  AppDir, FileName, Component: String;
  Attributes: LongWord;
begin
  AppDir := ExpandConstant('{app}');
  FileName := AddBackslash(AppDir) + '_internal\' + RelativeName;
  Component := FileName;
  { Inspect each component through the install directory without following links. }
  while Length(Component) >= Length(AppDir) do
  begin
    Attributes := RuntimeAttributes(Component);
    if (Attributes = $FFFFFFFF) or ((Attributes and $400) <> 0) then
      Exit;
    if Length(Component) = Length(AppDir) then
      Break;
    Component := ExtractFileDir(Component);
  end;
  try
    if CompareText(GetSHA256OfFile(FileName), ExpectedHash) <> 0 then
      Exit;
    if DeleteFile(FileName) then
      Log('Removed retired v1.3.0 runtime file: ' + RelativeName)
    else
      Log('Could not remove retired v1.3.0 runtime file: ' + RelativeName);
  except
    Log('Could not verify retired v1.3.0 runtime file: ' + RelativeName);
  end;
end;

#define RetiredRuntimeFile(str Name, str Hash) FileExists(RuntimeDir + "\" + Name) ? "" : "  RemoveRetiredRuntimeFile('" + Name + "', '" + Hash + "');"
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep <> ssPostInstall then
    Exit;
  #include "retired_runtime_130.iss"
end;
#endif
