"""What the household already has: Audiobookshelf, a Calibre library with Calibre-Web, or plain folders."""

from __future__ import annotations

import asyncio
import html
import logging
import re
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from gleeman import AGENT
from gleeman.checks import SOUND, TEXT
from gleeman.config import Settings
from gleeman.indexers import Trouble, trouble
from gleeman.releases import ORDINALS, SEGMENT, SMALL, Wanted, _Reader, volume
from gleeman.words import counted, full_title, main_title, same_author, same_book, title_key, words

log = logging.getLogger("gleeman.libraries")
Book = dict[str, Any]
FRESH = 600                 # seconds until the lists are read again
EDITION = re.compile(rf"[\s,:–—-]+(?:{'|'.join(ORDINALS)}|\d+(?:st|nd|rd|th))(?: anniversary)? edition$", re.I)


@dataclass(frozen=True)
class Owned:
    kind: str
    id: str
    title: str
    authors: tuple[str, ...]
    minutes: float = 0
    asin: str = ""
    path: str = ""
    link: str = ""


class Audiobookshelf:
    def __init__(self, http: httpx.AsyncClient, settings: Settings):
        self.http, self.url, self.key = http, settings["audiobookshelf.url"], settings["audiobookshelf.key"]
        self.link = settings["audiobookshelf.link"] or self.url

    async def _ask(self, path: str, json: Any = None, **query: Any) -> httpx.Response:
        answer = await self.http.request("POST" if json is not None else "GET", f"{self.url}/api/{path}", params=query, json=json, timeout=60, headers={"Authorization": f"Bearer {self.key}"})
        answer.raise_for_status()
        return answer

    async def libraries(self) -> list[dict[str, Any]]:
        return [entry for entry in (await self._ask("libraries")).json()["libraries"] if entry["mediaType"] == "book"]

    async def test(self) -> str:
        libraries = await self.libraries()
        if not libraries:
            raise Trouble("Audiobookshelf has no library for books.")
        user = (await self._ask("me")).json()
        if user.get("type") not in ("root", "admin"):
            return f"Audiobookshelf works. The key belongs to {user.get('username')}, who is no administrator, so new books appear only after Audiobookshelf's own scan."
        return f"Audiobookshelf, {counted(len(libraries), 'library', 'libraries')}"

    async def items(self) -> list[Owned]:
        found = []
        for library in await self.libraries():
            answer = await self._ask(f"libraries/{library['id']}/items", limit=0, minified=1)
            found += await asyncio.to_thread(self._read, answer)      # ten megabytes for five thousand books
        return found

    def _read(self, answer: httpx.Response) -> list[Owned]:
        found = []
        for item in answer.json()["results"]:
            media = item.get("media") or {}
            meta = media.get("metadata") or {}
            if item.get("isMissing") or item.get("isInvalid") or not meta.get("title"):
                continue
            authors = tuple(name.strip() for name in (meta.get("authorName") or "").split(", ") if name.strip())
            same = {"id": item["id"], "title": meta["title"], "authors": authors, "asin": meta.get("asin") or "", "path": item["path"], "link": f"{self.link}/item/{item['id']}"}
            if media.get("numTracks") or media.get("numAudioFiles"):
                found.append(Owned("audiobook", minutes=(media.get("duration") or 0) / 60, **same))
            if media.get("ebookFormat"):
                found.append(Owned("ebook", **same))
        return found

    async def announce(self, place: Path, relative: Path) -> None:
        """Ask for a look at one new folder. It costs nothing, while a scan of the whole library may take long. A library without a watcher knows only the scan."""
        file = next((path for path in sorted(place.iterdir()) if path.suffix.lower() in SOUND), None)
        for library in await self.libraries():
            if (library.get("settings") or {}).get("disableWatcher"):
                await self._ask(f"libraries/{library['id']}/scan", json={})
            elif file:
                for folder in library["folders"]:
                    await self._ask("watcher/update", json={"libraryId": library["id"], "type": "add", "path": f"{folder['fullPath'].rstrip('/')}/{relative}/{file.name}"})


