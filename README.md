# Hivemind

Hivemind controls a fleet of Windows PCs from one web panel. Upload audio or video, play it on every online client at once, force or lock volume, pick each device's sound output, arm a video to fire on the next HDMI plug-in, and run commands across devices. Installed clients reconnect on their own and update themselves when a newer build lands on the server.

Open source under the [MIT license](LICENSE).

> Heads up: the admin panel includes a remote command runner that executes shell commands on connected client PCs. Only install clients on machines you own or administer, and keep the panel behind a strong password. See Security notes below.

## Features

- Upload MP3 audio and MP4 video from the browser.
- Play or stop on all clients at once, or on a selected subset.
- Forced volume slider, applied as both stream volume and system master volume.
- Volume lock, so a device cannot change its own volume (persists across reconnects).
- Fullscreen video playback with no controls, plus an HDMI schedule that plays a video once on the next display plug-in.
- Remote command runner across selected or all online devices, with live output.
- Live device list with online, playing, locked, and version badges.
- One-click Windows installer built on the server, plus self-updating clients (SHA-256 checked).
- Dark and light theme, following the operating system preference.

## Ports (chosen to avoid common conflicts)

| Role | Port | Notes |
|------|------|-------|
| App (uvicorn) | **18765** | Bind on localhost or all interfaces |
| Nginx HTTP | **18780** | Public reverse proxy (optional) |
| Nginx HTTPS | **18743** | TLS reverse proxy (optional) |

Change the app port with `REMOSPEAKER_PORT`.

## Deploy with Docker (recommended)

From this machine (defaults to `server@your-server-host` and your SSH key at `%USERPROFILE%\key`):

```powershell
.\deploy.ps1
```

That uploads the app, builds the image, and starts the container on port **18765**.

Override the target if needed:

```powershell
$env:DEPLOY_SERVER = "your-server-host"
$env:DEPLOY_USER = "server"
$env:DEPLOY_DIR = "/home/server/remospeaker"
$env:DEPLOY_KEY = "$env:USERPROFILE\key"
.\deploy.ps1
```

Credentials live on the server in `/home/server/remospeaker/.env`. The first deploy writes a starter `.env`; change the admin password and client token in it before real use.

## Quick start (local, without Docker)

```powershell
cd hivemind
$env:REMOSPEAKER_ADMIN_PASSWORD = "your-strong-password"
$env:REMOSPEAKER_CLIENT_TOKEN = "your-client-token"
$env:REMOSPEAKER_PORT = "18765"
.\scripts\run_server.ps1
```

Linux:

```bash
export REMOSPEAKER_ADMIN_PASSWORD='your-strong-password'
export REMOSPEAKER_CLIENT_TOKEN='your-client-token'
export REMOSPEAKER_PORT=18765
./scripts/run_server.sh
```

Open `http://SERVER:18765` and sign in with the admin password. If no password is set, the panel starts on the built-in `default` password and shows a warning banner until you change it.

If the panel is behind nginx with a public URL, set the base clients should use:

```bash
export REMOSPEAKER_PUBLIC_URL='https://your.domain:18743'
```

That makes client audio and video download URLs correct.

## Nginx

1. Copy `nginx/remospeaker.conf` into your nginx config (e.g. `/etc/nginx/sites-available/remospeaker`).
2. Adjust `server_name` and certificate paths for HTTPS.
3. Keep the app on `127.0.0.1:18765`.
4. Reload nginx.

The config already enables WebSocket upgrades for `/ws/` and raises the upload size limit.

## Build Windows client EXEs

On a Windows machine with Python:

```powershell
.\scripts\build_client.ps1
```

Produces, in `dist/`:

- `RemoSpeakerSetup.exe`, the installer bootstrap
- `RemoSpeakerClient.exe`, the background client
- `RemoSpeakerWatchdog.exe`, which restarts the client if it crashes

Leave the files in `dist/` on the server. The server bakes its own config into a single standalone installer from these.

By default the EXEs use the plain Windows application icon (no PyInstaller logo). To ship your own icon, pass a `.ico`:

```powershell
.\scripts\build_client.ps1 -IconPath .\branding\app.ico
```

(or set the `REMOSPEAKER_ICON` environment variable).

## Deploy a client PC

1. In the admin UI, open **Setup** and click **Download installer**.
2. Run the downloaded `RemoSpeakerStandalone.exe` on the target PC.
3. It installs to `%LOCALAPPDATA%\RemoSpeaker`, adds a user startup entry, and launches the client in the background.

The client reconnects automatically and appears under **Devices** in the admin UI.

## Client auto-update

Installed clients check the server for a newer build on connect and periodically.

1. Rebuild the client EXEs with `.\scripts\build_client.ps1` and keep them in `dist/` on the server.
2. Online clients detect the new binary by SHA-256, download it, replace themselves, and restart.
3. The **Devices** tab shows version badges and an **Update outdated** action to push immediately.

Update checks use the shared client token (`REMOSPEAKER_CLIENT_TOKEN`).

## Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `REMOSPEAKER_HOST` | `0.0.0.0` | Bind address |
| `REMOSPEAKER_PORT` | `18765` | App port |
| `REMOSPEAKER_ADMIN_PASSWORD` | `default` | Admin login (change it) |
| `REMOSPEAKER_CLIENT_TOKEN` | `remo-client-secret` | Shared client auth token (change it) |
| `REMOSPEAKER_PUBLIC_URL` | _(empty)_ | Public base URL behind a proxy |
| `REMOSPEAKER_MAX_UPLOAD_MB` | `500` | Max MP3/MP4 size |
| `REMOSPEAKER_APP_NAME` | `Hivemind` | Display name shown in the panel and browser tab |

The admin password can also be changed from the panel's **Setup** tab, which stores it in `server/data/settings.json` and takes priority over the environment variable.

## Security notes

- Change the default admin password and client token before any real use. The panel shows a red banner while either default is active.
- Prefer HTTPS via nginx (`18743`) when clients are off-LAN.
- The client token is embedded in the setup package; treat the installer as a secret for your fleet.
- The remote command runner executes commands on client PCs. Anyone who can sign in can run them, so keep the panel private.

## Smoke test

With the server running:

```bash
REMOSPEAKER_ADMIN_PASSWORD=your-password python scripts/smoke_test.py
```

It checks the index page, static assets, login, upload, play, and volume endpoints.

## Layout

```
hivemind/
  server/           FastAPI app + admin UI
  client/           Windows client + bootstrap sources
  scripts/          Run / build / smoke-test helpers
  nginx/            Reverse proxy sample
  dist/             Built EXEs (after build)
```

## Branding

The panel shows **Hivemind** by default. Set `REMOSPEAKER_APP_NAME` to change the display name shown in the admin panel and the browser tab, no rebuild needed:

```bash
export REMOSPEAKER_APP_NAME="Acme Audio"
```

The installer's one dialog just reports "Clean install complete" and whether it ran as administrator, with no product name.

Internal identifiers stay `RemoSpeaker`: the client/watchdog/setup EXE names, the `%LOCALAPPDATA%\RemoSpeaker` install folder, and the `RemoSpeaker` startup registry entry (the `REMOSPEAKER_*` environment variables too). For a full rebrand, find-and-replace `RemoSpeaker` across `client/` and `server/config.py`, rename the files in `client/`, and rebuild. Ship your own EXE icon with `build_client.ps1 -IconPath` (see above).

## Contributing

Issues and pull requests are welcome. Keep changes focused and run the smoke test before opening a PR.

## License

[MIT](LICENSE) © 2026 JustMrKoala
