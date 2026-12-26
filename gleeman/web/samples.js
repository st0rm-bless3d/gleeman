// A single audio element survives page changes and keeps the first tap a play gesture on iOS.
import { duration, h, icon } from "./lib.js";

const audio = new Audio();
audio.preload = "metadata";
const missing = new Set();
let current;
let loading = false;
const dock = h("div", { class: "sample-dock" });
const voices = (names) => names.length ? names.slice(0, 2).join(", ") + (names.length > 2 ? " and others" : "") : "Audiobook";

export function stopSample() {
  current = null;
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  dock.remove();
  update();
}

function play(book, edition) {
  if (current?.id !== edition.id) {
    current = { id: edition.id, book: book.id, title: book.title };
    audio.src = `api/sample/${encodeURIComponent(edition.id)}`;
    dock.replaceChildren(control(book, edition), h("span", {}, book.title),
      h("button", { class: "plain", "aria-label": "Stop sample", onclick: stopSample }, icon("x")));
  }
  if (audio.paused) {
    loading = true;
    audio.play().catch((error) => {
      if (error.name !== "AbortError" && current?.id === edition.id) unavailable();
    });
  } else audio.pause();
  update();
}

function unavailable() {
  if (!current) return;
  missing.add(current.id);
  stopSample();
}

function paint(button) {
  const active = current?.id === button.dataset.sample;
  const none = missing.has(button.dataset.sample);
  const playing = active && !audio.paused;
  const state = none ? "No" : playing ? "Pause" : "Play";
  const label = `${state} sample${none ? " for" : " of"} ${button.dataset.title}`;
  if (button.getAttribute("aria-label") !== label) {
    button.setAttribute("aria-label", label);
    button.title = label;
    button.disabled = none;
    button.replaceChildren(icon(none ? "ban" : playing ? "pause" : "play"));
  }
  button.classList.toggle("loading", playing && loading);
  button.setAttribute("aria-busy", String(playing && loading));
  const fraction = active && Number.isFinite(audio.duration) && audio.duration ? audio.currentTime / audio.duration : 0;
  button.style.setProperty("--played", `${fraction * 100}%`);
}

function update() {
  const dialog = document.querySelector("dialog");
  const show = current && !audio.paused && (dialog ? dialog.querySelector(".listening .sample")?.dataset.sample !== current.id :
    !document.querySelector(`.card > [data-sample="${CSS.escape(current.id)}"]`));
  if (show) {
    const parent = dialog ?? document.body;
    if (dock.parentNode !== parent) parent.append(dock);
  } else dock.remove();
  document.querySelectorAll(".sample").forEach(paint);
  for (const line of document.querySelectorAll(".listening")) {
    const id = line.querySelector(".sample").dataset.sample;
    const active = current?.id === id;
    const left = Math.ceil(audio.duration - audio.currentTime);
    line.querySelector("time").textContent = missing.has(id) ? "No sample" : active && loading && !audio.paused ? "Loading…" :
      active && Number.isFinite(left) ? `−${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : "";
    for (const skip of line.querySelectorAll(".skip")) skip.hidden = !active || audio.paused;
  }
}

audio.addEventListener("error", () => { if (audio.error && audio.error.code !== MediaError.MEDIA_ERR_ABORTED) unavailable(); });
audio.addEventListener("ended", stopSample);
for (const event of ["playing", "waiting", "pause", "timeupdate", "durationchange"]) audio.addEventListener(event, () => {
  if (event === "playing" || event === "pause") loading = false;
  if (event === "waiting") loading = true;
  if (event === "timeupdate" && audio.readyState >= audio.HAVE_CURRENT_DATA && !audio.seeking) loading = false;
  update();
});

function control(book, edition) {
  const button = h("button", { type: "button", class: "sample", "data-sample": edition.id, "data-title": book.title, onclick: () => play(book, edition) });
  paint(button);
  return button;
}

export const corner = (book) => book.audiobook && control(book, book);

function skip(seconds) {
  const seek = () => {
    if (!Number.isFinite(audio.duration)) return;
    const time = Math.max(0, Math.min(audio.duration, audio.currentTime + seconds));
    if (audio.fastSeek) audio.fastSeek(time);
    else audio.currentTime = time;
  };
  return h("button", { class: "plain skip", "aria-label": `${seconds < 0 ? "Back" : "Forward"} 15 seconds`, hidden: true, onclick: seek }, icon(seconds < 0 ? "back" : "forward"));
}

export function listen(book) {
  const editions = book.recordings ?? [];
  const selected = editions.find((entry) => entry.id === (book.asked.audiobook?.recording || current?.id)) ?? editions[0] ?? book;
  const speaker = h("span", { class: "grow" });
  const line = h("div", { class: "listening" }, control(book, selected), speaker, h("time", { "aria-label": "Time left" }), skip(-15), skip(15));
  const list = h("div", { class: "editions", role: "group", "aria-label": "Recordings" });
  function select(entry) {
    if (!book.asked.audiobook) book.recording = entry.id;
    line.firstChild.replaceWith(control(book, entry));
    show(entry);
    if (current?.book === book.id && !audio.paused && current.id !== entry.id) {
      if (missing.has(entry.id)) stopSample();
      else play(book, entry);
    } else update();
  }
  function show(entry) {
    const readers = entry.narrators.slice(0, 4).flatMap((name, index) => [index ? ", " : "read by ", h("a", { href: `#/narrator/${encodeURIComponent(name)}` }, name)]);
    speaker.replaceChildren(...(readers.length ? readers : ["Audiobook"]), entry.narrators.length > 4 ? " and others" : "");
    for (const button of list.children) button.setAttribute("aria-pressed", String(button.dataset.edition === entry.id));
  }
  if (editions.length > 1) {
    for (const entry of editions) {
      const facts = [entry.dramatized && "Dramatized", entry.minutes && duration(entry.minutes), entry.year].filter(Boolean).join(" · ");
      list.append(h("button", { type: "button", "data-edition": entry.id, onclick: () => select(entry) }, icon("check"),
        h("span", { class: "grow" }, voices(entry.narrators)), h("span", {}, facts)));
    }
    if (selected.id !== book.id && !book.asked.audiobook) book.recording = selected.id;
  }
  show(selected);
  setTimeout(update);
  return h("section", { class: "samples" }, line, editions.length > 1 && list);
}
