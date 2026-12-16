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
  #define DisplayName "{cm:CollectorDisplayName}"
#else
  #define DisplayName InstallerName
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
AppName={#DisplayName}
AppVersion={#AppVersion}
AppVerName={#DisplayName} v{#AppVersion}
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
UninstallDisplayName={#DisplayName}
UninstallDisplayIcon={app}\{#AppExeName}
SetupIconFile={#ProjectDir}\assets\video-collector.ico
WizardStyle=modern
ShowLanguageDialog=yes
LanguageDetectionMethod=uilanguage
UsePreviousLanguage=yes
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
Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"; LicenseFile: "{#PayloadDir}\documents\zh-CN\agreement.txt"; InfoBeforeFile: "{#PayloadDir}\documents\zh-CN\guide.txt"
Name: "chinesetrad"; MessagesFile: "compiler:Languages\ChineseTraditional.isl"; LicenseFile: "{#PayloadDir}\documents\zh-TW\agreement.txt"; InfoBeforeFile: "{#PayloadDir}\documents\zh-TW\guide.txt"
Name: "english"; MessagesFile: "compiler:Default.isl"; LicenseFile: "{#PayloadDir}\documents\en\agreement.txt"; InfoBeforeFile: "{#PayloadDir}\documents\en\guide.txt"

[Messages]
chinesesimp.WizardLicense=使用许可与隐私说明
chinesesimp.LicenseLabel=请阅读使用范围、免责声明和隐私说明。
chinesesimp.LicenseLabel3=软件与所得视频禁止商用。个人可依许可非商业分发软件，修改版须标注修改并保留许可。
chinesesimp.LicenseAccepted=我已阅读并同意许可协议(&A)
chinesesimp.LicenseNotAccepted=我不同意(&D)
chinesetrad.WizardLicense=使用授權與隱私權說明
chinesetrad.LicenseLabel=請閱讀使用範圍、免責聲明和隱私權說明。
chinesetrad.LicenseLabel3=軟體及取得的影片禁止商用。個人可依授權非商業散布軟體，修改版須註明修改內容並保留授權。
chinesetrad.LicenseAccepted=我已閱讀並同意授權條款(&A)
chinesetrad.LicenseNotAccepted=我不同意(&D)
english.WizardLicense=License and privacy notice
english.LicenseLabel=Read the terms, disclaimer and privacy notice.
english.LicenseLabel3=No commercial use of the app or videos. Individuals may share the app free of charge under the license. Retain notices and identify changes.
english.LicenseAccepted=I &accept the license agreement
english.LicenseNotAccepted=I &do not accept

[CustomMessages]
chinesesimp.CollectorDisplayName=视频采集器
chinesetrad.CollectorDisplayName=影片擷取器
english.CollectorDisplayName=VideoCollector
chinesesimp.ViewOriginal=查看简体中文原文
chinesetrad.ViewOriginal=檢視簡體中文原文
english.ViewOriginal=View original in Simplified Chinese
chinesesimp.CloseOriginal=关闭
chinesetrad.CloseOriginal=關閉
english.CloseOriginal=Close
chinesesimp.LaunchApp=启动 VideoCollector
chinesetrad.LaunchApp=啟動 VideoCollector
english.LaunchApp=Launch VideoCollector

#ifndef ValidationBuild
[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
#endif

[Files]
Source: "{#PayloadDir}\documents\zh-CN\agreement.txt"; DestName: "vc-original.txt"; Flags: dontcopy
Source: "{#PayloadDir}\documents\*"; DestDir: "{app}\documents"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\隐私说明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\documents\zh-CN\language.txt"; DestDir: "{app}"; DestName: "ui-language.txt"; Languages: chinesesimp; Flags: ignoreversion
Source: "{#PayloadDir}\documents\zh-TW\language.txt"; DestDir: "{app}"; DestName: "ui-language.txt"; Languages: chinesetrad; Flags: ignoreversion
Source: "{#PayloadDir}\documents\en\language.txt"; DestDir: "{app}"; DestName: "ui-language.txt"; Languages: english; Flags: ignoreversion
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
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchApp}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent
#endif

; 不递归删除安装目录，卸载仅移除上面登记的程序文件和快捷方式。

[Code]
procedure ViewOriginal(Sender: TObject);
var
  Original: TSetupForm;
  Memo: TNewMemo;
  CloseButton: TNewButton;
begin
  if not FileExists(ExpandConstant('{tmp}\vc-original.txt')) then
    ExtractTemporaryFile('vc-original.txt');
  Original := CreateCustomForm(WizardForm.ClientWidth, WizardForm.ClientHeight, False, True);
  try
    Original.Caption := CustomMessage('ViewOriginal');
    Original.ClientWidth := WizardForm.ClientWidth;
    Original.ClientHeight := WizardForm.ClientHeight;
    Original.Position := poScreenCenter;
    CloseButton := TNewButton.Create(Original);
    CloseButton.Parent := Original;
    CloseButton.Caption := CustomMessage('CloseOriginal');
    CloseButton.SetBounds(Original.ClientWidth - ScaleX(105), Original.ClientHeight - ScaleY(38),
                          ScaleX(92), ScaleY(26));
    CloseButton.ModalResult := mrOK;
    CloseButton.Cancel := True;
    CloseButton.Default := True;
    Memo := TNewMemo.Create(Original);
    Memo.Parent := Original;
    Memo.ReadOnly := True;
    Memo.ScrollBars := ssVertical;
    Memo.WordWrap := True;
    Memo.SetBounds(ScaleX(12), ScaleY(12), Original.ClientWidth - ScaleX(24),
                   CloseButton.Top - ScaleY(22));
    Memo.Lines.LoadFromFile(ExpandConstant('{tmp}\vc-original.txt'));
    Original.ShowModal;
  finally
    Original.Free;
  end;
end;

procedure InitializeWizard;
var
  OriginalButton: TNewButton;
begin
  if ActiveLanguage <> 'chinesesimp' then
  begin
    OriginalButton := TNewButton.Create(WizardForm);
    OriginalButton.Parent := WizardForm.LicenseMemo.Parent;
    OriginalButton.Caption := CustomMessage('ViewOriginal');
    with WizardForm.LicenseMemo do
    begin
      Height := Height - ScaleY(33);
      OriginalButton.SetBounds(Left, Top + Height + ScaleY(3), Width, ScaleY(26));
    end;
    OriginalButton.OnClick := @ViewOriginal;
  end;
end;

#if Defined(RuntimeDir) && (AppVersion == "1.3.1" || AppVersion == "1.3.2" || AppVersion == "1.3.3" || AppVersion == "1.3.4" || AppVersion == "1.3.5" || AppVersion == "1.4.0" || AppVersion == "1.4.1" || AppVersion == "1.4.2" || AppVersion == "1.4.3")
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
