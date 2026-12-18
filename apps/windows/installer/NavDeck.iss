; NavDeck for Windows: a per-user installer (Inno Setup 6). Design: docs/install.md.
; Built by apps/windows/package.ps1, which stages the files and passes:
;   /DAppVersion=1.0.0  /DAppVersionInfo=1.0.0+1a2b3c4d5e  /DStageDir=<stage>  /DOutputDir=<dist>
;   /DRepoUrl=https://github.com/<owner>/<repo>   (publisher + support links; a fork links to itself)
;
; J15, the app's own update: NavDeck downloads this installer and runs it as
;   NavDeck-Setup-x.y.z.exe /SILENT /SUPPRESSMSGBOXES /NORESTART /NAVDECKUPDATE=1
; after it has quit itself (CloseApplications closes anything left from {app}). /SILENT shows
; only a progress window; the tasks of the last install are kept (UsePreviousTasks), and
; /NAVDECKUPDATE=1 starts NavDeck again at the end (the "Start NavDeck now" box is skipped in a
; silent run).
;
; Per user, no admin: {autopf} is %LOCALAPPDATA%\Programs. User data (%APPDATA%\NavDeck,
; %LOCALAPPDATA%\NavDeck) is never written or removed here.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppVersionInfo
  #define AppVersionInfo AppVersion
#endif
#ifndef StageDir
  #define StageDir "..\..\..\dist\stage\NavDeck"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\..\dist"
#endif
#ifndef RepoUrl
  ; the repo's REPOSITORY file (owner/name) is the one place the repository is written down
  #define RepoFile FileOpen(AddBackslash(SourcePath) + "..\..\..\REPOSITORY")
  #define RepoUrl "https://github.com/" + Trim(FileRead(RepoFile))
  #expr FileClose(RepoFile)
  #undef RepoFile
#endif

