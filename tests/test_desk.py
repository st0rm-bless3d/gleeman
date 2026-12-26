"""The way of a request, from the question to the shelf."""

import asyncio
import json
import os
import shutil
import sqlite3
import threading
import time
from collections import namedtuple
from datetime import date, timedelta

import httpx
import media
import pytest
from conftest import turn
from world import MB, Offer, recording

from gleeman import importer
from gleeman.config import Wrong
from gleeman.desk import wanted_of
from gleeman.releases import Release, rank

pytestmark = pytest.mark.anyio
WORLDS = {"id": "a:B000000001", "title": "The War of the Worlds", "subtitle": "", "authors": ["H. G. Wells"], "narrators": ["A. Reader"], "series": "", "number": "", "also": [], "minutes": 391,
          "lengths": [391], "released": "2020-05-05", "year": 1898, "asin": "B000000001", "cover": "https://m.media-amazon.com/images/x._SL500_.jpg", "about": "", "publisher": "", "audiobook": True, "work": "", "language": "en"}
EMMA = WORLDS | {"id": "a:B000000002", "title": "Emma", "authors": ["Jane Austen"], "minutes": 960, "lengths": [960], "asin": "B000000002"}
NAME = "H. G. Wells - The War of the Worlds"


def sound(minutes):
    return lambda folder: media.mp3(folder / "The War of the Worlds.mp3", minutes)


def text(title="Emma", author="Jane Austen", words=None):
    return lambda folder: media.epub(folder / "x.epub", title, author, words)


GOOD = Offer(f"{NAME} (Unabridged) MP3 64kbps", 188 * MB, sound(391))
SHORT = Offer(f"{NAME} (Unabridged) M4B 64kbps", 189 * MB, sound(97), grabs=500)
SHARED = Offer(f"{NAME} [M4B]", 190 * MB, sound(391), torrent=True)
BOOK = Offer("Jane Austen - Emma (retail) (epub)", MB, text(), category=7020)


def state(program, number=1):
    row = program.desk.show(number)
    return row["state"], row["note"]


def events(program, number=1):
    return [row["text"] for row in program.store.all("SELECT text FROM events WHERE request = ? ORDER BY id", number)]


# From the question to the shelf

async def test_an_audiobook_arrives(program, world, ada, tmp_path):
    world.offers = [GOOD]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    assert state(program) == ("downloading", f"Downloading {GOOD.name} from News.")
    next(iter(world.jobs.values())).progress = 0.4
    await turn(program)
    assert program.desk.show(1)["progress"] == 0.4
    world.finish()
    await turn(program)
    assert state(program) == ("done", "In the library.")

    folder = tmp_path / "audiobooks" / "H. G. Wells" / "The War of the Worlds"
    assert sorted(path.name for path in folder.iterdir()) == ["The War of the Worlds.mp3", "cover.jpg", "metadata.opf"]
    assert not world.jobs and not list(world.downloads.iterdir())           # nothing stays in the download program
    assert world.messages == [{"topic": "ada", "title": "Your audiobook is here", "message": "The War of the Worlds by H. G. Wells", "tags": ["books"], "click": "https://listen.example/item/item-1"}]


async def test_an_ebook_arrives_by_torrent(program, world, ada, tmp_path):
    world.offers = [Offer("Jane Austen - Emma [EPUB]", MB, text(), torrent=True, category=7020, magnet=True)]
    await program.desk.ask(ada, EMMA, ["ebook"])
    await turn(program)
    world.finish()
    await turn(program)
    assert state(program) == ("done", "In the library.")
    assert (tmp_path / "ebooks" / "Jane Austen" / "Emma" / "Emma - Jane Austen.epub").is_file()
    assert len(world.jobs) == 1 and list(world.downloads.rglob("*.epub"))       # the torrent goes on sharing


async def test_the_next_release_when_the_first_is_wrong(program, world, ada):
    world.offers = [GOOD, SHORT]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    assert SHORT.name in state(program)[1]
    questions = len(world.asked)
    world.finish()
    await turn(program)
    await turn(program)
    assert GOOD.name in state(program)[1]
    world.finish()
    await turn(program)
    assert state(program)[0] == "done"
    assert f"{SHORT.name}: it lasts 1.6 hours and the book 6.5 hours." in events(program)
    assert len(world.asked) == questions            # the first search already knew the second release


