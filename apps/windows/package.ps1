<#
.SYNOPSIS
  Build the NavDeck installer: dist\NavDeck-Setup-<version>.exe (docs/install.md).

.DESCRIPTION
  1. Version: VERSION (repo root) + the git short SHA ("-dirty" if tracked files changed).
  2. dotnet publish of NavDeck.App (self-contained, win-x64) into dist\stage\NavDeck, plus
     bridge\ (code only: never bridge.toml, decks.json, logs or tests) and deck\ (icons,
     fonts, layouts).
  3. The Windows embeddable Python and the Pillow wheel: downloaded once into dist\cache,
     checked against the pinned SHA-256 below, unpacked into stage\python.
  4. The deck app: built in WSL by apps/android/build.sh (needs its toolchain and the signing
     key, see build.sh), or -Apk <file>, or left out with -SkipApk.
  5. Inno Setup's ISCC.exe compiles apps\windows\installer\NavDeck.iss. Its publisher and
     support links, and the app's update check (J15), point at -RepoUrl (default: the REPOSITORY
     file), so a fork or a fresh public copy links to itself. The release workflow (.github/workflows/release.yml) runs
     this with -Apk (built and signed on a Linux runner) and -RepoUrl.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File apps\windows\package.ps1
  powershell -File apps\windows\package.ps1 -SkipApk -NoInstaller     # CI: stage only
#>
param(
  [string]$Version = "",
  [string]$Out = "",
  [string]$Apk = "",
  [switch]$SkipApk,
  [switch]$NoInstaller,
  [string]$Iscc = "",
  [string]$RepoUrl = "",
  [string]$WslDistro = "Debian"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest is 10x slower with the bar

# ---- pinned downloads (update the version, URL and hash together) ---------------------------
$PyVersion = "3.14.10"
$PyTag = "314"
$PyUrl = "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip"
$PySha256 = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
$PillowWheel = "pillow-13.0.0-cp314-cp314-win_amd64.whl"   # = bridge/requirements-app.txt
$PillowUrl = "https://files.pythonhosted.org/packages/cp314/p/pillow/$PillowWheel"
$PillowSha256 = "f7cbb7a64e7ec664775195e4f81923bc8a93d9451b963f844e59118f63147a7a"

$win = Split-Path -Parent $MyInvocation.MyCommand.Path        # apps\windows
$repo = Split-Path -Parent (Split-Path -Parent $win)
if (-not $Out) { $Out = Join-Path $repo "dist" }
$stage = Join-Path $Out "stage\NavDeck"
$cache = Join-Path $Out "cache"
New-Item -ItemType Directory -Force $Out, $cache | Out-Null

function Step($msg) { Write-Host "== $msg" -ForegroundColor Cyan }

# ---- 1. version -------------------------------------------------------------------------------
$commit = (git -C $repo rev-parse --short=10 HEAD 2>$null)
if (-not $commit) { $commit = "unknown" }
elseif (git -C $repo status --porcelain --untracked-files=no) {
  $commit = "$commit-dirty"
  Write-Warning "tracked files differ from HEAD: the build is stamped $commit"
}
if (-not $Version) { $Version = (Get-Content (Join-Path $repo "VERSION") -Raw).Trim() }
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "VERSION must look like 1.2.3, not '$Version'" }
$info = "$Version+$commit"
Step "NavDeck $info"
# where the app's update check (J15) and the installer's links point: -RepoUrl, else the repo's
# REPOSITORY file (owner/name, the one place it is written down)
if (-not $RepoUrl) { $RepoUrl = "https://github.com/" + (Get-Content (Join-Path $repo "REPOSITORY") -Raw).Trim() }
$RepoUrl = $RepoUrl.TrimEnd('/') -replace '\.git$', ''
if ($RepoUrl -notmatch '^https://github\.com/([\w.-]+/[\w.-]+)$') { throw "-RepoUrl must look like https://github.com/<owner>/<repo>, not '$RepoUrl'" }
$repoName = $Matches[1]
Step "releases from $repoName"

# ---- 2. app, bridge, deck assets --------------------------------------------------------------
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
Step "dotnet publish"
dotnet publish (Join-Path $win "src\NavDeck.App") -c Release -r win-x64 --self-contained `
  -p:WindowsAppSDKSelfContained=true -p:Version=$Version -p:InformationalVersion=$info -p:NavDeckRepo=$repoName `
  -o $stage -nologo -v quiet
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed" }
Get-ChildItem $stage -Filter *.pdb -Recurse | Remove-Item