[Setup]
; never change the AppId: upgrades find the existing install (and its Apps & features entry) by it
#ifdef TestBuild
; test builds (docs/install.md, "Testing the installer") never share the real AppId
AppId={{2C79C133-8EE6-4129-B3C5-56C13EFCF35C}
#else
AppId={{6A7AC584-53A1-4E34-9F3C-A39F2CBCBF03}
#endif
AppName=NavDeck
AppVersion={#AppVersion}
AppVerName=NavDeck {#AppVersion}
VersionInfoVersion={#AppVersion}
VersionInfoProductTextVersion={#AppVersionInfo}
AppPublisher=NavDeck
AppPublisherURL={#RepoUrl}
AppSupportURL={#RepoUrl}/issues
AppUpdatesURL={#RepoUrl}/releases/latest
DefaultDirName={autopf}\NavDeck
DefaultGroupName=NavDeck
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
WizardStyle=modern
SetupIconFile=..\src\NavDeck.App\Assets\NavDeck.ico
UninstallDisplayIcon={app}\NavDeck.exe
UninstallDisplayName=NavDeck
OutputDir={#OutputDir}
OutputBaseFilename=NavDeck-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
; close a running NavDeck from this folder (Restart Manager, by path: a dev copy elsewhere
; keeps running). The app ignores ENDSESSION_CLOSEAPP for "deck off at shutdown".
CloseApplications=force
RestartApplications=no
UsePreviousTasks=yes
; J14: speak the Windows display language (Dutch when Windows is Dutch, else English, the first
; [Languages] entry); ask only when Windows shows neither
LanguageDetectionMethod=uilanguage
ShowLanguageDialog=auto

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "nl"; MessagesFile: "compiler:Languages\Dutch.isl"

[CustomMessages]
en.AutostartTask=Start NavDeck with Windows (in the tray)
nl.AutostartTask=NavDeck starten met Windows (in het systeemvak)
en.LaunchNow=Start NavDeck now
nl.LaunchNow=NavDeck nu starten
; J4: adb (Google's SDK Platform-Tools) can't be bundled (its licence forbids redistribution),
; so the installer offers to fetch it with winget, with consent: a checked task, shown only when
; adb isn't found and winget is there. docs/install.md, "adb".
en.AdbGroup=Android connection tools weren't found on this PC. NavDeck needs them to talk to your decks.
nl.AdbGroup=Android-verbindingstools zijn niet gevonden op deze pc. NavDeck heeft ze nodig om met je decks te praten.
en.AdbTask=Install Android connection tools with winget. They're Google's SDK Platform-Tools; installing them means you accept Google's licence terms.
nl.AdbTask=Android-verbindingstools installeren met winget. Het zijn Google's SDK Platform-Tools; door ze te installeren ga je akkoord met de licentievoorwaarden van Google.
en.AdbInstalling=Installing Android connection tools with winget...
nl.AdbInstalling=Android-verbindingstools installeren met winget...
en.AdbMissing=Android connection tools aren't installed yet. NavDeck needs them to reach your decks. Download "SDK Platform-Tools for Windows" from Google:
nl.AdbMissing=Android-verbindingstools zijn nog niet geinstalleerd. NavDeck heeft ze nodig om je decks te bereiken. Download "SDK Platform-Tools for Windows" van Google:
en.AdbMissingWinget=Android connection tools aren't installed. Install them later with "winget install Google.PlatformTools", or download "SDK Platform-Tools for Windows" from Google:
nl.AdbMissingWinget=Android-verbindingstools zijn niet geinstalleerd. Installeer ze later met "winget install Google.PlatformTools", of download "SDK Platform-Tools for Windows" van Google:

[Tasks]
Name: "autostart"; Description: "{cm:AutostartTask}"
Name: "installadb"; Description: "{cm:AdbTask}"; GroupDescription: "{cm:AdbGroup}"; Check: OfferAdb

[InstallDelete]
; an upgrade replaces the code folders whole, so files a new version dropped don't linger
Type: filesandordirs; Name: "{app}\bridge"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\deck"
Type: filesandordirs; Name: "{app}\deck-app"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\NavDeck"; Filename: "{app}\NavDeck.exe"; WorkingDir: "{app}"

[Registry]
; the same value the app's Settings switch writes (apps/windows/src/NavDeck.Core/Autostart.cs)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "NavDeck"; ValueData: """{app}\NavDeck.exe"" --tray"; Tasks: autostart

[Run]
; J4, only when the box is ticked (and, in a silent install, only with an explicit /TASKS=installadb).
; Per user, no admin: winget puts the portable package under %LOCALAPPDATA%\Microsoft\WinGet, where
; NavDeck looks for adb (bridge/adbfind.py). NavDeck starts after this, so it finds adb at once.
Filename: "{code:WingetExe}"; Parameters: "install --id Google.PlatformTools --exact --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity"; StatusMsg: "{cm:AdbInstalling}"; Flags: waituntilterminated; Tasks: installadb; Check: RunAdbInstall
Filename: "{app}\NavDeck.exe"; Description: "{cm:LaunchNow}"; Flags: nowait postinstall skipifsilent
; J15: an update the app started (/NAVDECKUPDATE=1) brings NavDeck back by itself
Filename: "{app}\NavDeck.exe"; Flags: nowait; Check: IsAppUpdate

[UninstallDelete]
; Python writes __pycache__ next to the code; user data lives elsewhere and stays
Type: filesandordirs; Name: "{app}\bridge"
Type: filesandordirs; Name: "{app}\python"

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

function AdbOnPath(): Boolean;
var
  Path, Dir: String;
  P: Integer;
begin
  Result := False;
  Path := GetEnv('PATH') + ';';
  while (not Result) and (Length(Path) > 0) do
  begin
    P := Pos(';', Path);
    Dir := Trim(Copy(Path, 1, P - 1));
    Delete(Path, 1, P);
    if (Dir <> '') and FileExists(AddBackslash(Dir) + 'adb.exe') then
      Result := True;
  end;
end;

function AdbFound(): Boolean;
var
  FindRec: TFindRec;
  Pkgs: String;
begin
#ifdef TestAdbMissing
  { test builds only (docs/install.md, "Testing the installer"): pretend adb is missing until
    the stub winget has run }
  Result := FileExists(ExpandConstant('{#TestAdbMissing}'));
  Exit;
#endif
  Result := AdbOnPath()
    or ((GetEnv('ANDROID_HOME') <> '') and FileExists(AddBackslash(GetEnv('ANDROID_HOME')) + 'platform-tools\adb.exe'))
    or ((GetEnv('ANDROID_SDK_ROOT') <> '') and FileExists(AddBackslash(GetEnv('ANDROID_SDK_ROOT')) + 'platform-tools\adb.exe'))
    or FileExists(ExpandConstant('{localappdata}\Android\Sdk\platform-tools\adb.exe'));
  if Result then Exit;
  Pkgs := ExpandConstant('{localappdata}\Microsoft\WinGet\Packages\');
  if FindFirst(Pkgs + 'Google.PlatformTools_*', FindRec) then
  try
    repeat
      if FileExists(Pkgs + FindRec.Name + '\platform-tools\adb.exe') then
        Result := True;
    until Result or not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

{ ---- J4: adb with winget, with consent ------------------------------------------------------ }
const
  PlatformToolsUrl = 'https://developer.android.com/tools/releases/platform-tools';

var
  AdbAtStart: Boolean;
  AdbNote, AdbLink: TNewStaticText;

{ winget is an app execution alias in the user's WindowsApps folder (App Installer) }
function WingetExe(Param: String): String;
begin
#ifdef TestWinget
  Result := ExpandConstant('{#TestWinget}');
#else
  Result := ExpandConstant('{localappdata}\Microsoft\WindowsApps\winget.exe');
#endif
end;

function WingetFound(): Boolean;
begin
  Result := FileExists(WingetExe(''));
end;

{ the task is only offered when there's something to do and a way to do it }
function OfferAdb(): Boolean;
begin
  Result := (not AdbAtStart) and WingetFound();
end;

{ a silent install runs winget only when /TASKS or /MERGETASKS names installadb: no box, no consent }
function RunAdbInstall(): Boolean;
begin
  Result := (not WizardSilent())
    or (Pos('installadb', Lowercase(ExpandConstant('{param:TASKS|}') + ',' + ExpandConstant('{param:MERGETASKS|}'))) > 0);
end;

{ J15: NavDeck ran this installer to update itself, and wants to be started again }
function IsAppUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:NAVDECKUPDATE|0}') = '1';
end;

function InitializeSetup(): Boolean;
begin
  AdbAtStart := AdbFound();
  Result := True;
end;

procedure AdbLinkClick(Sender: TObject);
var
  Err: Integer;
begin
  ShellExec('open', PlatformToolsUrl, '', '', SW_SHOWNORMAL, ewNoWait, Err);
end;

procedure InitializeWizard();
begin
  AdbNote := TNewStaticText.Create(WizardForm);
  AdbNote.Parent := WizardForm.FinishedPage;
  AdbNote.AutoSize := False;
  AdbNote.WordWrap := True;
  AdbNote.Visible := False;
  AdbLink := TNewStaticText.Create(WizardForm);
  AdbLink.Parent := WizardForm.FinishedPage;
  AdbLink.Caption := PlatformToolsUrl;
  AdbLink.Font.Color := clBlue;
  AdbLink.Font.Style := [fsUnderline];
  AdbLink.Cursor := crHand;
  AdbLink.OnClick := @AdbLinkClick;
  AdbLink.Visible := False;
end;

{ the finish page: if adb still isn't there (no winget, box unticked, or winget failed), say so
  and link to Google's download. NavDeck itself looks again whenever it starts. }
procedure CurPageChanged(CurPageID: Integer);
var
  Top: Integer;
begin
  if CurPageID <> wpFinished then Exit;
  if AdbFound() then
  begin
    Log('adb found: no note on the finish page');
    Exit;
  end;
  Log('adb not found: finish page links to the Platform-Tools download');
  if WingetFound() then
    AdbNote.Caption := CustomMessage('AdbMissingWinget')
  else
    AdbNote.Caption := CustomMessage('AdbMissing');
  { at the foot of the page: the run list above stretches to fill the page, so it is shortened
    to end above the note }
  AdbNote.Left := WizardForm.FinishedLabel.Left;
  AdbNote.Width := WizardForm.FinishedLabel.Width;
  AdbNote.Height := ScaleY(48);
  AdbLink.Left := AdbNote.Left;
  AdbLink.Top := WizardForm.FinishedPage.ClientHeight - AdbLink.Height - ScaleY(12);
  AdbNote.Top := AdbLink.Top - AdbNote.Height - ScaleY(2);
  Top := AdbNote.Top - ScaleY(8);
  if WizardForm.RunList.Visible and (WizardForm.RunList.Top + WizardForm.RunList.Height > Top) then
    WizardForm.RunList.Height := Top - WizardForm.RunList.Top;
  AdbNote.Visible := True;
  AdbLink.Visible := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Cur: String;
begin
  { remove Start with Windows only when it points at this install (a dev copy keeps its own) }
  if (CurUninstallStep = usPostUninstall)
    and RegQueryStringValue(HKCU, RunKey, 'NavDeck', Cur)
    and (Pos(Lowercase(ExpandConstant('{app}\NavDeck.exe')), Lowercase(Cur)) > 0) then
    RegDeleteValue(HKCU, RunKey, 'NavDeck');
end;
