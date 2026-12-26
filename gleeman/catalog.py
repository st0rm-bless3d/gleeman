"""Find books: Audible's catalogue knows the recordings, Open Library knows almost everything else."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import math
import re
import time
from collections.abc import Sequence
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import httpx

from gleeman.config import Settings
from gleeman.releases import DRAMATIZED
from gleeman.store import Store
from gleeman.words import last_name, main_title, same_book, title_key, words

if TYPE_CHECKING:
    from gleeman.libraries import Owned

log = logging.getLogger("gleeman.catalog")
Book = dict[str, Any]

COVER_HOSTS = re.compile(r"(?:m\.media-amazon\.com|images-na\.ssl-images-amazon\.com|covers\.openlibrary\.org|(?:[\w-]+\.)*archive\.org|comicvine\.gamespot\.com)")
AUDIBLE = {"us": "com", "uk": "co.uk", "ca": "ca", "au": "com.au", "in": "in", "de": "de", "fr": "fr", "es": "es", "it": "it", "jp": "co.jp"}
LANGUAGES = {"english": "en", "german": "de", "french": "fr", "spanish": "es", "italian": "it", "dutch": "nl", "portuguese": "pt", "swedish": "sv", "danish": "da",
             "norwegian": "no", "polish": "pl", "japanese": "ja"}
LIBRARY_CODES = {"en": "eng", "de": "ger", "fr": "fre", "es": "spa", "it": "ita", "nl": "dut", "pt": "por", "sv": "swe", "da": "dan", "no": "nor", "pl": "pol", "ja": "jpn"}
GROUPS = "contributors,media,product_attrs,product_desc,product_extended_attrs,rating,series,sample"
FIELDS = "key,title,subtitle,author_name,first_publish_year,cover_i,edition_count,ratings_average,ratings_count,readinglog_count,language,series_name,series_position"
# Things sold beside a book that are not the book.
BESIDE = re.compile(r"\b(?:summary|summaries|study guide|workbook|analysis of|review of|companion to|coloring book|colouring book|trivia|quiz|conversation starters|"
                    r"notes on|key takeaways|sparknotes|cliffsnotes|book club kit|teacher'?s guide|journal|calendar|tarot|sampler|excerpt|preview edition)\b", re.I)
SET = re.compile(r"\b(?:box(?:ed)? ?set|books? collection|collection set|\d+[- ]books?|books? \d+\s*[-–&]\s*\d+|omnibus|bundle|complete (?:series|collection))\b|\s/\s|\w/\w.*/", re.I)


async def load_cover(http: httpx.AsyncClient, address: str, *, jpeg: bool = False) -> bytes:
    """Use the same hosts and size limit for the page and the library."""
    try:
        async with asyncio.timeout(30):
            url = httpx.URL(address)
            for _ in range(5):
                if url.scheme != "https" or url.port is not None or url.userinfo or not COVER_HOSTS.fullmatch(url.host):
                    return b""
                async with http.stream("GET", url, timeout=20, follow_redirects=False) as answer:
                    if answer.has_redirect_location:
                        url = url.join(answer.headers["location"])
                        continue
                    kind = answer.headers.get("content-type", "").partition(";")[0].lower()
                    if answer.status_code != 200 or not kind.startswith("image/") or jpeg and kind != "image/jpeg":
                        return b""
                    data = bytearray()
                    async for piece in answer.aiter_bytes():
                        if len(data) + len(piece) > 5_000_000:
                            return b""
                        data.extend(piece)
                    return bytes(data)
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
        pass
    return b""


def _plain(text: str | None) -> str:
    text = re.sub(r"</p>|<br\s*/?>|</li>", "\n", text or "", flags=re.I)
    return re.sub(r"\n\s*\n+", "\n\n", html.unescape(re.sub(r"<[^<>]+>", "", text))).strip()


def _title(title: str, series: str = "") -> str:
    """Without edition and series in brackets: "Dune (Unabridged)", "Iron Flame (The Empyrean, 2)"."""
    # Keep a volume that would otherwise disappear with the catalog's edition notes.
    title = re.sub(r"[, ]+[(\[]?(?:book|vol(?:ume)?\.?) +0*(\d+)[)\]]?$", r" \1", title, flags=re.I)

    def drop(match: re.Match[str]) -> str:
        inside = match.group(1)
        known = series and " ".join(words(series)) in " ".join(words(inside))
        return "" if known or re.search(r"\b(?:unabridged|edition|a novel|book \d+|adaptation|tie-in|vol(?:ume)? \d+)\b", inside, re.I) else match.group(0)
    return re.sub(r"\s*[(\[]([^()\[\]]*)[)\]]", drop, title).strip() or title.strip()


def _place(number: str | None) -> float:
    """A place in a series as a number. Books without one come last."""
    found = re.match(r"\d+(?:\.\d+)?", number or "")
    return float(found.group(0)) if found else 9999


def from_audible(item: dict[str, Any]) -> Book:
    every = sorted(item.get("series") or [], key=lambda entry: _place(entry.get("sequence")))
    series = every[0] if every else {}
    rating = (item.get("rating") or {}).get("overall_distribution") or {}
    released = item.get("release_date") or ""
    title = item.get("title") or ""
    dramatized = bool(DRAMATIZED.search(f"{title} {item.get('subtitle') or ''}"))
    if dramatized:
        title = re.sub(r"\s*[(:\[-]\s*dramati[sz]ed (?:adaptation|edition)[\])]?\s*$", "", title, flags=re.I) or title
    name = re.sub(r"\s+(?:series|trilogy|saga)$", "", series.get("title") or "", flags=re.I)
    people = [re.sub(r"\s+\.?$", "", person["name"]) for person in item.get("authors") or []]
    return {
        "sample_url": item.get("sample_url") or "", "dramatized": dramatized,
        "id": "a:" + item["asin"], "asin": item["asin"], "work": "", "title": _title(title, name), "subtitle": _plain(item.get("subtitle")),
        "authors": [name for name in people if " - " not in name] or [name.split(" - ")[0] for name in people],
        "narrators": [person["name"] for person in item.get("narrators") or []],
        "series": name, "series_id": series.get("asin") or "", "number": (series.get("sequence") or "").strip(), "also": [entry["title"] for entry in every[1:] if entry.get("title")],
        "released": released, "year": int(released[:4]) if released[:4].isdigit() else 0, "minutes": item.get("runtime_length_min") or 0,
        "lengths": [item["runtime_length_min"]] if item.get("runtime_length_min") else [], "language": LANGUAGES.get((item.get("language") or "").lower(), item.get("language") or ""),
        "cover": (item.get("product_images") or {}).get("500", ""), "rating": round(float(rating.get("average_rating") or 0), 1), "ratings": rating.get("num_ratings") or 0,
        "about": _plain(item.get("publisher_summary") or item.get("merchandising_summary")), "publisher": item.get("publisher_name") or "",
        # Nobody shares computer voices, so such a title only counts as an ebook.
        "audiobook": not any(person["name"].casefold() in ("virtual voice", "virtual voice narration", "computer voice", "digital voice") for person in item.get("narrators") or [])}


def from_library(item: dict[str, Any], language: str) -> Book:
    series = (item.get("series_name") or [""])[0]
    return {
        "id": "w:" + item["key"].rsplit("/", 1)[-1], "asin": "", "work": item["key"].rsplit("/", 1)[-1], "title": _title(item.get("title") or "", series),
        "subtitle": item.get("subtitle") or "", "authors": (item.get("author_name") or [])[:4], "narrators": [], "series": series, "series_id": "",
        "number": (item.get("series_position") or [""])[0] if series else "", "also": [], "released": "", "year": item.get("first_publish_year") or 0, "minutes": 0, "lengths": [],
        "language": language if LIBRARY_CODES.get(language) in (item.get("language") or []) else "", "cover": f"https://covers.openlibrary.org/b/id/{item['cover_i']}-L.jpg" if item.get("cover_i") else "",
        "rating": round(float(item.get("ratings_average") or 0), 1), "ratings": item.get("ratings_count") or 0, "about": "", "publisher": "", "audiobook": False,
        "readers": item.get("readinglog_count") or 0, "editions": item.get("edition_count") or 0}


def _wanted_recording(item: dict[str, Any], language: str) -> bool:
    format_type = item.get("format_type")
    full_cast = bool(DRAMATIZED.search(f"{item.get('title')} {item.get('subtitle') or ''}"))
    return (LANGUAGES.get((item.get("language") or "").lower()) == language and (format_type == "unabridged" or format_type == "abridged" and full_cast)
            and item.get("content_type") == "Product"
            and "Podcast" not in (item.get("content_delivery_type") or "") and item.get("content_delivery_type") != "BookSeries" and bool(item.get("authors"))
            and not BESIDE.search(f"{item.get('title')} {item.get('subtitle') or ''}") and not SET.search(item.get("title") or ""))


def same_work(book: Book, other: Book) -> bool:
    if book.get("number") and other.get("number") and _place(book["number"]) != _place(other["number"]):
        return False
    return same_book(book["title"], book["authors"], other["title"], other["authors"], (book.get("series", ""), other.get("series", ""), *other.get("also", [])))


def _same(book: Book, other: Book) -> bool:
    if not same_work(book, other):
        return False
    if title_key(book["title"]) == title_key(other["title"]):
        return not (book["series"] and book["series"] == other["series"] and book["number"] and other["number"] and book["number"] != other["number"])
    near = 1.1
    return not book["lengths"] or not other["lengths"] or any(1 / near < one / two < near for one in book["lengths"] for two in other["lengths"])


def _editions(book: Book) -> list[Book]:
    if not book["audiobook"]:
        return []
    if book.get("recordings"):
        return book["recordings"]
    return [{key: book.get(key) for key in ("id", "narrators", "minutes", "year", "dramatized", "sample_url")}]


def merge(recordings: list[Book], works: list[Book]) -> list[Book]:
    """One entry for each book, with every recording's length."""
    found: list[Book] = []
    for book in recordings + sorted(works, key=lambda work: work.get("readers", 0) + work.get("editions", 0), reverse=True):
        same = next((other for other in found if _same(book, other)), None)
        if same is None:
            found.append(book | {"recordings": _editions(book), "lengths": book["lengths"] if book["audiobook"] else []})
            continue
        if book["asin"] and not book["audiobook"]:
            continue
        choices = {entry["id"]: entry for entry in same["recordings"] + _editions(book)}
        same["recordings"] = list(choices.values())
        same["lengths"] = same["lengths"] + [minutes for minutes in book["lengths"] if minutes not in same["lengths"]]
        if book["audiobook"] and not same["audiobook"]:
            same.update({name: book[name] for name in ("asin", "narrators", "minutes", "released", "publisher", "audiobook", "also")},
                        **{name: book[name] for name in ("series", "series_id", "number", "about", "cover") if book[name]},
                        ratings=max(same["ratings"], book["ratings"]), rating=book["rating"] or same["rating"], id=book["id"])
        elif book["audiobook"]:
            if book["ratings"] > 3 * same["ratings"]:
                keep = {name: book[name] for name in ("id", "asin", "title", "subtitle", "narrators", "minutes", "cover", "rating", "ratings", "about", "publisher", "released")}
                if book["series"]:
                    keep |= {name: book[name] for name in ("series", "series_id", "number", "also")}
                same.update(keep)
            continue
        for name in ("readers", "editions"):
            same[name] = max(same.get(name, 0), book.get(name, 0))
        same["cover"] = same["cover"] or book["cover"]
        if same["work"]:
            continue            # adaptations and annotated editions have records of their own, with other years and subtitles
        same["work"] = book["work"]
        for name in ("series", "number") if same["audiobook"] else ("series", "number", "subtitle"):
            if not same[name] and (name != "number" or same["series"] == book["series"]):
                same[name] = book[name]
        # An old book with a new recording keeps its own year, also when nobody has written it down.
        same["year"] = min(same["year"] or 9999, book["year"]) if book["year"] else 0 if book.get("editions", 0) > 20 else same["year"]
    for book in found:
        editions = book["recordings"]
        editions.sort(key=lambda entry: entry["id"] != book["id"])
        if editions:
            book.update(sample_url=editions[0]["sample_url"], dramatized=editions[0]["dramatized"])
    return found