def calibre(folder: Path, link: str) -> list[Owned]:
    """The books of a Calibre library, read from its database."""
    with sqlite3.connect(f"file:{folder / 'metadata.db'}?mode=ro", uri=True, timeout=10) as db:
        rows = db.execute("SELECT b.id, b.title, b.path, (SELECT group_concat(a.name, char(31)) FROM books_authors_link l JOIN authors a ON a.id = l.author WHERE l.book = b.id) "
                          "FROM books b WHERE EXISTS (SELECT 1 FROM data d WHERE d.book = b.id)").fetchall()
    db.close()
    return [Owned("ebook", str(number), title, tuple(name.replace("|", ",") for name in (authors or "").split("\x1f") if name), path=str(folder / path),
                  link=f"{link}/book/{number}" if link else "") for number, title, path, authors in rows]


def plain(folder: Path, kind: str) -> list[Owned]:
    """A folder without a library program: every "Author/Title" is a book."""
    endings = SOUND if kind == "audiobook" else TEXT
    found = {}
    for path in folder.rglob("*"):
        if path.suffix.lower() in endings and not path.name.startswith(".") and path.is_file():
            parts = path.relative_to(folder).parts
            title = path.stem if kind == "ebook" or len(parts) == 1 else re.split(r" - ", parts[-2])[-1] if len(parts) > 2 else parts[0]
            author = parts[0] if len(parts) > 1 else ""
            found[title, author] = Owned(kind, str(path), title, (author,) if author else (), path=str(path.parent))
    return list(found.values())


class CalibreWeb:
    """The shelves of Calibre-Web, which a Kobo reader synchronises. Calibre-Web has to accept a reader's name in a header ("Allow Reverse Proxy Authentication")."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings, self.transport = settings, transport

    @property
    def ready(self) -> bool:
        return bool(self.settings["calibreweb.url"] and self.settings["calibreweb.header"])

    def _open(self, name: str) -> httpx.AsyncClient:
        """A visit of its own for every reader, because the cookies of one must not serve another."""
        try:
            told = name.encode("latin-1")           # Calibre-Web, like every Python web server, reads a header this way
        except UnicodeEncodeError:
            raise Trouble(f"Calibre-Web cannot be told the name {name}: a header carries only Western European letters.") from None
        headers = {b"User-Agent": AGENT.encode(), self.settings["calibreweb.header"].encode(): told}
        return httpx.AsyncClient(base_url=self.settings["calibreweb.url"], headers=headers, trust_env=False, transport=self.transport, timeout=20)

    async def _page(self, http: httpx.AsyncClient, name: str) -> str:
        answer = await http.get("/")
        if answer.is_redirect or answer.is_success and not re.search(rf'id="top_user"[^>]*>\s*(?:<[^>]*>\s*)*{re.escape(name)}\s*<', answer.text, re.I):
            raise Trouble(f"Calibre-Web does not know {name}, or it does not accept names in the header {self.settings['calibreweb.header']}.")
        answer.raise_for_status()
        return answer.text

    async def shelves(self, name: str) -> dict[str, str]:
        """The shelves that a reader sees, by their number."""
        async with self._open(name) as http:
            page = await self._page(http, name)
        found = re.findall(r'<a[^>]*href="[^"]*/shelf/(\d+)"[^>]*>(.*?)</a>', page, re.S)
        return {number: re.sub(r"\s*\(\d+\)$", "", html.unescape(re.sub(r"<[^>]+>", "", text)).strip()) for number, text in found}

    async def put(self, name: str, shelf: str, book: str) -> None:
        """Put a book on a reader's shelf. Raises Trouble or httpx.HTTPError when that fails."""
        async with self._open(name) as http:
            page = await self._page(http, name)
            token = re.search(r'name="csrf[-_]token"[^>]*(?:value|content)="([^"]+)"', page)
            answer = await http.post(f"/shelf/add/{int(shelf)}/{int(book)}", headers={"X-Requested-With": "XMLHttpRequest", "Referer": self.settings["calibreweb.url"], "X-CSRFToken": token.group(1) if token else ""})
        if answer.status_code == 403:
            raise Trouble(f"Calibre-Web does not let {name} change this shelf.")
        if answer.status_code == 400 and "already" not in answer.text and "bereits" not in answer.text:
            raise Trouble(f"Calibre-Web refuses to put a book on the shelf of {name}.")
        if answer.status_code != 400:
            answer.raise_for_status()


