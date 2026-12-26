// The frame: signing in, moving between pages, and the sheet that lies over them.
import { act, api, h, icon, spinner } from "./lib.js";
import { stopSample } from "./samples.js";
import * as books from "./books.js";
import * as requests from "./requests.js";
import * as settings from "./settings.js";

export let me = null;
const root = document.getElementById("app");
const PAGES = { "": books.discover, author: books.author, narrator: books.narrator, series: books.series, requests: requests.requests, following: requests.following, settings: settings.settings, account: settings.account };
let drawn = "";         // the page under the sheet, so that opening a sheet does not draw it again
let timers = { page: [], sheet: [] };
let layer = "page";

// Addresses: #/page/part?name=value, and in "book" or "request" what lies on top.

function read(address = location.hash) {
  const [path, text = ""] = address.replace(/^#\/?/, "").split("?");
  return { parts: path.split("/"), query: Object.fromEntries(new URLSearchParams(text)) };
}

/** The address of this page with other values, for a sheet over it. */
export function here(values) {
  const { parts, query } = read();
  const next = new URLSearchParams(query);
  if ("book" in values || "request" in values) ["book", "request"].forEach((name) => next.delete(name));
  for (const [name, value] of Object.entries(values)) if (value) next.set(name, value);
  return `#/${parts.join("/")}${next.size ? `?${next}` : ""}`;
}

export function go(address, replace = false) {
  if (replace) history.replaceState(null, "", address);
  else history.pushState(null, "", address);
  draw();
}

/** Repeat a task while its page is open and visible. */
export function every(seconds, work) {
  timers[layer].push(setInterval(() => document.visibilityState === "visible" && Promise.resolve(work()).catch(() => {}), seconds * 1000));
}

function stop(name) {
  timers[name].forEach(clearInterval);
  timers[name] = [];
}

/** Draw the page under the sheet again. */
export function reload() {
  drawn = "";
  draw();
}

/** Ask who we are again, because a number in the frame or the rights may have changed. */
export async function refresh(all = true) {
  me = await api("me");
  frame();
  if (all) reload();
}

export function signedOut() {
  stopSample();
  books.stopSearch();
  me = { ...me, user: null };
  stop("page");
  stop("sheet");
  document.querySelector("dialog")?.remove();
  drawn = "";
  door();
}

function draw() {
  if (!me?.user) return door();
  const { parts, query } = read();
  if (parts[0] === "requests" && /^\d+$/.test(parts[1] ?? "")) return go(`#/requests?request=${parts[1]}`, true);
  const { book, request, ...rest } = query;
  const page = `${parts.join("/")}?${new URLSearchParams(rest)}`;
  const main = document.querySelector("main");
  if (page !== drawn) {
    const again = drawn.split("?")[0] === page.split("?")[0];
    drawn = page;
    stop("page");
    layer = "page";
    const show = PAGES[parts[0]] ?? books.discover;
    books.stopSearch();
    const content = show({ parts, query: rest });
    if (content !== main.firstChild) main.replaceChildren(content);
    document.title = [main.querySelector("h1")?.textContent, me.name].filter(Boolean).join(" · ");
    if (!again) scrollTo(0, 0);
    document.querySelectorAll("[data-page]").forEach((link) => (link.dataset.page === (parts[0] in { author: 1, narrator: 1, series: 1 } ? "" : parts[0]) ? link.setAttribute("aria-current", "page") : link.removeAttribute("aria-current")));
    const field = document.querySelector("#search input");
    const value = parts[0] === "" ? (rest.q ?? "") : "";
    if (field.value.trim() !== value && !(document.activeElement === field && field.value.trim().length === 1 && !value)) field.value = value;
  }
  sheet(book, request);
}

let last = "";

function sheet(book, request) {
  const what = book ? `book ${book}` : request ? `request ${request}` : "";
  let dialog = document.querySelector("dialog");
  if (!what) {
    stop("sheet");
    last = "";
    dialog?.close();
    dialog?.remove();
    return;
  }
  if (!dialog) {
    dialog = h("dialog", { class: "sheet", "aria-labelledby": "sheet-title", oncancel: (event) => { event.preventDefault(); close(); }, onclick: (event) => event.target === dialog && close() },
      h("div", { class: "shut" }, h("button", { type: "button", "aria-label": "Close", onclick: close }, icon("x"))), h("div", { class: "inside" }));
    document.body.append(dialog);
    dialog.showModal();
  }
  stop("sheet");
  layer = "sheet";
  dialog.querySelector(".inside").replaceChildren(book ? books.sheet(book) : requests.sheet(request));
  layer = "page";
  if (what !== last) dialog.scrollTop = 0;
  last = what;
}

const close = () => go(here({ book: null }), true);

// The frame around all pages

function frame() {
  if (!me.user) return door();
  const admin = me.user.role === "admin";
  const count = (number) => number > 0 && h("b", { class: "count" }, String(number));
  const link = (page, name, text, number = 0) => h("a", { href: `#/${page}`, "data-page": page }, icon(name), h("span", {}, text), count(number));
  const links = () => [link("", "search", "Find"), link("requests", "inbox", "Requests", me.waiting), link("following", "bookmark", "Following"), admin && link("settings", "settings", "Settings", me.trouble), link("account", "user", me.user.name)];
  if (!document.querySelector("main")) {
    const field = h("input", { type: "search", placeholder: me.comics ? "Title, author, narrator, ISBN or comic" : "Title, author, narrator or ISBN", "aria-label": "Search", enterkeyhint: "search", autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
    const find = (submit) => {
      const { parts, query } = read();
      const searching = !parts[0] && !!query.q;
      const comics = searching && query.in === "comics";
      const text = field.value.trim();
      if (!submit && (comics && text || text.length === 1 && !searching)) return;
      if (!searching && text.length < 2 && parts[0] === "") return;
      const address = new URLSearchParams(parts[0] ? {} : query);
      if (text.length >= 2) address.set("q", text);
      else address.delete("q");
      if (!text) address.delete("in");
      go(`#/${address.size ? `?${address}` : ""}`, searching);
    };
    field.addEventListener("input", (event) => {
      if (!event.isComposing) find(false);
    });
    const search = h("form", { id: "search", role: "search", onsubmit: (event) => {
      event.preventDefault();
      field.blur();
      find(true);
    } }, icon("search"), field);
    root.replaceChildren(h("header", { class: "top" }, h("a", { class: "brand", href: "#/", "aria-label": me.name }, h("img", { src: "icon.svg", alt: "" }), h("span", {}, me.name)), search, h("nav", { class: "links", "aria-label": "Pages" })), h("main", { tabindex: "-1" }));
  }
  document.querySelector(".links").replaceChildren(...links().filter(Boolean));
}

// The door: signing in, and the first account

function door() {
  document.title = me?.name ?? "Gleeman";
  const first = me?.first;
  const form = h("form", { onsubmit: act(async () => {
    await api(first ? "setup" : "login", { name: form.elements.name.value, password: form.elements.password.value });
    root.replaceChildren(spinner());
    me = await api("me");
    frame();
    if (first) go("#/settings", true);
    else reload();
  }) },
  h("img", { src: "icon.svg", alt: "" }), h("h1", {}, me?.name ?? ""), first && h("p", { class: "dim" }, "Welcome. Create the account of the administrator."),
  h("label", {}, "Name", h("input", { name: "name", autocomplete: "username", required: true, autocapitalize: "off", spellcheck: "false" })),
  h("label", {}, "Password", h("input", { name: "password", type: "password", autocomplete: first ? "new-password" : "current-password", minlength: first ? 8 : null, required: true })),
  h("button", { type: "submit", class: "main wide" }, first ? "Create" : "Sign in"));
  root.replaceChildren(h("main", { class: "door" }, form));
  form.elements.name.focus();
}

window.addEventListener("hashchange", draw);
window.addEventListener("popstate", draw);
window.addEventListener("signed-out", () => me?.user && signedOut());
window.addEventListener("keydown", (event) => {
  if (event.key === "/" && !event.ctrlKey && !event.metaKey && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName) && !document.querySelector("dialog")) {
    event.preventDefault();
    document.querySelector("#search input")?.select();
  }
});
setInterval(() => document.visibilityState === "visible" && me?.user && api("me").then((next) => { const changed = JSON.stringify(next) !== JSON.stringify(me); me = next; if (changed) frame(); }, () => {}), 60000);

root.append(spinner());
api("me").then((found) => { me = found; document.title = me.name; frame(); if (me.user) draw(); }, (error) => root.replaceChildren(h("p", { class: "door" }, error.message)));
