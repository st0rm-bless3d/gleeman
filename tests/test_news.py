import asyncio
import sqlite3
from datetime import date, timedelta

import pytest
from world import recording

from gleeman import news
from gleeman.store import SCHEMA, Store

pytestmark = pytest.mark.anyio


def day(offset):
    return (date.today() + timedelta(days=offset)).isoformat()


def test_upgrade_keeps_follows(tmp_path):
    path = tmp_path / "books.db"
    old = sqlite3.connect(path)
    old.executescript(SCHEMA + "PRAGMA user_version = 1;")
    old.execute("INSERT INTO users(id, name, created) VALUES (1, 'Bee', 1)")
    old.execute("INSERT INTO follows(user, what, name, key, kinds, known, created) VALUES (1, 'author', 'Ann Lee', 'ann lee', 'ebook', '[\"somerset\"]', 1)")
    old.commit()
    old.close()
    store = Store(path)
    assert store.one("SELECT kinds, known FROM follows") == {"kinds": "ebook", "known": '["somerset"]'}
    assert news.books(store, 1) == []
    store.db.close()


async def test_news_belongs_to_the_reader_and_disappears_on_unfollow(program, ada, bob, world):
    world.recordings = [recording(f"B0000000{index:02}", title, "Ann Lee", release_date=day(offset))
                        for index, (title, offset) in enumerate([("Sun", -90), ("Dawn", 60), ("Dusk", -91), ("Moon", 61)])]
    number = await program.desk.follow(bob, "author", "Ann Lee", "", ["audiobook"])
    program.store.run("DELETE FROM cache WHERE key LIKE 'book:%'")
    await program.desk.news()
    world.calls.clear()
    assert news.books(program.store, ada["id"]) == []
    found = news.books(program.store, bob["id"])
    assert [book["title"] for book in found] == ["Sun", "Dawn"]
    assert found[0]["because"] == {"what": "author", "name": "Ann Lee"}
    assert (await program.catalog.book(found[0]["id"]))["cover"] == found[0]["cover"]
    assert not world.calls
    program.store.run("DELETE FROM follows WHERE id = ?", number)
    assert news.books(program.store, bob["id"]) == []
    assert program.store.value("SELECT count(*) FROM news") == 0


async def test_narrator_sends_one_message_on_publication_and_never_asks(program, bob, clock, world):
    cast = [{"name": name} for name in ("A. Reader", "Bea Fox", "Dan Row", "Ken Oak", "Lee Ice", "Cora Gale")]
    world.recordings = [
        recording("B000000001", "Elsewhere", "Ann Lee", release_date=day(-20)),
        recording("B000000002", "Elsewhere", "Ann Lee", release_date=day(2), narrators=cast[:2]),
        recording("B000000003", "Rivers", "Bea Rye", release_date=day(2), narrators=cast[:5]),
        recording("B000000004", "Crowds", "Bea Rye", release_date=day(2), narrators=cast),
        recording("B000000005", "Beyond", "Bea Rye", release_date=day(8))]
    for name in ("A. Reader", "Bea Fox"):
        await program.desk.follow(bob, "narrator", name, "", ["audiobook"])
    await program.desk.news()
    await asyncio.gather(*program.desk.messages)
    assert not world.messages
    assert [book["title"] for book in news.books(program.store, bob["id"])] == ["Elsewhere", "Rivers", "Beyond"]
    clock.go(days=2, minutes=1)
    await program.desk.news()
    await asyncio.gather(*program.desk.messages)
    clock.go(days=1, minutes=1)
    await program.desk.news()
    await asyncio.gather(*program.desk.messages)
    assert not program.store.value("SELECT count(*) FROM requests")
    (message,) = world.messages
    assert message["topic"] == "bob"
    assert "Elsewhere by Ann Lee, read by " in message["message"] and "Rivers by Bea Rye, read by " in message["message"]
    assert "https://www.audible.com/pd/B000000002" in message["message"] and "https://www.audible.com/pd/B000000003" in message["message"]
    assert "Crowds" not in message["message"] and "Beyond" not in message["message"]
    program.settings.save({"link": "https://books.example/"})
    clock.go(days=5, minutes=1)
    await program.desk.news()
    await asyncio.gather(*program.desk.messages)
    message = world.messages[1]
    assert (message["title"], message["message"], message["click"]) == ("New from A. Reader", "Beyond by Bea Rye", "https://books.example/#/?book=a%3AB000000005")
