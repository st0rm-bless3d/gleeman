// Finding books and asking for them.
import { act, api, button, choices, cover, day, duration, empty, h, icon, later, plural, toast } from "./lib.js";
import { go, here, me, refresh } from "./app.js";
import { corner, listen } from "./samples.js";

export const KINDS = { ebook: { icon: "book-open", name: "Ebook", one: "ebook" }, audiobook: { icon: "headphones", name: "Audiobook", one: "audiobook" }, comic: { icon: "layers", name: "Comic", one: "comic" } };
const WORDS = { asked: "Waits for approval", wanted: "Searching", missing: "Not found yet", downloading: "Downloading", importing: "Almost there" };

export const progress = (asked) => (asked.state === "downloading" && asked.progress > 0 ? `${Math.round(asked.progress * 100)} %` : WORDS[asked.state]);

/** The two small signs on a cover: green when the household has it, amber when it is on its way. */
function marks(book) {
  const found = [];
  for (const kind of Object.keys(KINDS)) {
    if (book.has[kind] !== undefined) found.push(h("span", { class: "mark has" }, icon(KINDS[kind].icon, `${KINDS[kind].name} in the library`)));
    else if (book.asked[kind]) found.push(h("span", { class: "mark asked" }, icon(KINDS[kind].icon, `${KINDS[kind].name}: ${progress(book.asked[kind])}`)));
  }
  return found.length ? h("div", { class: "marks" }, found) : null;
}

const place = (book) => here({ book: book.id });

export function card(book, number = "") {
  const picture = cover(book);
  picture.append(marks(book) ?? "");
  if (number) picture.append(h("span", { class: "nth" }, number));
  const link = h("a", { href: place(book) }, picture, h("strong", {}, book.title), h("span", {}, book.authors.length ? book.authors.slice(0, 2).join(", ") : [book.publisher, book.year || ""].filter(Boolean).join(", ")));
  return h("div", { class: "card", "data-book": book.id }, link, corner(book));
}

const grid = (books) => h("div", { class: "grid" }, books.map((book) => card(book)));

// The first page: what other people listen to, and the results of a search.

export function discover({ query }) {
  const text = (query.q ?? "").trim();
  if (!text) return shelves(query);
  if (!document.querySelector("main .results")) {
    shelfPosition = scrollY;
    scrollTo(0, 0);
  }
  return results(text, query.in === "comics" && me.comics);
}

let shelfPosition = 0;
let search;
let activity;
let announcement;

export function stopSearch() {
  clearTimeout(activity);
  clearTimeout(announcement);
  search?.abort();
  document.querySelector("#search")?.removeAttribute("aria-busy");
}

function results(text, comics) {
  const page = document.querySelector("main .results") ?? h("section", { class: "page results" });
  const count = page.querySelector('[role="status"]') ?? h("span", { class: "unseen", role: "status", "aria-atomic": "true" });
  const related = page.querySelector(".related") ?? h("div", { class: "related" });
  const area = page.querySelector(":scope > .later") ?? h("div", { class: "later" });
  if (!page.firstChild) {
    page.append(h("h1", { class: "unseen" }));
    area.append(document.querySelector("main .grid") ?? skeleton());
    page.append(related, area, count);
  }
  page.firstChild.textContent = `Books for “${text}”`;
  page.querySelector(".bar")?.remove();
  if (me.comics) related.before(h("div", { class: "bar" }, choices("What to search", [["", "Books"], ["comics", "Comics"]], comics ? "comics" : "", (value) => go(here({ in: value }), true))));
  if (comics) {
    related.replaceChildren();
    area.removeAttribute("aria-busy");
    area.replaceChildren(later(api(`comics?q=${encodeURIComponent(text)}`), (books) =>
      books.length ? grid(books) : empty("search", `Nothing found for “${text}”`, "Try the title or the publisher."), skeleton()));
    return page;
  }

  search = new AbortController();
  const { signal } = search;
  const bar = document.querySelector("#search");
  const start = performance.now();
  activity = setTimeout(() => bar.setAttribute("aria-busy", "true"), 300);
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, start + ms - performance.now())));
  const ask = (phase) => api(`search/${phase}?q=${encodeURIComponent(text)}`, undefined, "GET", signal);
  async function update() {
    let shown = false;
    try {
      for (const [phase, after] of [["local", 0], ["quick", 150], ["full", 420]]) {
        if (after) await wait(after);
        if (signal.aborted) return;
        const { books, links, complete } = await ask(phase);
        if (signal.aborted) return;
        if (books.length || complete || links.length && phase === "quick") {
          showMatches(area, related, books, links, text);
          shown = true;
          clearTimeout(announcement);
          announcement = setTimeout(() => { count.textContent = plural(books.length, "result"); }, complete ? 300 : 700);
        }
        if (complete) break;
      }
    } catch (error) {
      if (!signal.aborted && !shown) {
        related.replaceChildren();
        area.replaceChildren(empty("triangle-alert", "Search failed", error.message));
      }
    } finally {
      if (!signal.aborted) {
        clearTimeout(activity);
        bar.removeAttribute("aria-busy");
        area.removeAttribute("aria-busy");
      }
    }
  }
  area.setAttribute("aria-busy", "true");
  update();
  return page;
}

