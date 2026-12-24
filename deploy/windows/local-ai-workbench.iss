; 本地 AI 工作台 · Windows 安装器（Inno Setup 6）
;
; 编译：
;   powershell -File scripts\build_release.ps1 -NoZip
;   ISCC.exe /DMyAppVersion=0.20.7.0 deploy\windows\local-ai-workbench.iss
;
; 产物：dist\LocalAIWorkbench-<版本>-setup.exe
; 安装到当前用户目录，不需要管理员；卸载不会碰用户自己的模型和工作台外面的文件。

#ifndef MyAppVersion
  #define MyAppVersion "0.0.0.0"
#endif

#define MyAppName "本地 AI 工作台"
#define MyAppPublisher "shishuihanbei"
#define MyAppURL "https://github.com/shishuihanbei/local-ai-workbench"
#define MyAppExeName "start.bat"

; T22：payload 目录支持覆盖。默认仍是仓库 dist\payload（标准构建口径）；
; 用 build_release.ps1 -OutDir 把 payload 打到别处时，必须同时传 /DPayloadDir=<该目录>，
; 否则编译出来的 setup.exe 会静默打进 dist\payload 里的旧内容，和绿色 zip 不一致。
#ifndef PayloadDir
  #define PayloadDir "..\..\dist\payload"
#endif

[Setup]
AppId={{8E7A1C62-4D2B-4F1E-9E33-5B1F0C7A9D41}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/tags
DefaultDirName={localappdata}\Local AI Workbench
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; 装到用户目录，全程不需要管理员
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\..\dist
OutputBaseFilename=LocalAIWorkbench-{#MyAppVersion}-setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName}
LicenseFile=..\..\LICENSE
; 运行中的服务会锁 DLL，装之前先让用户关掉
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinese"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面图标"; GroupDescription: "快捷方式："; Flags: checkedonce
Name: "autostart"; Description: "开机自动启动工作台"; GroupDescription: "启动项："; Flags: unchecked

[Files]
; payload 由 scripts\build_release.ps1 生成
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
    ValueName: "LocalAIWorkbench"; ValueData: """{app}\{#MyAppExeName}"""; \
    Flags: uninsdeletevalue; Tasks: autostart

[Run]
; 首次安装后直接启动：start.ps1 会建虚拟环境、装依赖、拉起服务并打开浏览器
Filename: "powershell.exe"; \
    Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\start.ps1"""; \
    WorkingDir: "{app}"; Description: "立即启动 {#MyAppName}"; \
    Flags: postinstall nowait shellexec skipifsilent

[UninstallRun]
; 先停服务，别让 python.exe 占着文件
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\stop.ps1"""; \
    RunOnceId: "StopService"; Flags: runhidden

[UninstallDelete]
; 虚拟环境、pip 缓存、日志这些纯运行期垃圾，卸载时一并清掉（否则会留几百 MB）；
; 对话库 data\workbench.db、用户的 models\ 与 downloads\ 一律保留，卸载不碰用户数据
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\data\cache"
Type: filesandordirs; Name: "{app}\data\logs"
Type: filesandordirs; Name: "{app}\__pycache__"
; T6 实测：首次启动生成的桌面入口和“只建一次”标记若不清理，卸载后会留下指向已删 open.ps1 的失效图标
Type: files; Name: "{userdesktop}\AI 工作台.wbapp"
Type: files; Name: "{userdesktop}\AI 工作台.url"
Type: files; Name: "{app}\data\.desktop_shortcuts"
; T22 实测：上面只清了首次启动建的自定义入口，安装器自己在 [Icons] 建的 .lnk 只靠卸载记录回收；
; 一旦覆盖安装留下旧卸载记录（例如用户手工删过安装目录），卸载器就不认识这条图标，
; 卸载后桌面会留下指向已删 start.bat 的失效快捷方式。这里显式声明本程序创建的三条图标，
; 只删自己的固定名字，不加通配符，不碰用户自定义快捷方式
Type: files; Name: "{userdesktop}\{#MyAppName}.lnk"
Type: files; Name: "{group}\{#MyAppName}.lnk"
Type: files; Name: "{group}\卸载 {#MyAppName}.lnk"

[Code]
function InitializeSetup(): Boolean;
var
  ResultCode: Integer;
begin
  Result := True;
  // 只提示，不拦：没有 Python 时 start.ps1 会给出同样的说明
  if not Exec('cmd.exe', '/c where python >nul 2>nul', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    MsgBox('没检测到 Python。安装完成后请先装 Python 3.10–3.13（勾选 Add to PATH），再运行工作台。', mbInformation, MB_OK);
  end
  else if ResultCode <> 0 then
    MsgBox('没检测到 Python。安装完成后请先装 Python 3.10–3.13（勾选 Add to PATH），再运行工作台。', mbInformation, MB_OK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  // 卸载时撤掉首次启动注册的 .wbapp 文件类型；用户数据（workbench.db/models/downloads）不动
  if CurUninstallStep = usPostUninstall then
  begin
    Exec('reg.exe', 'delete "HKCU\Software\Classes\AIWorkbench.App" /f', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Exec('reg.exe', 'delete "HKCU\Software\Classes\.wbapp" /f', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;
end;
