"""Comics are the business of Mylar3: it searches, downloads and files them. This only asks it."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import httpx

from gleeman.catalog import Book, _plain
from gleeman.config import Settings, Wrong
from gleeman.desk import Desk
from gleeman.indexers import Trouble, trouble
from gleeman.store import Store
from gleeman.words import title_key, words

log = logging.getLogger("gleeman.comics")


class Comics:
    def __init__(self, http: httpx.AsyncClient, store: Store, settings: Settings, desk: Desk):
        self.http, self.store, self.settings, self.desk = http, store, settings, desk
        self.here: dict[str, tuple[int, int]] = {}      # how many issues of each comic Mylar3 has, and of how many
        self.read = -1e9
        self.one = asyncio.Lock()       # Mylar3 hears one thing at a time, or an old answer undoes a new wish

    @property
    def ready(self) -> bool:
        return bool(self.settings["mylar.url"] and self.settings["mylar.key"])

    async def _call(self, command: str, timeout: float = 30, **query: Any) -> Any:
        answer = await self.http.get(f"{self.settings['mylar.url']}/api", params={"apikey": self.settings["mylar.key"], "cmd": command, **query}, timeout=timeout)
        answer.raise_for_status()
        body = answer.json()
        if isinstance(body, dict) and body.get("success") is False:
            raise Trouble("Mylar3 refuses the request.")
        return body

    async def _status(self, number: str) -> str:
        """Active, Paused or Loading, and nothing when Mylar3 does not know the comic."""
        rows = ((await self._call("getComic", id=number)).get("data") or {}).get("comic") or []
        return str(rows[0].get("status") or "Active") if rows else ""

    async def _tell(self, command: str, number: str) -> None:
        """Mylar3 answers these with a bare OK."""
        answer = await self.http.get(f"{self.settings['mylar.url']}/api", params={"apikey": self.settings["mylar.key"], "cmd": command, "id": number}, timeout=30)
        answer.raise_for_status()

    async def test(self) -> str:
        try:
            version = (await self._call("getVersion")).get("data") or {}
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            raise trouble("Mylar3", error) from None
        return f"Mylar3 {str(version.get('current_version') or '')[:12]}".strip()

    async def search(self, text: str) -> list[Book]:
        text = re.sub(r"\s+", " ", text).strip()[:100]
        key = f"comics:{text.lower()}"
        if (known := self.store.recall(key)) is not None:
            return known
        # Series with the same name differ by their year, but the search only knows names.
        name = re.sub(r"\s*\(?\b((?:19|20)\d\d)\)?$", "", text) or text
        year = int(text[len(name):].strip(" ()") or 0)
        rows = await self._call("findComic", timeout=60, name=name)
        found: list[Book] = [{"id": f"c:{row['comicid']}", "title": row.get("name") or "", "year": int(row["comicyear"]) if str(row.get("comicyear") or "").isdigit() else 0,
                  "publisher": row.get("publisher") or "", "cover": (row.get("comicimage") or "").replace("/scale_large/", "/scale_medium/"), "issues": int(row.get("issues") or 0), "authors": [],
                  "about": _plain(row.get("deck") if (row.get("deck") or "").strip() else row.get("description"))}
                 for row in (rows if isinstance(rows, list) else []) if re.fullmatch(r"\d{1,12}", str(row.get("comicid") or ""))]

        def fits(book: Book) -> tuple[int, int, int]:
            exact = 3 if title_key(book["title"]) in (title_key(text), title_key(name)) else 2 if title_key(book["title"]).startswith(title_key(name)) else int(set(words(name)) <= set(words(book["title"])))
            return exact, -abs(book["year"] - year) if year else 0, book["issues"]
        found = sorted(found, key=fits, reverse=True)[:60]
        for book in found:
            self.store.keep("book:" + book["id"], book, 60 * 86400)
        return self.store.keep(key, found, 6 * 3600)

    async def ask(self, user: dict[str, Any], book: Book) -> dict[str, Any]:
        """Members' wishes for comics wait for an administrator like all others."""
        if not self.ready:
            raise Wrong("Mylar3 is not set up yet.")
        if self.desk.never("comic", book):
            raise Wrong("This comic is on the list of books that are never fetched.")
        now = time.time()
        row = self.store.one("SELECT * FROM requests WHERE kind = 'comic' AND key = ? AND state NOT IN ('declined', 'cancelled')", book["id"])
        if row:
            self.store.run("INSERT OR IGNORE INTO readers(request, user, created) VALUES(?, ?, ?)", row["id"], user["id"], now)
            return row
        self.desk.room(user)
        free = user["role"] == "admin" or user["trusted"]
        with self.store:
            number = self.store.add("requests", kind="comic", book=json.dumps(book, ensure_ascii=False), key=book["id"], title=book["title"], author=book["publisher"],
                                    state="wanted" if free else "asked", created=now, changed=now, next=now)
            self.store.add("readers", request=number, user=user["id"], created=now)
        if free:
            await self.start(number)
        else:
            self.desk.tell_admins(f"{user['name']} asks for a comic", book["title"])
        return self.store.one("SELECT * FROM requests WHERE id = ?", number) or {}

    async def start(self, number: int) -> None:
        async with self.one:
            await self._start(number)

    async def _start(self, number: int) -> None:
        row = self.store.one("SELECT * FROM requests WHERE id = ? AND state = 'wanted'", number)
        if row is None:         # cancelled in the meantime
            return
        try:
            status = await self._status(row["key"][2:])
            # Only what this program added or woke up is put to sleep again when nobody wants it any more.
            earlier = self.store.run("UPDATE requests SET ours = 0 WHERE kind = 'comic' AND key = ? AND id != ? AND ours", row["key"], number)
            if not self._update(number, ours=int(bool(row["ours"] or earlier or status in ("", "Paused")))):
                return
            if status == "Paused":
                await self._tell("resumeComic", row["key"][2:])
            elif not status:
                await self._call("addComic", timeout=60, id=row["key"][2:])
            state, note = "downloading", "Mylar3 looks for the issues."
        except (httpx.HTTPError, ValueError, AttributeError, Trouble) as error:
            state, note = "wanted", str(trouble("Mylar3", error))
        self._update(number, state=state, note=note, changed=time.time(), next=time.time() + 600)

    async def cancel(self, number: int) -> None:
        await self.desk.cancel(number)
        if not self.one.locked():       # else the next round does it
            await self.rest()

    async def rest(self) -> None:
        """Mylar3 stops looking for cancelled comics. It keeps what it has. While it still loads a comic, or is away, this waits."""
        async with self.one:
            await self._rest()

    async def _rest(self) -> None:
        for row in self.store.all("SELECT * FROM requests WHERE kind = 'comic' AND state = 'cancelled' AND ours"):
            try:
                status = await self._status(row["key"][2:])
                if status not in ("", "Loading"):
                    await self._tell("pauseComic", row["key"][2:])
            except (httpx.HTTPError, ValueError, AttributeError, Trouble) as error:
                log.info("Mylar3 does not pause %s yet: %s", row["title"], trouble("Mylar3", error))
                continue
            if status not in ("", "Loading") or time.time() - row["finished"] > 86400:
                self.store.change("requests", row["id"], ours=0)

    def _update(self, number: int, **values: Any) -> int:
        """Change a request only while it is open: somebody may have cancelled it while Mylar3 was answering."""
        names = ", ".join(f"{name} = ?" for name in values)
        return self.store.run(f"UPDATE requests SET {names} WHERE id = ? AND state IN ('wanted', 'downloading')", *values.values(), number)

    async def _count(self, number: str) -> tuple[int, int, int]:
        """How many issues of a comic are here, how many exist, and how many Mylar3 is looking for."""
        issues = [str(issue.get("status")) for issue in ((await self._call("getComic", id=number)).get("data") or {}).get("issues") or []]
        return sum(status in ("Downloaded", "Archived") for status in issues), len(issues), sum(status in ("Wanted", "Snatched", "Failed") for status in issues)

    async def refresh(self) -> None:
        """What the household has already, twice an hour."""
        if time.monotonic() < self.read + 1800:
            return
        self.read = time.monotonic()
        try:
            rows = (await self._call("getIndex")).get("data") or []
            self.here = {f"c:{row['id']}": (await self._count(row["id"]))[:2] for row in rows}
        except (httpx.HTTPError, ValueError, AttributeError, KeyError, Trouble) as error:
            log.info("Mylar3 does not tell which comics it has: %s", trouble("Mylar3", error))

    async def watch(self) -> list[dict[str, Any]]:
        """Ask Mylar3 how far it is. Returns the requests that are complete now."""
        complete = []
        await self.rest()
        for row in self.store.all("SELECT * FROM requests WHERE kind = 'comic' AND state IN ('wanted', 'downloading') AND next <= ?", time.time()):
            if row["state"] == "wanted":
                await self.start(row["id"])
                continue
            try:
                have, total, open_ = await self._count(row["key"][2:])
            except (httpx.HTTPError, ValueError, AttributeError, Trouble) as error:
                log.info("Mylar3 does not tell about %s: %s", row["title"], trouble("Mylar3", error))
                continue
            # A running series never ends, so it is done when nothing is wanted at the moment.
            state = "done" if have and not open_ else "downloading"
            note = f"{have} of {total} issues." if total else "Mylar3 has not loaded the list of issues yet."
            changed = self._update(row["id"], state=state, progress=have / total if total else 0, note=note, changed=time.time() if state == "done" else row["changed"],
                                   next=time.time() + 900, finished=time.time() if state == "done" else 0)
            if changed and state == "done":
                complete.append(row)
        return complete
