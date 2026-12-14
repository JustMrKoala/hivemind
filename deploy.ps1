$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$RemoteHost = if ($env:DEPLOY_SERVER) { $env:DEPLOY_SERVER } else { "your-server-host" }
$RemoteUser = if ($env:DEPLOY_USER) { $env:DEPLOY_USER } else { "server" }
$RemoteDir = if ($env:DEPLOY_DIR) { $env:DEPLOY_DIR } else { "/home/server/remospeaker" }
$Archive = "remospeaker-deploy.tar.gz"

$SshKey = $null
if ($env:DEPLOY_KEY) { $SshKey = $env:DEPLOY_KEY }
elseif (Test-Path "$env:USERPROFILE\key") { $SshKey = "$env:USERPROFILE\key" }
elseif (Test-Path "$env:USERPROFILE\.ssh\key") { $SshKey = "$env:USERPROFILE\.ssh\key" }
elseif (Test-Path "$env:USERPROFILE\.ssh\id_ed25519") { $SshKey = "$env:USERPROFILE\.ssh\id_ed25519" }
elseif (Test-Path "$env:USERPROFILE\.ssh\id_rsa") { $SshKey = "$env:USERPROFILE\.ssh\id_rsa" }

if (-not $SshKey -or -not (Test-Path $SshKey)) {
    throw "SSH key not found. Set DEPLOY_KEY or place key at $env:USERPROFILE\key"
}

$SshOpts = @(
    "-i", $SshKey,
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", "ConnectTimeout=20",
    "-o", "PasswordAuthentication=no",
    "-o", "PreferredAuthentications=publickey"
)

$Target = "$RemoteUser@$RemoteHost"

Write-Host "RemoSpeaker deploy -> ${Target}:${RemoteDir}"
Write-Host "SSH key: $SshKey"

Write-Host "[1/5] Testing SSH..."
& ssh @SshOpts $Target "echo connected"
if ($LASTEXITCODE -ne 0) { throw "SSH connection failed" }

if (-not (Test-Path "dist\RemoSpeakerClient.exe") -or -not (Test-Path "dist\RemoSpeakerSetup.exe")) {
    Write-Host "Client EXEs missing in dist/. Building..."
    & powershell -ExecutionPolicy Bypass -File ".\scripts\build_client.ps1"
}

Write-Host "[2/5] Creating archive..."
if (Test-Path $Archive) { Remove-Item -Force $Archive }
& tar -czf $Archive `
    --exclude="__pycache__" `
    --exclude="*.pyc" `
    --exclude=".git" `
    --exclude=".venv" `
    --exclude="venv" `
    --exclude="build" `
    --exclude="client" `
    --exclude="*.md" `
    Dockerfile `
    docker-compose.yml `
    .dockerignore `
    .env.example `
    requirements.txt `
    pyproject.toml `
    server `
    dist `
    nginx `
    deploy
if ($LASTEXITCODE -ne 0) { throw "Failed to create archive" }

Write-Host "[3/5] Uploading..."
& ssh @SshOpts $Target "mkdir -p $RemoteDir"
if ($LASTEXITCODE -ne 0) { throw "Failed to create remote directory" }
& scp @SshOpts $Archive "${Target}:${RemoteDir}/$Archive"
if ($LASTEXITCODE -ne 0) {
    Remove-Item -Force $Archive -ErrorAction SilentlyContinue
    throw "SCP upload failed"
}

Write-Host "[4/5] Extracting and preparing .env..."
$PublicUrl = "http://${RemoteHost}:18765"
$RemotePrep = @"
set -e
cd '$RemoteDir'
tar -xzf '$Archive'
rm -f '$Archive'
if [ ! -f .env ]; then
  cat > .env <<EOF
REMOSPEAKER_ADMIN_PASSWORD=default
REMOSPEAKER_CLIENT_TOKEN=remo-client-secret
REMOSPEAKER_PUBLIC_URL=$PublicUrl
REMOSPEAKER_MAX_UPLOAD_MB=500
EOF
  echo "Created .env with default admin password: default"
else
  echo "Keeping existing .env"
  if ! grep -qE '^REMOSPEAKER_PUBLIC_URL=https?://[^[:space:]]+' .env; then
    sed -i 's|^REMOSPEAKER_PUBLIC_URL=.*|REMOSPEAKER_PUBLIC_URL=$PublicUrl|' .env || echo "REMOSPEAKER_PUBLIC_URL=$PublicUrl" >> .env
    echo "Repaired REMOSPEAKER_PUBLIC_URL"
  fi
  if grep -qE '^REMOSPEAKER_MAX_UPLOAD_MB=' .env; then
    sed -i 's|^REMOSPEAKER_MAX_UPLOAD_MB=.*|REMOSPEAKER_MAX_UPLOAD_MB=500|' .env
  else
    echo 'REMOSPEAKER_MAX_UPLOAD_MB=500' >> .env
  fi
  echo "Ensured REMOSPEAKER_MAX_UPLOAD_MB=500"
fi
"@
& ssh @SshOpts $Target $RemotePrep
if ($LASTEXITCODE -ne 0) {
    Remove-Item -Force $Archive -ErrorAction SilentlyContinue
    throw "Remote prepare failed"
}

Write-Host "[5/5] Building and starting container..."
& ssh @SshOpts $Target "cd '$RemoteDir' && docker compose down --remove-orphans 2>/dev/null || true; docker compose up -d --build"
$deployExit = $LASTEXITCODE
Remove-Item -Force $Archive -ErrorAction SilentlyContinue
if ($deployExit -ne 0) { throw "docker compose failed" }

Write-Host "Waiting for health..."
Start-Sleep -Seconds 5
& ssh @SshOpts $Target "cd '$RemoteDir' && docker compose ps && curl -fsS http://127.0.0.1:18765/health && echo && echo '--- credentials ---' && grep -E 'REMOSPEAKER_(ADMIN_PASSWORD|CLIENT_TOKEN|PUBLIC_URL)=' .env"

Write-Host ""
Write-Host "Deploy complete."
Write-Host "Admin UI: $PublicUrl"
Write-Host "Logs: ssh -i `"$SshKey`" $Target `"cd $RemoteDir && docker compose logs -f`""
