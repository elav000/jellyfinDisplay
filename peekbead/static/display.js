import { $, element, text, status, renderList } from "./ui.js";

import { createJellyfin } from "./jellyfin-screen.js";
import { createServices } from "./services-screen.js";

const dialog = $("#panel");
const header = $(".top");
const headerButtons = $(".header-buttons");
const displayMenu = $("#display-menu");
const menuButton = $("#display-menu-button");
const fullscreenButton = $("#fullscreen-button");
const fullscreenError = $("#fullscreen-error");
const HEADER_IDLE_MS = 5000;
const builtInScreens = [createJellyfin({ openPanel, backPanel, send, displayTime }), createServices({ openPanel, send })];
const modules = Object.fromEntries(builtInScreens.map((screen) => [screen.id, screen]));
const modulePanels = builtInScreens.map((screen) => screen.panels);
const panels = Object.assign({
  modules: { title: "Modules", section: "#module-panel", render: renderModulePicker },
  settings: { title: "Display settings", section: "#settings-panel" },
  theme: { title: "Theme", section: "#theme-panel", parent: "settings", render: renderThemes },
  glance: { title: "Clock & weather", section: "#glance-panel", parent: "settings", open: openGlance, close: closeGlance, render: renderWeatherSettings },
}, ...modulePanels);

const clockFormats = {
  "12-hour": new Intl.DateTimeFormat([], { hour: "numeric", minute: "2-digit", hourCycle: "h12" }),
  "24-hour": new Intl.DateTimeFormat([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }),
};
const dateFormat = new Intl.DateTimeFormat([], { weekday: "short", month: "short", day: "numeric" });

let snapshot = null;
let panel = null;
let panelVersion = 0;
let visibleModule = null;
const savedModule = localStorage.getItem("display-module");
let currentModule = Object.hasOwn(modules, savedModule) ? savedModule : "jellyfin";
let online = false;
let reconnect = 500;
let reconnectTimer = null;
let socket = null;
let pageActive = !document.hidden;
let headerCanHide = false;
let headerTimer = null;
let weatherLocation = null;
let weatherResults = [];
let weatherSearchId = 0;

function openPanel(name) {
  if (!displayMenu.hidden) {
    setDisplayMenu(false);
    menuButton.focus();
  }
  const previous = panel;
  panels[previous]?.close?.();
  panel = name;
  ++panelVersion;
  for (const [key, { section }] of Object.entries(panels)) $(section).hidden = key !== name;
  const { title, parent, open } = panels[name];
  text("#panel-title", title);
  $("#back-panel").hidden = !parent;
  $("#panel-error").hidden = true;
  open?.();
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  renderPanel();
  const previousRow = panels[previous]?.parent === name && $(`[data-panel="${previous}"]`);
  (previousRow || $("#panel-title")).focus();
  updateClock();
}

function backPanel() {
  const parent = panels[panel]?.parent;
  if (parent) openPanel(parent);
}

function openGlance() {
  const settings = snapshot?.glance;
  $("#clock-style").value = settings?.clock ?? "12-hour";
  $("#weather-unit").value = settings?.unit ?? "F";
  $("#weather-query").value = "";
  $("#weather-search-status").hidden = true;
  $("#search-weather").disabled = false;
  weatherLocation = settings?.location ?? null;
  weatherResults = [];
}

function closeGlance() {
  ++weatherSearchId;
}

async function send(endpoint, payload) {
  const version = panelVersion;
  $("#panel-error").hidden = true;
  try {
    const response = await fetch("/api/" + endpoint, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error ?? "Could not update the display.");
    return dialog.open && version === panelVersion ? result : false;
  } catch (error) {
    if (!dialog.open || version !== panelVersion) return false;
    text("#panel-error", error.message);
    $("#panel-error").hidden = false;
    return false;
  }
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

function setDisplayMenu(open) {
  displayMenu.hidden = !open;
  menuButton.setAttribute("aria-expanded", String(open));
}

function hideHeader() {
  if (!headerCanHide) return;
  clearTimeout(headerTimer);
  setDisplayMenu(false);
  header.classList.add("controls-hidden");
  headerButtons.inert = true;
}

function revealHeader() {
  clearTimeout(headerTimer);
  header.classList.remove("controls-hidden");
  headerButtons.inert = false;
  if (headerCanHide && displayMenu.hidden && !dialog.open) {
    headerTimer = setTimeout(() => {
      if (dialog.open || headerButtons.querySelector(":focus-visible")) return;
      hideHeader();
    }, HEADER_IDLE_MS);
  }
}

function isHeaderBackground(target) {
  return target instanceof Element && header.contains(target) && !target.closest("button, #display-menu");
}

function revealOnInteraction(event) {
  if (!headerCanHide) return;
  if (event.type === "pointerdown" && isHeaderBackground(event.target)) return;
  if (modules[currentModule].retainHiddenHeader?.(event)) return;
  revealHeader();
}

function updateHeaderMode() {
  const canHide = Boolean(modules[currentModule].canHideHeader?.());
  if (headerCanHide !== canHide || (!canHide && header.classList.contains("controls-hidden"))) {
    headerCanHide = canHide;
    revealHeader();
  }
}

function renderScreen() {
  const active = modules[currentModule];
  if (visibleModule !== active) {
    visibleModule?.setActive?.(false);
    for (const screen of builtInScreens) {
      screen.screen.hidden = screen !== active;
      if (screen.footer) screen.footer.hidden = screen !== active;
      for (const control of screen.headerControls ?? []) control.hidden = screen !== active;
    }
    text("#brand-label", active.brand);
    visibleModule = active;
    active.setActive?.(pageActive);
    reportScreen();
  }
  active.render();
  updateHeaderMode();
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
  if (dialog.open) panels[panel]?.render?.();
}

function renderModulePicker() {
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
}

function renderThemes() {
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
}

function reportScreen() {
  if (socket?.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ screen: currentModule }));
  }
}