async def test_reposts_of_a_short_recording(program, world, ada, clock):
    repost = Offer(SHORT.name, SHORT.size + 240_000, SHORT.make, torrent=True)
    world.offers = [SHORT, repost]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    world.finish()
    await turn(program)
    await turn(program)
    assert state(program)[0] == "missing" and not world.jobs
    program.settings.save({"releases.prefer": "torrent"})
    world.offers = [repost, Offer(SHORT.name, SHORT.size + MB, GOOD.make)]
    clock.go(hours=1)
    await turn(program)
    assert program.store.value("SELECT size FROM grabs WHERE state = 'downloading'") == SHORT.size + MB
    other, refused = program.desk.releases(1)
    assert other["reason"] == "" and refused["reason"].startswith("it lasts")
    await program.desk.take(1, refused["id"])
    assert not program.store.all("SELECT * FROM refused")


async def test_a_failed_download(program, world, ada):
    world.offers = [GOOD, SHARED]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    world.finish("failed", "Aborted, cannot be completed - https://sabnzbd.org/x")
    await turn(program)
    await turn(program)
    assert SHARED.name in state(program)[1]
    assert program.store.value("SELECT reason FROM refused") == "the news servers do not have all of its parts"


async def test_a_torrent_that_nobody_shares(program, world, ada, clock):
    world.offers = [SHARED, Offer(f"{NAME} MP3 [other]", 180 * MB, sound(391), torrent=True, seeders=2)]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    assert SHARED.name in state(program)[1]
    clock.go(minutes=14)
    await turn(program)
    assert SHARED.name in state(program)[1]
    clock.go(minutes=2)
    await turn(program)
    await turn(program)
    assert "[other]" in state(program)[1]
    assert len(world.jobs) == 1
    clock.go(days=1)                    # there is no other release now, so this one gets three days
    await turn(program)
    assert state(program)[0] == "downloading"
    clock.go(days=2, minutes=1)
    await turn(program)
    assert state(program)[0] == "wanted" and not world.jobs


async def test_progress_buys_time(program, world, ada, clock):
    world.offers = [SHARED, GOOD]
    program.settings.save({"releases.prefer": "torrent"})
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    (job,) = world.jobs.values()
    for progress in (0.2, 0.4, 0.6):
        clock.go(minutes=14)
        job.progress = progress
        await turn(program)
    clock.go(minutes=80)                # more than half of it is there, so it gets six times as long
    await turn(program)
    assert SHARED.name in state(program)[1]
    clock.go(minutes=11)
    await turn(program)
    assert state(program)[0] == "wanted"


async def test_nothing_found(program, world, ada, clock):
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    assert state(program) == ("missing", "Nothing found yet.")
    searches = len(world.asked)
    clock.go(minutes=59)
    await turn(program)
    assert len(world.asked) == searches
    waits = []
    for _ in range(12):
        waits.append(round((program.desk.show(1)["next"] - clock.time()) / 3600))
        clock.go(hours=waits[-1] + 1)
        await turn(program)
    assert waits[1:] == [6] + 7 * [24] + 3 * [168]
    world.offers = [GOOD]
    clock.go(days=8)
    await turn(program)
    assert state(program)[0] == "downloading"


# Books that wait

async def test_a_book_before_its_day(program, world, ada, clock):
    day = date.today() + timedelta(days=30)
    await program.desk.ask(ada, WORLDS | {"released": day.isoformat()}, ["audiobook"])
    await turn(program)
    assert state(program) == ("missing", f"Comes out on {day:%B} {day.day}, {day.year}.")
    assert not world.asked and 29 * 86400 < program.desk.show(1)["next"] - clock.time() < 31 * 86400
    await program.desk.retry(1)             # somebody knows better
    await turn(program)
    assert world.asked and state(program)[0] == "missing" and "Comes out" in state(program)[1]


