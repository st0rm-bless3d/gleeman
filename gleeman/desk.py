"""The way of a request: asked, searched, downloaded, checked, filed, in the library."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from gleeman import checks, importer, notify
from gleeman.catalog import Book, Catalog, key_of, load_cover, same_work
from gleeman.config import Settings, Wrong
from gleeman.downloaders import NAMES, State, client, fetch
from gleeman.indexers import Gone, Prowlarr, Trouble, trouble
from gleeman.libraries import FRESH, Audiobookshelf, CalibreWeb, Owned, Shelves
from gleeman.releases import Preferences, Verdict, Wanted, different_volume
from gleeman.store import Store
from gleeman.words import counted, sentence, title_key, words

log = logging.getLogger("gleeman.desk")
KINDS = ("ebook", "audiobook")
OPEN = ("asked", "wanted", "missing", "downloading", "importing")
HOUR, DAY = 3600, 86400
AGAIN = [HOUR, 6 * HOUR] + [DAY] * 7        # after each search without a result; later once a week
# Indexers can report slightly different byte counts for the same recording.
REFUSED = ("x.request = r.request AND x.name = r.name AND (x.size = r.size OR "
           "(round(x.size / 1e6) = round(r.size / 1e6) AND (SELECT kind FROM requests WHERE id = r.request) = 'audiobook'))")


class Enough(Wrong):
    """A member has as many open requests as allowed."""


def wanted_of(kind: str, book: Book, language: str) -> Wanted:
    chosen = kind == "audiobook" and bool(book.get("recording"))
    others = tuple(name for other in book.get("recordings", []) if other["id"] != book["recording"] for name in other["narrators"]) if chosen else ()
    return Wanted(kind, book["title"], tuple(book["authors"]), book.get("series") or "", book.get("number") or "", (book.get("minutes") or 0) if kind == "audiobook" else 0,
                  language, book.get("subtitle") or "", tuple(book.get("also") or []), tuple(book.get("narrators") or []),
                  chosen=chosen, other_narrators=others, dramatized=chosen and bool(book.get("dramatized")))


class Desk:
    def __init__(self, http: httpx.AsyncClient, store: Store, settings: Settings, catalog: Catalog, prowlarr: Prowlarr, shelves: Shelves, calibreweb: CalibreWeb):
        self.http, self.store, self.settings = http, store, settings
        self.catalog, self.prowlarr, self.shelves, self.calibreweb = catalog, prowlarr, shelves, calibreweb
        self.wake = asyncio.Event()
        self.trouble: dict[str, str] = {}           # what the administrator has to look at
        self.busy: set[int] = set()                 # requests that are being searched or imported
        self.lost: dict[int, int] = defaultdict(int)
        self.later: dict[tuple[int, str, int], float] = {}      # releases whose source has a problem at the moment, and until when they are left alone
        self.importing = asyncio.Lock()
        self.looked = 0.0                           # when the libraries were last asked for new books
        self.messages: set[asyncio.Task[None]] = set()

    # Asking

    def preferences(self) -> Preferences:
        return Preferences(self.settings["releases.prefer"], self.settings["releases.dramatized"], self.settings["releases.pdf"], int(self.settings["releases.smallest"]))

    def able(self, kind: str) -> str:
        """Why this kind of book cannot be fetched, or "" when it can."""
        if not self.prowlarr.ready:
            return "Prowlarr is not set up yet."
        if not self.settings["usenet.type"] and not self.settings["torrent.type"]:
            return "No download program is set up yet."
        if not self.settings[f"{kind}s.folder"]:
            return f"The folder for {kind}s is not set yet."
        return ""

    def never(self, kind: str, book: Book) -> bool:
        text = " ".join(words(" ".join([book["title"], book.get("subtitle") or "", book.get("series") or "", *(book.get("also") or []), *book["authors"]])))
        return any(f" {' '.join(words(name))} " in f" {text} " for name in self._banned(kind))

    def _banned(self, kind: str) -> list[str]:
        entries = [entry.rpartition(":") for entry in self.settings["requests.never"]]
        return [name for only, _, name in entries if name.strip() and (not only.strip() or only.strip().lower() == kind)]

    def open_request(self, kind: str, book: Book) -> dict[str, Any] | None:
        marks = ", ".join("?" * len(OPEN))
        for row in self.store.all(f"SELECT * FROM requests WHERE kind = ? AND state IN ({marks})", kind, *OPEN):
            other = json.loads(row["book"])
            if row["key"] == key_of(book) or same_work(book, other):
                return row
        return None

    async def ask(self, user: dict[str, Any], book: Book, kinds: list[str], again: bool = False) -> list[dict[str, Any]]:
        """Ask for a book. Raises Wrong with the reason when nothing can be done."""
        await self.shelves.ready()
        if self.settings["requests.both"]:
            kinds = [*kinds, *(kind for kind in KINDS if kind not in kinds and not self.able(kind) and not self.shelves.find(kind, book) and (kind == "ebook" or book.get("audiobook")))]
        made, reasons = [], []
        for kind in kinds:
            try:
                made.append(self._ask(user, book, kind, again))
            except Wrong as error:
                reasons.append(error)
        if not made:
            raise reasons[0] if reasons else Wrong("Ask for an ebook or an audiobook.")
        self.wake.set()
        return made

    def _ask(self, user: dict[str, Any], book: Book, kind: str, again: bool) -> dict[str, Any]:
        if kind not in KINDS:
            raise Wrong("Ask for an ebook or an audiobook.")
        if reason := self.able(kind):
            raise Wrong(reason)
        if self.never(kind, book):
            raise Wrong("This book is on the list of books that are never fetched.")
        if self._banned(kind) and not set(words(" ".join(book["authors"]))) - {"unknown"}:
            raise Wrong("The catalogue does not name the author, so this book cannot be compared with the list of books that are never fetched.")
        if not again and self.shelves.find(kind, book):
            raise Wrong(f"The household has this {kind} already.")
        now = time.time()
        free = user["role"] == "admin" or user["trusted"]
        if row := self.open_request(kind, book):
            if kind == "audiobook" and book.get("recording") and book["recording"] != json.loads(row["book"]).get("recording"):
                raise Wrong("Someone has already asked for another recording of this book.")
            self.store.run("INSERT OR IGNORE INTO readers(request, user, created) VALUES(?, ?, ?)", row["id"], user["id"], now)
            if row["state"] == "asked" and free:
                self.approve(row["id"])
            return self.show(row["id"])
        self.room(user)
        book = dict(book)
        book.pop("sample_url", None)
        editions = book.pop("recordings", [])
        if kind == "audiobook" and book.get("recording"):
            book["recordings"] = [{"id": edition["id"], "narrators": edition["narrators"]} for edition in editions]
        else:
            book.pop("recording", None)
        with self.store:
            number = self.store.add("requests", kind=kind, book=json.dumps(book, ensure_ascii=False), key=key_of(book), title=book["title"], author=(book["authors"] or [""])[0],
                                    state="wanted" if free else "asked", created=now, changed=now)
            self.store.add("readers", request=number, user=user["id"], created=now)
            self.note(number, f"Asked for the {kind}.")
        if not free:
            self.tell_admins(f"{user['name']} asks for a book", f"{book['title']} by {(book['authors'] or ['unknown'])[0]} ({kind})")
        return self.show(number)

    def room(self, user: dict[str, Any]) -> None:
        """Raises Enough when a member has as many open requests as allowed."""
        limit = self.settings["requests.limit"]
        if limit and user["role"] != "admin" and not user["trusted"]:
            marks = ", ".join("?" * len(OPEN))
            count = self.store.value(f"SELECT count(*) FROM requests JOIN readers ON request = id WHERE user = ? AND state IN ({marks})", user["id"], *OPEN)
            if count >= limit:
                raise Enough(f"You have {counted(count, 'open request')}. Wait for a book before you ask for more.")

    def show(self, number: int) -> dict[str, Any]:
        row = self.store.one("SELECT * FROM requests WHERE id = ?", number)
        if row is None:
            raise Wrong("This request does not exist.")
        return row

    def note(self, number: int, text: str) -> None:
        last = self.store.one("SELECT id, text FROM events WHERE request = ? ORDER BY id DESC LIMIT 1", number)
        if last and last["text"] == text[:500]:
            self.store.change("events", last["id"], at=time.time())
        else:
            self.store.add("events", request=number, at=time.time(), text=text[:500])

    def change(self, number: int, state: str, note: str = "", wait: float = 0, **more: Any) -> None:
        now = time.time()
        self.store.change("requests", number, state=state, note=note[:300], changed=now, next=now + wait, **more)
        if note:
            self.note(number, note)

    def approve(self, number: int) -> None:
        if self.show(number)["state"] != "asked":
            raise Wrong("This request does not wait for an answer.")
        self.change(number, "wanted", "Approved.")
        self.wake.set()

    def decline(self, number: int, reason: str = "") -> None:
        row = self.show(number)
        if row["state"] != "asked":
            raise Wrong("This request does not wait for an answer.")
        self.change(number, "declined", reason.strip() or "Declined.", finished=time.time())
        self.tell_readers(row, "Your request was declined", f"{row['title']}{f': {reason.strip()}' if reason.strip() else ''}")

    async def cancel(self, number: int) -> None:
        row = self.show(number)
        if row["state"] not in OPEN:
            raise Wrong("This request is finished.")
        if number in self.busy:
            raise Wrong("Wait a moment, the program is working on this request.")
        self.change(number, "cancelled", "Cancelled.", finished=time.time())
        await self._drop(number, "cancelled")

    def _can_reopen(self, row: dict[str, Any]) -> None:
        if row["state"] not in OPEN and self.open_request(row["kind"], json.loads(row["book"])):
            raise Wrong("There is a newer request for this book.")

    async def retry(self, number: int) -> None:
        """Search at once, also for releases that were refused before."""
        row = self.show(number)
        if number in self.busy:
            raise Wrong("The program is searching already.")
        if row["state"] not in ("missing", "wanted", "cancelled", "declined", "done"):
            raise Wrong("This book is on its way.")
        self._can_reopen(row)
        self.later = {key: until for key, until in self.later.items() if key[0] != number}
        with self.store:
            self.store.run("DELETE FROM refused WHERE request = ?", number)
            self.store.run("DELETE FROM releases WHERE request = ?", number)
            self.change(number, "wanted", "Searching again.", tries=1 if self._comes(row) else 0, finished=0, place="", link="", progress=0)       # also before the book is out
        self.wake.set()

    async def take(self, number: int, release: int) -> None:
        """An administrator chose a release by hand."""
        row = self.show(number)
        found = self.store.one("SELECT * FROM releases WHERE id = ? AND request = ?", release, number)
        if found is None:
            raise Wrong("This release is not known any more. Search again.")
        if different_volume(found["name"], wanted_of(row["kind"], json.loads(row["book"]), self.settings["books.language"])):
            raise Wrong("This release is a different volume.")
        if number in self.busy or row["state"] == "importing":
            raise Wrong("This book is being filed already.")
        self._can_reopen(row)
        self.busy.add(number)
        try:
            self.change(number, "wanted", f"{found['name']} was chosen by hand.")
            self.store.run(f"DELETE FROM refused AS x WHERE request = ? AND EXISTS (SELECT 1 FROM releases r WHERE r.id = ? AND {REFUSED})", number, release)
            await self._drop(number, "replaced by hand")
            if not await self._grab(row, found):
                if row["state"] not in OPEN:
                    self.store.change("requests", number, state=row["state"], note=row["note"], next=row["next"])
                raise Wrong(self.store.value("SELECT text FROM events WHERE request = ? ORDER BY id DESC LIMIT 1", number))
        finally:
            self.busy.discard(number)

    # Searching

    def releases(self, number: int) -> list[dict[str, Any]]:
        return self.store.all("SELECT * FROM (SELECT r.id, r.name, r.size, r.protocol, r.indexer, r.seeders, r.score, r.format, r.kbps, r.collection, r.found, "
                              f"coalesce((SELECT x.reason FROM refused x WHERE {REFUSED} ORDER BY x.at DESC LIMIT 1), r.reason) AS reason "
                              "FROM releases r WHERE r.request = ?) ORDER BY reason != '', score DESC LIMIT 100", number)

    def _choices(self, number: int) -> list[dict[str, Any]]:
        rows = self.store.all("SELECT r.* FROM releases r WHERE r.request = ? AND r.reason = '' AND r.link != '' AND NOT EXISTS "
                              f"(SELECT 1 FROM refused x WHERE {REFUSED}) ORDER BY r.score DESC", number)
        return [row for row in rows if self.later.get((number, row["name"], row["size"]), 0) < time.time()][:8]

    @staticmethod
    def _comes(row: dict[str, Any]) -> str:
        """The day on which a book comes out, or "" when it is out."""
        released: str = json.loads(row["book"]).get("released") or ""
        return released if released > date.today().isoformat() else ""

    def _wait_for(self, number: int, released: str) -> None:
        day = datetime.fromisoformat(released)
        self.change(number, "missing", f"Comes out on {day:%B} {day.day}, {day.year}.", wait=max(HOUR, day.timestamp() + 12 * HOUR - time.time()), tries=0)

    async def look(self, number: int) -> list[Verdict]:
        """Ask the sources and remember what they have."""
        row = self.show(number)
        wanted = wanted_of(row["kind"], json.loads(row["book"]), self.settings["books.language"])
        verdicts, silent = await self.prowlarr.search(wanted, self.preferences())
        now = time.time()
        with self.store:
            self.store.run("DELETE FROM releases WHERE request = ?", number)
            for verdict in verdicts[:150]:
                release = verdict.release
                self.store.add("releases", request=number, name=release.name, size=release.size, protocol=release.protocol, indexer=release.indexer, seeders=release.seeders,
                               link=release.link, key=release.key, score=round(verdict.score, 1), reason=verdict.reason, format=verdict.format, kbps=verdict.kbps,
                               collection=int(verdict.collection), found=now)
            fit = sum(verdict.fits for verdict in verdicts)
            self.note(number, f"{counted(len(verdicts), 'release')} found, {fit} {'fits' if fit == 1 else 'fit'}.{f' No answer from {', '.join(silent)}.' if silent else ''}")
        return verdicts

    async def _search(self, number: int) -> None:
        row = self.show(number)
        released = self._comes(row)
        if released and row["tries"] == 0:
            self._wait_for(number, released)
            return
        choices = self._choices(number)
        if not choices:
            try:
                await self.look(number)
                self.trouble.pop("search", None)
            except Trouble as error:
                self.trouble["search"] = str(error)
                self.change(number, row["state"], f"Not searched: {error}", wait=min(HOUR, 300 * (row["tries"] + 1)))
                return
            choices = self._choices(number)
        for release in choices:
            if await self._grab(row, release):
                return
            if self.show(number)["state"] not in ("wanted", "missing") or self.show(number)["next"] > time.time():
                return
        if released:
            self._wait_for(number, released)
            return
        tries = row["tries"]
        wait = AGAIN[tries] if tries < len(AGAIN) else 7 * DAY
        found = self.store.value("SELECT count(*) FROM releases WHERE request = ?", number)
        note = "Nothing found yet." if not found else "Nothing that fits yet."
        self.store.run("DELETE FROM releases WHERE request = ? AND reason = ''", number)
        self.change(number, "missing", note, wait=wait, tries=tries + 1)

    def refuse(self, number: int, name: str, size: int, reason: str) -> None:
        self.store.run("INSERT OR REPLACE INTO refused VALUES(?, ?, ?, ?, ?)", number, name, size, reason[:300], time.time())

    async def _grab(self, row: dict[str, Any], release: dict[str, Any]) -> bool:
        number, protocol = row["id"], release["protocol"]
        try:
            parcel = await fetch(self.http, release["link"], protocol, release["name"], self.settings["prowlarr.url"])
        except Trouble as error:
            if isinstance(error, Gone):
                self.refuse(number, release["name"], release["size"], str(error))
            else:
                self.later[number, release["name"], release["size"]] = time.time() + 6 * HOUR
            self.note(number, f"{release['name']} could not be loaded from {release['indexer']}: {error}")
            return False
        try:
            program = client(self.http, self.settings, protocol)
            # A torrent that somebody put there before is not ours to remove.
            ours = not parcel.hash or not await program.states([parcel.hash]) or bool(self.store.one("SELECT 1 FROM grabs WHERE handle = ? AND state = 'downloading' AND ours", parcel.hash))
            handle = await program.add(parcel)
            self.trouble.pop(protocol, None)
        except (Trouble, httpx.HTTPError, ValueError, KeyError) as error:
            said = trouble(NAMES.get(self.settings[f"{protocol}.type"], protocol), error)
            self.trouble[protocol] = str(said)
            self.change(number, row["state"] if row["state"] in ("wanted", "missing") else "wanted", f"Waiting for the download program: {said}", wait=300)
            return False
        now = time.time()
        with self.store:
            self.store.add("grabs", request=number, name=release["name"], size=release["size"], protocol=protocol, indexer=release["indexer"], key=release["key"],
                           client=program.service, handle=handle, state="downloading", started=now, moved=now, ours=int(ours))
            self.change(number, "downloading", f"Downloading {release['name']} from {release['indexer']}.", progress=0, tries=0, finished=0, place="", link="")
        return True

    # Downloading

    async def _drop(self, number: int, reason: str) -> None:
        """Stop the running download of a request and remove its files."""
        for grab in self.store.all("SELECT * FROM grabs WHERE request = ? AND state = 'downloading'", number):
            self.store.change("grabs", grab["id"], state="dropped", ended=time.time(), reason=reason)
            shared = self.store.one("SELECT 1 FROM grabs WHERE handle = ? AND state IN ('downloading', 'done')", grab["handle"])       # a finished torrent goes on sharing
            if grab["ours"] and not shared:
                try:
                    await client(self.http, self.settings, grab["protocol"]).remove(grab["handle"], files=True)
                except (Trouble, httpx.HTTPError, ValueError, KeyError) as error:
                    log.warning("A stopped download stays in %s: %s", grab["client"], trouble(grab["client"], error))

    async def watch(self) -> None:
        """Look after everything that is being downloaded."""
        for protocol in ("usenet", "torrent"):
            grabs = self.store.all("SELECT g.* FROM grabs g JOIN requests r ON r.id = g.request WHERE g.state = 'downloading' AND g.protocol = ? AND r.state = 'downloading'", protocol)
            if not grabs:
                continue
            try:
                states = await client(self.http, self.settings, protocol).states({grab["handle"] for grab in grabs})
                self.trouble.pop(protocol, None)
            except (Trouble, httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                self.trouble[protocol] = str(trouble(NAMES.get(self.settings[f"{protocol}.type"], protocol), error))
                continue
            for grab in grabs:
                number = grab["request"]
                # An earlier book may have taken minutes to file, and meanwhile somebody may have cancelled this one.
                if number in self.busy or not self.store.one("SELECT 1 FROM grabs g JOIN requests r ON r.id = g.request WHERE g.id = ? AND g.state = 'downloading' AND r.state = 'downloading'", grab["id"]):
                    continue
                self.busy.add(number)       # nobody changes the request while it is looked after
                try:
                    await self._follow(grab, states.get(grab["handle"]))
                except Exception:
                    log.exception("Request %s could not be followed", number)
                    self.store.change("requests", number, note="An unexpected error; see the log.")
                finally:
                    self.busy.discard(number)

    async def _follow(self, grab: dict[str, Any], state: State | None) -> None:
        number, now = grab["request"], time.time()
        if state is None:
            self.lost[grab["id"]] += 1
            if self.lost[grab["id"]] >= 20:         # a download program that has just started does not show everything at once
                await self._next(grab, "it was removed from the download program")
            return
        self.lost.pop(grab["id"], None)
        if state.progress > grab["progress"]:
            grab |= {"progress": state.progress, "moved": now}
            self.store.change("grabs", grab["id"], progress=state.progress, moved=now)
            self.store.change("requests", number, progress=state.progress)
        if state.status in ("waiting", "stuck", "downloading"):
            note = f"{sentence(state.reason[:300])}." if state.reason else f"Downloading {grab['name']} from {grab['indexer']}."[:300]
            self.store.run("UPDATE requests SET note = ? WHERE id = ? AND note != ?", note, number, note)
        if state.status in ("waiting", "stuck"):
            self.store.change("grabs", grab["id"], moved=now)       # the release is not to blame
            if state.status == "stuck":
                self.trouble[grab["protocol"]] = note
        elif state.status == "failed":
            await self._next(grab, state.reason or "the download failed")
        elif state.status == "done":
            async with self.importing:
                await self._file(grab, state)
        elif grab["protocol"] == "torrent":
            still = now - grab["moved"]
            others = [choice for choice in self._choices(number) if (choice["name"], choice["size"]) != (grab["name"], grab["size"])]
            if others and still > 60 * self.settings["releases.patience"] * (1 if state.progress < 0.5 else 6):
                await self._next(grab, f"nobody shares it (no progress for {still / 60:.0f} minutes)")
            elif still > 3 * DAY:       # nothing else is there, so it may take its time
                await self._next(grab, "nobody shared it for three days")

    async def _next(self, grab: dict[str, Any], reason: str) -> None:
        """Give up on a release and go on with the next one."""
        number = grab["request"]
        self.refuse(number, grab["name"], grab["size"], reason)
        await self._drop(number, reason)
        self.change(number, "wanted", f"{grab['name']}: {reason}.", progress=0)
        self.wake.set()

    # Filing

    async def _file(self, grab: dict[str, Any], state: State) -> None:
        row = self.show(grab["request"])
        number, kind, book = row["id"], row["kind"], json.loads(row["book"])
        path = Path(self.settings.local_path(state.path))
        library = Path(self.settings[f"{kind}s.folder"])
        if not await asyncio.to_thread(lambda: self.settings.safe_download(path) and os.path.exists(path)):         # also False where this program may not look
            self.trouble["paths"] = f"{grab['client']} saved a book in {state.path or 'an unknown place'}, and this program cannot see that place. Check the download paths in the settings, and the rights of the folder."
            self.store.change("requests", number, note="Downloaded, but the files cannot be found.")
            return
        if not await asyncio.to_thread(library.is_dir):
            self.trouble["paths"] = f"The folder {library} does not exist."
            return
        self.trouble.pop("paths", None)
        wanted = wanted_of(kind, book, self.settings["books.language"])
        try:
            if kind == "audiobook":
                contents = await asyncio.to_thread(checks.audiobook, path, wanted, book.get("lengths") or [])
            else:
                contents = await asyncio.to_thread(checks.ebook, path, wanted, self.settings["releases.pdf"])
        except checks.Refused as error:
            await self._next(grab, str(error))
            return
        except OSError as error:        # the rights of a folder, or a disk: another release would fare no better
            self.trouble["paths"] = f"{grab['client']} saved a book in {state.path}, and this program may not read it: {error.strerror or error}. Check the rights of the download folder."
            self.store.change("requests", number, note="Downloaded, but the files cannot be read.")
            return
        size = sum(file.stat().st_size for file in contents.files)
        if shutil.disk_usage(library).free < 1.05 * size + 500_000_000:
            self.trouble["space"] = f"There is not enough space in {library}."
            self.store.change("requests", number, note="Downloaded. Waiting for space in the library.")
            return
        self.trouble.pop("space", None)
        filing = asyncio.create_task(self._put(grab, row, contents, library, await self._cover(book) if kind == "audiobook" else b""))
        try:
            place = await asyncio.shield(filing)
        except asyncio.CancelledError:          # the program stops, but this step has to be whole
            await filing
            raise
        if place:
            await self._announce(kind, place)

    async def _put(self, grab: dict[str, Any], row: dict[str, Any], contents: checks.Contents, library: Path, cover: bytes) -> Path | None:
        """Put the files into the library, write it down, and only then remove a Usenet download."""
        number, kind, book = row["id"], row["kind"], json.loads(row["book"])
        try:
            if kind == "audiobook":
                place = await asyncio.to_thread(importer.store_audiobook, contents, library, self.settings["audiobooks.names"], book, cover)
            else:
                place = await asyncio.to_thread(importer.store_ebook, contents, library, self.settings["ebooks.names"], book)
        except OSError as error:
            self.trouble["library"] = f"The book cannot be written to {library}: {error.strerror or error}"
            self.store.change("requests", number, note="Downloaded, but it cannot be written to the library.")
            return None
        self.trouble.pop("library", None)
        with self.store:
            self.store.change("grabs", grab["id"], state="done", progress=1, ended=time.time())
            about = f"{contents.minutes / 60:.1f} hours, {counted(len(contents.files), 'file')}" if kind == "audiobook" else contents.format.upper()
            self.change(number, "importing", f"Checked and filed ({about}).", place=str(place), progress=1)
        if grab["protocol"] == "usenet":
            try:
                for file in contents.files:
                    file.unlink(missing_ok=True)
                await client(self.http, self.settings, "usenet").remove(grab["handle"], files=True)
            except (Trouble, httpx.HTTPError, ValueError, KeyError, OSError) as error:
                log.warning("A finished download stays in %s: %s", grab["client"], error.strerror if isinstance(error, OSError) else trouble(grab["client"], error))
        return place

    async def _cover(self, book: Book) -> bytes:
        data = await load_cover(self.http, book["cover"].replace("_SL500_", "_SL1000_"), jpeg=True) if book.get("cover") else b""
        return data if len(data) > 2000 else b""

    async def _announce(self, kind: str, place: Path) -> None:
        if kind == "audiobook" and self.settings["audiobookshelf.url"]:
            try:
                await Audiobookshelf(self.http, self.settings).announce(place, place.relative_to(self.settings["audiobooks.folder"]))
            except (httpx.HTTPError, ValueError, KeyError, OSError) as error:
                log.info("Audiobookshelf has to find %s by itself: %s", place.name, trouble("Audiobookshelf", error))

    def _arrived(self, row: dict[str, Any]) -> Owned | None:
        """The library's record of a book that was filed."""
        if row["kind"] == "audiobook" and row["place"]:
            relative = str(Path(row["place"]).relative_to(self.settings["audiobooks.folder"])) if Path(row["place"]).is_relative_to(self.settings["audiobooks.folder"]) else row["place"]
            return next((book for book in self.shelves.books if book.kind == "audiobook" and book.path.rstrip("/").endswith("/" + relative)), None)
        return self.shelves.find(row["kind"], json.loads(row["book"]))

    async def finish(self) -> None:
        """Books that were filed are done as soon as the library shows them."""
        rows = self.store.all("SELECT * FROM requests WHERE state = 'importing'")
        now = time.time()
        if not rows or now - max(row["changed"] for row in rows) > 180 and now - self.looked < 60:
            return
        self.looked = now
        await self.shelves.refresh(force=True)
        for row in rows:
            kind = row["kind"]
            listed = bool(self.settings["audiobookshelf.url"] if kind == "audiobook" else self.settings["calibre.folder"])
            owned = self._arrived(row)
            if owned or not listed or now - row["changed"] > DAY:
                note = "In the library." if owned or not listed else "Filed, but the library does not show it yet."
                self.change(row["id"], "done", note, finished=now, link=owned.link if owned else "")
                self.tell_readers(row, f"Your {kind} is here", f"{row['title']} by {row['author']}", owned.link if owned else "")

    async def shelve(self) -> None:
        """Put new ebooks on the Calibre-Web shelves of those who asked for them."""
        if not self.calibreweb.ready:
            return
        failed: dict[str, str] = {}         # readers whose shelf does not work at the moment, and why
        for row in self.store.all("SELECT r.id, r.book, d.user, u.name, u.shelf FROM requests r JOIN readers d ON d.request = r.id JOIN users u ON u.id = d.user "
                                  "WHERE r.kind = 'ebook' AND r.state = 'done' AND r.finished > ? AND d.shelved = 0 AND u.shelf != ''", time.time() - 7 * DAY):
            if row["name"] in failed or not (owned := self.shelves.find("ebook", json.loads(row["book"]))):
                continue
            try:
                await self.calibreweb.put(row["name"], row["shelf"], owned.id)
            except (Trouble, httpx.HTTPError, ValueError) as error:
                failed[row["name"]] = str(trouble("Calibre-Web", error))
                if isinstance(error, httpx.TransportError):
                    break                   # Calibre-Web itself does not answer
                continue
            self.trouble.pop("shelf", None)
            self.store.run("UPDATE readers SET shelved = ? WHERE request = ? AND user = ?", time.time(), row["id"], row["user"])
            self.note(row["id"], f"Put on the shelf of {row['name']} in Calibre-Web.")
        if failed:
            self.trouble["shelf"] = next(iter(failed.values()))

    # Following

    async def follow(self, user: dict[str, Any], what: str, name: str, key: str, kinds: list[str]) -> int:
        if what not in ("author", "series") or not kinds or set(kinds) - set(KINDS):
            raise Wrong("Follow an author or a series, for ebooks or audiobooks.")
        books = await (self.catalog.by_author(name) if what == "author" else self.catalog.series(key))
        if not books:
            raise Wrong("Nothing is known about this name.")
        today = date.today().isoformat()
        known = sorted({title_key(book["title"]) for book in books if book["released"] <= today})
        key = key if what == "series" else " ".join(words(name))
        self.store.run("DELETE FROM follows WHERE user = ? AND what = ? AND key = ?", user["id"], what, key)
        return self.store.add("follows", user=user["id"], what=what, name=name, key=key, kinds=",".join(kinds), known=json.dumps(known), created=time.time())

    async def news(self) -> None:
        """Ask for the new books of everyone that somebody follows."""
        for row in self.store.all("SELECT * FROM follows WHERE checked < ?", time.time() - DAY):
            user = self.store.one("SELECT * FROM users WHERE id = ?", row["user"])
            try:
                books = await (self.catalog.by_author(row["name"]) if row["what"] == "author" else self.catalog.series(row["key"]))
            except (httpx.HTTPError, ValueError, KeyError) as error:
                log.info("Nothing new about %s: %s", row["name"], trouble("the catalogue", error))
                continue
            known = set(json.loads(row["known"]))
            soon = (date.today() + timedelta(days=180)).isoformat()
            for book in books:
                key = title_key(book["title"])
                if key in known or book["released"] > soon or len(book["authors"]) > 3:       # not every collection with one story of an author
                    continue
                known.add(key)
                for kind in row["kinds"].split(","):
                    try:
                        await self.ask(user or {}, book, [kind])
                    except Enough:
                        known.discard(key)          # tomorrow there may be room
                    except Wrong as error:
                        log.info("%s is not asked for: %s", book["title"], error)
            self.store.change("follows", row["id"], known=json.dumps(sorted(known)), checked=time.time())

    # Telling

    def tell_readers(self, row: dict[str, Any], title: str, text: str, link: str = "") -> None:
        for user in self.store.all("SELECT u.* FROM users u JOIN readers r ON r.user = u.id WHERE r.request = ? AND u.notify != ''", row["id"]):
            try:            # the rules may have changed since the address was saved
                self._tell(notify.check(user["notify"], user["role"] == "admin", self.settings["notify.admins"]), title, text, link)
            except Wrong as error:
                log.warning("No message for %s: %s", user["name"], error)

    def tell_admins(self, title: str, text: str) -> None:
        if self.settings["notify.admins"]:
            self._tell(self.settings["notify.admins"], title, text)

    def _tell(self, address: str, title: str, text: str, link: str = "") -> None:
        async def work() -> None:
            try:
                await notify.send(self.http, address, title, text, link)
            except httpx.HTTPError as error:
                log.warning("A message was not delivered: %s", trouble("the service", error))
        task = asyncio.get_running_loop().create_task(work())
        self.messages.add(task)
        task.add_done_callback(self.messages.discard)

    # Working

    async def step(self) -> None:
        """Search for what is due, two books at a time."""
        due = [row["id"] for row in self.store.all("SELECT id FROM requests WHERE kind != 'comic' AND state IN ('wanted', 'missing') AND next <= ? ORDER BY state DESC, next LIMIT 20", time.time())
               if row["id"] not in self.busy]
        limit = asyncio.Semaphore(2)

        async def one(number: int) -> None:
            async with limit:
                if number in self.busy or self.show(number)["state"] not in ("wanted", "missing"):
                    return
                self.busy.add(number)
                try:
                    await self._search(number)
                except Exception:
                    log.exception("Request %s could not be searched", number)
                    self.change(number, self.show(number)["state"], "An unexpected error; see the log.", wait=HOUR)
                finally:
                    self.busy.discard(number)
        await asyncio.gather(*(one(number) for number in due))

    async def run(self) -> None:
        """Work until cancelled."""
        async def every(seconds: float, work: Any) -> None:
            while True:
                try:
                    await work()
                except Exception:
                    log.exception("%s failed", work.__name__)
                await asyncio.sleep(seconds)

        async def search() -> None:
            self.wake.clear()
            await self.step()
            try:
                await asyncio.wait_for(self.wake.wait(), 30)
            except TimeoutError:
                pass

        async def tidy() -> None:
            self.store.tidy()
            for kind in KINDS:
                if folder := self.settings[f"{kind}s.folder"]:
                    await asyncio.to_thread(importer.tidy, Path(folder))
            self.later = {key: until for key, until in self.later.items() if until > time.time()}

        # A stop in the wrong moment may leave a request without its download.
        self.store.run("UPDATE requests SET state = 'wanted', next = 0 WHERE state = 'downloading' AND kind != 'comic' AND NOT EXISTS (SELECT 1 FROM grabs WHERE request = requests.id AND state = 'downloading')")
        await asyncio.gather(every(0.2, search), every(15, self.watch), every(10, self.finish), every(60, self.shelve), every(FRESH, self.shelves.refresh), every(HOUR, self.news), every(DAY, tidy))
