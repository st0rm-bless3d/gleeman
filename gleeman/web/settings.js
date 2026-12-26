// Settings for administrators, and everybody's own account.
import { act, api, button, choices, h, icon, later, plural, toast, when } from "./lib.js";
import { go, me, refresh, signedOut } from "./app.js";

const NAMES = { sabnzbd: "SABnzbd", nzbget: "NZBGet", qbittorrent: "qBittorrent", transmission: "Transmission", deluge: "Deluge", usenet: "Usenet", torrent: "Torrents", neither: "Neither",
  en: "English", de: "German", fr: "French", es: "Spanish", it: "Italian", nl: "Dutch", pt: "Portuguese", sv: "Swedish", da: "Danish", no: "Norwegian", pl: "Polish", ja: "Japanese",
  us: "United States", uk: "United Kingdom", ca: "Canada", au: "Australia", in: "India", jp: "Japan" };
const REGIONS = { ...NAMES, de: "Germany", fr: "France", es: "Spain", it: "Italy" };

// Every group is one form. "only" hides a field that the chosen program does not need.
const GROUPS = [
  ["Sources", "prowlarr", "Prowlarr knows the indexers and asks them all.", [
    ["prowlarr.url", "Address", "http://prowlarr:9696"], ["prowlarr.key", "API key", "Prowlarr: Settings, General"]]],
  ["Usenet", "usenet", "", [
    ["usenet.type", "Program"], ["usenet.url", "Address", "http://sabnzbd:8080", (v) => v["usenet.type"]], ["usenet.key", "API key", "SABnzbd: Config, General", (v) => v["usenet.type"] === "sabnzbd"],
    ["usenet.user", "User name", "", (v) => v["usenet.type"] === "nzbget"], ["usenet.password", "Password", "", (v) => v["usenet.type"] === "nzbget"],
    ["usenet.category", "Category", "It has to exist in the program, without a script of its own.", (v) => v["usenet.type"]]]],
  ["Torrents", "torrent", "", [
    ["torrent.type", "Program"], ["torrent.url", "Address", "http://qbittorrent:8080", (v) => v["torrent.type"]], ["torrent.user", "User name", "", (v) => v["torrent.type"] && v["torrent.type"] !== "deluge"],
    ["torrent.password", "Password", "", (v) => v["torrent.type"]], ["torrent.category", "Category", "", (v) => v["torrent.type"]],
    ["torrent.folder", "Download folder", "As the download program sees it. Empty means its own default.", (v) => v["torrent.type"]]]],
  ["Paths", "", "Fill this in when the download program and this one see the same folder under different names.", [
    ["paths", "Folders", "One per line: /downloads=/media/downloads"]]],
  ["Audiobooks", "audiobookshelf", "", [
    ["audiobooks.folder", "Library folder", "/media/audiobooks"], ["audiobooks.names", "Folder for each book", "{author}, {title}, {series}, {number}, {year} and {narrator}. Empty parts disappear."],
    ["audiobookshelf.url", "Audiobookshelf", "http://audiobookshelf:80"], ["audiobookshelf.key", "API key", "Audiobookshelf: Settings, API Keys, for an administrator"], ["audiobookshelf.link", "Address for readers", "https://audiobooks.example.com, when it differs"]]],
  ["Ebooks", "calibreweb", "", [
    ["ebooks.folder", "Library folder", "Or the import folder of Calibre-Web Automated"], ["ebooks.names", "Folder for each book", "Leave this empty for an import folder."],
    ["calibre.folder", "Calibre library", "The folder with metadata.db, read only. It tells which ebooks are there."],
    ["calibreweb.url", "Calibre-Web", "http://calibre-web:8083"], ["calibreweb.link", "Address for readers", "https://books.example.com, when it differs"],
    ["calibreweb.header", "Sign-in header", "The header of “Allow Reverse Proxy Authentication” in Calibre-Web. With it, new ebooks go to each reader's own shelf, which a Kobo synchronises."]]],
  ["Folders", "folders", "", []],
  ["Comics", "mylar", "Mylar3 searches, downloads and files the issues.", [
    ["mylar.url", "Mylar3", "http://mylar3:8090"], ["mylar.key", "API key", "Mylar3: Settings, Web Interface"], ["kavita.link", "Address for readers", "https://comics.example.com, where the comics are read"]]],
  ["Which release", "", "", [
    ["books.language", "Language"], ["books.region", "Audible catalogue"], ["releases.prefer", "Prefer"], ["releases.smallest", "Lowest bit rate", "kbit/s. Smaller audiobooks are taken only when nothing else is there."],
    ["releases.patience", "Patience", "Minutes without progress until a torrent gives way to the next release."], ["releases.dramatized", "Accept dramatizations"], ["releases.pdf", "Accept PDF files"]]],
  ["Requests", "", "", [
    ["requests.both", "Always ask for both formats", "Whoever asks for a book gets the ebook and the audiobook."], ["requests.limit", "Open requests per member", "0 means no limit."],
    ["requests.never", "Never fetch", "One title, series or author per line. “audiobook: name” means only the audiobook."]]],
  ["Messages", "notify", "", [["notify.admins", "For administrators", "ntfy, Discord, Gotify, Home Assistant, tgram:// or json+https://"], ["link", "Address of this page", "https://gleeman.example.com, for links in messages"]]],
  ["Sign-in proxy", "", "For Authelia, Authentik and others. The header counts only when it comes from one of the listed addresses. Enter the address of any other reverse proxy too, or wrong passwords of one visitor lock out the others.", [
    ["access.header", "Header with the name", "Remote-User"], ["access.proxies", "Addresses of the proxy", "172.18.0.5 or 172.18.0.0/16"], ["access.admins", "Administrators", "One name per line"]]],
];

