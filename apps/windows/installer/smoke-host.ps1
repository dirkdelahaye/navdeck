<#
.SYNOPSIS
  Start the host of a staged or installed NavDeck on its bundled Python, in scratch data
  folders, and check that it answers (docs/install.md). Used by CI and for local tests.

.DESCRIPTION
  -Dir is the program folder (dist\stage\NavDeck, or an install). -Data is a scratch folder:
  NAVDECK_CONFIG_DIR = <Data>\config, LOCALAPPDATA = <Data>\local, so the real
  %APPDATA%\NavDeck and %LOCALAPPDATA%\NavDeck are never read or written. Unless
  -KeepConfig, a config with one fake deck (serial TEST-NONE, port 17999) is written first,
  so the bridge it starts can't reach a real deck or a running bridge's forwarded port.
  The host runs with --mode own and is stopped at the end.
#>
param(
  [Parameter(Mandatory)] [string]$Dir,
  [Parameter(Mandatory)] [string]$Data,
  [switch]$KeepConfig
)
$ErrorActionPreference = "Stop"
$Dir = (Resolve-Path $Dir).Path
New-Item -ItemType Directory -Force $Data | Out-Null
$Data = (Resolve-Path $Data).Path
$py = Join-Path $Dir "python\python.exe"
$bridge = Join-Path $Dir "bridge"
if (-not (Test-Path $py)) { throw "no bundled Python at $py" }
$cfg = Join-Path $Data "config"
$local = Join-Path $Data "local"
New-Item -ItemType Directory -Force $cfg, $local | Out-Null
if (-not $KeepConfig) {
  Set-Content -Encoding utf8 (Join-Path $cfg "bridge.toml") @(
    '[bridge]', 'layouts_dir = "layouts"', '',
    '[homeassistant]', 'url = "http://ha.example:8123"', ('token_file = "' + ((Join-Path $local "NavDeck\ha_token") -replace '\\', '/') + '"'), '',
    '[devices.test]', 'serial = "TEST-NONE"', 'port = 17999', 'layout = "example"'
  )
  New-Item -ItemType Directory -Force (Join-Path $cfg "layouts") | Out-Null
  Copy-Item (Join-Path $Dir "deck\layouts\*.toml") (Join-Path $cfg "layouts")
}

$token = [Convert]::ToBase64String((1..32 | ForEach-Object { Get-Random -Maximum 256 } | ForEach-Object { [byte]$_ }))
$psi = New-Object System.Diagnostics.ProcessStartInfo $py
foreach ($a in "-u", "-m", "navdeck_host", "--mode", "own") { $psi.ArgumentList.Add($a) }
$psi.WorkingDirectory = $bridge
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.Environment["NAVDECK_API_TOKEN"] = $token
$psi.Environment["NAVDECK_CONFIG_DIR"] = $cfg
$psi.Environment["LOCALAPPDATA"] = $local
$psi.Environment["PYTHONUTF8"] = "1"
$p = [System.Diagnostics.Process]::Start($psi)
try {
  $url = $null
  $deadline = (Get-Date).AddSeconds(60)
  while (-not $url -and (Get-Date) -lt $deadline) {
    $t = $p.StandardOutput.ReadLineAsync()
    if (-not $t.Wait(60000)) { break }
    $line = $t.Result
    if ($null -eq $line) { break }
    if ($line.StartsWith("NAVDECK_HOST_READY ")) { $url = $line.Substring(19).Trim() }
  }
  if (-not $url) { throw "no ready line from the host: $($p.StandardError.ReadToEnd())" }
  $h = @{ Authorization = "Bearer $token" }
  $health = Invoke-RestMethod -Headers $h "$url/v1/health"
  $paths = Invoke-RestMethod -Headers $h "$url/v1/paths"
  Start-Sleep -Seconds 3
  $status = Invoke-RestMethod -Headers $h "$url/v1/status"
  $bridgeExe = if ($status.bridge.pid) { (Get-Process -Id $status.bridge.pid -ErrorAction SilentlyContinue).Path }
  [pscustomobject]@{
    url = $url; health_ok = $health.ok; mode = $health.mode
    host_python = $p.MainModule.FileName; bridge_python = $bridgeExe
    config = $paths.config; checkout = $paths.checkout; version = $paths.version
    bundled_apk = ($paths.bundled_apk | ConvertTo-Json -Compress); adb = $paths.adb
    bridge_running = $status.bridge.running; bridge_pid = $status.bridge.pid
  } | Format-List
  if (-not $health.ok) { throw "health not ok" }
  if ($paths.checkout) { throw "an install must not count as a checkout" }
} finally {
  if (-not $p.HasExited) { $p.Kill($true) }
}
