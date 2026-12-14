(() => {
  const state = {
    token: localStorage.getItem("remospeaker_token") || "",
    selectedAudioId: null,
    currentAudioName: null,
    selectedVideoId: null,
    currentVideoName: null,
    clients: [],
    audioFiles: [],
    videoFiles: [],
    forcedVolume: 80,
    security: null,
    selected: new Set(),
    open: new Set(),
    search: "",
    ws: null,
    reconnectTimer: null,
    busy: false,
    tab: localStorage.getItem("remospeaker_tab") || "play",
    clientBuild: null,
    volumeTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  const ui = {
    loginView: $("login-view"),
    appView: $("app-view"),
    loginForm: $("login-form"),
    password: $("password"),
    loginError: $("login-error"),
    loginDownloadBtn: $("login-download-btn"),
    loginStandaloneStatus: $("login-standalone-status"),
    loginInstallOneliner: $("login-install-oneliner"),
    loginCopyOnelinerBtn: $("login-copy-oneliner-btn"),
    logoutBtn: $("logout-btn"),
    liveBadge: $("live-badge"),
    trackTitle: $("track-title"),
    trackSub: $("track-sub"),
    playAllBtn: $("play-all-btn"),
    stopAllBtn: $("stop-all-btn"),
    volumeSlider: $("volume-slider"),
    volumeValue: $("volume-value"),
    audioFile: $("audio-file"),
    addAudioBtn: $("add-audio-btn"),
    audioList: $("audio-list"),
    videoFile: $("video-file"),
    addVideoBtn: $("add-video-btn"),
    videoList: $("video-list"),
    playVideoAllBtn: $("play-video-all-btn"),
    playVideoSelectedBtn: $("play-video-selected-btn"),
    deviceCount: $("device-count"),
    clientSearch: $("client-search"),
    clientList: $("client-list"),
    selectAllBtn: $("select-all-btn"),
    clearSelectBtn: $("clear-select-btn"),
    playSelectedBtn: $("play-selected-btn"),
    stopSelectedBtn: $("stop-selected-btn"),
    lockSelectedBtn: $("lock-selected-btn"),
    unlockSelectedBtn: $("unlock-selected-btn"),
    updateClientsBtn: $("update-clients-btn"),
    updateAllBtn: $("update-all-btn"),
    updateBanner: $("update-banner"),
    updateBannerText: $("update-banner-text"),
    remoteCommand: $("remote-command"),
    remoteTimeout: $("remote-timeout"),
    runRemoteBtn: $("run-remote-btn"),
    remoteOutput: $("remote-output"),
    clearOutputBtn: $("clear-output-btn"),
    standaloneStatus: $("standalone-status"),
    downloadStandaloneBtn: $("download-standalone-btn"),
    rebuildStandaloneBtn: $("rebuild-standalone-btn"),
    installOneliner: $("install-oneliner"),
    copyOnelinerBtn: $("copy-oneliner-btn"),
    clientBuildInfo: $("client-build-info"),
    passwordForm: $("password-form"),
    currentPassword: $("current-password"),
    newPassword: $("new-password"),
    confirmPassword: $("confirm-password"),
    passwordError: $("password-error"),
    toast: $("toast"),
    securityBanner: $("security-banner"),
    securityBannerText: $("security-banner-text"),
    securityBannerBtn: $("security-banner-btn"),
    statOnline: $("stat-online"),
    statPlaying: $("stat-playing"),
    statSelected: $("stat-selected"),
    statOutdated: $("stat-outdated"),
    statOutdatedWrap: $("stat-outdated-wrap"),
  };

  function on(el, event, handler) {
    if (!el) return;
    el.addEventListener(event, handler);
  }

  function toast(msg, kind) {
    if (!ui.toast) return;
    ui.toast.textContent = msg;
    ui.toast.classList.remove("error", "ok");
    if (kind === "error") ui.toast.classList.add("error");
    if (kind === "ok") ui.toast.classList.add("ok");
    ui.toast.classList.add("show");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => ui.toast.classList.remove("show", "error", "ok"), 3200);
  }

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function applyBranding(name) {
    if (!name || typeof name !== "string") return;
    try {
      document.title = name;
    } catch {}
    const loginTitle = document.getElementById("login-title");
    if (loginTitle) loginTitle.textContent = name;
    document.querySelectorAll(".brand-name").forEach((el) => {
      el.textContent = name;
    });
  }

  function isTypingInClientList() {
    const a = document.activeElement;
    if (!a || !ui.clientList || !ui.clientList.contains(a)) return false;
    const tag = a.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || a.isContentEditable;
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    let body = options.body;
    if (body && !(body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }
    const res = await fetch(path, { ...options, headers, body });
    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { detail: text };
      }
    }
    if (res.status === 401) {
      logout(false);
      throw new Error("Session expired. Sign in again.");
    }
    if (!res.ok) {
      const detail = data && data.detail;
      throw new Error(typeof detail === "string" ? detail : "Request failed");
    }
    return data;
  }

  function showLogin() {
    if (ui.appView) ui.appView.classList.add("hidden");
    if (ui.loginView) ui.loginView.classList.remove("hidden");
  }

  function showApp() {
    if (ui.loginView) ui.loginView.classList.add("hidden");
    if (ui.appView) ui.appView.classList.remove("hidden");
    setTab(state.tab || "play");
  }

  function logout(callApi) {
    if (callApi && state.token) api("/api/logout", { method: "POST" }).catch(() => {});
    state.token = "";
    localStorage.removeItem("remospeaker_token");
    if (state.ws) {
      try {
        state.ws.close();
      } catch {}
      state.ws = null;
    }
    showLogin();
  }

  function setLive(ok) {
    if (!ui.liveBadge) return;
    ui.liveBadge.textContent = ok ? "Live" : "Reconnecting";
    ui.liveBadge.classList.toggle("live", ok);
    ui.liveBadge.classList.toggle("soft", !ok);
  }

  function setTab(name) {
    const allowed = new Set(["play", "videos", "devices", "tools", "setup"]);
    if (!allowed.has(name)) name = "play";
    state.tab = name;
    localStorage.setItem("remospeaker_tab", name);
    document.querySelectorAll(".tab").forEach((el) => {
      const onTab = el.getAttribute("data-tab") === name;
      el.classList.toggle("active", onTab);
      el.setAttribute("aria-selected", onTab ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      const id = panel.id.replace("panel-", "");
      panel.classList.toggle("hidden", id !== name);
    });
  }

  function selectedOnline() {
    return state.clients
      .filter((c) => c.status === "online" && state.selected.has(c.client_id))
      .map((c) => c.client_id);
  }

  function outdatedOnline() {
    return state.clients
      .filter((c) => c.status === "online" && c.outdated)
      .map((c) => c.client_id);
  }

  function ensureSelectedAudio() {
    if (state.selectedAudioId && state.audioFiles.some((a) => a.id === state.selectedAudioId)) {
      return state.selectedAudioId;
    }
    if (state.audioFiles.length) {
      state.selectedAudioId = state.audioFiles[0].id;
      state.currentAudioName = state.audioFiles[0].name;
      return state.selectedAudioId;
    }
    return null;
  }

  function ensureSelectedVideo() {
    if (state.selectedVideoId && state.videoFiles.some((v) => v.id === state.selectedVideoId)) {
      return state.selectedVideoId;
    }
    if (state.videoFiles.length) {
      state.selectedVideoId = state.videoFiles[0].id;
      state.currentVideoName = state.videoFiles[0].name;
      return state.selectedVideoId;
    }
    return null;
  }

  function trackName() {
    if (!state.selectedAudioId) return state.currentAudioName;
    const f = state.audioFiles.find((a) => a.id === state.selectedAudioId);
    return f ? f.name : state.currentAudioName;
  }

  function updateHero() {
    const name = trackName();
    const online = state.clients.filter((c) => c.status === "online").length;
    const playing = state.clients.filter((c) => c.status === "online" && c.playing).length;
    const outdated = outdatedOnline().length;
    const hasAudio = !!ensureSelectedAudio() || !!name;
    if (ui.trackTitle) {
      ui.trackTitle.textContent = playing > 0 ? name || "Playing" : name || "Nothing playing";
    }
    if (ui.trackSub) {
      ui.trackSub.textContent =
        playing > 0
          ? `Playing on ${playing} device${playing === 1 ? "" : "s"}`
          : hasAudio
            ? online
              ? `${online} device${online === 1 ? "" : "s"} ready`
              : "Track ready — connect a device to play"
            : "Add an MP3 in Music, then press Play all";
    }
    if (ui.deviceCount) {
      ui.deviceCount.textContent = `${online} online · ${state.selected.size} selected`;
    }
    if (ui.volumeValue) ui.volumeValue.textContent = `${state.forcedVolume}%`;
    if (ui.volumeSlider && document.activeElement !== ui.volumeSlider) {
      ui.volumeSlider.value = String(state.forcedVolume);
    }
    if (ui.statOnline) ui.statOnline.textContent = String(online);
    if (ui.statPlaying) ui.statPlaying.textContent = String(playing);
    if (ui.statSelected) ui.statSelected.textContent = String(state.selected.size);
    if (ui.statOutdated) ui.statOutdated.textContent = String(outdated);
    if (ui.statOutdatedWrap) ui.statOutdatedWrap.classList.toggle("hidden", outdated === 0);
    if (ui.updateBanner) {
      ui.updateBanner.classList.toggle("hidden", outdated === 0);
      if (ui.updateBannerText) {
        ui.updateBannerText.textContent =
          outdated === 1
            ? "1 device is running an older client and can auto-update."
            : `${outdated} devices are running an older client and can auto-update.`;
      }
    }
    if (ui.updateClientsBtn) ui.updateClientsBtn.disabled = outdated === 0;
    if (ui.playAllBtn) ui.playAllBtn.disabled = !hasAudio;
  }

  function formatExec(r) {
    if (!r) return "";
    let out = `$ ${r.command || ""}\n`;
    if (r.stdout) out += r.stdout;
    if (r.stderr) out += (r.stdout ? "\n" : "") + r.stderr;
    if (r.exit_code != null) out += `\n[exit ${r.exit_code}]`;
    return out.trim();
  }

  function renderAudio() {
    if (!ui.audioList) return;
    if (!state.audioFiles.length) {
      ui.audioList.innerHTML = `<li class="empty">
        <strong>No tracks yet</strong>
        <span class="muted small">Use Add MP3 above, then press Play all.</span>
      </li>`;
      return;
    }
    ensureSelectedAudio();
    ui.audioList.innerHTML = state.audioFiles
      .map((f) => {
        const active = f.id === state.selectedAudioId ? "active" : "";
        return `<li class="${active}" data-id="${f.id}">
          <div class="item-main">
            <strong>${esc(f.name)}</strong>
            <span>${Math.max(1, Math.round(f.size / 1024))} KB</span>
          </div>
          <div class="item-actions">
            <button type="button" class="btn secondary" data-act="select-audio" data-id="${f.id}">Select</button>
            <button type="button" class="btn primary" data-act="play-audio" data-id="${f.id}">Play</button>
            <button type="button" class="btn danger" data-act="delete-audio" data-id="${f.id}">Delete</button>
          </div>
        </li>`;
      })
      .join("");
  }

  function renderVideos() {
    if (!ui.videoList) return;
    if (!state.videoFiles.length) {
      ui.videoList.innerHTML = `<li class="empty">
        <strong>No videos yet</strong>
        <span class="muted small">Add an MP4, then play fullscreen or arm HDMI schedule on a device.</span>
      </li>`;
      return;
    }
    ensureSelectedVideo();
    ui.videoList.innerHTML = state.videoFiles
      .map((f) => {
        const active = f.id === state.selectedVideoId ? "active" : "";
        const mb = (Number(f.size || 0) / (1024 * 1024)).toFixed(1);
        return `<li class="${active}" data-id="${f.id}">
          <div class="item-main">
            <strong>${esc(f.name)}</strong>
            <span>${mb} MB</span>
          </div>
          <div class="item-actions">
            <button type="button" class="btn secondary" data-act="select-video" data-id="${f.id}">Select</button>
            <button type="button" class="btn primary" data-act="play-video" data-id="${f.id}">Fullscreen</button>
            <button type="button" class="btn danger" data-act="delete-video" data-id="${f.id}">Delete</button>
          </div>
        </li>`;
      })
      .join("");
    if (ui.playVideoAllBtn) ui.playVideoAllBtn.disabled = !ensureSelectedVideo();
  }

  function filteredClients() {
    const q = state.search.trim().toLowerCase();
    let list = state.clients.slice();
    if (q) {
      list = list.filter(
        (c) =>
          (c.name || "").toLowerCase().includes(q) ||
          (c.hostname || "").toLowerCase().includes(q)
      );
    }
    list.sort((a, b) => {
      const ao = a.status === "online" ? 0 : 1;
      const bo = b.status === "online" ? 0 : 1;
      if (ao !== bo) return ao - bo;
      if (a.outdated !== b.outdated) return a.outdated ? -1 : 1;
      return (a.name || "").localeCompare(b.name || "");
    });
    return list;
  }

  function renderClients(force) {
    if (!ui.clientList) return;
    if (!force && isTypingInClientList()) return;

    const alive = new Set(state.clients.map((c) => c.client_id));
    for (const id of [...state.selected]) if (!alive.has(id)) state.selected.delete(id);
    for (const id of [...state.open]) if (!alive.has(id)) state.open.delete(id);

    const list = filteredClients();
    if (!state.clients.length) {
      ui.clientList.innerHTML = `<div class="empty">No devices yet. Open Setup and download the Windows installer.</div>`;
      updateHero();
      return;
    }
    if (!list.length) {
      ui.clientList.innerHTML = `<div class="empty">No devices match your search.</div>`;
      updateHero();
      return;
    }

    ui.clientList.innerHTML = list
      .map((c) => {
        const online = c.status === "online";
        const checked = state.selected.has(c.client_id) ? "checked" : "";
        const opened = state.open.has(c.client_id);
        const selected = state.selected.has(c.client_id) ? "selected" : "";
        const outdatedCls = c.outdated ? "outdated" : "";
        const locked = !!c.volume_locked;
        const status = c.playing ? "Playing" : online ? "Online" : "Offline";
        const pill = c.playing ? "live" : online ? "soft" : "warn";
        const disabled = online ? "" : "disabled";
        const ver = c.version ? `v${esc(c.version)}` : "unknown";
        const verPill = c.outdated
          ? `<span class="pill warn" title="Update available">Update · ${ver}</span>`
          : c.version
            ? `<span class="pill soft">${ver}</span>`
            : "";
        const lockPill = locked
          ? `<span class="pill warn" title="Volume is locked">Locked ${c.locked_volume != null ? c.locked_volume : c.volume}%</span>`
          : "";
        const hdmiArmed = c.hdmi_schedule && c.hdmi_schedule.video_id;
        const hdmiPill = hdmiArmed
          ? `<span class="pill warn" title="Next HDMI plug will play this video">HDMI · ${esc(c.hdmi_schedule.name || "video")}</span>`
          : "";
        const videoPill = c.video_playing ? `<span class="pill live">Video</span>` : "";
        const nowPlaying =
          c.playing && c.playing_name
            ? `<span class="pill live now-playing" title="Now playing: ${esc(c.playing_name)}">▶ ${esc(c.playing_name)}</span>`
            : "";
        const outputs = Array.isArray(c.output_devices) ? c.output_devices : [];
        const outputOptions = outputs
          .map(
            (d) =>
              `<option value="${esc(d.id)}" ${d.default ? "selected" : ""}>${esc(d.name)}${d.default ? " (current)" : ""}</option>`
          )
          .join("");
        const outputBlock = outputs.length
          ? `<label class="muted small">Sound output</label>
             <div class="inline-range">
               <select class="field" data-act="output-select" data-id="${c.client_id}" ${disabled}>${outputOptions}</select>
               <button type="button" class="btn secondary" data-act="set-output" data-id="${c.client_id}" ${disabled}>Set output</button>
             </div>`
          : "";
        return `<article class="device-card ${selected} ${outdatedCls}" data-id="${c.client_id}">
          <div class="device-head">
            <label>
              <input type="checkbox" data-act="pick" data-id="${c.client_id}" ${checked} ${disabled}>
              <div class="item-main">
                <strong>${esc(c.name)}</strong>
                <span>${esc(c.hostname)} · ${c.volume}%</span>
              </div>
            </label>
            <div class="device-pills">
              <span class="pill ${pill}">${status}</span>
              ${nowPlaying}
              ${videoPill}
              ${lockPill}
              ${hdmiPill}
              ${verPill}
            </div>
          </div>
          <div class="device-actions">
            <button type="button" class="btn primary" data-act="play-one" data-id="${c.client_id}" ${disabled}>Play</button>
            <button type="button" class="btn secondary" data-act="stop-one" data-id="${c.client_id}" ${disabled}>Stop</button>
            <button type="button" class="btn secondary" data-act="toggle-lock" data-id="${c.client_id}" ${disabled}>${locked ? "Unlock volume" : "Lock volume"}</button>
            <button type="button" class="btn secondary" data-act="hdmi-arm" data-id="${c.client_id}" ${disabled}>${hdmiArmed ? "Clear HDMI video" : "Arm HDMI video"}</button>
            ${
              c.outdated
                ? `<button type="button" class="btn secondary" data-act="update-one" data-id="${c.client_id}" ${disabled}>Update</button>`
                : ""
            }
            <button type="button" class="btn ghost" data-act="toggle" data-id="${c.client_id}">${opened ? "Less" : "More"}</button>
          </div>
          <div class="device-more ${opened ? "" : "hidden"}">
            <div class="inline-range">
              <input type="range" min="0" max="100" value="${c.volume}" data-act="vol-range" data-id="${c.client_id}" ${disabled} aria-label="Volume">
              <button type="button" class="btn secondary" data-act="set-vol" data-id="${c.client_id}" ${disabled}>Set</button>
            </div>
            <p class="muted small">${locked ? "Volume is locked. Changing it updates the locked level." : "Lock volume to prevent this PC from changing it."}</p>
            <p class="muted small">${hdmiArmed ? `HDMI armed: ${esc(c.hdmi_schedule.name || "video")} plays once on next plug-in.` : "Arm HDMI video uses the selected video from the Videos tab."}</p>
            ${outputBlock}
            <input type="text" class="field" data-act="rename-input" data-id="${c.client_id}" value="${esc(c.name)}" placeholder="Device name">
            <button type="button" class="btn secondary" data-act="rename" data-id="${c.client_id}">Save name</button>
            <input type="text" class="field" data-act="cmd-input" data-id="${c.client_id}" placeholder="Command for this device" ${disabled}>
            <button type="button" class="btn secondary" data-act="run-one" data-id="${c.client_id}" ${disabled}>Run</button>
            <pre class="output" style="min-height:80px;max-height:140px">${esc(formatExec(c.last_exec) || "No output yet.")}</pre>
            <button type="button" class="btn ghost" data-act="remove" data-id="${c.client_id}">Remove</button>
          </div>
        </article>`;
      })
      .join("");
    updateHero();
  }

  function renderSecurity() {
    if (!ui.securityBanner) return;
    const s = state.security;
    const issues = [];
    if (s && s.default_password) issues.push("the default admin password");
    if (s && s.default_token) issues.push("the default client token");
    if (!issues.length) {
      ui.securityBanner.classList.add("hidden");
      return;
    }
    if (ui.securityBannerText) {
      const list =
        issues.length === 1 ? issues[0] : issues.slice(0, -1).join(", ") + " and " + issues[issues.length - 1];
      ui.securityBannerText.textContent =
        `This server still uses ${list}. Anyone who reaches it can control your devices.` +
        (s.default_token ? " Set REMOSPEAKER_CLIENT_TOKEN and restart to rotate the token." : "");
    }
    if (ui.securityBannerBtn) {
      ui.securityBannerBtn.classList.toggle("hidden", !(s && s.default_password));
    }
    ui.securityBanner.classList.remove("hidden");
  }

  function renderBuildInfo() {
    if (!ui.clientBuildInfo) return;
    const b = state.clientBuild;
    if (!b) {
      ui.clientBuildInfo.textContent = "";
      return;
    }
    if (!b.available) {
      ui.clientBuildInfo.textContent = "Client binary not found on server. Build with scripts/build_client.ps1.";
      return;
    }
    const sizeMb = (Number(b.size || 0) / (1024 * 1024)).toFixed(1);
    ui.clientBuildInfo.textContent = `Server client build ${b.version || "?"} · ${sizeMb} MB · auto-update enabled`;
  }

  async function refresh() {
    const data = await api("/api/status");
    state.clients = data.clients || [];
    state.audioFiles = data.audio_files || [];
    state.videoFiles = data.video_files || [];
    state.forcedVolume = data.forced_volume ?? 80;
    state.clientBuild = data.client_build || null;
    state.security = data.security || null;
    applyBranding(data.app_name);
    if (data.current_audio_name) state.currentAudioName = data.current_audio_name;
    if (data.current_audio_id) state.selectedAudioId = data.current_audio_id;
    if (data.current_video_name) state.currentVideoName = data.current_video_name;
    if (data.current_video_id) state.selectedVideoId = data.current_video_id;
    ensureSelectedAudio();
    ensureSelectedVideo();
    renderAudio();
    renderVideos();
    renderClients(true);
    renderBuildInfo();
    renderSecurity();
    updateHero();
  }

  async function refreshStandalone() {
    try {
      const data = await fetch("/api/standalone/status").then((r) => r.json());
      applyBranding(data.app_name);
      const label = data.ready
        ? "Installer ready"
        : data.building
          ? "Building installer"
          : data.can_build
            ? "Builds on first download"
            : "Installer files missing";
      if (ui.standaloneStatus) {
        ui.standaloneStatus.textContent = label;
        ui.standaloneStatus.className = "pill " + (data.ready ? "live" : "soft");
      }
      if (ui.loginStandaloneStatus) ui.loginStandaloneStatus.textContent = label;
    } catch {
      if (ui.standaloneStatus) ui.standaloneStatus.textContent = "Installer status unknown";
    }
  }

  function connectWs() {
    if (!state.token) return;
    if (state.ws) {
      try {
        state.ws.close();
      } catch {}
    }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/admin?token=${encodeURIComponent(state.token)}`);
    state.ws = ws;
    ws.onopen = () => setLive(true);
    ws.onclose = () => {
      setLive(false);
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = setTimeout(connectWs, 2000);
    };
    ws.onerror = () => {
      try {
        ws.close();
      } catch {}
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "clients") {
          state.clients = msg.clients || [];
          if (typeof msg.forced_volume === "number") state.forcedVolume = msg.forced_volume;
          if (msg.current_audio_id) state.selectedAudioId = msg.current_audio_id;
          if (msg.current_audio_name) state.currentAudioName = msg.current_audio_name;
          renderClients(false);
          updateHero();
        } else if (msg.type === "exec_result" && msg.result) {
          const c = state.clients.find((x) => x.client_id === msg.result.client_id);
          if (c) {
            c.last_exec = msg.result;
            renderClients(false);
          }
        }
      } catch {}
    };
  }

  async function play(ids) {
    if (state.busy) return;
    const audioId = ensureSelectedAudio();
    if (!audioId) {
      setTab("play");
      toast("Add an MP3 first", "error");
      return;
    }
    state.busy = true;
    try {
      const body = { audio_id: audioId };
      if (ids && ids.length) body.client_ids = ids;
      const data = await api("/api/play", { method: "POST", body });
      toast(`Playing on ${data.sent} device${data.sent === 1 ? "" : "s"}`, "ok");
      renderAudio();
      updateHero();
    } catch (e) {
      toast(e.message || "Play failed", "error");
    } finally {
      state.busy = false;
    }
  }

  async function playVideo(ids) {
    if (state.busy) return;
    const videoId = ensureSelectedVideo();
    if (!videoId) {
      setTab("videos");
      toast("Add an MP4 first", "error");
      return;
    }
    state.busy = true;
    try {
      const body = { video_id: videoId };
      if (ids && ids.length) body.client_ids = ids;
      const data = await api("/api/video/play", { method: "POST", body });
      toast(`Fullscreen video on ${data.sent} device${data.sent === 1 ? "" : "s"}`, "ok");
      renderVideos();
    } catch (e) {
      toast(e.message || "Video play failed", "error");
    } finally {
      state.busy = false;
    }
  }

  async function scheduleHdmi(ids, clear) {
    try {
      const body = { clear: !!clear };
      if (ids && ids.length) body.client_ids = ids;
      if (!clear) {
        const videoId = ensureSelectedVideo();
        if (!videoId) {
          setTab("videos");
          toast("Select a video first", "error");
          return;
        }
        body.video_id = videoId;
      }
      const data = await api("/api/video/hdmi-schedule", { method: "POST", body });
      toast(
        clear
          ? `HDMI schedule cleared on ${data.sent} device${data.sent === 1 ? "" : "s"}`
          : `HDMI armed on ${data.sent} device${data.sent === 1 ? "" : "s"}`,
        "ok"
      );
      await refresh();
    } catch (e) {
      toast(e.message || "HDMI schedule failed", "error");
    }
  }

  async function stop(ids) {
    if (state.busy) return;
    state.busy = true;
    try {
      const body = ids && ids.length ? { client_ids: ids } : {};
      const data = await api("/api/stop", { method: "POST", body });
      toast(`Stopped ${data.sent} device${data.sent === 1 ? "" : "s"}`, "ok");
    } catch (e) {
      toast(e.message || "Stop failed", "error");
    } finally {
      state.busy = false;
    }
  }

  async function setVolume(volume, ids) {
    try {
      const body = { volume };
      if (ids && ids.length) body.client_ids = ids;
      const data = await api("/api/volume", { method: "POST", body });
      if (!ids) state.forcedVolume = data.volume;
      toast(`Volume set to ${data.volume}%`, "ok");
      updateHero();
    } catch (e) {
      toast(e.message || "Volume failed", "error");
    }
  }

  async function setVolumeLock(locked, ids, volume) {
    try {
      const body = { locked: !!locked };
      if (ids && ids.length) body.client_ids = ids;
      if (volume != null && !Number.isNaN(Number(volume))) body.volume = Number(volume);
      const data = await api("/api/volume/lock", { method: "POST", body });
      toast(
        locked
          ? `Volume locked on ${data.sent} device${data.sent === 1 ? "" : "s"}`
          : `Volume unlocked on ${data.sent} device${data.sent === 1 ? "" : "s"}`,
        "ok"
      );
      await refresh();
    } catch (e) {
      toast(e.message || "Lock failed", "error");
    }
  }

  async function pushUpdate(ids) {
    try {
      const body = ids && ids.length ? { client_ids: ids } : {};
      const data = await api("/api/clients/update", { method: "POST", body });
      toast(`Update sent to ${data.sent} device${data.sent === 1 ? "" : "s"}`, "ok");
    } catch (e) {
      toast(e.message || "Update failed", "error");
    }
  }

  async function runCommand(command, ids) {
    const timeout = Number(ui.remoteTimeout && ui.remoteTimeout.value) || 30;
    if (ui.runRemoteBtn) ui.runRemoteBtn.disabled = true;
    try {
      const body = { command, timeout };
      if (ids && ids.length) body.client_ids = ids;
      const data = await api("/api/exec", { method: "POST", body });
      const blocks = (data.results || []).map((r) => {
        return `=== ${r.name || r.client_id} ===\n${formatExec(r)}`;
      });
      const chunk = `> ${command}\n` + blocks.join("\n\n");
      if (ui.remoteOutput) {
        ui.remoteOutput.textContent = (ui.remoteOutput.textContent ? ui.remoteOutput.textContent + "\n\n" : "") + chunk;
        ui.remoteOutput.scrollTop = ui.remoteOutput.scrollHeight;
      }
      for (const r of data.results || []) {
        const c = state.clients.find((x) => x.client_id === r.client_id);
        if (c) c.last_exec = r;
      }
      renderClients(false);
      toast("Command finished", "ok");
    } catch (e) {
      toast(e.message || "Command failed", "error");
    } finally {
      if (ui.runRemoteBtn) ui.runRemoteBtn.disabled = false;
    }
  }

  function downloadInstaller() {
    // Cache-bust so a CDN in front of the server never serves a stale installer.
    window.location.href = `/download/standalone.exe?v=${Date.now()}`;
    toast("Download started", "ok");
    setTimeout(refreshStandalone, 1500);
  }

  function scheduleVolumeApply() {
    clearTimeout(state.volumeTimer);
    state.volumeTimer = setTimeout(() => {
      if (!ui.volumeSlider) return;
      const v = Number(ui.volumeSlider.value);
      if (v === state.forcedVolume) return;
      setVolume(v, null);
    }, 350);
  }

  function looksLikeAudio(file) {
    const name = (file && file.name ? file.name : "").toLowerCase();
    const type = (file && file.type ? file.type : "").toLowerCase();
    return name.endsWith(".mp3") || type.includes("audio/mpeg") || type.includes("audio/mp3");
  }

  function looksLikeVideo(file) {
    const name = (file && file.name ? file.name : "").toLowerCase();
    const type = (file && file.type ? file.type : "").toLowerCase();
    return (
      name.endsWith(".mp4") ||
      name.endsWith(".m4v") ||
      type.includes("video/mp4") ||
      type.includes("video/x-m4v") ||
      type === "application/mp4"
    );
  }

  async function uploadSelectedFile() {
    const file = ui.audioFile && ui.audioFile.files && ui.audioFile.files[0];
    if (!file) return;
    if (!looksLikeAudio(file)) {
      if (ui.audioFile) ui.audioFile.value = "";
      return toast("Please choose an MP3 file", "error");
    }
    const fd = new FormData();
    fd.append("file", file, file.name || "track.mp3");
    toast(`Uploading ${file.name}...`);
    try {
      const data = await api("/api/upload", { method: "POST", body: fd });
      state.selectedAudioId = data.id;
      state.currentAudioName = data.name;
      if (ui.audioFile) ui.audioFile.value = "";
      await refresh();
      toast(`Added ${data.name}`, "ok");
    } catch (e) {
      toast(e.message || "Upload failed", "error");
    }
  }

  async function uploadSelectedVideo() {
    const file = ui.videoFile && ui.videoFile.files && ui.videoFile.files[0];
    if (!file) return;
    if (!looksLikeVideo(file)) {
      if (ui.videoFile) ui.videoFile.value = "";
      return toast("Please choose an MP4 file", "error");
    }
    const fd = new FormData();
    fd.append("file", file, file.name || "video.mp4");
    toast(`Uploading ${file.name}...`);
    try {
      const data = await api("/api/upload", { method: "POST", body: fd });
      state.selectedVideoId = data.id;
      state.currentVideoName = data.name;
      if (ui.videoFile) ui.videoFile.value = "";
      await refresh();
      toast(`Added ${data.name}`, "ok");
      setTab("videos");
    } catch (e) {
      toast(e.message || "Upload failed", "error");
    }
  }

  function installCommand() {
    return `irm ${location.origin}/install.ps1 | iex`;
  }

  function wireOneliner(codeEl, btnEl) {
    if (codeEl) codeEl.textContent = installCommand();
    on(btnEl, "click", async () => {
      try {
        await navigator.clipboard.writeText(installCommand());
        toast("Command copied", "ok");
      } catch {
        const sel = window.getSelection();
        if (codeEl && sel) {
          const range = document.createRange();
          range.selectNodeContents(codeEl);
          sel.removeAllRanges();
          sel.addRange(range);
        }
        toast("Press Ctrl+C to copy", "error");
      }
    });
  }

  function bind() {
    document.querySelectorAll(".tab").forEach((el) => {
      on(el, "click", () => setTab(el.getAttribute("data-tab")));
    });

    wireOneliner(ui.installOneliner, ui.copyOnelinerBtn);
    wireOneliner(ui.loginInstallOneliner, ui.loginCopyOnelinerBtn);

    on(ui.loginForm, "submit", async (e) => {
      e.preventDefault();
      if (ui.loginError) ui.loginError.textContent = "";
      try {
        const data = await api("/api/login", {
          method: "POST",
          body: { password: ui.password ? ui.password.value : "" },
        });
        state.token = data.token;
        localStorage.setItem("remospeaker_token", state.token);
        showApp();
        await refresh();
        connectWs();
        refreshStandalone();
      } catch (err) {
        if (ui.loginError) ui.loginError.textContent = err.message || "Wrong password";
      }
    });

    on(ui.logoutBtn, "click", () => logout(true));
    on(ui.securityBannerBtn, "click", () => {
      setTab("setup");
      if (ui.currentPassword) ui.currentPassword.focus();
    });
    on(ui.loginDownloadBtn, "click", downloadInstaller);
    on(ui.downloadStandaloneBtn, "click", downloadInstaller);

    on(ui.rebuildStandaloneBtn, "click", async () => {
      ui.rebuildStandaloneBtn.disabled = true;
      ui.rebuildStandaloneBtn.textContent = "Building…";
      try {
        await api("/api/standalone/build", { method: "POST", body: {} });
        toast("Installer rebuilt", "ok");
        await refreshStandalone();
      } catch (e) {
        toast(e.message || "Rebuild failed", "error");
      } finally {
        ui.rebuildStandaloneBtn.disabled = false;
        ui.rebuildStandaloneBtn.textContent = "Rebuild";
      }
    });

    on(ui.playAllBtn, "click", () => play(null));
    on(ui.stopAllBtn, "click", () => stop(null));
    on(ui.playSelectedBtn, "click", () => {
      const ids = selectedOnline();
      if (!ids.length) return toast("Select at least one online device", "error");
      play(ids);
    });
    on(ui.stopSelectedBtn, "click", () => {
      const ids = selectedOnline();
      if (!ids.length) return toast("Select at least one online device", "error");
      stop(ids);
    });
    on(ui.lockSelectedBtn, "click", () => {
      const ids = selectedOnline();
      if (!ids.length) return toast("Select at least one online device", "error");
      setVolumeLock(true, ids, state.forcedVolume);
    });
    on(ui.unlockSelectedBtn, "click", () => {
      const ids = selectedOnline();
      if (!ids.length) return toast("Select at least one online device", "error");
      setVolumeLock(false, ids);
    });

    on(ui.volumeSlider, "input", () => {
      if (ui.volumeValue && ui.volumeSlider) {
        ui.volumeValue.textContent = `${ui.volumeSlider.value}%`;
      }
    });
    on(ui.volumeSlider, "change", scheduleVolumeApply);
    on(ui.volumeSlider, "pointerup", scheduleVolumeApply);

    on(ui.updateClientsBtn, "click", () => {
      const ids = outdatedOnline();
      if (!ids.length) return toast("All online devices are up to date");
      pushUpdate(ids);
    });
    on(ui.updateAllBtn, "click", () => {
      const ids = outdatedOnline();
      if (!ids.length) return toast("All online devices are up to date");
      pushUpdate(ids);
    });

    on(ui.addAudioBtn, "click", () => {
      if (ui.audioFile) ui.audioFile.click();
    });
    on(ui.audioFile, "change", uploadSelectedFile);
    on(ui.addVideoBtn, "click", () => {
      if (ui.videoFile) ui.videoFile.click();
    });
    on(ui.videoFile, "change", uploadSelectedVideo);
    on(ui.playVideoAllBtn, "click", () => playVideo(null));
    on(ui.playVideoSelectedBtn, "click", () => {
      const ids = selectedOnline();
      if (!ids.length) return toast("Select at least one online device", "error");
      playVideo(ids);
    });

    on(ui.videoList, "click", async (e) => {
      const btn = e.target.closest("[data-act]");
      if (!btn || !ui.videoList.contains(btn)) return;
      const act = btn.getAttribute("data-act");
      const id = btn.getAttribute("data-id");
      if (act === "select-video") {
        state.selectedVideoId = id;
        const f = state.videoFiles.find((a) => a.id === id);
        if (f) state.currentVideoName = f.name;
        renderVideos();
        toast("Video ready", "ok");
      } else if (act === "play-video") {
        state.selectedVideoId = id;
        await playVideo(null);
        renderVideos();
      } else if (act === "delete-video") {
        if (!confirm("Delete this video?")) return;
        try {
          await api(`/api/audio/${id}`, { method: "DELETE" });
          if (state.selectedVideoId === id) state.selectedVideoId = null;
          await refresh();
          toast("Video deleted", "ok");
        } catch (err) {
          toast(err.message || "Delete failed", "error");
        }
      }
    });

    on(ui.audioList, "click", async (e) => {
      const btn = e.target.closest("[data-act]");
      if (!btn || !ui.audioList.contains(btn)) return;
      const act = btn.getAttribute("data-act");
      const id = btn.getAttribute("data-id");
      if (act === "select-audio") {
        state.selectedAudioId = id;
        const f = state.audioFiles.find((a) => a.id === id);
        if (f) state.currentAudioName = f.name;
        renderAudio();
        updateHero();
        toast("Track ready", "ok");
      } else if (act === "play-audio") {
        state.selectedAudioId = id;
        await play(null);
        renderAudio();
      } else if (act === "delete-audio") {
        if (!confirm("Delete this track?")) return;
        try {
          await api(`/api/audio/${id}`, { method: "DELETE" });
          if (state.selectedAudioId === id) state.selectedAudioId = null;
          await refresh();
          toast("Track deleted", "ok");
        } catch (err) {
          toast(err.message || "Delete failed", "error");
        }
      }
    });

    on(ui.clientSearch, "input", () => {
      state.search = (ui.clientSearch && ui.clientSearch.value) || "";
      renderClients(true);
    });

    on(ui.selectAllBtn, "click", () => {
      state.clients.forEach((c) => {
        if (c.status === "online") state.selected.add(c.client_id);
      });
      renderClients(true);
    });

    on(ui.clearSelectBtn, "click", () => {
      state.selected.clear();
      renderClients(true);
    });

    on(ui.clientList, "click", async (e) => {
      const btn = e.target.closest("[data-act]");
      if (!btn || !ui.clientList.contains(btn)) return;
      const act = btn.getAttribute("data-act");
      const id = btn.getAttribute("data-id");
      if (!id) return;

      if (act === "toggle") {
        if (state.open.has(id)) state.open.delete(id);
        else state.open.add(id);
        renderClients(true);
        return;
      }
      if (act === "play-one") return play([id]);
      if (act === "stop-one") return stop([id]);
      if (act === "update-one") return pushUpdate([id]);
      if (act === "toggle-lock") {
        const client = state.clients.find((x) => x.client_id === id);
        const locked = client ? !!client.volume_locked : false;
        const card = btn.closest(".device-card");
        const range = card && card.querySelector('[data-act="vol-range"]');
        const volume = range
          ? Number(range.value)
          : client
            ? client.volume
            : state.forcedVolume;
        return setVolumeLock(!locked, [id], volume);
      }
      if (act === "hdmi-arm") {
        const client = state.clients.find((x) => x.client_id === id);
        const armed = client && client.hdmi_schedule && client.hdmi_schedule.video_id;
        if (armed) return scheduleHdmi([id], true);
        return scheduleHdmi([id], false);
      }
      if (act === "set-vol") {
        const card = btn.closest(".device-card");
        const range = card && card.querySelector('[data-act="vol-range"]');
        const volume = range ? Number(range.value) : 80;
        return setVolume(volume, [id]);
      }
      if (act === "set-output") {
        const card = btn.closest(".device-card");
        const sel = card && card.querySelector('[data-act="output-select"]');
        const deviceId = sel ? sel.value : "";
        if (!deviceId) return toast("No output device selected", "error");
        const name = sel && sel.options[sel.selectedIndex] ? sel.options[sel.selectedIndex].text : "";
        try {
          await api(`/api/clients/${id}/output`, { method: "POST", body: { device_id: deviceId } });
          toast(`Output set to ${name.replace(/ \(current\)$/, "")}`, "ok");
        } catch (err) {
          toast(err.message || "Set output failed", "error");
        }
        return;
      }
      if (act === "rename") {
        const card = btn.closest(".device-card");
        const input = card && card.querySelector('[data-act="rename-input"]');
        const name = input ? input.value.trim() : "";
        if (!name) return toast("Name cannot be empty", "error");
        try {
          await api(`/api/clients/${id}`, { method: "PATCH", body: { name } });
          toast("Name saved", "ok");
        } catch (err) {
          toast(err.message || "Rename failed", "error");
        }
        return;
      }
      if (act === "run-one") {
        const card = btn.closest(".device-card");
        const input = card && card.querySelector('[data-act="cmd-input"]');
        const command = input ? input.value.trim() : "";
        if (!command) return toast("Enter a command", "error");
        return runCommand(command, [id]);
      }
      if (act === "remove") {
        try {
          await api(`/api/clients/${id}`, { method: "DELETE" });
          state.selected.delete(id);
          state.open.delete(id);
          toast("Removed", "ok");
        } catch (err) {
          toast(err.message || "Remove failed", "error");
        }
      }
    });

    on(ui.clientList, "change", (e) => {
      const t = e.target;
      if (!(t instanceof HTMLInputElement)) return;
      if (t.getAttribute("data-act") !== "pick") return;
      const id = t.getAttribute("data-id");
      if (!id) return;
      if (t.checked) state.selected.add(id);
      else state.selected.delete(id);
      const card = t.closest(".device-card");
      if (card) card.classList.toggle("selected", t.checked);
      updateHero();
    });

    on(ui.runRemoteBtn, "click", () => {
      const command = ui.remoteCommand ? ui.remoteCommand.value.trim() : "";
      if (!command) return toast("Enter a command", "error");
      const ids = selectedOnline();
      runCommand(command, ids.length ? ids : null);
    });

    on(ui.remoteCommand, "keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (ui.runRemoteBtn) ui.runRemoteBtn.click();
      }
    });

    on(ui.clearOutputBtn, "click", () => {
      if (ui.remoteOutput) ui.remoteOutput.textContent = "";
    });

    on(ui.passwordForm, "submit", async (e) => {
      e.preventDefault();
      if (ui.passwordError) ui.passwordError.textContent = "";
      if (ui.newPassword.value !== ui.confirmPassword.value) {
        if (ui.passwordError) ui.passwordError.textContent = "Passwords do not match";
        return;
      }
      try {
        await api("/api/settings/password", {
          method: "POST",
          body: {
            current_password: ui.currentPassword.value,
            new_password: ui.newPassword.value,
          },
        });
        ui.passwordForm.reset();
        toast("Password changed. Sign in again.", "ok");
        logout(false);
      } catch (err) {
        if (ui.passwordError) ui.passwordError.textContent = err.message || "Could not change password";
      }
    });
  }

  async function boot() {
    bind();
    refreshStandalone();
    if (!state.token) {
      showLogin();
      return;
    }
    try {
      showApp();
      await refresh();
      connectWs();
    } catch {
      logout(false);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      boot().catch((e) => toast(e.message || "Failed to start", "error"));
    });
  } else {
    boot().catch((e) => toast(e.message || "Failed to start", "error"));
  }
})();