def _fits(query: list[str], text: list[str]) -> bool:
    return bool(query) and set(query[:-1]).issubset(text) and any(word.startswith(query[-1]) for word in text)


def _terms(book: Book) -> list[str]:
    people = [*book["authors"], *book["narrators"]]
    for recording in book.get("recordings") or []:
        people.extend(recording.get("narrators") or [])
    return words(re.sub(r"\b[dl]['’](?=\w)", "", " ".join([book["title"], book["subtitle"], book["series"], *people]), flags=re.I))


def links_for(text: str, books: list[Book], suggestions: Sequence[dict[str, str]] = ()) -> list[dict[str, str]]:
    """Match a name on its own, even when the book has several readers."""
    query = words(text)
    links: dict[tuple[str, str], dict[str, str]] = {}

    def add(what: str, name: str, identity: str = "") -> None:
        parts = words(name)
        if _fits(query, parts) and (what != "series" or re.fullmatch(r"[A-Z0-9]{10}", identity)):
            links.setdefault((what, " ".join(parts)), {"what": what, "name": name, "id": identity or name})

    for link in suggestions:
        add(link["what"], link["name"], link["id"])
    for book in books:
        if book.get("series_id"):
            add("series", book["series"], book["series_id"])
        for author in book["authors"]:
            add("author", author)
        for recording in [book, *(book.get("recordings") or [])]:
            for reader in recording.get("narrators") or []:
                add("narrator", reader)
    return sorted(links.values(), key=lambda link: words(link["name"]) != query)[:3]


