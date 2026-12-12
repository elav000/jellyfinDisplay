"use strict";

const $ = (selector) => document.querySelector(selector);
const dialog = $("#panel");
const albumArt = $("#album-art");
const header = $(".top");
const headerButtons = $(".header-buttons");
const mediaText = $(".media-text");
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
const marqueeFields = ["title", "subtitle"].map((id) => ({
  field: $("#" + id), content: $("#" + id + "-text"), signature: "", distance: 0, animation: null,
  fitTitle: id === "title",
}));
const HEADER_IDLE_MS = 5000;
const DEFAULT_COVER_STYLE = { fit: "cover", radius: 10, edge: 0 };
const DEFAULT_TITLE_SCROLL = { repeat: "once", speed: 42 };
const SCROLL_PASSES = { once: 1, twice: 2, continuous: Infinity };
const panels = {
  devices: ["Playback devices", "#device-panel"],
  rename: ["Rename device", "#rename-panel"],
  modules: ["Modules", "#module-panel"],
  settings: ["Display settings", "#settings-panel"],
  cover: ["Album cover", "#cover-panel"],
  titleScroll: ["Title scrolling", "#title-scroll-panel"],
  glance: ["Clock & weather", "#glance-panel"],
  setup: ["Jellyfin Quick Connect", "#setup-panel"],
  services: ["Manage services", "#manage-panel"],
};
const deviceStates = {
  playing: "Playing", paused: "Paused", idle: "Idle", offline: "Not reporting",
  unknown: "Unknown", stale: "Signal stale", ambiguous: "Multiple sessions",
};
const serviceStates = {
  reachable: "Reachable", protected: "Sign-in required", error: "HTTP error",
  unreachable: "Unreachable", checking: "Checking",
};
const modules = {
  jellyfin: {
    name: "Jellyfin", brand: "Jellyfin", screen: "#jellyfin-screen", summary: "Now playing for a selected device",
    render: renderJellyfin, showsDevices: true,
  },
  services: {
    name: "Services", brand: "Home", screen: "#services-screen", summary: "HTTP reachability from this Pi",
    render: renderServices,
  },
};
const clockFormats = {
  "12-hour": new Intl.DateTimeFormat([], { hour: "numeric", minute: "2-digit", hourCycle: "h12" }),
  "24-hour": new Intl.DateTimeFormat([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }),
};
const kbpsFormat = new Intl.NumberFormat([], { maximumFractionDigits: 0 });
const mbpsFormat = new Intl.NumberFormat([], { maximumFractionDigits: 2 });

let snapshot = null;
let panel = null;
const savedModule = localStorage.getItem("display-module");
let currentModule = Object.hasOwn(modules, savedModule) ? savedModule : "jellyfin";
let online = false;
let reconnect = 500;
let playbackAnchor = null;
let mainAction = null;
let renameDeviceId = null;
let artworkUrl = null;
let artworkRetryAt = 0;
let headerCanHide = false;
let headerTimer = null;
let coverDraft = null;
let appliedCoverStyle = null;
let marqueeFrame = null;
let weatherLocation = null;
let weatherResults = [];
let weatherSearchId = 0;

function element(tag, value, classes) {
  const node = document.createElement(tag);
  node.textContent = value ?? "";
  if (classes) node.className = classes;
  return node;
}

function text(selector, value) {
  const node = $(selector);
  if (node.textContent === (value ?? "")) return false;
  node.textContent = value ?? "";
  return true;
}

function scrollSettings(item) {
  return item.fitTitle ? snapshot?.titleScroll ?? DEFAULT_TITLE_SCROLL : DEFAULT_TITLE_SCROLL;
}