export function settings() {
  return h("section", { class: "page narrow" }, h("h1", {}, "Settings"), later(api("settings"), (all) => [state(), ...GROUPS.map((group) => form(group, all)), accounts(), keys()]));
}

function state() {
  const box = h("div");
  api("status").then(({ trouble, counts, owned, version }) => {
    const open = ["asked", "wanted", "missing", "downloading", "importing"].reduce((sum, name) => sum + (counts[name] ?? 0), 0);
    box.append(
      ...Object.values(trouble).map((text) => h("p", { class: "note bad" }, icon("triangle-alert"), h("span", {}, text))),
      ...Object.entries(me.kinds).filter(([, reason]) => reason).map(([kind, reason]) => h("p", { class: "note" }, icon("info"), h("span", {}, `${kind === "ebook" ? "Ebooks" : "Audiobooks"}: ${reason}`))),
      h("p", { class: "dim" }, `${plural(owned.ebook, "ebook")} and ${plural(owned.audiobook, "audiobook")} in the library, ${plural(open, "open request")}. Version ${version}.`));
  }, () => {});
  return box;
}

function form([title, test, text, fields], all) {
  const values = Object.fromEntries(Object.entries(all).map(([key, field]) => [key, field.value]));
  const changed = {};
  const lines = fields.map(([key, name, hint = "", only]) => {
    const field = all[key];
    const input = control(key, field, (value) => { changed[key] = value; values[key] = value; show(); save.disabled = false; });
    const wrong = h("span", { class: "wrong", role: "alert", id: `${key}-wrong` });
    const node = h("label", { class: `field ${field.kind}` }, h("span", { class: "name" }, name), input, h("span", { class: "hint", id: `${key}-hint` }, field.fixed ? "Set by the environment" : hint), wrong);
    input.setAttribute("aria-label", name);             // the name alone, and the rest as its description
    input.setAttribute("aria-describedby", `${key}-hint ${key}-wrong`);
    return { key, node, wrong, only };
  });
  const show = () => lines.forEach(({ node, only }) => { node.hidden = only ? !only(values) : false; });
  const said = h("p", { class: "said", role: "status" });
  const save = h("button", { type: "submit", class: "main", disabled: true }, "Save");
  const store = async () => {
    lines.forEach(({ wrong }) => { wrong.textContent = ""; });
    if (!Object.keys(changed).length) return;
    try {
      await api("settings", changed, "PUT");
    } catch (error) {
      for (const { key, wrong } of lines) wrong.textContent = error.fields?.[key] ?? "";
      throw error;
    }
    if (test === "notify" && "notify.admins" in changed) {
      const input = lines[0].node.querySelector("input");
      input.value = "";
      input.placeholder = changed["notify.admins"] ? "Set. Type to replace it" : "";
      remove.hidden = !changed["notify.admins"];
    }
    Object.keys(changed).forEach((key) => delete changed[key]);
    save.disabled = true;
    refresh(false);
  };
  const remove = button("Remove", async () => {
    changed["notify.admins"] = "";
    await store();
    toast("Removed.");
  });
  remove.hidden = !values["notify.admins"] || all["notify.admins"].fixed;
  const check = async () => {
    said.className = "said";
    said.textContent = "";
    await store();
    try {
      said.textContent = (await api(`settings/test/${test}`, {})).text;
      said.classList.add("good");
    } catch (error) {
      said.textContent = error.message;
      said.classList.add("bad");
    }
  };
  show();
  return h("form", { class: "group", onsubmit: act(async () => { await store(); toast("Saved."); }), autocomplete: "off" }, h("h2", {}, title), text && h("p", { class: "dim" }, text), lines.map(({ node }) => node), said,
    h("div", { class: "row" }, fields.length > 0 && save, test === "notify" && remove, test && button("Test", check, { name: "refresh-cw" })));
}

