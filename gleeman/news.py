"""Daily requests, recording announcements and each reader's shelf of new books."""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx

from gleeman import desk as requests
from gleeman.catalog import AUDIBLE, Book, Catalog, key_of
from gleeman.config import Wrong
from gleeman.indexers import trouble
from gleeman.store import Store
from gleeman.words import title_key, words

log = logging.getLogger("gleeman.news")


def _today() -> date:
    return date.fromtimestamp(time.time())


def _window() -> tuple[str, str]:
    return (_today() - timedelta(days=90)).isoformat(), (_today() + timedelta(days=60)).isoformat()


def books(store: Store, user: int) -> list[Book]:
    """First what is out, then what is coming. One entry per book, even if a reader follows both its author and its series."""
    today = _today().isoformat()
    rows = store.all("SELECT n.book, f.what, f.name FROM follows f JOIN news n ON n.follow = f.id WHERE f.user = ? AND n.released BETWEEN ? AND ? "
                     "ORDER BY n.released > ?, abs(julianday(n.released) - julianday(?)), f.id, n.identity", user, *_window(), today, today)
    found: dict[str, Book] = {}
    for row in rows:
        book = json.loads(row["book"])
        book["because"] = {"what": row["what"], "name": row["name"]}
        found.setdefault(key_of(book), book)
    return list(found.values())


async def _lookup(catalog: Catalog, what: str, name: str, key: str) -> list[Book]:
    if what == "author":
        found = await catalog.by_author(name)
    elif what == "series":
        found = await catalog.series(key)
    else:
        # A new recording may share a title with one that came out years ago.
        found = [book for book in await catalog.by_narrator(name) if len(book["narrators"]) <= 5]
    # Keep links and samples usable even when this check got a cached list.
    return catalog._remember(found)


def _save(store: Store, number: int, found: list[Book]) -> None:
    start, end = _window()
    store.run("DELETE FROM news WHERE follow = ?", number)
    for book in found:
        if start <= book["released"] <= end:
            store.run("INSERT OR IGNORE INTO news VALUES(?, ?, ?, ?)", number, book["id"], book["released"], json.dumps(book))


async def follow(desk: requests.Desk, user: dict[str, Any], what: str, name: str, key: str, kinds: list[str]) -> int:
    if what == "narrator":
        kinds = []
    elif what not in ("author", "series") or not kinds or set(kinds) - set(requests.KINDS):
        raise Wrong("Follow an author or a series for books, or a narrator for messages.")
    found = await _lookup(desk.catalog, what, name, key)
    if not found:
        raise Wrong("Nothing is known about this name.")
    today = _today().isoformat()
    known = {book["id"] if what == "narrator" else title_key(book["title"]) for book in found if book["released"] <= today}
    key = key if what == "series" else " ".join(words(name))
    with desk.store as store:
        store.run("DELETE FROM follows WHERE user = ? AND what = ? AND key = ?", user["id"], what, key)
        number = store.add("follows", user=user["id"], what=what, name=name, key=key, kinds=",".join(kinds), known=json.dumps(sorted(known)), created=time.time())
        _save(store, number, found)
        return number


async def _ask(desk: requests.Desk, row: dict[str, Any], user: dict[str, Any], found: list[Book], known: set[str]) -> None:
    soon = (_today() + timedelta(days=180)).isoformat()
    for book in found:
        key = title_key(book["title"])
        if key in known or book["released"] > soon or len(book["authors"]) > 3:       # not every collection with one story of an author
            continue
        known.add(key)
        for kind in row["kinds"].split(","):
            try:
                await desk.ask(user, book, [kind])
            except requests.Enough:
                known.discard(key)          # tomorrow there may be room
            except Wrong as error:
                log.info("%s is not asked for: %s", book["title"], error)


def _announce(desk: requests.Desk, user: dict[str, Any], released: list[Book]) -> None:
    here, region = desk.settings["link"], AUDIBLE[desk.settings["books.region"]]
    links = [f"{here}/#/?book={quote(book['id'], safe='')}" if here else f"https://www.audible.{region}/pd/{quote(book['asin'], safe='')}" for book in released]
    lines = [f"{book['title']} by {', '.join(book['authors'])}" for book in released]
    if len(released) == 1:
        desk.tell_reader(user, f"New from {released[0]['because']}", lines[0], links[0])
    elif here:
        desk.tell_reader(user, "New recordings", "\n".join(f"{line}, read by {book['because']}" for line, book in zip(lines, released, strict=True)), f"{here}/")
    else:
        desk.tell_reader(user, "New recordings", "\n\n".join(f"{line}, read by {book['because']}\n{link}" for line, book, link in zip(lines, released, links, strict=True)), links[0])


async def check(desk: requests.Desk) -> None:
    """Request new books and send a single message per reader for new recordings."""
    store = desk.store
    now = datetime.fromtimestamp(time.time())
    today = now.date().isoformat()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    messages: dict[int, dict[str, Book]] = {}
    for row in store.all("SELECT * FROM follows WHERE checked < ? OR (what = 'narrator' AND checked < ?)", time.time() - requests.DAY, midnight):
        try:
            found = await _lookup(desk.catalog, row["what"], row["name"], row["key"])
        except (httpx.HTTPError, ValueError, KeyError) as error:
            log.info("Nothing new about %s: %s", row["name"], trouble("the catalogue", error))
            continue
        if not store.value("SELECT 1 FROM follows WHERE id = ? AND created = ?", row["id"], row["created"]):
            continue
        user = store.one("SELECT * FROM users WHERE id = ?", row["user"])
        if not user:
            continue
        known = set(json.loads(row["known"]))
        if row["what"] == "narrator":
            start = date.fromtimestamp(row["created"]).isoformat()
            for book in found:
                if book["id"] not in known and start <= book["released"] <= today:
                    messages.setdefault(row["user"], {})[book["id"]] = book | {"because": row["name"]}
                    known.add(book["id"])
        else:
            await _ask(desk, row, user, found, known)
        with store:
            if store.run("UPDATE follows SET known = ?, checked = ? WHERE id = ? AND created = ?", json.dumps(sorted(known)), time.time(), row["id"], row["created"]):
                _save(store, row["id"], found)
    for reader, recordings in messages.items():
        if user := store.one("SELECT * FROM users WHERE id = ? AND notify != ''", reader):
            _announce(desk, user, list(recordings.values()))