def _suggestions(result: dict[str, Any]) -> tuple[list[str], list[dict[str, str]]]:
    asins: dict[str, None] = {}
    links = []
    for item in (result.get("model") or {}).get("items") or []:
        row = item.get("model") or {}
        kind = row.get("__component_type")
        if kind == "AsinRow":
            product = row.get("product_metadata") or {}
            asin = product.get("asin") or ""
            if not product.get("number_of_children") and product.get("author_name") and re.fullmatch(r"[A-Z0-9]{10}", asin):
                asins[asin] = None
        elif kind == "CollectionRowItem":
            links.append({"what": "series", "name": (row.get("title") or {}).get("value") or "", "id": row.get("series_asin") or ""})
        elif kind == "AuthorItemV2":
            name = ((row.get("person_metadata") or {}).get("name") or {}).get("value") or ""
            links.append({"what": "author", "name": name, "id": name})
    return list(asins)[:50], links


def _ahead(books: list[Book]) -> list[Book]:
    """First what will come out, then the best known."""
    today = date.today().isoformat()
    return sorted(books, key=lambda book: (0, book["released"], 0) if book["released"] > today else (1, "", -book["ratings"]))


def _relevance(book: Book, query: list[str]) -> float:
    # Whoever looks for "dune" does not mean "Mémoires d'une jeune fille".
    title, everything = words(book["title"]), _terms(book)
    covered = sum(any(word == other or (len(word) > 3 or index == len(query) - 1) and other.startswith(word) for other in everything)
                  for index, word in enumerate(query)) / max(1, len(query))
    if covered < 0.6:
        return -1000
    asked = " ".join(query)
    exact = title_key(book["title"]) == title_key(asked) or " ".join(title) in asked and len(title) > 1
    known = math.log10(1 + book["ratings"] + 20 * book.get("readers", 0) + 5 * book.get("editions", 0))
    return covered * 60 + (0 if not exact else 25 if book["audiobook"] or book.get("readers", 0) > 300 else 5) + 12 * known - (0 if book["cover"] else 15) - (0 if known > 1.2 else 30)