function showMatches(area, related, books, links, text) {
  related.replaceChildren(...links.map(({ what, name, id }) => h("a", {
    href: what === "series" ? `#/series/${encodeURIComponent(id)}?name=${encodeURIComponent(name)}` : `#/${what}/${encodeURIComponent(name)}`,
  }, name, h("span", { class: "dim" }, `, ${what}`))));
  if (!books.length) {
    area.replaceChildren(...(links.length ? [] : [empty("search", `Nothing found for “${text}”`, "Try the title and the author's last name, or the ISBN.")]));
    return;
  }
  const cards = area.querySelector(".grid");
  if (!cards) return area.replaceChildren(grid(books));
  const found = new Map(books.map((book) => [book.id, book]));
  const shown = new Map();
  for (const node of [...cards.children]) {
    const book = found.get(node.dataset.book);
    if (!book) node.remove();
    else {
      node.querySelector("a").href = place(book);
      shown.set(book.id, node);
    }
  }
  cards.removeAttribute("aria-busy");
  // Cards stay where they are, unless another book is now the best match.
  const order = cards.firstChild?.dataset.book === books[0].id ? new Set([...shown.keys(), ...found.keys()]) : found.keys();
  [...order].forEach((id, index) => {
    const node = shown.get(id) ?? card(found.get(id));
    if (cards.children[index] !== node) cards.insertBefore(node, cards.children[index] ?? null);
  });
}

function skeleton() {
  return h("div", { class: "grid", "aria-busy": "true" }, Array.from({ length: 12 }, () => h("div", { class: "card ghost" }, h("div", { class: "cover" }))));
}