function control(key, field, change) {
  const { kind, value, choices: options, fixed } = field;
  const id = { name: key, disabled: fixed };
  const names = key === "books.region" ? REGIONS : NAMES;
  if (kind === "choice") return h("select", { ...id, onchange: (event) => change(event.target.value) }, options.map((option) => h("option", { value: option, selected: option === value }, option ? names[option] ?? option : "None")));
  if (kind === "switch") return h("input", { ...id, type: "checkbox", role: "switch", checked: value, onchange: (event) => change(event.target.checked) });
  if (kind === "number") return h("input", { ...id, type: "number", value, inputmode: "numeric", oninput: (event) => change(event.target.value) });
  if (kind === "secret") return h("input", { ...id, type: "password", placeholder: value ? "Set. Type to replace it" : "", autocomplete: "new-password", oninput: (event) => change(event.target.value) });
  if (kind === "pairs" || kind === "words" || kind === "networks") {
    const lines = value.map((entry) => (Array.isArray(entry) ? entry.join("=") : entry));
    return h("textarea", { ...id, rows: Math.max(2, lines.length + 1), spellcheck: "false", value: lines.join("\n"), oninput: (event) => change(event.target.value.split("\n").map((line) => line.trim()).filter(Boolean)) });
  }
  return h("input", { ...id, type: "text", value, spellcheck: "false", autocapitalize: "off", oninput: (event) => change(event.target.value) });
}

function accounts() {
  const list = h("div", { class: "list" });
  const load = async () => {
    const rows = await api("users");
    list.replaceChildren(...rows.map((user) => {
      const own = user.id === me.user.id;
      const change = (body) => act(async () => { await api(`users/${user.id}`, body(), "PATCH"); await load(); });
      return h("div", { class: "request" }, icon(user.role === "admin" ? "shield" : "user"), h("div", { class: "grow" }, h("strong", {}, user.name),
        h("span", { class: "dim small" }, `${plural(user.requests, "request")}, ${user.seen ? `seen ${when(user.seen)}` : "never seen"}${user.password ? "" : ", no password"}`)),
      user.role !== "admin" && h("label", { class: "check" }, h("input", { type: "checkbox", checked: user.trusted, onchange: change(() => ({ trusted: !user.trusted })) }), "no approval needed"),
      button("Password", async () => {
        const password = prompt(`New password for ${user.name} (at least 8 characters)`);
        if (!password) return;
        await api(`users/${user.id}`, { password }, "PATCH");
        toast("Changed.");
        await load();
      }, { name: "key-round" }),
      !own && button(user.role === "admin" ? "Make member" : "Make administrator", async () => { await api(`users/${user.id}`, { role: user.role === "admin" ? "member" : "admin" }, "PATCH"); await load(); }),
      !own && button("", async () => {
        if (!confirm(`Remove ${user.name}? The books stay.`)) return;
        await api(`users/${user.id}`, undefined, "DELETE");
        await load();
      }, { name: "trash-2", label: `Remove ${user.name}` }));
    }));
  };
  const add = h("form", { class: "row wrap", onsubmit: act(async (event) => {
    const { name, password } = event.target.elements;
    await api("users", { name: name.value, password: password.value });
    event.target.reset();
    await load();
  }) }, h("input", { name: "name", placeholder: "Name", required: true, "aria-label": "Name", autocomplete: "off" }), h("input", { name: "password", type: "password", placeholder: "Password", "aria-label": "Password", autocomplete: "new-password" }), h("button", { type: "submit" }, icon("plus"), "Add"));
  return h("section", { class: "group" }, h("h2", {}, "Accounts"), later(load(), () => list), add);
}

