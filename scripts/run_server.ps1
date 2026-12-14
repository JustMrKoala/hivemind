$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

# Leave REMOSPEAKER_ADMIN_PASSWORD / REMOSPEAKER_CLIENT_TOKEN unset to use the
# built-in defaults; the panel warns until you change them.
if (-not $env:REMOSPEAKER_PORT) { $env:REMOSPEAKER_PORT = "18765" }
if (-not $env:REMOSPEAKER_HOST) { $env:REMOSPEAKER_HOST = "0.0.0.0" }

python -m pip install -r requirements.txt
python -m server.main