function shelves(query) {
  const position = document.querySelector("main .results") && shelfPosition;
  shelfPosition = 0;
  const order = query.order ?? "popular";
  const category = query.shelf ?? "";
  const names = h("nav", { class: "chips", "aria-label": "Categories" });
  const change = (more) => {
    const next = new URLSearchParams(Object.entries({ shelf: category, order, ...more }).filter(([name, value]) => value && !(name === "order" && value === "popular")));
    return `#/${next.size ? `?${next}` : ""}`;
  };
  api("shelves").then(
    (rows) => {
      names.replaceChildren(...rows.map((row) => h("a", { href: change({ shelf: row.id }), "aria-current": row.id === category ? "page" : null }, row.name)));
      names.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest", inline: "center" });
    },
    () => names.remove(),
  );
  const news = h("div", { class: "releases-shelf" });
  const today = new Date().toLocaleDateString("sv-SE");
  const soon = (date) => new Date(`${date}T12:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  api("news").then((books) => {
    if (!books.length) return;
    news.append(h("h2", { class: "month" }, "New for you"), h("div", { class: "covers" }, books.map((book) => card(book, book.released > today ? soon(book.released) : ""))));
  }, () => {});
  const nothing = { popular: "Nothing is on this shelf.", new: "No well-known book has come out here lately.", soon: "No announced book is known here." };
  return h("section", { class: "page" }, h("h1", { class: "unseen" }, "Books"),
    news, h("div", { class: "bar" }, names, choices("Order", [["popular", "Popular"], ["new", "New"], ["soon", "Coming"]], order, (value) => go(change({ order: value }), true))),
    later(api(`shelf?${new URLSearchParams({ category, order })}`), (books) => {
      if (position) requestAnimationFrame(() => {
        if (!document.querySelector("main .results")) scrollTo(0, position);
      });
      return books.length ? (order === "soon" ? calendar(books) : grid(books)) : empty("library", nothing[order]);
    }, skeleton()));
}

function calendar(books) {
  const months = Map.groupBy(books, (book) => book.released.slice(0, 7));
  return [...months].map(([month, list]) => h("section", {}, h("h2", { class: "month" }, new Date(`${month}-15T12:00:00`).toLocaleDateString([], { month: "long", year: "numeric" })), grid(list)));
}

// All books of an author or a series.

export function author({ parts }) {
  const name = decodeURIComponent(parts[1] ?? "");
  return list(name, "author", name, "", api(`author?name=${encodeURIComponent(name)}`), (books) => grid(books));
}

export function narrator({ parts }) {
  const name = decodeURIComponent(parts[1] ?? "");
  return list(name, "narrator", name, "", api(`narrator?name=${encodeURIComponent(name)}`), grid);
}

export function series({ parts, query }) {
  return list(query.name ?? "Series", "series", query.name ?? "", parts[1], api(`series/${encodeURIComponent(parts[1])}`), (books) => [rest(books), h("div", { class: "grid" }, books.map((book) => card(book, book.number)))]);
}

function list(title, what, name, key, promise, show) {
  const page = h("section", { class: "page" }, h("header", { class: "head" }, h("h1", {}, title), h("div", { class: "head-actions" })));
  page.append(later(promise, (books) => {
    if (!books.length) return empty("library", "No books are known here");
    page.querySelector(".head-actions").append(follow(what, name, key));
    return show(books);
  }, skeleton()));
  return page;
}

/** One button for everything of a series that is still missing. */
function rest(books) {
  const today = new Date().toISOString().slice(0, 10);
  const able = Object.keys(me.kinds).filter((kind) => !me.kinds[kind]);
  const open = able.map((kind) => [kind, books.filter((book) => book.has[kind] === undefined && !book.asked[kind] && book.released <= today && (kind === "ebook" || book.audiobook))]).filter(([, missing]) => missing.length);
  if (!open.length) return null;
  return h("div", { class: "row wrap" }, open.map(([kind, missing]) => button(`Ask for ${missing.length === 1 ? "the missing" : `all ${missing.length} missing`} ${KINDS[kind].one}${missing.length === 1 ? "" : "s"}`, async () => {
    let done = 0;
    for (const book of missing) {
      await api("requests", { book: book.id, kinds: [kind] });
      done += 1;
    }
    toast(`Asked for ${plural(done, KINDS[kind].one)}.`);
    refresh();
  }, { name: KINDS[kind].icon })));
}

function follow(what, name, key) {
  const box = h("span");
  const draw = (row) => box.replaceChildren(row
    ? button("Following", async () => { await api(`follows/${row.id}`, undefined, "DELETE"); draw(null); }, { name: "bookmark-check", kind: "on", label: "Stop following" })
    : button("Follow", async () => {
      const kinds = Object.keys(me.kinds).filter((kind) => !me.kinds[kind]);
      const { id } = await api("follows", { what, name, key, kinds: what === "narrator" ? [] : kinds.length ? kinds : ["ebook"] });
      toast(what !== "narrator" ? `New books ${what === "author" ? `by ${name}` : `in ${name}`} are asked for by themselves.`
        : me.user.notify ? `You get a message when ${name} reads something new.` : "New recordings appear on the first page. For messages, add an address to your account.");
      draw({ id });
    }, { name: "bookmark" }));
  api("follows").then((rows) => {
    const same = (text) => text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
    draw(rows.find((row) => row.what === what && (what === "series" ? row.key === key : same(row.name) === same(name))));
  }, () => {});
  return box;
}

// The sheet with everything about one book.

export function sheet(identity) {
  return later(api(`book/${encodeURIComponent(identity)}`), details);
}

function details(book) {
  const comic = book.id.startsWith("c:");
  const facts = [
    !book.recordings?.length && book.minutes ? duration(book.minutes) : "",
    book.issues ? plural(book.issues, "issue") : "",
    book.recordings?.length ? "" : book.released > new Date().toISOString().slice(0, 10) ? `comes out ${day(book.released)}` : book.year || "",
    book.publisher,
  ].filter(Boolean);
  const about = h("div", { class: "about" }, (book.about || "").split("\n").filter(Boolean).map((text) => h("p", {}, text)));
  const box = h("article", { class: "book" },
    h("header", {}, cover(book, true), h("div", {},
      h("h1", { id: "sheet-title" }, book.title),
      book.subtitle && h("p", { class: "subtitle" }, book.subtitle),
      book.authors.length > 0 && h("p", {}, "by ", book.authors.map((name, place) => [place ? ", " : "", h("a", { href: `#/author/${encodeURIComponent(name)}` }, name)])),
      book.series && h("p", {}, book.series_id ? h("a", { href: `#/series/${book.series_id}?name=${encodeURIComponent(book.series)}` }, book.series) : book.series, book.number && ` ${book.number}`),
      h("p", { class: "dim facts" }, book.rating > 0 && book.ratings > 4 && h("span", { class: "rating" }, icon("star"), `${book.rating.toFixed(1)} (${book.ratings.toLocaleString()})`), facts.map((fact) => h("span", {}, String(fact))))),
    ),
    book.audiobook && listen(book),
    h("div", { class: "kinds" }, comic ? row(book, "comic") : rows(book)),
    about);
  if (book.about?.length > 500) {
    about.classList.add("long");
    about.after(h("button", { type: "button", class: "plain", onclick: (event) => { about.classList.toggle("long"); event.currentTarget.textContent = about.classList.contains("long") ? "Show more" : "Show less"; } }, "Show more"));
  }
  if (book.series_id) box.append(strip(book.series, `#/series/${book.series_id}?name=${encodeURIComponent(book.series)}`, api(`series/${book.series_id}`), book, true));
  if (book.authors.length) box.append(strip(`More by ${book.authors[0]}`, `#/author/${encodeURIComponent(book.authors[0])}`, api(`author?name=${encodeURIComponent(book.authors[0])}`), book, false));
  return box;
}