function updateFullscreen() {
  const fullscreen = Boolean(document.fullscreenElement);
  const label = fullscreen ? "Exit fullscreen" : "Enter fullscreen";
  fullscreenButton.dataset.fullscreen = String(fullscreen);
  fullscreenButton.setAttribute("aria-label", label);
  fullscreenButton.title = label;
  fullscreenError.hidden = true;
}

async function toggleFullscreen() {
  fullscreenError.hidden = true;
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch {
    fullscreenError.hidden = false;
    text("#fullscreen-error", "Chromium couldn’t switch fullscreen mode.");
  }
}

function connect() {
  if (socket || !pageActive) return;
  const connection = new WebSocket(new URL("/ws", location.href));
  socket = connection;
  connection.onopen = () => {
    if (socket === connection) reportScreen();
  };
  connection.onmessage = (event) => {
    if (socket !== connection) return;
    let state;
    try {
      state = JSON.parse(event.data);
    } catch (error) {
      console.error("Invalid display snapshot", error);
      return;
    }
    if (!state || typeof state !== "object" || Array.isArray(state)) return;
    snapshot = state;
    online = true;
    reconnect = 500;
    document.documentElement.dataset.theme = snapshot.theme;
    $("#demo").hidden = !snapshot.demo;
    for (const screen of builtInScreens) screen.sync?.(snapshot, online);
    updateClock();
    renderWeather();
    renderScreen();
    renderPanel();
  };
  connection.onclose = () => {
    if (socket !== connection) return;
    socket = null;
    online = false;
    for (const screen of builtInScreens) screen.sync?.(snapshot, online);
    renderScreen();
    renderPanel();
    reconnectTimer = setTimeout(connect, reconnect);
    reconnect = Math.min(reconnect * 2, 10000);
  };
}

function setPageActive(active) {
  if (pageActive === active) return;
  pageActive = active;
  visibleModule?.setActive?.(active);
  if (active) {
    connect();
  } else {
    clearTimeout(reconnectTimer);
    const closing = socket;
    socket = null;
    closing?.close();
  }
}

document.addEventListener("visibilitychange", () => setPageActive(!document.hidden));
window.addEventListener("pagehide", () => setPageActive(false));
window.addEventListener("pageshow", () => setPageActive(!document.hidden));

$("#modules-button").onclick = () => openPanel("modules");
$("#settings-button").onclick = () => openPanel("settings");
menuButton.onclick = () => {
  setDisplayMenu(displayMenu.hidden);
  revealHeader();
};
document.addEventListener("click", (event) => {
  if (displayMenu.hidden || menuButton.contains(event.target) || displayMenu.contains(event.target)) return;
  setDisplayMenu(false);
  revealHeader();
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || displayMenu.hidden) return;
  event.preventDefault();
  setDisplayMenu(false);
  menuButton.focus();
  revealHeader();
});
fullscreenButton.hidden = !document.fullscreenEnabled;
fullscreenButton.onclick = toggleFullscreen;
document.addEventListener("fullscreenchange", updateFullscreen);
updateFullscreen();
$("#weather-button").onclick = () => openPanel("glance");
$("#back-panel").onclick = backPanel;
$("#close-panel").onclick = () => dialog.close();
for (const button of dialog.querySelectorAll("[data-panel]")) {
  button.onclick = () => openPanel(button.dataset.panel);
}
$("#clock-button").onclick = revealHeader;
header.addEventListener("click", (event) => {
  if (!headerCanHide || !isHeaderBackground(event.target)) return;
  if (header.classList.contains("controls-hidden")) revealHeader();
  else hideHeader();
});
dialog.addEventListener("close", () => {
  if (dialog.open) return;
  ++panelVersion;
  panels[panel]?.close?.();
  panel = null;
  updateClock();
  revealHeader();
});
document.addEventListener("pointerdown", revealOnInteraction);
document.addEventListener("keydown", revealOnInteraction);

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
    backPanel();
  }
};
function updateClock() {
  const now = new Date();
  const date = $("#display-date");
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  const today = `${now.getFullYear()}-${month}-${day}`;
  if (date.dateTime !== today) {
    date.dateTime = today;
    date.textContent = dateFormat.format(now);
  }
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
  modules[currentModule].clockUpdated?.(clock);
}

updateClock();
renderScreen();
connect();
setInterval(updateClock, 1000);