function playMarquee(item, autoplay = false) {
  if (!item.distance) return;
  item.animation?.cancel();
  const rtl = getComputedStyle(item.field).direction === "rtl";
  if (reduceMotion.matches) {
    if (!autoplay) item.field.scrollLeft = item.field.scrollLeft ? 0 : item.distance * (rtl ? -1 : 1);
    return;
  }
  item.field.scrollLeft = 0;
  const settings = scrollSettings(item);
  const hold = 700;
  const travel = Math.max(250, item.distance / settings.speed * 1000);
  const duration = travel + hold * 2;
  const end = `translateX(${item.distance * (rtl ? 1 : -1)}px)`;
  item.animation = item.content.animate([
    { transform: "translateX(0)", offset: 0 },
    { transform: "translateX(0)", offset: hold / duration },
    { transform: end, offset: (hold + travel) / duration },
    { transform: end, offset: 1 },
  ], { duration, iterations: SCROLL_PASSES[settings.repeat] });
}

function refreshMarquees() {
  marqueeFrame = null;
  if (currentModule !== "jellyfin" || $("#playing").hidden || (artworkUrl && albumArt.hidden && artworkRetryAt === Infinity)) return;
  for (const item of marqueeFields) {
    const { field, content } = item;
    const width = field.clientWidth;
    const settings = scrollSettings(item);
    const signature = `${width}/${innerWidth}/${innerHeight}/${settings.repeat}/${settings.speed}/${content.textContent}`;
    if (!width || signature === item.signature) continue;
    item.signature = signature;
    item.animation?.cancel();
    field.scrollLeft = 0;
    field.classList.remove("marquee");
    if (item.fitTitle) {
      field.style.removeProperty("--fitted-title-size");
      const textWidth = content.getBoundingClientRect().width;
      if (textWidth > width) {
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

function status(node, value, label) {
  node.dataset.status = value ?? "";
  node.textContent = label ?? "";
}

function openPanel(name) {
  panel = name;
  for (const [key, [, selector]] of Object.entries(panels)) $(selector).hidden = key !== name;
  text("#panel-title", panels[name][0]);
  $("#panel-error").hidden = true;
  if (name === "setup") $("#shared-sessions").checked = Boolean(snapshot?.shared);
  if (name === "cover") {
    const style = snapshot?.coverStyle ?? DEFAULT_COVER_STYLE;
    $("#cover-fit").value = style.fit;
    $("#cover-radius").value = style.radius;
    $("#cover-edge").value = style.edge;
    previewCoverStyle();
  } else if (coverDraft) {
    closeCoverPreview();
  }
  if (name === "titleScroll") {
    const settings = snapshot?.titleScroll ?? DEFAULT_TITLE_SCROLL;
    $("#title-scroll-repeat").value = settings.repeat;
    $("#title-scroll-speed").value = settings.speed;
    updateScrollSpeed();
  }
  if (name === "glance") {
    const settings = snapshot?.glance;
    $("#clock-style").value = settings?.clock ?? "12-hour";
    $("#weather-unit").value = settings?.unit ?? "F";
    $("#weather-query").value = "";
    $("#weather-search-status").hidden = true;
    $("#search-weather").disabled = false;
    weatherLocation = settings?.location ?? null;
    weatherResults = [];
    ++weatherSearchId;
  }
  if (!dialog.open) dialog.showModal();
  $("#close-panel").focus();
  renderPanel();
  updateClock();
}

async function send(endpoint, payload) {
  $("#panel-error").hidden = true;
  try {
    const response = await fetch("/api/" + endpoint, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error ?? "Could not update the display.");
    return result;
  } catch (error) {
    text("#panel-error", error.message);
    $("#panel-error").hidden = false;
    return false;
  }
}

function selectedDevice() {
  return snapshot?.devices.find((device) => device.id === snapshot.selected);
}

function clockMode() {
  return dialog.open && panel === "glance" ? $("#clock-style").value : snapshot?.glance?.clock ?? "12-hour";
}

function displayTime(date) {
  return clockFormats[clockMode() === "24-hour" ? "24-hour" : "12-hour"].format(date);
}

function weatherCondition(code, day) {
  if (code === 0 || code === 1) return [day ? "☀︎" : "☾", code ? "Mostly clear" : "Clear"];
  if (code === 2 || code === 3) return ["☁︎", code === 2 ? "Partly cloudy" : "Overcast"];
  if (code === 45 || code === 48) return ["≋", "Fog"];
  if (code >= 95) return ["ϟ", "Thunderstorms"];
  if ([71, 73, 75, 77, 85, 86].includes(code)) return ["❄︎", "Snow"];
  if (code >= 51 && code <= 82) return ["☂︎", "Rain"];
  return ["", "Current temperature"];
}

function renderWeather() {
  const widget = $("#weather-button");
  const weather = snapshot?.glance;
  widget.hidden = !weather?.observation;
  if (widget.hidden) return;
  const { temperature, code, day } = weather.observation;
  const [symbol, conditions] = weatherCondition(code, day);
  const reading = `${temperature}°${weather.unit}`;
  text("#weather-symbol", symbol);
  text("#weather-temperature", reading);
  const description = `${weather.location.label} · ${conditions} · ${reading}${weather.status === "stale" ? " · Last available reading" : ""}`;
  widget.title = description;
  widget.setAttribute("aria-label", `Clock and weather settings. ${description}`);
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

function bitrateLabel(play) {
  if (!play.bitrate) return "";
  if (play.type === "Music" || play.bitrate < 1000000) {
    return `${play.videoBitrateOnly ? "Video " : ""}${kbpsFormat.format(play.bitrate / 1000)} kbps`;
  }
  return `${play.videoBitrateOnly ? "Video " : ""}${mbpsFormat.format(play.bitrate / 1000000)} Mbps`;
}

function streamBadge(play = {}) {
  const depth = play.bitDepth;
  const rate = play.sampleRate ? mbpsFormat.format(play.sampleRate / 1000) : "";
  const resolution = depth && rate ? `${depth}/${rate}` : [depth ? `${depth}-bit` : "", rate ? `${rate} kHz` : ""].filter(Boolean).join(" ");
  const format = [play.audioCodec?.toUpperCase(), resolution].filter(Boolean).join(" ") || play.diagnostics || "";
  const bitrate = bitrateLabel(play);
  text("#stream-format", format);
  text("#stream-bitrate", bitrate);
  $("#stream-format").hidden = !format;
  $("#stream-bitrate").hidden = !bitrate;
  const badge = $("#stream-badge");
  badge.hidden = !format && !bitrate;
  badge.title = [play.audioCodec?.toUpperCase() || play.diagnostics, depth ? `${depth}-bit` : "", rate ? `${rate} kHz` : "", bitrate].filter(Boolean).join(" · ");
}

function hideHeader() {
  clearTimeout(headerTimer);
  header.classList.add("controls-hidden");
  headerButtons.inert = true;
}

function revealHeader() {
  clearTimeout(headerTimer);
  header.classList.remove("controls-hidden");
  headerButtons.inert = false;
  if (headerCanHide && !dialog.open) {
    headerTimer = setTimeout(() => {
      if (dialog.open || headerButtons.querySelector(":focus-visible")) return;
      hideHeader();
    }, HEADER_IDLE_MS);
  }
}

function isHeaderBackground(target) {
  return target instanceof Element && header.contains(target) && !target.closest("button");
}

function revealOnInteraction(event) {
  if (!headerCanHide) return;
  if (event.type === "pointerdown" && isHeaderBackground(event.target)) return;
  const onTrackText = event.target instanceof Element && event.target.closest("#title, #subtitle");
  if (onTrackText && (event.type === "pointerdown" || event.key === "Enter" || event.key === " ")) return;
  revealHeader();
}

function updateHeaderMode() {
  const canHide = currentModule === "jellyfin" && online && snapshot.status === "ready" && selectedDevice()?.state === "playing";
  if (headerCanHide !== canHide) {
    headerCanHide = canHide;
    revealHeader();
  }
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

function message(title, detail, action = null, label = "", kicker = "Jellyfin Display") {
  $("#playing").hidden = true;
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
  status($("#footer-status"), null, "");
  if (!online) return message("Connecting to display", "Waiting for the local kiosk to reconnect.");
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
  $("#playing").hidden = false;
  $("#message").hidden = true;
  const playbackLabel = { paused: "Paused", stale: "Last reported" }[device.state];
  $("#kind").hidden = !playbackLabel;
  text("#kind", playbackLabel);
  const titleChanged = text("#title-text", play.title);
  const subtitleChanged = text("#subtitle-text", [play.subtitle, play.albumYear ? String(play.albumYear) : "", play.runtime ? runtimeLabel(play.runtime) : ""].filter(Boolean).join(" · "));
  renderArtwork(play.artworkUrl);
  if (titleChanged || subtitleChanged) scheduleMarquees();
  status($("#footer-status"), null, play.method);
  streamBadge(play);
  renderProgress();
}

function renderServices() {
  text("#footer-text", "Home network");
  $("#timeline").hidden = true;
  streamBadge();
  const services = snapshot?.services ?? [];
  status($("#footer-status"), null, online ? `${services.length} ${services.length === 1 ? "service" : "services"}` : "Reconnecting");
  $("#manage-services").hidden = !online || Boolean(snapshot?.demo);
  $("#no-services").hidden = services.length > 0;
  renderList($("#service-list"), services, (service) => {
    const row = element("li");
    const details = element("div");
    details.append(element("strong", service.name));
    if (online && Number.isFinite(service.ms)) details.append(element("small", `${service.ms} ms · HTTP ${service.code}`));
    const label = element("span", "", "status");
    status(label, online ? service.status : null, online ? serviceStates[service.status] : "Unknown");
    row.append(details, label);
    return row;
  }, online);
}

function renderScreen() {
  const active = modules[currentModule];
  for (const module of Object.values(modules)) $(module.screen).hidden = module !== active;
  $("#devices-button").hidden = !active.showsDevices;
  text("#brand-label", active.brand);
  active.render();
  const showMarquees = currentModule === "jellyfin" && !$("#playing").hidden;
  for (const { animation } of marqueeFields) {
    if (!animation) continue;
    if (!showMarquees && animation.playState === "running") animation.pause();
    if (showMarquees && animation.playState === "paused") animation.play();
  }
  updateHeaderMode();
}

function renderList(container, values, render, extra = null) {
  const signature = JSON.stringify([values, extra]);
  if (container.dataset.signature === signature) return;
  const focusId = container.contains(document.activeElement) ? document.activeElement.dataset.focusId : null;
  container.replaceChildren(...values.map(render));
  container.dataset.signature = signature;
  if (focusId) [...container.querySelectorAll("button")].find((button) => button.dataset.focusId === focusId)?.focus();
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

function renderWeatherSettings() {
  const current = snapshot?.glance;
  const location = weatherLocation;
  const issue = location?.label === current?.location?.label && current?.status === "unavailable" ? " · Weather unavailable" : "";
  text("#weather-location", location ? `${location.label}${issue}` : "Choose a city to show weather.");
  $("#clear-weather").hidden = !location;
  const list = $("#weather-results");
  list.hidden = weatherResults.length === 0;
  renderList(list, weatherResults, (entry) => {
    const row = element("li");
    const button = element("button", entry.label);
    button.type = "button";
    button.dataset.focusId = `${entry.latitude}/${entry.longitude}`;
    button.setAttribute("aria-pressed", String(location?.latitude === entry.latitude && location?.longitude === entry.longitude));
    button.onclick = () => {
      weatherLocation = entry;
      weatherResults = [];
      renderWeatherSettings();
      $("#glance-form button[type='submit']").focus();
    };
    row.append(button);
    return row;
  }, location);
}

async function searchWeather() {
  const request = ++weatherSearchId;
  const button = $("#search-weather");
  const status = $("#weather-search-status");
  button.disabled = true;
  status.hidden = false;
  status.textContent = "Looking for cities…";
  weatherResults = [];
  renderWeatherSettings();
  const result = await send("weather-search", { query: $("#weather-query").value });
  if (request !== weatherSearchId) return;
  button.disabled = false;
  weatherResults = result?.locations ?? [];
  status.hidden = !result || weatherResults.length > 0;
  if (result && !weatherResults.length) status.textContent = "No cities found.";
  renderWeatherSettings();
}

function renderPanel() {
  if (!dialog.open) return;
  if (panel === "modules") {
    renderList($("#module-panel"), Object.keys(modules), (key) => {
      const { name, summary } = modules[key];
      const button = element("button");
      button.type = "button";
      button.setAttribute("aria-pressed", String(currentModule === key));
      button.append(element("strong", name), element("small", summary));
      button.onclick = () => {
        currentModule = key;
        localStorage.setItem("display-module", key);
        dialog.close();
        renderScreen();
      };
      return button;
    }, currentModule);
  } else if (panel === "settings") {
    $("#connection-button").hidden = Boolean(snapshot?.demo);
    renderList($("#theme-list"), snapshot?.themes ?? [], ([id, name]) => {
      const button = element("button");
      button.type = "button";
      button.dataset.focusId = id;
      button.setAttribute("aria-pressed", String(id === snapshot.theme));
      const swatch = element("span", "", "swatch");
      swatch.dataset.swatch = id;
      swatch.setAttribute("aria-hidden", "true");
      button.append(swatch, element("span", name));
      button.addEventListener("click", () => send("theme", { theme: id }));
      return button;
    }, snapshot?.theme);
  } else if (panel === "devices") {
    renderDevices();
  } else if (panel === "cover") {
    renderCoverPreview();
  } else if (panel === "glance") {
    renderWeatherSettings();
  } else if (panel === "setup") {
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
  } else if (panel === "services") {
    const entries = (snapshot?.services ?? []).map(({ id, name }) => ({ id, name }));
    renderList($("#managed-services"), entries, ({ id, name }) => {
      const row = element("li", "", "managed-row");
      const remove = element("button", "Remove");
      remove.type = "button";
      remove.setAttribute("aria-label", "Remove " + name);
      remove.addEventListener("click", () => send("services", { action: "remove", id }));
      row.append(element("strong", name, "managed-name"), remove);
      return row;
    });
  }
}

function connect() {
  const socket = new WebSocket(new URL("/ws", location.href));
  socket.onmessage = (event) => {
    online = true;
    reconnect = 500;
    const previousScroll = snapshot?.titleScroll ?? DEFAULT_TITLE_SCROLL;
    snapshot = JSON.parse(event.data);
    const currentScroll = snapshot.titleScroll ?? DEFAULT_TITLE_SCROLL;
    if (previousScroll.repeat !== currentScroll.repeat || previousScroll.speed !== currentScroll.speed) scheduleMarquees();
    const play = selectedDevice()?.playback;
    playbackAnchor = play ? { play, at: performance.now() } : null;
    document.documentElement.dataset.theme = snapshot.theme;
    if (!coverDraft) applyCoverStyle();
    $("#demo").hidden = !snapshot.demo;
    updateClock();
    renderWeather();
    renderScreen();
    renderPanel();
  };
  socket.onclose = () => {
    online = false;
    playbackAnchor = null;
    renderScreen();
    renderPanel();
    setTimeout(connect, reconnect);
    reconnect = Math.min(reconnect * 2, 10000);
  };
}

$("#devices-button").onclick = () => openPanel("devices");
$("#modules-button").onclick = () => openPanel("modules");
$("#settings-button").onclick = () => openPanel("settings");
$("#cover-settings-button").onclick = () => openPanel("cover");
$("#title-scroll-settings-button").onclick = () => openPanel("titleScroll");
$("#glance-settings-button").onclick = () => openPanel("glance");
$("#weather-button").onclick = () => openPanel("glance");
$("#connection-button").onclick = () => openPanel("setup");
$("#manage-services").onclick = () => openPanel("services");
$("#message-action").onclick = () => mainAction && openPanel(mainAction);
$("#close-panel").onclick = () => dialog.close();
$("#clock-button").onclick = revealHeader;
header.addEventListener("click", (event) => {
  if (!headerCanHide || !isHeaderBackground(event.target)) return;
  if (header.classList.contains("controls-hidden")) revealHeader();
  else hideHeader();
});
dialog.addEventListener("close", () => {
  if (coverDraft) closeCoverPreview();
  if (panel === "glance") ++weatherSearchId;
  updateClock();
  revealHeader();
});
document.addEventListener("pointerdown", revealOnInteraction);
document.addEventListener("keydown", revealOnInteraction);
albumArt.onload = () => {
  albumArt.hidden = !artworkUrl;
  scheduleMarquees();
};
albumArt.onerror = () => {
  albumArt.hidden = true;
  artworkRetryAt = performance.now() + 30000;
  scheduleMarquees();
};
$("#preview-art").onload = (event) => { event.target.hidden = false; };
$("#preview-art").onerror = (event) => { event.target.hidden = true; };
$("#cover-form").oninput = previewCoverStyle;
$("#cancel-cover").onclick = () => openPanel("settings");
$("#cover-form").onsubmit = async (event) => {
  event.preventDefault();
  if (await send("cover-style", coverDraft)) openPanel("settings");
};
function updateScrollSpeed() {
  text("#title-scroll-speed-value", `${$("#title-scroll-speed").value} px/s`);
}
$("#title-scroll-speed").oninput = updateScrollSpeed;
$("#cancel-title-scroll").onclick = () => openPanel("settings");
$("#title-scroll-form").onsubmit = async (event) => {
  event.preventDefault();
  const repeat = $("#title-scroll-repeat").value;
  const speed = Number($("#title-scroll-speed").value);
  if (await send("title-scroll", { repeat, speed })) openPanel("settings");
};
$("#clock-style").onchange = updateClock;
$("#search-weather").onclick = searchWeather;
$("#weather-query").onkeydown = (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  if (!$("#search-weather").disabled) searchWeather();
};
$("#clear-weather").onclick = () => {
  weatherLocation = null;
  renderWeatherSettings();
};
$("#glance-form").onsubmit = async (event) => {
  event.preventDefault();
  if (await send("clock-weather", { clock: $("#clock-style").value, unit: $("#weather-unit").value, location: weatherLocation })) {
    openPanel("settings");
  }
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
$("#service-form").onsubmit = async (event) => {
  event.preventDefault();
  if (await send("services", { action: "add", name: $("#service-name").value, url: $("#service-url").value })) {
    event.target.reset();
  }
};
function updateClock() {
  const now = new Date();
  const clock = displayTime(now);
  const analog = clockMode() === "analog";
  const dial = $("#analog-clock");
  dial.hidden = !analog;
  $("#clock").hidden = analog;
  text("#clock", clock);
  if (analog) {
    dial.style.setProperty("--hour", `${now.getHours() * 30 + now.getMinutes() * .5}deg`);
    dial.style.setProperty("--minute", `${now.getMinutes() * 6}deg`);
    dial.style.setProperty("--second", `${now.getSeconds() * 6}deg`);
  }
  const label = `Show controls. Local time ${clock}.`;
  const button = $("#clock-button");
  if (button.getAttribute("aria-label") !== label) button.setAttribute("aria-label", label);
  if (currentModule === "jellyfin" && online && snapshot.status === "ready" && selectedDevice()?.state === "idle") {
    text("#message-title", clock);
  }
}

updateClock();
renderScreen();
connect();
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
setInterval(updateClock, 1000);
setInterval(() => {
  if (currentModule === "jellyfin" && playbackAnchor?.play.advanceFor > 0) renderProgress();
}, 150);