async def test_a_member_waits_for_an_answer(program, world, bob):
    program.settings.save({"notify.admins": "https://ntfy.sh/admins"})
    world.offers = [GOOD]
    (row,) = await program.desk.ask(bob, WORLDS, ["audiobook"])
    await turn(program)
    assert row["state"] == "asked" and not world.asked
    assert world.messages[0]["topic"] == "admins" and world.messages[0]["title"] == "bob asks for a book"
    program.desk.approve(1)
    await turn(program)
    assert state(program)[0] == "downloading"
    with pytest.raises(Wrong, match="does not wait"):
        program.desk.approve(1)


async def test_a_declined_request(program, world, bob):
    await program.desk.ask(bob, WORLDS, ["audiobook"])
    program.desk.decline(1, "Not for children")
    await turn(program)
    assert state(program) == ("declined", "Not for children")
    assert world.messages[-1] == {"topic": "bob", "title": "Your request was declined", "message": "The War of the Worlds: Not for children", "tags": ["books"]}
    (again,) = await program.desk.ask(bob, WORLDS, ["audiobook"])           # they may ask again
    assert again["id"] == 2


async def test_two_people_want_the_same_book(program, world, ada, bob):
    (first,) = await program.desk.ask(bob, WORLDS, ["audiobook"])
    (second,) = await program.desk.ask(ada, WORLDS | {"id": "w:OL1W", "title": "War of the Worlds"}, ["audiobook"])
    assert second["id"] == first["id"] and second["state"] == "wanted"          # an administrator's own wish is an approval
    world.offers = [GOOD]
    await turn(program)
    world.finish()
    await turn(program)
    assert sorted(message["topic"] for message in world.messages) == ["ada", "bob"]


async def test_a_reader_chooses_a_recording(program, world, ada, bob):
    title = "Harbor on the Moon"
    book = {"id": "a:B000000001", "title": title, "authors": ["Alma Quill"], "narrators": ["Ivo Starling"], "minutes": 360, "lengths": [300, 360],
            "recording": "a:B000000002", "recordings": [{"id": "a:B000000001", "narrators": ["Nora Bell"], "minutes": 300},
                                                        {"id": "a:B000000002", "narrators": ["Ivo Starling"], "minutes": 360}]}
    unnamed = f"Alma Quill - {title} M4B"
    right = f"{unnamed} (read by Ivo Starling)"
    wrong = f"{unnamed} (read by Nora Bell)"
    releases = [Release(name, 175 * MB, "usenet") for name in (unnamed, wrong, right)]
    chosen = wanted_of("audiobook", book, "en")
    preferred, unknown, refused = rank(releases, chosen)
    assert preferred.release.name == right and preferred.fits
    assert unknown.release.name == unnamed and unknown.fits
    assert refused.release.name == wrong and refused.reason == "another narrator"
    assert all(result.fits for result in rank(releases, wanted_of("audiobook", book | {"recording": ""}, "en")))
    drama = Release(f"{unnamed} (Dramatized)", 175 * MB, "usenet")
    assert rank([drama], wanted_of("audiobook", book | {"dramatized": True}, "en"))[0].fits

    await program.desk.ask(ada, book, ["audiobook"])
    with pytest.raises(Wrong, match="another recording"):
        await program.desk.ask(bob, book | {"recording": "a:B000000001"}, ["audiobook"])
    world.offers = [Offer(right, 175 * MB, lambda folder: media.mp3(folder / "Nora Bell.mp3", 360)),
                    Offer(unnamed, 175 * MB, lambda folder: media.mp3(folder / "book.mp3", 300))]
    await turn(program)
    world.finish()
    await turn(program)
    assert program.store.value("SELECT reason FROM refused") == "another narrator"
    await turn(program)
    world.finish()
    await turn(program)
    assert "it lasts 5.0 hours and the book 6.0 hours" in program.store.value("SELECT reason FROM refused WHERE name = ?", unnamed)


async def test_the_limit_for_members(program, bob):
    program.settings.save({"requests.limit": 1})
    await program.desk.ask(bob, WORLDS, ["audiobook"])
    with pytest.raises(Wrong, match="You have 1 open request. Wait for a book"):
        await program.desk.ask(bob, EMMA, ["ebook"])


async def test_books_the_household_has(program, world, ada):
    world.owns("The War of the Worlds", "H. G. Wells", 391)
    with pytest.raises(Wrong, match="has this audiobook already"):
        await program.desk.ask(ada, WORLDS, ["audiobook"])
    assert await program.desk.ask(ada, WORLDS, ["audiobook"], again=True)          # a better copy


