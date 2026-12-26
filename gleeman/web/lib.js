// Small helpers. There is no framework and no build step: the browser runs these files as they are.

/** Create an element. Text always arrives as text, never as HTML. */
export function h(tag, props, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(props ?? {})) {
    if (value == null || value === false) continue;
    if (name === "class") element.className = value;
    else if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (["value", "checked", "disabled", "hidden", "selected", "indeterminate"].includes(name)) element[name] = value;
    else element.setAttribute(name, value === true ? "" : value);
  }
  element.append(...children.flat(9).filter((child) => child != null && child !== false && child !== ""));
  return element;
}

const SVG = "http://www.w3.org/2000/svg";

export function icon(name, label) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("class", "icon");
  if (label) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
  } else svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(SVG, "use");
  use.setAttribute("href", `icons.svg#${name}`);
  svg.append(use);
  return svg;
}

export class Refused extends Error {
  constructor(message, status = 0, fields = null) {
    super(message);
    this.status = status;
    this.fields = fields;
  }
}

/** Ask the server. Without a body this is a GET. */
export async function api(path, body, method = body === undefined ? "GET" : "POST", signal) {
  let answer;
  try {
    answer = await fetch(`api/${path}`, body === undefined ? { method, signal } : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    throw new Refused("The server cannot be reached.");
  }
  const data = await answer.json().catch(() => ({}));
  if (answer.status === 401 && path !== "me") window.dispatchEvent(new Event("signed-out"));
  if (!answer.ok) throw new Refused(data.error ?? `The server answers with error ${answer.status}.`, answer.status, data.fields);
  return data;
}

export function toast(text, kind = "good") {
  const box = h("div", { class: `toast ${kind}` }, icon(kind === "good" ? "check" : "triangle-alert"), h("span", {}, text));
  document.getElementById("toasts").append(box);
  setTimeout(() => box.remove(), kind === "good" ? 3500 : 7000);
}

/** Run an action of a button: no second press while it works, and a message when it fails. */
export function act(work) {
  return async (event) => {
    event.preventDefault();
    const button = event.submitter ?? event.currentTarget;
    if (button.getAttribute("aria-busy") === "true") return;
    button.setAttribute("aria-busy", "true");
    try {
      await work(event);
    } catch (error) {
      if (!(error instanceof Refused)) console.error(error);
      if (error.status !== 401) toast(error.message, "bad");
    } finally {
      button.removeAttribute("aria-busy");
    }
  };
}

export const button = (text, work, { kind = "", name = null, label = null, disabled = false } = {}) =>
  h("button", { type: "button", class: kind, onclick: act(work), "aria-label": label, title: label, disabled }, name && icon(name), text);

export const plural = (count, one, many = `${one}s`) => `${count.toLocaleString()} ${count === 1 ? one : many}`;

export function duration(minutes) {
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60 ? `${minutes % 60} min` : ""}`.trim();
}

export function size(bytes) {
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : bytes >= 1e6 ? `${Math.round(bytes / 1e6)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} kB`;
}

const DAY = 86400;

export function when(seconds) {
  const date = new Date(seconds * 1000);
  const away = seconds - Date.now() / 1000;
  const time = date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (Math.abs(away) < 60) return "now";
  if (away < 0 && away > -3600) return `${Math.round(-away / 60)} min ago`;
  if (away > 0 && away < 3600) return `in ${Math.round(away / 60)} min`;
  const days = Math.round((new Date(date).setHours(12, 0, 0, 0) - new Date().setHours(12, 0, 0, 0)) / 1000 / DAY);
  if (days === 0) return time;
  if (days === -1) return `yesterday, ${time}`;
  if (days === 1) return `tomorrow, ${time}`;
  return date.toLocaleDateString([], { month: "short", day: "numeric", year: date.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
}

/** A day like "2027-03-04" as people write it. */
export const day = (text) => new Date(`${text}T12:00:00`).toLocaleDateString([], { month: "long", day: "numeric", year: "numeric" });

export function cover(book, eager = false) {
  const box = h("div", { class: "cover" });
  const letters = () => {
    let sum = 0;
    for (const char of book.title) sum = (sum * 31 + char.codePointAt(0)) % 997;
    box.replaceChildren(h("div", { class: `letters patch-${sum % 6}`, "aria-hidden": "true" }, h("b", {}, book.title), h("span", {}, book.authors?.[0] ?? book.author ?? book.publisher ?? "")));
  };
  if (!book.cover) letters();
  else box.append(h("img", { src: `api/cover/${encodeURIComponent(book.book ?? book.id)}`, alt: "", loading: eager ? "eager" : "lazy", decoding: "async", onerror: letters }));
  return box;
}

export const spinner = () => h("div", { class: "wait" }, icon("loader-circle", "Loading"));

export const empty = (name, title, ...text) => h("div", { class: "empty" }, icon(name), h("h2", {}, title), ...text.map((part) => (typeof part === "string" ? h("p", {}, part) : part)));

/** Show what a promise brings: first a spinner, then the result or the reason why there is none. */
export function later(promise, show, waiting = spinner()) {
  const box = h("div", { class: "later" }, waiting);
  promise.then(show).then(
    (content) => box.replaceChildren(...[content].flat().filter(Boolean)),
    (error) => {
      if (!(error instanceof Refused)) console.error(error);
      box.replaceChildren(error.status === 401 ? "" : empty("triangle-alert", "This did not work", error.message));
    },
  );
  return box;
}

/** A row of choices of which one is active. */
export function choices(label, options, active, choose) {
  return h("div", { class: "segments", role: "group", "aria-label": label }, options.map(([value, text]) => h("button", { type: "button", "aria-pressed": String(value === active), onclick: () => choose(value) }, text)));
}