/** A line of covers that can be pushed sideways. */
function strip(title, address, promise, current, numbers) {
  const box = h("section", { class: "strip" });
  promise.then((books) => {
    const others = books.filter((book) => numbers || book.id !== current.id && book.series !== current.series || !current.series && book.id !== current.id);
    if (others.length < 2) return;
    const covers = h("div", { class: "covers" }, others.slice(0, 40).map((book) => {
      const entry = card(book, numbers ? book.number : "");
      if (book.id === current.id) entry.setAttribute("aria-current", "true");
      return entry;
    }));
    box.append(h("h2", {}, h("a", { href: address }, title, icon("chevron-right"))), covers);
    const mine = covers.querySelector("[aria-current]");
    if (mine) covers.scrollLeft = mine.offsetLeft - covers.offsetLeft - 60;
  }, () => {});
  return box;
}

const ask = async (book, kinds) => {
  const made = await api("requests", { book: book.id, kinds, recording: kinds.includes("audiobook") ? book.recording : undefined });
  const waits = made.some((request) => request.state === "asked");
  toast(waits ? "Asked. Somebody has to approve it." : book.released > new Date().toISOString().slice(0, 10) ? "Asked. The search begins when the book is out." : "Asked. The search has begun.");
  refresh();
};

function rows(book) {
  const kinds = ["ebook", "audiobook"].filter((kind) => !me.kinds[kind] || book.has[kind] !== undefined);
  if (!kinds.length) return h("p", { class: "note" }, icon("info"), me.user.role === "admin" ? h("span", {}, "Nothing can be fetched yet. ", h("a", { href: "#/settings" }, "Open the settings"), ".") : "Nothing can be fetched yet. An administrator has to finish the settings.");
  const free = kinds.filter((kind) => !me.kinds[kind] && book.has[kind] === undefined && !book.asked[kind] && (kind === "ebook" || book.audiobook));
  const list = kinds.map((kind) => row(book, kind, me.both && free.length === 2));
  if (me.both && free.length === 2) list.push(h("div", { class: "row" }, button("Ask for this book", () => ask(book, free), { kind: "main wide", name: "plus" })));
  return list;
}

function row(book, kind, quiet = false) {
  const { icon: sign, name, one } = KINDS[kind];
  const line = h("div", { class: "kind" }, icon(sign), h("div", { class: "grow" }, h("strong", {}, name)));
  const say = (text, style = "") => line.children[1].append(h("span", { class: style }, text));
  const asked = book.asked[kind];
  if (book.has[kind] !== undefined) {
    say(book.part ? `In the library: ${book.part}` : "In the library", "good");
    if (kind === "ebook" && me.user.shelf) line.append(button("On my shelf", async () => { await api("me/shelf", { book: book.id }); toast("It is on your shelf in Calibre-Web."); }, { name: "tablet-smartphone", label: "Put this ebook on my shelf in Calibre-Web" }));
    if (book.has[kind]) line.append(h("a", { class: "button", href: book.has[kind], target: "_blank", rel: "noopener" }, "Open", icon("external-link")));
  } else if (asked) {
    say(progress(asked), "warm");
    if (asked.mine || me.user.role === "admin") line.append(h("a", { class: "button", href: `#/requests/${asked.id}` }, "Details"));
    else line.append(button("Tell me too", () => ask(book, [kind]), { name: "bell" }));
  } else {
    const known = kind !== "audiobook" || book.audiobook;
    if (!known) say("No recording is known", "dim");
    if (!quiet) line.append(button("Ask for it", () => ask(book, [kind]), { kind: known ? "main" : "", name: "plus", label: `Ask for the ${one}` }));
  }
  return line;
}