async def test_books_that_are_never_fetched(program, ada):
    program.settings.save({"requests.never": ["audiobook: H. G. Wells", "emma"]})
    with pytest.raises(Wrong, match="never fetched"):
        await program.desk.ask(ada, WORLDS, ["audiobook"])
    assert await program.desk.ask(ada, WORLDS, ["ebook"])
    with pytest.raises(Wrong, match="never fetched"):
        await program.desk.ask(ada, EMMA, ["ebook"])


async def test_always_both_formats(program, ada, bob):
    program.settings.save({"requests.both": True})
    assert [row["kind"] for row in await program.desk.ask(ada, WORLDS, ["ebook"])] == ["ebook", "audiobook"]
    assert [row["kind"] for row in await program.desk.ask(ada, EMMA | {"audiobook": False}, ["ebook"])] == ["ebook"]


# Trouble

async def test_prowlarr_is_away(program, world, ada, clock):
    world.offers = [GOOD]
    world.broken["prowlarr"] = httpx.ConnectError
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    assert state(program) == ("wanted", "Not searched: Prowlarr cannot be reached.")
    assert program.desk.trouble == {"search": "Prowlarr cannot be reached."}
    world.broken.clear()
    clock.go(minutes=6)
    await turn(program)
    assert state(program)[0] == "downloading" and not program.desk.trouble


async def test_the_download_program_is_away(program, world, ada, clock):
    world.offers = [GOOD]
    world.broken["sabnzbd"] = httpx.ConnectError
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    assert state(program) == ("wanted", "Waiting for the download program: SABnzbd cannot be reached.")
    world.broken.clear()
    clock.go(minutes=6)
    searches = len(world.asked)
    await turn(program)
    assert state(program)[0] == "downloading" and len(world.asked) == searches and not program.desk.trouble


async def test_a_source_that_reached_its_limit_gets_another_chance(program, world, ada, clock):
    limited = Offer(GOOD.name, GOOD.size, GOOD.make, answer=httpx.Response(200, text="Daily limit reached"))
    world.offers = [limited]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    assert state(program)[0] == "missing" and "Perhaps its daily limit is reached." in " ".join(events(program))
    assert not program.store.all("SELECT * FROM refused")
    limited.answer = None
    clock.go(hours=1, minutes=1)
    await turn(program)
    assert state(program)[0] == "missing"           # it is left alone for six hours
    clock.go(hours=6, minutes=1)
    await turn(program)
    assert state(program)[0] == "downloading"


async def test_a_release_that_is_gone_is_refused_for_good(program, world, ada):
    world.offers = [Offer(GOOD.name, GOOD.size, GOOD.make, answer=httpx.Response(404)), SHARED]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    assert SHARED.name in state(program)[1]
    assert program.store.value("SELECT reason FROM refused") == "The source does not have it any more."


async def test_files_that_cannot_be_seen(program, world, ada):
    paths = program.settings.fixed.pop("paths")
    world.offers = [GOOD]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    world.finish()
    await turn(program)
    assert state(program) == ("downloading", "Downloaded, but the files cannot be found.")
    assert "/downloads/" in program.desk.trouble["paths"]
    program.settings.save({"paths": paths})
    await turn(program)
    assert state(program)[0] == "done" and not program.desk.trouble


async def test_no_space(program, world, ada, monkeypatch):
    free = [1000]
    monkeypatch.setattr(shutil, "disk_usage", lambda _: namedtuple("usage", "total used free")(10**13, 1, free[0]))
    world.offers = [GOOD]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    world.finish()
    await turn(program)
    assert state(program) == ("downloading", "Downloaded. Waiting for space in the library.") and "space" in program.desk.trouble
    free[0] = 10**12
    await turn(program)
    assert state(program)[0] == "done" and not program.desk.trouble


async def test_a_paused_download_is_nobodys_fault(program, world, ada, clock):
    world.offers = [SHARED, GOOD]
    program.settings.save({"releases.prefer": "torrent"})
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    (job,) = world.jobs.values()
    job.state = "paused"
    for _ in range(3):
        clock.go(days=2)
        await turn(program)
    assert state(program) == ("downloading", "Paused in qBittorrent.")
    job.state = "error"
    await turn(program)
    assert "full disk" in state(program)[1] and "torrent" in program.desk.trouble