class Catalog:
    def __init__(self, http: httpx.AsyncClient, store: Store, settings: Settings):
        self.http, self.store, self.settings = http, store, settings
        self._index: dict[str, list[str]] | None = None
        self._library: Sequence[Owned] = ()
        self._titles: list[list[str]] = []

    async def _json(self, url: str, **query: Any) -> dict[str, Any]:
        for again in (True, False):
            try:
                answer = await self.http.get(url, params=query, timeout=20)
                if answer.status_code in (429, 500, 502, 503, 504) and again:
                    await asyncio.sleep(1.5)
                    continue
                answer.raise_for_status()
                return answer.json()
            except httpx.TransportError:
                if not again:
                    raise
        raise httpx.TransportError("no answer")

    async def _audible(self, path: str = "products", **query: Any) -> dict[str, Any]:
        host = f"https://api.audible.{AUDIBLE[self.settings['books.region']]}/1.0/catalog/"
        return await self._json(host + path, response_groups=GROUPS, image_sizes="500", **query) if path.startswith("products") else await self._json(host + path)

    async def _recordings(self, **query: Any) -> list[Book]:
        language = self.settings["books.language"]
        return [from_audible(item) for item in (await self._audible(**query)).get("products") or [] if item.get("title") and _wanted_recording(item, language)]

    async def _works(self, query: str, limit: int = 30) -> list[Book]:
        language = self.settings["books.language"]
        code = LIBRARY_CODES[language]
        found = await self._json("https://openlibrary.org/search.json", q=query, limit=limit, fields=FIELDS, lang=language)
        return [from_library(item, language) for item in found.get("docs") or []
                if item.get("author_name") and (not item.get("language") or code in item["language"])
                and not BESIDE.search(f"{item['title']} {item.get('subtitle') or ''} {' '.join(item['author_name'])}") and not SET.search(item["title"])]

    def _remember(self, books: list[Book]) -> list[Book]:
        with self.store:
            for book in books:
                for edition in book.get("recordings", [])[1:]:
                    preview = {name: book[name] for name in ("authors", "title", "audiobook")}
                    self.store.keep("sample:" + edition["id"], preview | edition, 60 * 86400)
                self.store.keep("book:" + book["id"], book, 60 * 86400)
                if self._index is not None:
                    self._index[book["id"]] = _terms(book)
        return books

    def _key(self, source: str, text: str) -> str:
        return f"{source}:{self.settings['books.region']}:{self.settings['books.language']}:{text.casefold()}"

    def known(self, text: str, library: Sequence[Owned] = ()) -> list[Book]:
        """Look up a prefix in the library and the books already seen, without waiting for either catalogue."""
        if (answer := self.cached(text)) is not None:
            return answer
        query = words(text)
        if self._index is None:
            rows = self.store.db.execute("SELECT value FROM cache WHERE key GLOB 'book:[aw]:*' AND until > ?", (time.time(),))
            self._index = {book["id"]: _terms(book) for (value,) in rows if (book := json.loads(value)).get("title")}
        if self._library is not library:
            self._library = library
            self._titles = [words(" ".join([entry.title, *entry.authors])) for entry in library]
        found: dict[str, Book] = {}
        for identity, terms in self._index.items():
            if _fits(query, terms) and (book := self.store.recall("book:" + identity)):
                found.setdefault(key_of(book), book)
                if len(found) == 40:
                    break
        for entry, terms in zip(library, self._titles, strict=True):
            if len(found) >= 40:
                break
            if not _fits(query, terms):
                continue
            book = from_library({"key": "", "title": entry.title, "author_name": entry.authors}, self.settings["books.language"])
            key = key_of(book)
            if key in found:
                continue
            identity = "l:" + hashlib.sha256(key.encode()).hexdigest()[:24]
            book.update(id=identity, asin=entry.asin, minutes=entry.minutes, audiobook=entry.kind == "audiobook")
            found[key] = self.store.keep("book:" + identity, book, 3600)
        return sorted(found.values(), key=lambda book: _relevance(book, query), reverse=True)[:12]

    def cached_quick(self, text: str) -> tuple[list[Book], list[dict[str, str]]] | None:
        known = self.store.recall(self._key("quick", " ".join(text.split())[:200]))
        return (known[0], known[1]) if known is not None else None

    async def quick(self, text: str) -> tuple[list[Book], list[dict[str, str]]]:
        """Fetch all suggested books together, including their readers."""
        text = " ".join(text.split())[:200]
        if (known := self.cached_quick(text)) is not None:
            return known
        host = AUDIBLE[self.settings["books.region"]]
        answer = await self._json(f"https://api.audible.{host}/1.0/searchsuggestions", key_strokes=text, site_variant="desktop")
        asins, suggestions = _suggestions(answer)
        query = words(text)
        recordings = {asin: book for asin in asins if (book := self.store.recall("book:a:" + asin)) and "sample_url" in book and book["language"] == self.settings["books.language"]}
        missing = [asin for asin in asins if asin not in recordings]
        if missing:
            fresh = await self._recordings(asins=",".join(missing))
            recordings.update({book["asin"]: book for book in fresh})
        books = merge([recordings[asin] for asin in asins if asin in recordings and _fits(query, _terms(recordings[asin]))], [])
        self._remember(books)
        links = links_for(text, books, suggestions)
        self.store.keep(self._key("quick", text), [books, links], 6 * 3600)
        return books, links

    @staticmethod
    def _query(text: str) -> str:
        # The catalogues know "J. K. Rowling" and not "jk rowling".
        return re.sub(r"\b(?!(?:dr|mr|ms|st|vs|tv|cd|nd|rd|th)\b)([b-df-hj-np-tv-z])([b-df-hj-np-tv-z])\b(?=\s+\w{3})", r"\1. \2.", " ".join(text.split())[:200], flags=re.I)

    def cached(self, text: str) -> list[Book] | None:
        return self.store.recall(self._key("search:3", self._query(text)))

    async def search(self, text: str) -> list[Book]:
        """The best matches first. One source may fail; when both do, the error reaches the caller."""
        text = self._query(text)
        isbn = re.sub(r"[-\s]", "", text)
        isbn = isbn if re.fullmatch(r"97[89]\d{10}|\d{9}[\dXx]", isbn) else ""
        key = self._key("search:3", text)
        if (known := self.store.recall(key)) is not None:
            return known
        answers = await asyncio.gather(self._recordings(keywords=text, num_results=40, products_sort_by="Relevance"), self._works(f"isbn:{isbn}" if isbn else text), return_exceptions=True)
        lists = [answer for answer in answers if not isinstance(answer, BaseException)]
        for answer in answers:
            if isinstance(answer, BaseException):
                log.warning("A catalogue did not answer: %s", type(answer).__name__)
        if not lists:
            raise httpx.TransportError("no catalogue answers")
        recordings, works = (answer if not isinstance(answer, BaseException) else [] for answer in answers)
        books = merge(recordings, works)
        query = words(text)
        if isbn and works and not recordings:
            books = merge(await self._recordings(keywords=f"{works[0]['title']} {works[0]['authors'][0]}", num_results=10), works)
            books = [book for book in books if book["work"]]
        elif not isbn:
            scored = [(_relevance(book, query), book) for book in books]
            books = [book for score, book in sorted(scored, key=lambda pair: pair[0], reverse=True) if score > 0][:40]
            if len(books) > 1 and max(score for score, _ in scored) > 90:
                # Beside a well-known book, records that nobody has read are mistakes and copies.
                books = [book for book in books if book["ratings"] or book.get("readers", 0) > 4 or book.get("editions", 0) > 3]
            # One title lookup can fill an ebook hit. Avoid asking once per edition, copy or partial match.
            if books and not books[0]["audiobook"] and books[0]["authors"]:
                book = books[0]
                try:
                    found = await self._recordings(title=main_title(book["title"]), author=book["authors"][0], num_results=10)
                    books = merge(books, [other for other in found if same_work(book, other)])
                except (httpx.HTTPError, ValueError):
                    pass
            quick = self.cached_quick(text)
            for book in [*(quick[0] if quick else []), *self.known(text)]:
                if not any(same_work(book, other) for other in books):
                    books.append(book)
        return self.store.keep(key, self._remember(books), 6 * 3600 if len(lists) == 2 else 300)

    async def book(self, identity: str) -> Book | None:
        """One book by its id, with its description."""
        book = self.store.recall("book:" + identity)
        if book is None:
            if identity.startswith("a:") and re.fullmatch(r"[A-Z0-9]{10}", identity[2:]):
                item = (await self._audible("products/" + identity[2:])).get("product") or {}
                if not item.get("title"):
                    return None
                book = from_audible(item)
            elif re.fullmatch(r"w:OL\d+W", identity):
                docs = (await self._json("https://openlibrary.org/search.json", q=f"key:/works/{identity[2:]}", fields=FIELDS)).get("docs") or []
                if not docs:
                    return None
                book = from_library(docs[0], self.settings["books.language"])
            else:
                return None
            self._remember([book])
        if not book["about"] and book["work"]:
            try:
                about = (await self._json(f"https://openlibrary.org/works/{book['work']}.json")).get("description") or ""
                book["about"] = _plain(about.get("value", "") if isinstance(about, dict) else about).split("\n----------")[0].strip()
                self._remember([book])
            except (httpx.HTTPError, ValueError):
                pass
        return book

    async def preview(self, identity: str) -> Book | None:
        if saved := self.store.recall("sample:" + identity):
            return dict(saved)
        book = await self.book(identity)
        if book and book.get("audiobook") and identity.startswith("a:") and "sample_url" not in book:
            # A link saved before the catalogue included samples.
            item = (await self._audible("products/" + book["asin"])).get("product") or {}
            if item.get("title"):
                book.update(sample_url=item.get("sample_url") or "")
                self._remember([book])
        return book

    async def details(self, identity: str) -> Book | None:
        """The list where the reader found the book may have shown just one recording, or none."""
        book = await self.book(identity)
        if not book or not book.get("authors") or len(book.get("recordings", [])) > 1:
            return book
        if not book.get("audiobook"):
            return await self._with_recordings(book)
        key = f"voices:{self.settings['books.region']}:{self.settings['books.language']}:{identity}"
        if choices := self.store.recall(key):
            if len(choices) > 1:
                book.update(recordings=choices)
                self._remember([book])
            return book
        try:
            others = await self._recordings(title=main_title(book["title"]), author=book["authors"][0], num_results=30)
        except (httpx.HTTPError, ValueError):
            return book
        # Keep the id on which the reader tapped, even when another edition has more ratings.
        (joined,) = merge([book, *(other for other in others if other["audiobook"] and _same(book, other))], [])
        book.update(recordings=joined["recordings"], lengths=joined["lengths"])
        book["recordings"].sort(key=lambda entry: entry["id"] != identity)
        self._remember([book])
        self.store.keep(key, book["recordings"], 86400)
        return book

    async def _with_recordings(self, book: Book) -> Book:
        key = self._key("spoken", book["id"])
        if (known := self.store.recall(key)) is not None:
            return known or book
        try:
            found = await self._recordings(title=main_title(book["title"]), author=book["authors"][0], num_results=30)
        except (httpx.HTTPError, ValueError):
            return book
        joined = merge([book], [other for other in found if other["audiobook"] and same_work(book, other)])[0]
        if not joined["audiobook"]:
            return self.store.keep(key, {}, 86400) or book
        return self.store.keep(key, self._remember([joined])[0], 86400)

    async def series(self, identity: str) -> list[Book]:
        """All books of an Audible series in reading order."""
        if not re.fullmatch(r"[A-Z0-9]{10}", identity):
            return []
        key = f"series:2:{self.settings['books.region']}:{self.settings['books.language']}:{identity}"
        if (known := self.store.recall(key)) is not None:
            return known
        parent = (await self._json(f"https://api.audible.{AUDIBLE[self.settings['books.region']]}/1.0/catalog/products/{identity}", response_groups="relationships,product_attrs")).get("product") or {}
        children = [child for child in parent.get("relationships") or [] if child.get("relationship_to_product") == "child"]
        place = {child["asin"]: (child.get("sequence") or "", int(child["sort"]) if str(child.get("sort") or "").isdigit() else 9999) for child in children}
        books: list[Book] = []
        asins = list(place)[:200]
        for start in range(0, len(asins), 50):
            books += await self._recordings(asins=",".join(asins[start:start + 50]))
        for book in books:
            book["number"] = place.get(book["asin"], ("", 0))[0] or book["number"]
        books = sorted(merge(books, []), key=lambda book: place.get(book["asin"], ("", 9999))[1])
        return self.store.keep(key, self._remember(books), 86400)

    async def by_author(self, name: str) -> list[Book]:
        """An author's books: first what will come out, then the best known. The newest are always among them."""
        wanted = " ".join(words(name))
        key = f"author:2:{self.settings['books.region']}:{self.settings['books.language']}:{wanted}"
        if (known := self.store.recall(key)) is not None:
            return known
        pages = await asyncio.gather(*(self._recordings(author=name, num_results=50, products_sort_by=order, page=page) for order, page in (("BestSellers", 0), ("BestSellers", 1), ("-ReleaseDate", 0))))
        books = merge([book for page in pages for book in page if any(" ".join(words(author)) == wanted for author in book["authors"])], [])
        return self.store.keep(key, self._remember(_ahead(books)), 86400)

    async def by_narrator(self, name: str) -> list[Book]:
        """What this reader has recorded: first what will come out, then the best known. The newest are always among them."""
        wanted = words(name)
        if not wanted:
            return []
        key = self._key("narrator", " ".join(wanted))
        if (known := self.store.recall(key)) is not None:
            return known

        async def page(order: str, number: int) -> dict[str, Any]:
            return await self._audible(narrator=name, num_results=50, products_sort_by=order, page=number)

        first = await page("-ReleaseDate", 0)
        pages = min(8, math.ceil((first.get("total_results") or 0) / 50))
        others = [("-ReleaseDate", 1)] if pages == 2 else [("-ReleaseDate", 1), *(("BestSellers", number) for number in range(pages))] if pages > 2 else []
        found: dict[str, Book] = {}
        for answer in [first, *await asyncio.gather(*(page(*other) for other in others))]:
            for item in answer.get("products") or []:
                if item.get("title") and _wanted_recording(item, self.settings["books.language"]) and any(words(reader["name"]) == wanted for reader in item.get("narrators") or []):
                    book = from_audible(item)
                    found[book["id"]] = book
        return self.store.keep(key, _ahead(list(found.values())), 86400)

    async def shelves(self) -> list[dict[str, str]]:
        """The names of the shelves on the first page."""
        key = "shelves:" + self.settings["books.region"]
        if (known := self.store.recall(key)) is None:
            found = (await self._audible("categories")).get("categories") or []
            known = self.store.keep(key, [{"id": entry["id"], "name": entry["name"]} for entry in found if entry["name"] != "Erotica"], 7 * 86400)
        return [{"id": "", "name": "All"}, *known]

    async def shelf(self, category: str, order: str = "popular") -> list[Book]:
        """What many people listen to at the moment: "popular", "new" from the last months, or "soon"."""
        if category and not re.fullmatch(r"\d{5,20}", category):
            return []
        key = f"best:2:{self.settings['books.region']}:{self.settings['books.language']}:{category}"
        books = self.store.recall(key)
        if books is None:
            query = {"products_sort_by": "BestSellers", "num_results": 50, **({"category_id": category} if category else {})}
            pages = await asyncio.gather(*(self._recordings(page=page, **query) for page in range(4)))
            books = self.store.keep(key, self._remember(merge([book for page in pages for book in page], [])), 12 * 3600)
        today, lately = date.today().isoformat(), (date.today() - timedelta(days=120)).isoformat()
        if order == "soon":
            return sorted((book for book in books if book["released"] > today), key=lambda book: book["released"])
        if order == "new":
            return [book for book in books if lately <= book["released"] <= today and book["ratings"] >= 20]
        return [book for book in books if book["released"] <= today and book["ratings"] >= 200]


def key_of(book: Book) -> str:
    """Requests with the same key mean the same book."""
    number = f"|{_place(book['number']):g}" if book.get("number") else ""
    return f"{title_key(book['title'])}|{last_name(book['authors'][0]) if book['authors'] else ''}{number}"
