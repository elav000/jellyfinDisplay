import { $, element, text, status, renderList, requestCommand } from "./ui.js";

export function createJellyfin({ openPanel, backPanel, send, displayTime }) {
  const playing = $("#playing");
  const albumArt = $("#album-art");
  const mediaText = $(".media-text");
  const playbackControls = $("#playback-controls");
  const playbackButtons = playbackControls.querySelectorAll("button");
  const playPause = $("#play-pause");
  const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const marqueeFields = ["title", "subtitle", "album", "track-details"].map((id) => ({
    field: $("#" + id), content: $("#" + id + "-text"), signature: "", distance: 0, animation: null,
    fitTitle: id === "title",
  }));
  const DEFAULT_COVER_STYLE = { fit: "cover", radius: 10, edge: 0 };
  const DEFAULT_TITLE_SCROLL = { repeat: "once", speed: 42 };
  const SCROLL_PASSES = { once: 1, twice: 2, continuous: Infinity };
  const deviceStates = {
    playing: "Playing", paused: "Paused", idle: "Idle", offline: "Not reporting",
    unknown: "Unknown", stale: "Signal stale", ambiguous: "Multiple sessions",
  };
  const sampleRateFormat = new Intl.NumberFormat([], { maximumFractionDigits: 2 });

  let snapshot = null;
  let online = false;
  let active = false;
  let progressTimer = null;
  let playbackAnchor = null;
  let mainAction = null;
  let renameDeviceId = null;
  let artworkUrl = null;
  let artworkRetryAt = 0;
  let coverDraft = null;
  let appliedCoverStyle = null;
  let marqueeFrame = null;
  let sendingPlayback = false;

  function scrollSettings(item) {
    return item.fitTitle ? snapshot?.titleScroll ?? DEFAULT_TITLE_SCROLL : DEFAULT_TITLE_SCROLL;
  }

  function playMarquee(item, autoplay = false) {
    if (!item.distance) return;
    item.animation?.cancel();
    const rtl = getComputedStyle(item.field).direction === "rtl";
    if (reduceMotion.matches || snapshot?.titleScroll?.reduceMotion) {
      if (!autoplay) item.field.scrollLeft = item.field.scrollLeft ? 0 : item.distance * (rtl ? -1 : 1);
      return;
    }
    item.field.scrollLeft = 0;
    const settings = scrollSettings(item);
    const hold = 700;
    const travel = Math.max(250, item.distance / settings.speed * 1000);
    const duration = travel + hold * 2;
    const iterations = autoplay ? SCROLL_PASSES[settings.repeat] : 1;
    const end = `translateX(${item.distance * (rtl ? 1 : -1)}px)`;
    item.animation = item.content.animate([
      { transform: "translateX(0)", offset: 0 },
      { transform: "translateX(0)", offset: hold / duration },
      { transform: end, offset: (hold + travel) / duration },
      { transform: end, offset: 1 },
    ], { duration, iterations });
  }

  function refreshMarquees() {
    marqueeFrame = null;
    if (!active || playing.hidden || (artworkUrl && albumArt.hidden && artworkRetryAt === Infinity)) return;
    const layout = playing.dataset.layout;
    for (const item of marqueeFields) {
      const { field, content } = item;
      const width = field.clientWidth;
      const settings = scrollSettings(item);
      const signature = `${layout}/${width}/${innerWidth}/${innerHeight}/${settings.repeat}/${settings.speed}/${Boolean(snapshot?.titleScroll?.reduceMotion)}/${content.textContent}`;
      if (!width || signature === item.signature) continue;
      item.signature = signature;
      item.animation?.cancel();
      field.scrollLeft = 0;
      field.classList.remove("marquee");
      if (item.fitTitle) {
        field.style.removeProperty("--fitted-title-size");
        const textWidth = content.getBoundingClientRect().width;
        if (layout !== "large-cover" && textWidth > width) {
          const baseSize = parseFloat(getComputedStyle(field).fontSize);
          const minimum = Math.max(32, baseSize * .72);
          const fittedSize = Math.max(minimum, baseSize * (width - 2) / textWidth);
          field.style.setProperty("--fitted-title-size", `${fittedSize.toFixed(2)}px`);
        }
      }
      const overflow = field.scrollWidth > width + 1;
      field.classList.toggle("marquee", overflow);
      item.distance = overflow ? Math.max(0, content.scrollWidth - width) : 0;
      if (item.distance) {
        field.tabIndex = 0;
        field.setAttribute("aria-description", "Click, tap, or press Enter to replay the scrolling text.");
        playMarquee(item, true);
      } else {
        field.removeAttribute("tabindex");
        field.removeAttribute("aria-description");
      }
    }
  }

  function scheduleMarquees() {
    if (marqueeFrame === null) marqueeFrame = requestAnimationFrame(refreshMarquees);
  }

  function selectedDevice() {
    return snapshot?.devices.find((device) => device.id === snapshot.selected);
  }

  function duration(seconds) {
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor(seconds / 60) % 60;
    const remainder = String(Math.floor(seconds) % 60).padStart(2, "0");
    return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${remainder}` : `${minutes}:${remainder}`;
  }

  function runtimeLabel(seconds) {
    const minutes = Math.round(seconds / 60);
    const hours = Math.floor(minutes / 60);
    return hours ? `${hours}h ${minutes % 60}m` : `${minutes} min`;
  }

  function streamBadge(play = {}) {
    const depth = play.bitDepth;
    const rate = play.sampleRate ? sampleRateFormat.format(play.sampleRate / 1000) : "";
    const resolution = depth && rate ? `${depth}/${rate}` : [depth ? `${depth}-bit` : "", rate ? `${rate} kHz` : ""].filter(Boolean).join(" ");
    const format = [play.audioCodec?.toUpperCase(), resolution].filter(Boolean).join(" ") || play.diagnostics || "";
    const badge = $("#stream-badge");
    text("#stream-badge", format);
    badge.hidden = !format;
    badge.title = [play.audioCodec?.toUpperCase() || play.diagnostics, depth ? `${depth}-bit` : "", rate ? `${rate} kHz` : ""].filter(Boolean).join(" · ");
  }

  function renderProgress() {
    const anchor = playbackAnchor;
    if (!anchor) return;
    const { play, at } = anchor;
    const value = play.position === null ? null :
      Math.min(play.runtime ?? Infinity, play.position + Math.min((performance.now() - at) / 1000, play.advanceFor));
    const hasRange = value !== null && play.runtime !== null;
    $("#progress").hidden = !hasRange;
    if (hasRange) $("#progress").value = value / play.runtime;
    $("#elapsed").hidden = value === null;
    $("#remaining").hidden = !hasRange && !play.live;
    text("#elapsed", value === null ? "" : duration(value));
    text("#remaining", hasRange ? "−" + duration(play.runtime - value) : (play.live ? "Live" : ""));
    $("#timeline").hidden = value === null && !play.live;
  }

  function renderArtwork(url = null) {
    if (url === artworkUrl && (!url || performance.now() < artworkRetryAt)) return;
    artworkUrl = url;
    albumArt.hidden = true;
    if (url) {
      artworkRetryAt = Infinity;
      albumArt.src = url;
    } else {
      albumArt.removeAttribute("src");
    }
  }

  function updateLayout() {
    const layout = snapshot?.playbackLayout === "large-cover" && !albumArt.hidden ? "large-cover" : "side-by-side";
    if (playing.dataset.layout === layout) return;
    playing.dataset.layout = layout;
    scheduleMarquees();
  }

  function applyCoverStyle(style = snapshot?.coverStyle ?? DEFAULT_COVER_STYLE) {
    if (appliedCoverStyle?.fit === style.fit && appliedCoverStyle.radius === style.radius && appliedCoverStyle.edge === style.edge) return;
    appliedCoverStyle = style;
    const root = document.documentElement;
    root.style.setProperty("--cover-fit", style.fit);
    root.style.setProperty("--cover-radius", `${style.radius}px`);
    root.style.setProperty("--cover-edge", `${style.edge}px`);
    root.dataset.coverSoft = String(style.edge > 0);
  }

  function previewCoverStyle() {
    coverDraft = { fit: $("#cover-fit").value, radius: Number($("#cover-radius").value), edge: Number($("#cover-edge").value) };
    text("#cover-radius-value", `${coverDraft.radius} px`);
    text("#cover-edge-value", `${coverDraft.edge} px`);
    applyCoverStyle(coverDraft);
  }

  function closeCoverPreview() {
    coverDraft = null;
    applyCoverStyle();
  }

  function renderCoverPreview() {
    const preview = $("#preview-art");
    const url = selectedDevice()?.playback?.artworkUrl ?? null;
    if (preview.getAttribute("src") === url) return;
    preview.hidden = true;
    if (url) preview.src = url;
    else preview.removeAttribute("src");
  }

  function message(title, detail, action = null, label = "", kicker = "PeekBead") {
    playing.hidden = true;
    playbackControls.hidden = true;
    text("#playback-error", "");
    $("#timeline").hidden = true;
    renderArtwork();
    streamBadge();
    $("#message").hidden = false;
    text("#message-kicker", kicker);
    text("#message-title", title);
    text("#message-detail", detail);
    mainAction = action;
    $("#message-action").hidden = !action;
    text("#message-action", label);
  }

  function renderJellyfin() {
    const device = selectedDevice();
    text("#footer-text", device?.name ?? "Jellyfin");
    if (!online) return message("Connecting to display", "Waiting for the local kiosk to reconnect.");
    if (snapshot.updatesPaused) return message("Jellyfin updates paused", "Resume updates in Settings to see playback again.", "jellyfinUpdates", "Open Settings");
    if (snapshot.status === "unconfigured") {
      if (snapshot.setup.state === "error") return message("Quick Connect needs attention", snapshot.setup.message, "setup", "Try Quick Connect again");
      return message("Connect to Jellyfin", "Approve a Quick Connect code from your Jellyfin account.", "setup", "Set up Quick Connect");
    }
    if (snapshot.status === "connecting") return message("Connecting to Jellyfin", "Looking for the Jellyfin server.");
    if (snapshot.status === "unauthenticated") return message("Sign in again", "Jellyfin rejected this display’s sign-in.", "setup", "Open Quick Connect");
    if (snapshot.status === "forbidden") return message("Access denied", "Check this display account’s permissions on Jellyfin.", "setup", "Jellyfin connection");
    if (snapshot.status === "unavailable") return message("Jellyfin unavailable", "The display will reconnect when the server is reachable.");
    if (!device && snapshot.devices.length === 0) {
      const detail = snapshot.shared ? "Start playback on a device that your Jellyfin account can see." :
        "Start playback under the display account, or enable shared device discovery in Jellyfin connection settings.";
      return message("No playback devices yet", detail, snapshot.shared ? "devices" : "setup", snapshot.shared ? "View devices" : "Jellyfin connection");
    }
    if (!device) return message("Choose a playback device", "Select the screen or speaker you want to follow.", "devices", "Choose device");
    if (device.state === "offline") return message("Device not reporting", "Playback will appear when Jellyfin reports this device again.", "devices", "View devices", device.name);
    if (device.state === "idle") return message(displayTime(new Date()), "Waiting for playback", null, "", device.name);
    if (device.state === "ambiguous") return message("Multiple playback sessions", "Jellyfin reported more than one playback session for this device.", "devices", "View devices", device.name);
    if (!device.playback) return message("Waiting for playback", "", null, "", device.name);

    const play = device.playback;
    playing.hidden = false;
    $("#message").hidden = true;
    const playbackLabel = { paused: "Paused", stale: "Last reported" }[device.state];
    $("#kind").hidden = !playbackLabel;
    text("#kind", playbackLabel);
    const titleChanged = text("#title-text", play.title);
    const music = play.type === "Music";
    const runtime = play.runtime ? runtimeLabel(play.runtime) : "";
    const subtitle = music ? play.artist ?? play.subtitle : [play.subtitle, runtime].filter(Boolean).join(" · ");
    const album = music ? play.album : "";
    const trackDetails = music ? [play.albumYear, runtime].filter(Boolean).join(" · ") : "";
    const subtitleChanged = text("#subtitle-text", subtitle);
    const albumChanged = text("#album-text", album);
    const trackDetailsChanged = text("#track-details-text", trackDetails);
    $("#subtitle").hidden = !subtitle;
    $("#album").hidden = !album;
    $("#track-details").hidden = !trackDetails;
    playbackControls.hidden = !device.canControlPlayback;
    const paused = device.state === "paused";
    playPause.dataset.paused = String(paused);
    playPause.title = paused ? "Play" : "Pause";
    playPause.setAttribute("aria-label", playPause.title);
    renderArtwork(play.artworkUrl);
    updateLayout();
    if (titleChanged || subtitleChanged || albumChanged || trackDetailsChanged) scheduleMarquees();
    streamBadge(play);
    renderProgress();
  }

  function renderDevices() {
    const devices = snapshot?.devices ?? [];
    const pinned = snapshot?.pinned;
    const selected = selectedDevice();
    const scope = snapshot?.shared ?
      "Showing devices from other Jellyfin accounts where available." : "Showing devices from the display account.";
    text("#device-help", devices.length ?
      (pinned ? "Unpin the selected device to switch to another." : scope) :
      `No devices reported yet. ${scope}`);
    const summaries = devices.map(({ playback, ...row }) => row);
    renderList($("#device-list"), summaries, (device) => {
      const row = element("li");
      const button = element("button", "", "device-row");
      button.type = "button";
      button.dataset.focusId = device.id;
      button.setAttribute("aria-pressed", String(selected?.id === device.id));
      button.disabled = !online || Boolean(pinned && pinned !== device.id);
      button.addEventListener("click", () => send("selection", { action: "select", id: device.id }));
      const names = element("span", "", "device-names");
      names.append(element("strong", device.name), element("small", [device.nickname && device.jellyfinName, device.client, device.user, device.title].filter(Boolean).join(" · ")));
      const label = element("span", "", "status");
      status(label, device.state, deviceStates[device.state]);
      button.append(names, label);
      row.append(button);
      return row;
    }, [pinned, selected?.id, online]);
    $("#device-actions").hidden = !selected;
    $("#pin-button").disabled = !online;
    $("#rename-button").disabled = !online;
    text("#pin-button", pinned ? "Unpin device" : "Pin selected device");
  }

  function renderSetup() {
    const setup = snapshot?.setup ?? {};
    const pending = ["starting", "waiting"].includes(setup.state);
    $("#setup-form").hidden = pending;
    $("#setup-wait").hidden = !pending;
    $("#setup-code").hidden = !setup.code;
    text("#setup-code", setup.code);
    text("#setup-instructions", setup.code ?
      "In Jellyfin, sign in to the account you want to use and enter this code under Settings → Quick Connect." :
      "Requesting a Quick Connect code…");
    text("#setup-result", setup.state === "done" ? "Jellyfin is connected." : setup.message);
    $("#setup-result").className = setup.state === "error" ? "error" : "muted";
  }

  function openCover() {
    const style = snapshot?.coverStyle ?? DEFAULT_COVER_STYLE;
    $("#cover-fit").value = style.fit;
    $("#cover-radius").value = style.radius;
    $("#cover-edge").value = style.edge;
    previewCoverStyle();
  }

  function openTitleScroll() {
    const settings = snapshot?.titleScroll ?? DEFAULT_TITLE_SCROLL;
    $("#title-scroll-repeat").value = settings.repeat;
    $("#title-scroll-reduce-motion").checked = Boolean(settings.reduceMotion);
    $("#title-scroll-speed").value = settings.speed;
    updateScrollSpeed();
  }

  function updateMarqueeVisibility() {
    const visible = active && !playing.hidden;
    for (const { animation } of marqueeFields) {
      if (!animation) continue;
      if (!visible && animation.playState === "running") animation.pause();
      if (visible && animation.playState === "paused") animation.play();
    }
  }

  function updateProgressTimer() {
    if (active && playbackAnchor?.play.advanceFor > 0) {
      progressTimer ??= setInterval(renderProgress, 150);
    } else {
      clearInterval(progressTimer);
      progressTimer = null;
    }
  }

  function canHideHeader() {
    return online && !snapshot.updatesPaused && snapshot.status === "ready" &&
      ["playing", "paused"].includes(selectedDevice()?.state);
  }

  function retainHiddenHeader(event) {
    return event.target instanceof Element &&
      event.target.closest("#title, .media-meta > p, .playback-buttons") &&
      (event.type === "pointerdown" || event.key === "Enter" || event.key === " ");
  }

  function sync(state, connected) {
    const previousScroll = snapshot?.titleScroll ?? DEFAULT_TITLE_SCROLL;
    if (state?.selected !== snapshot?.selected) text("#playback-error", "");
    snapshot = state;
    online = connected;
    const currentScroll = snapshot?.titleScroll ?? DEFAULT_TITLE_SCROLL;
    if (previousScroll.repeat !== currentScroll.repeat || previousScroll.speed !== currentScroll.speed || previousScroll.reduceMotion !== currentScroll.reduceMotion) scheduleMarquees();
    const play = online && selectedDevice()?.playback;
    playbackAnchor = play ? { play, at: performance.now() } : null;
    if (!coverDraft) applyCoverStyle();
    $("#connection-button").hidden = Boolean(snapshot?.demo);
    $("#jellyfin-updates-button").disabled = !online;
    text("#jellyfin-updates-button", snapshot?.updatesPaused ? "Resume Jellyfin updates" : "Pause Jellyfin updates");
    text("#jellyfin-updates-status", snapshot?.updatesPaused ? "Playback checks are paused on this kiosk." : "Playback checks run while the Jellyfin screen is visible.");
    updateProgressTimer();
  }

  function setActive(visible) {
    active = visible;
    updateMarqueeVisibility();
    updateProgressTimer();
    if (active) scheduleMarquees();
  }

  function clockUpdated(clock) {
    if (online && !snapshot.updatesPaused && snapshot.status === "ready" && selectedDevice()?.state === "idle") text("#message-title", clock);
  }

  $("#devices-button").onclick = () => openPanel("devices");
  for (const button of playbackButtons) {
    button.onclick = async () => {
      const device = selectedDevice();
      if (sendingPlayback || !active || playbackControls.hidden || !device?.canControlPlayback) return;
      sendingPlayback = true;
      for (const button of playbackButtons) button.setAttribute("aria-disabled", "true");
      text("#playback-error", "");
      try {
        await requestCommand("playback", { id: device.id, command: button.dataset.playback });
      } catch (error) {
        if (selectedDevice()?.id === device.id && !playbackControls.hidden) {
          text("#playback-error", error.message);
        }
      } finally {
        sendingPlayback = false;
        for (const button of playbackButtons) button.removeAttribute("aria-disabled");
      }
    };
  }
  $("#jellyfin-updates-button").onclick = () => send("jellyfin-updates", { paused: !snapshot.updatesPaused });
  $("#message-action").onclick = () => mainAction && openPanel(mainAction);
  albumArt.onload = () => {
    albumArt.hidden = !artworkUrl;
    updateLayout();
    scheduleMarquees();
  };
  albumArt.onerror = () => {
    albumArt.hidden = true;
    artworkRetryAt = performance.now() + 30000;
    updateLayout();
    scheduleMarquees();
  };
  $("#preview-art").onload = (event) => { event.target.hidden = false; };
  $("#preview-art").onerror = (event) => { event.target.hidden = true; };
  $("#cover-form").oninput = previewCoverStyle;
  $("#cover-form").onsubmit = async (event) => {
    event.preventDefault();
    if (await send("cover-style", coverDraft)) backPanel();
  };
  $("#playback-layout-form").onsubmit = async (event) => {
    event.preventDefault();
    if (await send("playback-layout", { layout: $("#playback-layout").value })) backPanel();
  };
  function updateScrollSpeed() {
    text("#title-scroll-speed-value", `${$("#title-scroll-speed").value} px/s`);
  }
  $("#title-scroll-speed").oninput = updateScrollSpeed;
  $("#title-scroll-form").onsubmit = async (event) => {
    event.preventDefault();
    const repeat = $("#title-scroll-repeat").value;
    const speed = Number($("#title-scroll-speed").value);
    const reduceMotion = $("#title-scroll-reduce-motion").checked;
    if (await send("title-scroll", { repeat, speed, reduceMotion })) backPanel();
  };
  $("#pin-button").onclick = () => {
    const selected = selectedDevice();
    if (selected) send("selection", { action: snapshot.pinned ? "unpin" : "pin", id: selected.id });
  };
  $("#rename-button").onclick = () => {
    const device = selectedDevice();
    if (!device) return;
    renameDeviceId = device.id;
    const input = $("#device-nickname");
    input.placeholder = device.jellyfinName;
    input.value = device.nickname ?? device.name;
    $("#reset-name").hidden = !device.nickname;
    openPanel("rename");
    input.focus();
    input.select();
  };
  async function saveNickname(name) {
    if (await send("selection", { action: "rename", id: renameDeviceId, name })) openPanel("devices");
  }
  $("#rename-form").onsubmit = (event) => {
    event.preventDefault();
    saveNickname($("#device-nickname").value);
  };
  $("#reset-name").onclick = () => saveNickname("");
  $("#setup-form").onsubmit = (event) => {
    event.preventDefault();
    send("setup", {
      action: "start", url: $("#server-url").value, shared: $("#shared-sessions").checked,
      allowAdmin: $("#allow-admin").checked,
    });
  };
  $("#cancel-setup").onclick = () => send("setup", { action: "reset" });
  new ResizeObserver(scheduleMarquees).observe(mediaText);
  window.addEventListener("resize", scheduleMarquees);
  for (const item of marqueeFields) {
    item.field.addEventListener("click", () => playMarquee(item));
    item.field.addEventListener("keydown", (event) => {
      if (item.distance && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault();
        playMarquee(item);
      }
    });
  }

  return {
    id: "jellyfin",
    name: "Jellyfin",
    brand: "Jellyfin",
    summary: "Now playing for a selected device",
    screen: $("#jellyfin-screen"),
    footer: $("#jellyfin-footer"),
    headerControls: [$("#devices-button")],
    panels: {
      devices: { title: "Playback devices", section: "#device-panel", render: renderDevices },
      rename: { title: "Rename device", section: "#rename-panel" },
      playbackLayout: {
        title: "Layout", section: "#playback-layout-panel", parent: "settings",
        open: () => { $("#playback-layout").value = snapshot?.playbackLayout ?? "side-by-side"; },
      },
      cover: { title: "Album cover", section: "#cover-panel", parent: "settings", open: openCover, close: closeCoverPreview, render: renderCoverPreview },
      titleScroll: { title: "Title scrolling", section: "#title-scroll-panel", parent: "settings", open: openTitleScroll },
      jellyfinSettings: { title: "Jellyfin", section: "#jellyfin-settings-panel", parent: "settings" },
      jellyfinUpdates: { title: "Jellyfin updates", section: "#jellyfin-updates-panel", parent: "jellyfinSettings" },
      setup: {
        title: "Jellyfin Quick Connect", section: "#setup-panel", parent: "jellyfinSettings", render: renderSetup,
        open: () => { $("#shared-sessions").checked = Boolean(snapshot?.shared); },
      },
    },
    sync,
    setActive,
    render() {
      renderJellyfin();
      updateMarqueeVisibility();
    },
    canHideHeader,
    retainHiddenHeader,
    clockUpdated,
  };
}
