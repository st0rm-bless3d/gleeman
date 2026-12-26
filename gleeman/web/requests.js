// What somebody asked for, and how far it is.
import { act, api, button, choices, cover, empty, h, icon, later, plural, size, toast, when } from "./lib.js";
import { every, go, here, me, reload } from "./app.js";
import { KINDS } from "./books.js";

const OPEN = ["asked", "wanted", "missing", "downloading", "importing"];
const LOOK = { asked: ["hourglass", "Waits for approval"], wanted: ["search", "Searching"], missing: ["clock", "Not found yet"], downloading: ["download", "Downloading"], importing: ["folder", "Checked and filed"],
  done: ["circle-check", "In the library"], declined: ["ban", "Declined"], cancelled: ["x", "Cancelled"] };

export function requests({ query }) {
  const admin = me.user.role === "admin";
  const state = query.state === "done" ? "done" : "open";
  const everyone = admin && query.who !== "me";
  const change = (more) => {
    const next = { state, who: everyone ? "" : "me", ...more };
    const text = new URLSearchParams(Object.entries(next).filter(([name, value]) => value && !(name === "state" && value === "open")));
    go(`#/requests${text.size ? `?${text}` : ""}`, true);
  };
  const box = h("div", { class: "list" });
  const load = async () => {
    const rows = await api(`requests?${new URLSearchParams({ state, everyone, limit: 200 })}`);
    const nothing = state === "open" ? empty("inbox", "Nothing is on its way", "Books that you ask for appear here until they are in the library.") : empty("library", "Nothing has arrived yet");
    box.replaceChildren(...(rows.length ? rows.map((row) => line(row, everyone)) : [nothing]));
  };
  every(state === "open" ? 6 : 60, load);
  return h("section", { class: "page" }, h("h1", { class: "unseen" }, "Requests"),
    admin && trouble(),
    h("div", { class: "bar" }, choices("State", [["open", "On the way"], ["done", "Finished"]], state, (value) => change({ state: value })), admin && choices("Whose", [["", "Everyone"], ["me", "Mine"]], everyone ? "" : "me", (value) => change({ who: value }))),
    later(load(), () => box));
}

function trouble() {
  const box = h("div");
  if (me.trouble) api("status").then(({ trouble: found }) => box.append(...Object.values(found).map((text) => h("p", { class: "note bad" }, icon("triangle-alert"), h("span", {}, text)))), () => {});
  return box;
}

const about = (row) => {
  if (row.state === "missing" && row.next) return `${row.note || "Not found yet."} Next try ${when(row.next)}.`;
  if (row.state === "downloading") return row.progress > 0 ? `${Math.round(row.progress * 100)} %` : row.note.startsWith("Downloading ") ? "Download begins" : row.note;
  if (row.state === "done") return `In the library since ${when(row.finished)}`;
  return row.note || LOOK[row.state][1];
};

function line(row, everyone) {
  const [sign, word] = LOOK[row.state];
  const entry = h("a", { class: `request ${row.state}`, href: here({ request: row.id }) }, cover(row),
    h("div", { class: "grow" },
      h("strong", {}, row.title), h("span", { class: "dim" }, [row.author, row.narrators?.join(", "), row.series && `${row.series} ${row.number}`.trim()].filter(Boolean).join(" · ")),
      h("span", { class: "state" }, icon(sign, word), about(row)),
      row.state === "downloading" && h("progress", { value: row.progress, max: 1, "aria-label": "Progress" }),
      everyone && row.readers.length > 0 && h("span", { class: "dim small" }, `${row.readers.join(", ")}, ${when(row.created)}`)),
    h("span", { class: "sort" }, icon(KINDS[row.kind].icon, KINDS[row.kind].name)));
  if (row.state !== "asked" || me.user.role !== "admin") return entry;
  return h("div", { class: "answer" }, entry, h("div", { class: "row" }, approve(row), decline(row)));
}

const approve = (row) => button("Approve", async () => { await api(`requests/${row.id}/approve`, {}); toast(`${row.title} is being searched.`); reload(); }, { kind: "main", name: "check" });
const decline = (row) => button("Decline", async () => {
  const reason = prompt("Reason (the reader sees it, and you may leave it empty)", "");
  if (reason === null) return;
  await api(`requests/${row.id}/decline`, { reason });
  reload();
}, { name: "x" });

// The sheet of one request

export function sheet(number) {
  const box = h("article", { class: "book" });
  let shown = "";
  const load = async () => {
    const row = await api(`requests/${number}`);
    const text = JSON.stringify(row);
    if (text === shown) return;
    shown = text;
    const open = box.querySelector("details")?.open;
    box.replaceChildren(...[content(row, load)].flat(3).filter(Boolean));
    if (open) box.querySelector("details").open = true;
  };
  every(6, load);
  return later(load(), () => box);
}