async def test_a_program_keeps_its_own_spelling(program, world, ada):
    """The note is a sentence, and "qBittorrent" starts with a small letter all the same."""
    world.offers = [SHARED]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    (job,) = world.jobs.values()
    job.state = "error"
    await turn(program)
    assert state(program)[1] == "qBittorrent reports an error, often a full disk or missing rights."


async def test_somebody_removes_the_download(program, world, ada):
    world.offers = [GOOD, SHARED]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    world.jobs.clear()
    for _ in range(19):
        await program.desk.watch()
    assert state(program)[0] == "downloading"           # a program that has just started shows nothing yet
    await turn(program)
    await turn(program)
    assert SHARED.name in state(program)[1]


async def test_a_stop_in_the_wrong_moment(program, ada):
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    program.store.change("requests", 1, state="downloading")
    work = asyncio.create_task(program.desk.run())
    await asyncio.sleep(0.3)
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)
    assert state(program)[0] == "missing"               # it was searched again


# By hand

async def test_choose_a_release(program, world, ada):
    world.offers = [GOOD, SHARED]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    other = program.store.value("SELECT id FROM releases WHERE protocol = 'torrent'")
    await program.desk.take(1, other)
    assert SHARED.name in state(program)[1] and [job.name for job in world.jobs.values()] == [SHARED.name]
    world.finish()
    await turn(program)
    assert state(program)[0] == "done"


async def test_a_choice_that_fails_says_why(program, world, ada):
    world.offers = [GOOD, SHARED]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    SHARED.answer = httpx.Response(404)
    try:
        with pytest.raises(Wrong, match="could not be loaded from Torrents: The source does not have it any more"):
            await program.desk.take(1, program.store.value("SELECT id FROM releases WHERE protocol = 'torrent'"))
    finally:
        SHARED.answer = None
    await turn(program)
    assert state(program)[0] == "downloading"           # it goes on with the others


async def test_cancel_and_ask_again(program, world, ada):
    world.offers = [GOOD]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    await program.desk.cancel(1)
    assert state(program) == ("cancelled", "Cancelled.") and not world.jobs
    await program.desk.retry(1)
    await turn(program)
    assert state(program)[0] == "downloading"
    with pytest.raises(Wrong, match="on its way"):
        await program.desk.retry(1)


async def test_a_torrent_of_somebody_else_stays(program, world, ada):
    """The household was sharing it before the request, and goes on when the request is cancelled."""
    world.offers = [SHARED]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    (job,) = world.jobs.values()
    await program.desk.cancel(1)
    assert not world.jobs                   # this one was ours
    world.jobs[job.handle] = job
    await program.desk.retry(1)
    await turn(program)
    assert state(program)[0] == "downloading"
    await program.desk.cancel(1)
    assert list(world.jobs) == [job.handle]


async def test_a_torrent_that_brought_a_book_stays(program, world, ada):
    """Two books from one torrent: the first is filed, the second is cancelled."""
    world.offers = [SHARED]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    await program.desk.ask(ada, EMMA, ["audiobook"])
    grab = program.store.one("SELECT * FROM grabs")
    program.store.add("grabs", **{name: value for name, value in grab.items() if name != "id"} | {"request": 2})
    program.store.run("UPDATE requests SET state = 'downloading' WHERE id = 2")
    program.store.run("UPDATE grabs SET state = 'done' WHERE request = 1")
    await program.desk.cancel(2)
    assert len(world.jobs) == 1


async def test_a_stop_while_a_book_is_filed(program, world, ada, monkeypatch):
    world.offers = [GOOD]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    world.finish()
    store, begun = importer.store_audiobook, threading.Event()

    def slow(*values):
        begun.set()
        time.sleep(0.3)
        return store(*values)
    monkeypatch.setattr(importer, "store_audiobook", slow)
    work = asyncio.create_task(program.desk.watch())
    await asyncio.to_thread(begun.wait, 5)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    assert state(program)[0] == "importing" and not world.jobs and not list(world.downloads.rglob("*.mp3"))