class Shelves:
    """All owned books in one index."""

    def __init__(self, http: httpx.AsyncClient, settings: Settings):
        self.http, self.settings = http, settings
        self.books: list[Owned] = []
        self.by_word: dict[str, set[int]] = {}
        self.by_asin: dict[str, int] = {}
        self.read = 0.0
        self.trouble: dict[str, str] = {}
        self.lock = asyncio.Lock()

    async def ready(self) -> None:
        """Wait only for the first list. Later ones are read in the background."""
        if not self.read:
            await self.refresh()

    async def refresh(self, force: bool = False) -> None:
        async with self.lock:
            if self.read and time.monotonic() - self.read < (5 if force else FRESH - 5):
                return
            books: list[Owned] = []
            problems: dict[str, str] = {}

            async def add(kind: str, name: str, work: Any) -> None:
                try:
                    books.extend(await work)
                except (httpx.HTTPError, OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
                    problems[name] = f"The Calibre library cannot be read: {error}" if isinstance(error, (OSError, sqlite3.Error)) else str(trouble(name, error))
                    books.extend(book for book in self.books if book.kind == kind)      # better an old list than none

            if self.settings["audiobookshelf.url"]:
                await add("audiobook", "Audiobookshelf", Audiobookshelf(self.http, self.settings).items())
            elif self.settings["audiobooks.folder"]:
                await add("audiobook", "The audiobook folder", asyncio.to_thread(plain, Path(self.settings["audiobooks.folder"]), "audiobook"))
            if self.settings["calibre.folder"]:
                await add("ebook", "Calibre", asyncio.to_thread(calibre, Path(self.settings["calibre.folder"]), self.settings["calibreweb.link"] or self.settings["calibreweb.url"]))
            elif self.settings["ebooks.folder"] and self.settings["ebooks.names"].strip():
                await add("ebook", "The ebook folder", asyncio.to_thread(plain, Path(self.settings["ebooks.folder"]), "ebook"))
            by_word, by_asin = await asyncio.to_thread(self._index, books)
            self.books, self.by_word, self.by_asin, self.trouble, self.read = books, by_word, by_asin, problems, time.monotonic()

    @staticmethod
    def _index(books: list[Owned]) -> tuple[dict[str, set[int]], dict[str, int]]:
        by_word: dict[str, set[int]] = defaultdict(set)
        for number, book in enumerate(books):
            for word in words(book.title):
                by_word[word].add(number)
        return dict(by_word), {book.asin: number for number, book in enumerate(books) if book.asin and book.kind == "audiobook"}

    def find(self, kind: str, book: Book) -> Owned | None:
        """The household's own copy of a book."""
        lengths = book.get("lengths") or []
        if kind == "audiobook" and (number := self.by_asin.get(book.get("asin") or "-")) is not None:
            return self.books[number]
        title = EDITION.sub("", book["title"])
        needed = [word for word in words(main_title(full_title(title))) if word not in SMALL] or words(title)
        numbers = set.intersection(*(self.by_word.get(word, set()) for word in needed)) if needed else set()
        reader = None
        for number in sorted(numbers):
            other = self.books[number]
            if other.kind != kind or book["authors"] and other.authors and not same_author(book["authors"], other.authors):
                continue
            if reader is None:
                reader = _Reader(Wanted(kind, title, tuple(book["authors"]), book.get("series") or "", book.get("number") or "", subtitle=book.get("subtitle") or "", also=tuple(book.get("also") or [])))
            theirs = EDITION.sub("", other.title)
            if (numbered := volume(theirs)) and numbered != (reader.number or "1"):
                continue
            if kind == "audiobook" and other.minutes and lengths:
                # Recordings of the same work can differ in length. Still exclude samples.
                low, high = (0.5, 2.0) if book["authors"] and other.authors and title_key(title) == title_key(theirs) else (0.7, 1.5)
                if not any(low <= other.minutes / length <= high for length in lengths):
                    continue
            if same_book(title, book["authors"], theirs, other.authors, (book.get("series") or "", *(book.get("also") or []))):
                return other
            if reader.title_in([part for part in SEGMENT.split(theirs) if part and part.strip()])[0] == "exact":
                return other
            near = kind == "audiobook" and other.minutes and any(0.95 < other.minutes / length < 1.05 for length in lengths)
            if near and len(needed) > 1 and title_key(theirs).startswith(title_key(main_title(title))):
                return other
        return None
