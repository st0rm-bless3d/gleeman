import sqlite3

import media
import pytest

from gleeman.indexers import Trouble
from gleeman.libraries import Audiobookshelf, calibre, plain

pytestmark = pytest.mark.anyio


def book(title, author, minutes=0, **more):
    return {"title": title, "authors": [author], "lengths": [minutes] if minutes else [], "asin": "", "series": "", "also": [], "subtitle": ""} | more


async def test_find_an_audiobook(program, world):
    world.owns("Dracula", "Bram Stoker", 950, asin="B000000001")
    world.owns("Barsoom 02 - The Gods of Mars (Unabridged)", "Edgar Rice Burroughs", 500)
    world.owns("Emma", "Jane Austen", 90)               # only a sample or a radio play
    await program.shelves.ready()
    find = program.shelves.find
    assert find("audiobook", book("Dracula", "Bram Stoker", 930)).link == "https://listen.example/item/item-1"
    assert find("audiobook", book("Another name", "Nobody", asin="B000000001"))
    assert find("audiobook", book("The Gods of Mars", "Edgar Rice Burroughs", 505, series="Barsoom", number="2"))
    assert find("audiobook", book("Emma", "Jane Austen", 960)) is None
    assert find("audiobook", book("Dracula", "Somebody Else", 930)) is None
    assert find("ebook", book("Dracula", "Bram Stoker")) is None


async def test_another_edition_of_an_owned_book(program, world):
    world.owns("Copper Skies", "Ada Grey", 650, asin="B000000001")
    world.owns("Winter Harbors, 2nd Edition", "Ada Grey", 400)
    world.owns("Glass Cities, Book 10", "Ada Grey", 400)
    await program.shelves.ready()
    find = program.shelves.find
    assert find("audiobook", book("Copper Skies, Second Edition", "Ada Grey", 400, asin="B000000002")).id == "item-1"
    assert find("audiobook", book("Copper Skies", "Ada Grey", 400, asin="B000000002")).id == "item-1"
    assert find("audiobook", book("Winter Harbors", "Ada Grey", 400)).id == "item-2"
    assert find("audiobook", book("Glass Cities, Book 1", "Ada Grey", 400)) is None


async def test_a_reader_whose_name_has_other_letters(program):
    program.settings.save({"calibreweb.url": "http://calibre-web", "calibreweb.header": "X-Remote-User"})
    assert await program.calibreweb.shelves("Zoë") == {"7": "Kobo & more"}
    with pytest.raises(Trouble, match="Western European"):
        await program.calibreweb.shelves("Łukasz")


async def test_an_old_list_is_better_than_none(program, world, clock):
    world.owns("Dracula", "Bram Stoker", 950)
    await program.shelves.ready()
    world.broken["audiobookshelf"] = 502
    clock.go(minutes=11)
    await program.shelves.refresh()
    assert program.shelves.find("audiobook", book("Dracula", "Bram Stoker"))
    assert program.shelves.trouble == {"Audiobookshelf": "Audiobookshelf answers with error 502."}


async def test_a_new_folder_is_announced_by_itself(program, world, tmp_path):
    media.mp3(tmp_path / "Bram Stoker" / "Dracula" / "1.mp3", 10)
    shelf = Audiobookshelf(program.http, program.settings)
    await shelf.announce(tmp_path / "Bram Stoker" / "Dracula", (tmp_path / "Bram Stoker" / "Dracula").relative_to(tmp_path))
    assert world.library[0]["path"] == "/audiobooks/Bram Stoker/Dracula"
    assert not any("/scan" in call for call in world.calls)         # that would read the whole library


def test_calibre(tmp_path):
    with sqlite3.connect(tmp_path / "metadata.db") as db:
        db.executescript("""CREATE TABLE books(id INTEGER PRIMARY KEY, title TEXT, path TEXT); CREATE TABLE authors(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE books_authors_link(book INTEGER, author INTEGER); CREATE TABLE data(book INTEGER, format TEXT);
            INSERT INTO books VALUES(1, 'Good Company', 'a/b'), (2, 'Without a file', 'c/d'); INSERT INTO authors VALUES(1, 'Ann Lee'), (2, 'Smith| Jr.');
            INSERT INTO books_authors_link VALUES(1, 1), (1, 2); INSERT INTO data VALUES(1, 'EPUB');""")
    (found,) = calibre(tmp_path, "https://read.example")
    assert (found.title, found.authors, found.link) == ("Good Company", ("Ann Lee", "Smith, Jr."), "https://read.example/book/1")


def test_plain_folders(tmp_path):
    media.mp3(tmp_path / "Jane Austen" / "Emma" / "01.mp3", 10)
    media.mp3(tmp_path / "Jane Austen" / "Emma" / "02.mp3", 10)
    media.epub(tmp_path / "Jane Austen" / "Emma" / "Emma.epub", "Emma", "Jane Austen")
    assert [(entry.title, entry.authors) for entry in plain(tmp_path, "audiobook")] == [("Emma", ("Jane Austen",))]
    assert [(entry.title, entry.authors) for entry in plain(tmp_path, "ebook")] == [("Emma", ("Jane Austen",))]


async def test_calibre_web(program, world):
    program.settings.save({"calibreweb.url": "http://calibre-web", "calibreweb.header": "X-Remote-User"})
    assert await program.calibreweb.shelves("ada") == {"7": "Kobo & more"}
    await program.calibreweb.put("ada", "7", "12")
    assert world.shelved == [("ada", "12")]
    with pytest.raises(Trouble, match="does not know carl"):
        await program.calibreweb.shelves("carl")