async def test_a_book_without_an_author_cannot_be_compared(program, ada):
    nameless = WORLDS | {"authors": ["Unknown"]}
    program.settings.save({"requests.never": ["audiobook: Emma"]})
    with pytest.raises(Wrong, match="does not name the author"):
        await program.desk.ask(ada, nameless, ["audiobook"])
    program.settings.save({"requests.never": []})
    assert await program.desk.ask(ada, nameless, ["audiobook"])


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read everything")
@pytest.mark.parametrize("closed", ["the file", "its folder", "all downloads"])
async def test_files_that_may_not_be_read(program, world, ada, closed):
    """The download program often runs as another user. That says nothing about the release."""
    world.offers = [GOOD]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    world.finish()
    (file,) = world.downloads.rglob("*.mp3")
    locked = {"the file": file, "its folder": file.parent, "all downloads": world.downloads}[closed]
    mode = locked.stat().st_mode
    locked.chmod(0)
    try:
        await turn(program)
    finally:
        locked.chmod(mode)
    assert state(program)[0] == "downloading" and world.jobs and not program.store.all("SELECT * FROM refused")
    assert program.desk.trouble["paths"]
    await turn(program)
    assert state(program)[0] == "done" and not program.desk.trouble


async def two_downloads(program, world, ada):
    world.offers = [GOOD, BOOK]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    await program.desk.ask(ada, EMMA, ["ebook"])
    await turn(program)


async def test_a_request_that_is_cancelled_while_another_book_is_filed(program, world, ada, monkeypatch):
    """Filing a long audiobook takes minutes."""
    await two_downloads(program, world, ada)
    file = program.desk._file

    async def meanwhile(grab, state):
        await program.desk.cancel(2)
        await file(grab, state)
    monkeypatch.setattr(program.desk, "_file", meanwhile)
    world.finish()
    next(job for job in world.jobs.values() if job.name == BOOK.name).state = "failed"
    await turn(program)
    assert state(program, 2) == ("cancelled", "Cancelled.")


async def test_no_cancel_while_the_next_release_is_chosen(program, world, ada, monkeypatch):
    """Else the request would come to life again when the old download is gone."""
    world.offers = [GOOD]
    await program.desk.ask(ada, WORLDS, ["audiobook"])
    await turn(program)
    drop, said = program.desk._drop, []

    async def meanwhile(number, reason):
        monkeypatch.setattr(program.desk, "_drop", drop)
        try:
            await program.desk.cancel(number)
        except Wrong as error:
            said.append(str(error))
        await drop(number, reason)
    monkeypatch.setattr(program.desk, "_drop", meanwhile)
    world.finish("failed")
    await turn(program)
    assert said == ["Wait a moment, the program is working on this request."]


async def test_one_download_that_goes_wrong_holds_up_no_other(program, world, ada, monkeypatch):
    await two_downloads(program, world, ada)
    file = program.desk._file

    async def broken(grab, state):
        if grab["request"] == 1:
            raise RuntimeError("something that nobody thought of")
        await file(grab, state)
    monkeypatch.setattr(program.desk, "_file", broken)
    world.finish()
    await turn(program)
    assert state(program) == ("downloading", "An unexpected error; see the log.") and state(program, 2)[0] == "done"


# Afterwards

def calibre_library(program, folder):
    """An empty Calibre library and the Calibre-Web that shows it."""
    with sqlite3.connect(folder / "metadata.db") as db:
        db.executescript("""CREATE TABLE books(id INTEGER PRIMARY KEY, title TEXT, path TEXT); CREATE TABLE authors(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE books_authors_link(book INTEGER, author INTEGER); CREATE TABLE data(book INTEGER, format TEXT); INSERT INTO authors VALUES(1, 'Jane Austen');""")
    program.settings.save({"calibre.folder": str(folder), "calibreweb.url": "http://calibre-web", "calibreweb.link": "https://read.example", "calibreweb.header": "X-Remote-User"})


def calibre_takes_in_emma(folder):
    with sqlite3.connect(folder / "metadata.db") as db:
        db.executescript("INSERT INTO books VALUES(31, 'Emma', 'x'); INSERT INTO books_authors_link VALUES(31, 1); INSERT INTO data VALUES(31, 'EPUB');")