function keys() {
  const list = h("div", { class: "list" });
  const load = async () => {
    const rows = await api("keys");
    list.replaceChildren(...rows.map((key) => h("div", { class: "request" }, icon("key-round"), h("div", { class: "grow" }, h("strong", {}, key.name), h("span", { class: "dim small" }, key.seen ? `used ${when(key.seen)}` : "never used")),
      button("", async () => { await api(`keys/${key.id}`, undefined, "DELETE"); await load(); }, { name: "trash-2", label: `Remove ${key.name}` }))));
  };
  const add = h("form", { class: "row wrap", onsubmit: act(async (event) => {
    const { key } = await api("keys", { name: event.target.elements.name.value });
    event.target.reset();
    await load();
    list.append(h("p", { class: "note" }, icon("key-round"), h("span", {}, "Copy it now, it is shown only once: ", h("code", {}, key))));
  }) }, h("input", { name: "name", placeholder: "Name of the program", required: true, "aria-label": "Name of the program", autocomplete: "off" }), h("button", { type: "submit" }, icon("plus"), "New key"));
  return h("section", { class: "group" }, h("h2", {}, "API keys"), h("p", { class: "dim" }, "Other programs send a key in the header X-Api-Key."), later(load(), () => list), add);
}

// Everybody's own account

export function account() {
  const { user } = me;
  const saveAddress = async (notify) => {
    await api("me", { notify }, "PATCH");
    await refresh();
    toast("Saved.");
  };
  const notify = h("form", { class: "group", onsubmit: act((event) => saveAddress(event.target.elements.notify.value)) },
    h("h2", {}, "Messages"), h("p", { class: "dim" }, user.role === "admin" ? "Where to tell you that a book has arrived: an ntfy topic, a Discord webhook, Gotify, or tgram://bot-token/chat." : "Where to tell you that a book has arrived: a topic on ntfy.sh, a Discord webhook, tgram://bot-token/chat, or the server your administrator uses."),
    h("label", { class: "field" }, h("span", { class: "name" }, "Address"), h("input", { name: "notify", required: true, autocomplete: "off", placeholder: user.notify ? "Set. Type to replace it" : "https://ntfy.sh/my-books", spellcheck: "false", autocapitalize: "off" })),
    h("div", { class: "row" }, h("button", { type: "submit", class: "main" }, "Save"), user.notify && button("Remove", () => saveAddress("")), button("Test", async () => { await api("me/test", {}); toast("Sent."); }, { name: "send" })));
  const password = user.password && h("form", { class: "group", onsubmit: act(async (event) => {
    const { old, password: next } = event.target.elements;
    await api("me", { old: old.value, password: next.value }, "PATCH");
    event.target.reset();
    toast("Changed. Other devices are signed out.");
  }) }, h("h2", {}, "Password"), h("input", { type: "text", name: "username", autocomplete: "username", value: user.name, hidden: true }),
    h("label", { class: "field" }, h("span", { class: "name" }, "Now"), h("input", { name: "old", type: "password", autocomplete: "current-password", required: true })),
    h("label", { class: "field" }, h("span", { class: "name" }, "New"), h("input", { name: "password", type: "password", autocomplete: "new-password", minlength: 8, required: true })),
    h("div", { class: "row" }, h("button", { type: "submit", class: "main" }, "Change")));
  return h("section", { class: "page narrow" }, h("h1", {}, user.name), user.shelf !== null && shelf(user), notify, password,
    h("div", { class: "row" }, button("Sign out", async () => { await api("logout", {}); signedOut(); }, { name: "log-out" })), h("p", { class: "dim small" }, `${me.name} ${me.version}`));
}

function shelf(user) {
  return h("section", { class: "group" }, h("h2", {}, "Kobo"), h("p", { class: "dim" }, "New ebooks that you asked for go to this shelf in Calibre-Web. Mark the shelf there for Kobo sync."),
    later(api("me/shelves"), (rows) => h("label", { class: "field" }, h("span", { class: "name" }, "Shelf"), h("select", { onchange: act(async (event) => { await api("me", { shelf: event.target.value }, "PATCH"); await refresh(false); toast("Saved."); }) },
      h("option", { value: "" }, "None"), rows.map((row) => h("option", { value: row.id, selected: row.id === user.shelf }, row.name))))));
}