function content(row, load) {
  const admin = me.user.role === "admin";
  const does = (action, text, options, body = {}) => button(text, async () => { await api(`requests/${row.id}/${action}`, body); await load(); reload(); }, options);
  const [sign] = LOOK[row.state];
  return [
    h("header", {}, cover(row, true), h("div", {},
      h("h1", { id: "sheet-title" }, h("a", { href: here({ request: null, book: row.book }) }, row.title)), h("p", {}, row.author && `by ${row.author}`), h("p", { class: "dim" }, KINDS[row.kind].name, row.narrators?.length && ` · ${row.narrators.join(", ")}`, row.series && `, ${row.series} ${row.number}`),
      h("p", { class: `state ${row.state}` }, icon(sign), about(row)), row.state === "downloading" && h("progress", { value: row.progress, max: 1, "aria-label": "Progress" }))),
    h("div", { class: "row wrap" },
      admin && row.state === "asked" && [approve(row), decline(row)],
      row.link && h("a", { class: "button main", href: row.link, target: "_blank", rel: "noopener" }, "Open", icon("external-link")),
      admin && ["missing", "wanted", "cancelled", "declined", "done"].includes(row.state) && row.kind !== "comic" && does("retry", row.state === "done" ? "Fetch it again" : "Search now", { name: "refresh-cw" }),
      OPEN.includes(row.state) && button(row.readers.length > 1 && !admin ? "I do not need it any more" : "Cancel", async () => { await api(`requests/${row.id}/cancel`, {}); history.back(); reload(); }, { name: "x" })),
    row.events.length > 0 && h("section", {}, h("h2", {}, "History"), h("ol", { class: "events" }, row.events.map((event) => h("li", {}, h("time", {}, when(event.at)), h("span", {}, event.text))))),
    admin && row.place && h("p", { class: "dim small path" }, icon("folder"), row.place),
    admin && row.releases?.length > 0 && releases(row, load),
  ];
}

function releases(row, load) {
  const fit = row.releases.filter((release) => !release.reason).length;
  return h("details", { open: row.state === "missing" }, h("summary", {}, `${plural(row.releases.length, "release")}, ${fit} ${fit === 1 ? "fits" : "fit"}`),
    h("ul", { class: "releases" }, row.releases.map((release) => h("li", { class: release.reason ? "refused" : "" },
      h("div", { class: "grow" }, h("strong", {}, release.name),
        h("span", { class: "dim small facts" }, h("span", {}, icon(release.protocol === "usenet" ? "newspaper" : "magnet"), release.indexer), h("span", {}, size(release.size)), release.format && h("span", {}, release.format.toUpperCase()),
          release.kbps > 0 && h("span", {}, `${release.kbps} kbit/s`), release.seeders != null && h("span", {}, `${release.seeders} seeders`)),
        release.reason && h("span", { class: "why" }, release.reason)),
      ["importing", "asked"].includes(row.state) ? null : button("Take", async () => {
        if (release.reason && !confirm(`This release was refused: ${release.reason}. Take it anyway?`)) return;
        await api(`requests/${row.id}/take`, { release: release.id });
        toast("The download has begun.");
        await load();
        reload();
      }, { label: `Take ${release.name}` })))));
}

// Authors and series that somebody follows

export function following() {
  const box = h("div", { class: "list" });
  const load = async () => {
    const rows = await api("follows");
    box.replaceChildren(...(rows.length ? rows.map((row) => h("div", { class: "request" }, icon(row.what === "narrator" ? "headphones" : row.what === "author" ? "user" : "library"), h("div", { class: "grow" },
      h("a", { href: row.what !== "series" ? `#/${row.what}/${encodeURIComponent(row.name)}` : `#/series/${row.key}?name=${encodeURIComponent(row.name)}` }, h("strong", {}, row.name)),
      h("span", { class: "dim" }, row.what === "narrator" ? "Narrator · Release alerts" : `${row.what === "author" ? "Author" : "Series"} · Request ${row.kinds.map((kind) => `${KINDS[kind].one}s`).join(" and ")}`)),
    button("Stop", async () => { await api(`follows/${row.id}`, undefined, "DELETE"); await load(); }, { name: "x", label: `Stop following ${row.name}` }))) : [empty("bookmark", "You follow nobody yet", "Follow an author or series for books, or a narrator for release alerts.")]));
  };
  return h("section", { class: "page narrow" }, h("h1", {}, "Following"), later(load(), () => box));
}
