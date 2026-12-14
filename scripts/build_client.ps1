param(
    # Path to a custom .ico for the EXEs. Leave empty for the plain default Windows
    # application icon (NONE) instead of the PyInstaller logo. You can also set the
    # REMOSPEAKER_ICON environment variable.
    [string]$IconPath = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

Write-Host "Installing client dependencies..."
python -m pip install -r client-requirements.txt pyinstaller

$Dist = Join-Path $Root "dist"
$Build = Join-Path $Root "build"
$ClientDir = Join-Path $Root "client"
New-Item -ItemType Directory -Force -Path $Dist | Out-Null

if (-not $IconPath -and $env:REMOSPEAKER_ICON) { $IconPath = $env:REMOSPEAKER_ICON }
if ($IconPath -and (Test-Path $IconPath)) {
    $Icon = (Resolve-Path $IconPath).Path
    Write-Host "Using custom icon: $Icon"
} else {
    # "NONE" tells PyInstaller to embed no icon, so Windows shows its plain default
    # executable icon rather than the PyInstaller logo.
    $Icon = "NONE"
    Write-Host "Using default Windows icon (no PyInstaller logo)"
}

Write-Host "Building RemoSpeakerClient.exe..."
python -m PyInstaller `
  --noconfirm `
  --clean `
  --onefile `
  --noconsole `
  --name RemoSpeakerClient `
  --icon $Icon `
  --distpath $Dist `
  --workpath (Join-Path $Build "client") `
  --specpath (Join-Path $Build "spec") `
  --paths $ClientDir `
  --version-file (Join-Path $ClientDir "file_version_info_client.txt") `
  --hidden-import version `
  --hidden-import volume_win `
  --hidden-import video_player_win `
  --hidden-import hdmi_watch `
  --hidden-import comtypes `
  --hidden-import comtypes.stream `
  --exclude-module numpy `
  --exclude-module PIL `
  --exclude-module tkinter `
  --exclude-module matplotlib `
  --exclude-module scipy `
  --exclude-module pandas `
  --exclude-module IPython `
  --exclude-module test `
  --exclude-module unittest `
  (Join-Path $ClientDir "remo_client.py")

Write-Host "Building RemoSpeakerWatchdog.exe..."
python -m PyInstaller `
  --noconfirm `
  --clean `
  --onefile `
  --noconsole `
  --name RemoSpeakerWatchdog `
  --icon $Icon `
  --distpath $Dist `
  --workpath (Join-Path $Build "watchdog") `
  --specpath (Join-Path $Build "spec") `
  --version-file (Join-Path $ClientDir "file_version_info_watchdog.txt") `
  --exclude-module numpy `
  --exclude-module PIL `
  --exclude-module tkinter `
  --exclude-module matplotlib `
  --exclude-module scipy `
  --exclude-module pandas `
  --exclude-module IPython `
  --exclude-module test `
  --exclude-module unittest `
  (Join-Path $ClientDir "watchdog.py")

Write-Host "Building RemoSpeakerSetup.exe (UAC admin installer)..."
python -m PyInstaller `
  --noconfirm `
  --clean `
  --onefile `
  --noconsole `
  --uac-admin `
  --name RemoSpeakerSetup `
  --icon $Icon `
  --distpath $Dist `
  --workpath (Join-Path $Build "setup") `
  --specpath (Join-Path $Build "spec") `
  --version-file (Join-Path $ClientDir "file_version_info_setup.txt") `
  --manifest (Join-Path $ClientDir "uac_admin.manifest") `
  (Join-Path $ClientDir "bootstrap.py")

Write-Host ""
Write-Host "Done."
Write-Host "Outputs:"
Write-Host "  $Dist\RemoSpeakerClient.exe"
Write-Host "  $Dist\RemoSpeakerWatchdog.exe"
Write-Host "  $Dist\RemoSpeakerSetup.exe"
Write-Host "Then open the admin panel and click Build standalone to bake server config into RemoSpeakerStandalone.exe"
