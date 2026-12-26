import asyncio
import importlib
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from world import World

from gleeman import desk
from gleeman.web import Program, create

ENVIRONMENT = {
    "PROWLARR_URL": "http://prowlarr", "PROWLARR_KEY": "prowlarr-key", "USENET_TYPE": "sabnzbd", "USENET_URL": "http://sabnzbd", "USENET_KEY": "sabnzbd-key",
    "TORRENT_TYPE": "qbittorrent", "TORRENT_URL": "http://qbittorrent", "TORRENT_USER": "reader", "TORRENT_PASSWORD": "torrent-password",
    "AUDIOBOOKSHELF_URL": "http://audiobookshelf", "AUDIOBOOKSHELF_KEY": "shelf-key", "AUDIOBOOKSHELF_LINK": "https://listen.example"}


class Clock:
    """The time of the program, which a test can put forward."""
    ahead = 0.0

    def go(self, **span: float) -> None:
        self.ahead += timedelta(**span).total_seconds()

    def time(self) -> float:
        return time.time() + self.ahead

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    for name in ("accounts", "comics", "desk", "indexers", "libraries", "news", "store"):
        monkeypatch.setattr(importlib.import_module(f"gleeman.{name}"), "time", clock)
    return clock


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    """All settings. A test may change them before it asks for the program."""
    for name in ("audiobooks", "ebooks", "downloads"):
        (tmp_path / name).mkdir()
    folders = {"AUDIOBOOKS_FOLDER": str(tmp_path / "audiobooks"), "EBOOKS_FOLDER": str(tmp_path / "ebooks"), "PATHS": f"{World.THERE}={tmp_path / 'downloads'}"}
    return {f"GLEEMAN_{name}": value for name, value in (ENVIRONMENT | folders).items()}


@pytest.fixture
async def program(tmp_path: Path, world: World, environment: dict[str, str], clock: Clock) -> AsyncIterator[Program]:
    program = Program(tmp_path / "data", environment, httpx.MockTransport(world.handle))
    yield program
    await program.http.aclose()


@pytest.fixture
async def ada(program: Program) -> dict[str, Any]:
    """The administrator, who gets messages on their phone."""
    user = program.store.add("users", name="ada", role="admin", trusted=1, notify="https://ntfy.sh/ada", shelf="7", created=1)
    return program.accounts.get(user) or {}


@pytest.fixture
async def bob(program: Program, ada: dict[str, Any]) -> dict[str, Any]:
    """A member whose requests wait for an answer."""
    user = program.store.add("users", name="bob", notify="https://ntfy.sh/bob", shelf="7", created=2)
    return program.accounts.get(user) or {}


@pytest.fixture
async def page(program: Program) -> AsyncIterator[httpx.AsyncClient]:
    """A browser that nobody has signed in with yet."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create(program, work=False)), base_url="http://books.example") as browser:
        yield browser


async def turn(program: Program) -> None:
    """One round of what the program does in the background, a quarter of a minute after the last one."""
    desk.time.go(seconds=15)          # type: ignore[attr-defined]
    await program.desk.step()
    await program.desk.watch()
    await program.desk.finish()
    await program.desk.shelve()
    await asyncio.gather(*program.desk.messages)