async def test_one_shelf_that_fails_holds_up_no_other(program, world, ada, clock, tmp_path):
    calibre_library(program, tmp_path)
    calibre_takes_in_emma(tmp_path)
    cara = program.store.add("users", name="cara", shelf="7", created=3)        # Calibre-Web does not know her
    for reader in (cara, ada["id"]):
        request = program.store.add("requests", kind="ebook", book=json.dumps(EMMA), key="emma", title="Emma", author="Jane Austen", state="done",
                                    created=clock.time(), changed=clock.time(), finished=clock.time())
        program.store.add("readers", request=request, user=reader, created=clock.time())
    await program.shelves.refresh()
    await program.desk.shelve()
    assert world.shelved == [("ada", "31")] and "cara" in program.desk.trouble["shelf"]


async def test_ebooks_go_to_the_shelf_of_each_reader(program, world, ada, bob, tmp_path):
    calibre_library(program, tmp_path)
    world.offers = [BOOK]
    await program.desk.ask(bob, EMMA, ["ebook"])
    await program.desk.ask(ada, EMMA, ["ebook"])
    await turn(program)
    world.finish()
    await turn(program)
    assert state(program)[0] == "importing"         # Calibre-Web has not taken it in yet
    calibre_takes_in_emma(tmp_path)
    program.shelves.read = -1e9
    await turn(program)
    assert state(program) == ("done", "In the library.") and program.desk.show(1)["link"] == "https://read.example/book/31"
    assert sorted(world.shelved) == [("ada", "31"), ("bob", "31")]
    await turn(program)
    assert len(world.shelved) == 2


async def test_follow_an_author(program, world, ada, bob, clock):
    world.recordings = [recording("B000000001", "The First", "Ann Lee")]
    await program.desk.follow(bob, "author", "Ann Lee", "", ["audiobook"])
    program.settings.save({"requests.limit": 1})
    soon = (date.today() + timedelta(days=20)).isoformat()
    world.recordings += [recording("B000000002", "The Second", "Ann Lee", release_date=soon), recording("B000000003", "The Third", "Ann Lee"),
                         recording("B000000004", "Stories of Many", "Ann Lee, Bea May, Cat Fox, Dan Roe"), recording("B000000005", "In Two Years", "Ann Lee", release_date="2099-01-01")]
    clock.go(days=1, hours=1)
    await program.desk.news()
    assert [row["title"] for row in program.store.all("SELECT title FROM requests")] == ["The Second"]
    assert json.loads(program.store.value("SELECT known FROM follows")) == ["first", "second"]          # the third has to wait for room
    program.settings.save({"requests.limit": 5})
    clock.go(days=1, hours=1)
    await program.desk.news()
    assert [row["title"] for row in program.store.all("SELECT title FROM requests")] == ["The Second", "The Third"]


async def test_follow_nothing(program, ada):
    with pytest.raises(Wrong, match="Nothing is known"):
        await program.desk.follow(ada, "author", "Nobody", "", ["ebook"])
    with pytest.raises(Wrong, match="Follow an author or a series"):
        await program.desk.follow(ada, "genre", "Horror", "", ["ebook"])


async def test_a_release_must_come_through_the_configured_source(program, world, ada):
    (row,) = await program.desk.ask(ada, WORLDS, ["audiobook"])
    release = dict(protocol="usenet", link="http://elsewhere.example/download", name="Sky", size=20, indexer="News")
    previous = len(world.calls)
    assert not await program.desk._grab(row, release)
    assert len(world.calls) == previous


async def test_manual_selection_keeps_the_volume_check(program, world, ada):
    book = EMMA | {"title": "Copper Skies - Thirtieth Annual Collection", "authors": ["Ada Grey"]}
    world.offers = [Offer("Ada Grey - Copper Skies 01 epub", MB, text("Copper Skies", "Ada Grey"), category=7020)]
    await program.desk.ask(ada, book, ["ebook"])
    await program.desk.look(1)
    (other,) = program.desk.releases(1)
    with pytest.raises(Wrong, match="volume"):
        await program.desk.take(1, other["id"])
    assert not world.jobs
