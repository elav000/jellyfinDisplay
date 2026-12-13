import { $, element, text, status, renderList } from "./ui.js";

export function createServices({ openPanel, send }) {
  const serviceStates = {
    reachable: "Reachable", protected: "Sign-in required", error: "HTTP error",
    unreachable: "Unreachable", checking: "Checking", unavailable: "Unavailable",
  };

  let snapshot = null;
  let online = false;

  function renderServices() {
    const services = snapshot?.services ?? [];
    status($("#services-footer-status"), null, online ? `${services.length} ${services.length === 1 ? "service" : "services"}` : "Reconnecting");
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

  function renderServiceSettings() {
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

  $("#manage-services").onclick = () => openPanel("services");
  $("#service-form").onsubmit = async (event) => {
    event.preventDefault();
    if (await send("services", { action: "add", name: $("#service-name").value, url: $("#service-url").value })) {
      event.target.reset();
    }
  };

  return {
    id: "services",
    name: "Services",
    brand: "Home",
    summary: "HTTP reachability from this Pi",
    screen: $("#services-screen"),
    footer: $("#services-footer"),
    panels: { services: { title: "Manage services", section: "#manage-panel", render: renderServiceSettings } },
    sync(state, connected) {
      snapshot = state;
      online = connected;
    },
    render: renderServices,
  };
}
