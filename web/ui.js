export const $ = (selector) => document.querySelector(selector);

export async function requestCommand(endpoint, payload) {
  const response = await fetch("/api/" + endpoint, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error ?? "Could not update the display.");
  return result;
}

export function element(tag, value, classes) {
  const node = document.createElement(tag);
  node.textContent = value ?? "";
  if (classes) node.className = classes;
  return node;
}

export function text(selector, value) {
  const node = $(selector);
  if (node.textContent === (value ?? "")) return false;
  node.textContent = value ?? "";
  return true;
}

export function status(node, value, label) {
  node.dataset.status = value ?? "";
  node.textContent = label ?? "";
}

export function renderList(container, values, render, extra = null) {
  const signature = JSON.stringify([values, extra]);
  if (container.dataset.signature === signature) return;
  const focusId = container.contains(document.activeElement) ? document.activeElement.dataset.focusId : null;
  container.replaceChildren(...values.map(render));
  container.dataset.signature = signature;
  if (focusId) [...container.querySelectorAll("button")].find((button) => button.dataset.focusId === focusId)?.focus();
}