$src = Join-Path $repo "bridge"
$bridgeOut = Join-Path $stage "bridge"
New-Item -ItemType Directory -Force (Join-Path $bridgeOut "navdeck_host") | Out-Null
Get-ChildItem $src -File -Filter *.py | Copy-Item -Destination $bridgeOut
Get-ChildItem (Join-Path $src "navdeck_host") -File -Filter *.py | Copy-Item -Destination (Join-Path $bridgeOut "navdeck_host")
foreach ($f in "bridge.example.toml", "actions.example.toml", "requirements-app.txt", "requirements-camera.txt", "README.md") {
  Copy-Item (Join-Path $src $f) $bridgeOut
}
foreach ($d in "icons", "fonts") {
  Copy-Item -Recurse (Join-Path $repo "deck\$d") (Join-Path $stage "deck\$d")
}
# device-family profiles: what a full setup installs (J31; the NAV4 boot screens). Only the
# PNGs: the render script and its source artwork stay in the repo.
Get-ChildItem (Join-Path $src "profiles") -Recurse -File -Filter "navdeck_*.png" | ForEach-Object {
  $rel = $_.FullName.Substring($src.Length).TrimStart('\')
  $to = Join-Path $bridgeOut $rel
  New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
  Copy-Item $_.FullName $to
}
# layouts: only the ones in git. Your own deck/layouts/*.toml are git-ignored and stay out of an installer.
$layOut = Join-Path $stage "deck\layouts"
New-Item -ItemType Directory -Force $layOut | Out-Null
$tracked = @(git -C $repo ls-files -- "deck/layouts/*.toml" 2>$null)
if ($LASTEXITCODE -ne 0 -or $tracked.Count -eq 0) { $tracked = @("deck/layouts/example.toml") }
foreach ($f in $tracked) { Copy-Item (Join-Path $repo $f) $layOut }
foreach ($f in "LICENSE", "NOTICE") { Copy-Item (Join-Path $repo $f) $stage }
Set-Content -NoNewline -Encoding ascii (Join-Path $stage "VERSION") $info

# ---- 3. Python + Pillow -----------------------------------------------------------------------
function Get-Pinned($url, $sha, $name) {
  $file = Join-Path $cache $name
  if (-not (Test-Path $file)) {
    Step "download $name"
    Invoke-WebRequest -Uri $url -OutFile "$file.part" -UseBasicParsing
    Move-Item -Force "$file.part" $file
  }
  $got = (Get-FileHash -Algorithm SHA256 $file).Hash.ToLowerInvariant()
  if ($got -ne $sha) {
    Remove-Item $file
    throw "${name}: SHA-256 $got, expected $sha (download removed)"
  }
  return $file
}
$pyZip = Get-Pinned $PyUrl $PySha256 "python-$PyVersion-embed-amd64.zip"
$pilWhl = Get-Pinned $PillowUrl $PillowSha256 $PillowWheel
Step "Python $PyVersion (embeddable) + $PillowWheel"
Add-Type -AssemblyName System.IO.Compression.FileSystem
$pyDir = Join-Path $stage "python"
[System.IO.Compression.ZipFile]::ExtractToDirectory($pyZip, $pyDir)
$site = Join-Path $pyDir "Lib\site-packages"
[System.IO.Compression.ZipFile]::ExtractToDirectory($pilWhl, $site)
# the embeddable Python only sees what its ._pth lists (no PATH, no registry, no cwd)
Set-Content -Encoding ascii (Join-Path $pyDir "python$PyTag._pth") @(
  "python$PyTag.zip", ".", "Lib\site-packages", "..\bridge"
)
$check = & (Join-Path $pyDir "python.exe") -c "import sys, ssl, ctypes, tomllib, PIL.Image, deckrender, bridge, navdeck_host.core; print(sys.version.split()[0], PIL.__version__)"
if ($LASTEXITCODE -ne 0) { throw "the bundled Python can't import the bridge" }
Write-Host "   bundled Python ok: $check"
Get-ChildItem $stage -Directory -Filter __pycache__ -Recurse | Remove-Item -Recurse -Force

# ---- 4. the deck app --------------------------------------------------------------------------
$apkDir = Join-Path $stage "deck-app"
if ($Apk) {
  New-Item -ItemType Directory -Force $apkDir | Out-Null
  Copy-Item $Apk (Join-Path $apkDir "navdeck.apk")
} elseif (-not $SkipApk) {
  Step "deck app (WSL $WslDistro, apps/android/build.sh)"
  function To-Wsl($p) { $p = $p -replace '\\', '/'; "/mnt/" + $p.Substring(0, 1).ToLower() + $p.Substring(2) }
  $wslOut = To-Wsl (Join-Path $Out "apk")
  $wslRepo = To-Wsl $repo
  $lines = wsl -d $WslDistro -- env "OUT=$wslOut" "BUILD_COMMIT=$commit" bash -lc "cd '$wslRepo' && sh apps/android/build.sh"
  if ($LASTEXITCODE -ne 0) { throw "the deck app build failed (see above; -Apk <file> or -SkipApk to go without)" }
  $built = Join-Path $Out "apk\navdeck.apk"
  if (-not (Test-Path $built)) { throw "build.sh made no $built" }
  New-Item -ItemType Directory -Force $apkDir | Out-Null
  Copy-Item $built (Join-Path $apkDir "navdeck.apk")
}
if (Test-Path (Join-Path $apkDir "navdeck.apk")) {
  $z = [System.IO.Compression.ZipFile]::OpenRead((Join-Path $apkDir "navdeck.apk"))
  try {
    $e = $z.GetEntry("assets/build.txt")
    if (-not $e) { throw "the APK has no build stamp (assets/build.txt)" }
    $r = New-Object System.IO.StreamReader($e.Open()); $stamp = $r.ReadToEnd(); $r.Close()
  } finally { $z.Dispose() }
  Write-Host "   deck app: $($stamp -replace '\s+', ' ')"
}

$size = (Get-ChildItem $stage -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("   staged {0:N0} MB in {1}" -f $size, $stage)
if ($NoInstaller) { return }

# ---- 5. installer -----------------------------------------------------------------------------
if (-not $Iscc) {
  $Iscc = @(
    (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source,
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
  ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
}
if (-not $Iscc) { throw "Inno Setup 6 not found: winget install JRSoftware.InnoSetup (or -Iscc <path>, or -NoInstaller)" }
$repoDef = @("/DRepoUrl=$RepoUrl")
Step "Inno Setup $($repoDef -join ' ')"
& $Iscc /Q "/DAppVersion=$Version" "/DAppVersionInfo=$info" "/DStageDir=$stage" "/DOutputDir=$Out" `
  @repoDef `
  (Join-Path $win "installer\NavDeck.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }
$setup = Join-Path $Out "NavDeck-Setup-$Version.exe"
Write-Host ("== {0} ({1:N1} MB)" -f $setup, ((Get-Item $setup).Length / 1MB)) -ForegroundColor Green
