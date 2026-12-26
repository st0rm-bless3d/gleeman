"""Ask Prowlarr's sources for releases, each one by itself so that a slow source delays nobody."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from gleeman.config import Settings
from gleeman.releases import PREFERRED, Preferences, Release, Verdict, Wanted, rank, volume
from gleeman.words import counted, full_title, last_name, main_title, spoken, subtitle, words

log = logging.getLogger("gleeman.indexers")
EACH = 45               # seconds for one question to one source
ALL = 100               # seconds for a whole search
CATEGORIES = {"ebook": 7000, "audiobook": 3030}


class Trouble(Exception):
    """A service does not work as it should. The text is shown to the administrator."""


class Gone(Trouble):
    """A source will never hand out this release."""


@dataclass(frozen=True)
class Source:
    id: int
    name: str
    protocol: str


def trouble(service: str, error: Exception) -> Trouble:
    """Say in plain words why a service did not answer. Never contains an address, because addresses may hold keys."""
    if isinstance(error, httpx.HTTPStatusError):
        code = error.response.status_code
        return Trouble(f"{service} refuses the key or password." if code in (401, 403) else f"{service} answers with error {code}.")
    if isinstance(error, httpx.TimeoutException):
        return Trouble(f"{service} did not answer in time.")
    if isinstance(error, httpx.TransportError):
        return Trouble(f"{service} cannot be reached.")
    if isinstance(error, (ValueError, KeyError, TypeError, IndexError, AttributeError)):
        return Trouble(f"{service} sent an answer that makes no sense.")
    return error if isinstance(error, Trouble) else Trouble(f"{service}: {type(error).__name__}")


def questions(wanted: Wanted) -> list[tuple[str, int | None]]:
    """What to ask a source, in this order, until something fits. Sources file audiobooks under many categories, so only the last question names one."""
    title = full_title(wanted.title)
    short, more = spoken(main_title(title)), spoken(subtitle(title))
    if more and (len(short) < 5 or words(short) == words(main_title(wanted.series))):
        short = f"{short} {number}" if (number := volume(more)) else more            # "Zodiac Academy: The Awakening" is found under its own name
    family = last_name(wanted.authors[0]) if wanted.authors else ""
    author = next((word for word in reversed(spoken(wanted.authors[0]).split()) if words(word) == [family]), family) if family else ""
    full = f"{short} {author}".strip()
    found: list[tuple[str, int | None]] = [(full, None)]
    if "'" in full:             # some sources know only "Ender's Game", others only "Enders Game"
        found.append((full.replace("'", ""), None))
    if (digits := " ".join(words(short))) != short.replace("'", ""):
        found.append((f"{digits} {author}".strip(), None))          # "Around the World in 80 Days"
    if len(short) > 3 and author:
        found.append((short, CATEGORIES[wanted.kind]))
    return found


class Prowlarr:
    def __init__(self, http: httpx.AsyncClient, settings: Settings):
        self.http, self.settings = http, settings
        self.slow: dict[int, float] = {}            # sources that failed, and until when they are left alone

    @property
    def ready(self) -> bool:
        return bool(self.settings["prowlarr.url"] and self.settings["prowlarr.key"])

    async def _get(self, path: str, timeout: float = 20, **query: Any) -> Any:
        answer = await self.http.get(f"{self.settings['prowlarr.url']}/api/v1/{path}", params=query, timeout=timeout, headers={"X-Api-Key": self.settings["prowlarr.key"]})
        answer.raise_for_status()
        return answer.json()

    async def test(self) -> str:
        try:
            version = (await self._get("system/status"))["version"]
            sources = await self.sources()
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise trouble("Prowlarr", error) from None
        if not sources:
            raise Trouble("Prowlarr has no enabled source for books.")
        return f"Prowlarr {version}, {counted(len(sources), 'source')}: {', '.join(source.name for source in sources)}"

    async def sources(self) -> list[Source]:
        protocols = {name for name in ("usenet", "torrent") if self.settings[f"{name}.type"]} or {"usenet", "torrent"}
        found = []
        for entry in await self._get("indexer"):
            categories = {category.get("id", 0) // 1000 for category in (entry.get("capabilities") or {}).get("categories") or []}
            if entry.get("enable") and entry.get("protocol") in protocols and (not categories or categories & {3, 7, 8}):
                found.append(Source(entry["id"], entry["name"], entry["protocol"]))
        return found

    async def _ask(self, source: Source, query: str, category: int | None) -> list[Release]:
        choice = {"categories": category} if category else {}
        rows = await self._get("search", timeout=EACH, query=query, type="search", limit=100, indexerIds=source.id, **choice)
        releases = []
        # AudioBook Bay always reports one source, whatever the truth is.
        count_seeders = source.protocol == "torrent" and "audiobook bay" not in source.name.lower()
        for row in rows[:100]:
            if not isinstance(row, dict) or row.get("protocol", source.protocol) != source.protocol:
                continue
            name, link = row.get("title"), row.get("magnetUrl") or row.get("downloadUrl")
            if not isinstance(name, str) or not name or not isinstance(link, str) or not link:
                continue
            try:
                size = int(row.get("size") or 0)
                categories = tuple(int(entry["id"]) for entry in row.get("categories") or [])
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
            seeders, grabs = row.get("seeders") if count_seeders else None, row.get("grabs")
            if any(value is not None and (not isinstance(value, int) or not 0 <= value < 2**63) for value in (size, seeders, grabs)):
                continue
            releases.append(Release(name=name[:500], size=size, protocol=source.protocol, indexer=source.name, seeders=seeders, grabs=grabs,
                                    categories=categories, link=link, key=str(row.get("infoHash") or row.get("guid") or "")))
        return releases

    async def search(self, wanted: Wanted, preferences: Preferences) -> tuple[list[Verdict], list[str]]:
        """All releases of all sources with a verdict, the best first, and the sources that did not answer."""
        try:
            sources = await self.sources()
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise trouble("Prowlarr", error) from None
        if not sources:
            raise Trouble("Prowlarr has no enabled source for books.")
        now = time.monotonic()
        awake = [source for source in sources if self.slow.get(source.id, 0) < now] or sources
        found: dict[tuple[str, int, str], Release] = {}
        silent: list[str] = [source.name for source in sources if source not in awake]

        async def ask(source: Source) -> None:
            for query, category in questions(wanted):
                try:
                    releases = await self._ask(source, query, category)
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                    silent.append(source.name)
                    if isinstance(error, httpx.TimeoutException):
                        self.slow[source.id] = time.monotonic() + 1800
                    log.warning("%s did not answer: %s", source.name, trouble(source.name, error))
                    return
                self.slow.pop(source.id, None)
                found.update({(release.name, release.size, release.indexer): release for release in releases})
                if any(verdict.fits for verdict in rank(releases, wanted, preferences)):
                    return

        tasks = {asyncio.create_task(ask(source)): source for source in awake}
        try:
            deadline, waiting = now + ALL, set(tasks)
            while waiting and time.monotonic() < deadline:
                done, waiting = await asyncio.wait(waiting, timeout=max(0.1, deadline - time.monotonic()), return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                # A good release from the preferred kind of source is enough once all sources of that kind have answered.
                if waiting and preferences.prefer != "neither" and not any(tasks[task].protocol == preferences.prefer for task in waiting) and time.monotonic() - now > 8:
                    best = next(iter(rank(list(found.values()), wanted, preferences)), None)
                    if best and best.fits and best.release.protocol == preferences.prefer and best.score >= PREFERRED + 20:
                        break
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        silent += [tasks[task].name for task in waiting]
        if not found and len(set(silent)) == len(sources):
            raise Trouble("None of the sources answered.")
        return rank(list(found.values()), wanted, preferences), sorted(set(silent))
