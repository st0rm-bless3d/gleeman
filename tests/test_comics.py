import asyncio

import pytest

from gleeman.config import Wrong

pytestmark = pytest.mark.anyio


@pytest.fixture
def comics(program):
    program.settings.save({"mylar.url": "http://mylar", "mylar.key": "mylar-key", "kavita.link": "https://comics.example"})
    return program.comics


def state(program):
    row = program.store.one("SELECT * FROM requests")
    return row["state"], row["note"], round(row["progress"], 2)


async def test_the_way_of_a_comic(program, comics, world, ada, clock):
    (book,) = await comics.search("little nemo")
    assert (book["id"], book["title"], book["year"], book["issues"], book["about"]) == ("c:1234", "Little Nemo", 1905, 3, "He dreams.")
    await comics.ask(ada, book)
    assert state(program) == ("downloading", "Mylar3 looks for the issues.", 0)
    for issues, expected in [([], ("downloading", "Mylar3 has not loaded the list of issues yet.", 0)), (["Downloaded", "Wanted", "Snatched"], ("downloading", "1 of 3 issues.", 0.33)),
                             (["Downloaded", "Archived", "Skipped"], ("done", "2 of 3 issues.", 0.67))]:
        world.issues = issues
        clock.go(minutes=16)
        complete = await comics.watch()
        assert state(program) == expected and bool(complete) == (expected[0] == "done")
    await program.desk.step()               # the search for books leaves comics alone
    assert not world.asked


@pytest.mark.parametrize(("asked", "first"), [("batman", 1940), ("batman 2016", 2016), ("Batman (2016)", 2016)])
async def test_the_comic_that_was_meant(comics, world, asked, first):
    many = [("The Art of Batman", 2020, 1), ("Batman", 2016, 170), ("Batman Annual", 1961, 28), ("Batman", 1940, 715)]
    world.comics = [{"comicid": str(number), "name": name, "comicyear": str(year), "issues": str(issues)} for number, (name, year, issues) in enumerate(many, 1)]
    found = [(book["title"], book["year"]) for book in await comics.search(asked)]
    assert found == [("Batman", first), ("Batman", 2016 if first == 1940 else 1940), ("Batman Annual", 1961), ("The Art of Batman", 2020)]


async def test_what_the_household_has(program, comics, world, page, clock):
    await page.post("/api/setup", json={"name": "ada", "password": "correct horse"})
    for issues, expected in [(["Downloaded", "Wanted", "Skipped"], {"comic": "https://comics.example"}), (["Wanted"], {})]:
        world.issues = issues
        clock.go(hours=1)
        await comics.refresh()
        (book,) = (await page.get("/api/comics", params={"q": "little nemo"})).json()
        assert book["has"] == expected and book.get("part") == ("1 of 3 issues" if expected else None)
    calls = len(world.calls)
    await comics.refresh()
    assert len(world.calls) == calls
    world.broken["mylar"] = 502
    clock.go(hours=1)
    await comics.refresh()                  # what is known stays


async def test_a_members_comic_waits(program, comics, bob, clock):
    (book,) = await comics.search("little nemo")
    assert (await comics.ask(bob, book))["state"] == "asked"
    clock.go(minutes=16)
    assert await comics.watch() == []
    assert state(program)[0] == "asked"
    assert (await comics.ask(bob, book))["id"] == 1


async def test_the_rules_for_books_hold_for_comics(program, comics, world, bob):
    program.settings.save({"requests.limit": 1, "notify.admins": "https://ntfy.sh/admins"})
    world.comics = [{"comicid": str(number), "name": name, "comicyear": "1920", "issues": "3"} for number, name in enumerate(("Krazy Kat", "Krazy Kat Sundays"), 1)]
    first, second = await comics.search("krazy kat")
    await comics.ask(bob, first)
    await asyncio.gather(*program.desk.messages)
    assert [message["topic"] for message in world.messages] == ["admins"]
    with pytest.raises(Wrong, match="open request"):
        await comics.ask(bob, second)
    program.settings.save({"requests.limit": 0, "requests.never": ["krazy kat"]})
    with pytest.raises(Wrong, match="never fetched"):
        await comics.ask(bob, second)


@pytest.mark.parametrize("command", ["addComic", "getComic"])
async def test_a_cancel_holds_while_mylar_answers(program, comics, world, ada, clock, monkeypatch, command):
    (book,) = await comics.search("little nemo")
    call = comics._call

    async def slow(name, *args, **query):
        answer = await call(name, *args, **query)
        if name == command:
            await program.desk.cancel(1)        # the reader changed their mind while Mylar3 was thinking
        return answer
    monkeypatch.setattr(comics, "_call", slow)
    await comics.ask(ada, book)
    world.issues = ["Wanted"]
    clock.go(minutes=16)
    await comics.watch()
    assert state(program)[0] == "cancelled"


async def test_mylar_is_away(program, comics, world, ada, clock):
    (book,) = await comics.search("little nemo")
    world.broken["mylar"] = 502
    await comics.ask(ada, book)
    assert state(program)[:2] == ("wanted", "Mylar3 answers with error 502.")
    world.broken.clear()
    clock.go(minutes=16)
    await comics.watch()
    assert state(program)[0] == "downloading"


async def test_through_the_page(program, comics, page):
    await page.post("/api/setup", json={"name": "ada", "password": "correct horse"})
    (book,) = (await page.get("/api/comics", params={"q": "little nemo"})).json()
    await page.post("/api/requests", json={"book": book["id"], "kinds": ["comic"]})
    assert (await page.get("/api/book/c:1234")).json()["asked"]["comic"]["state"] == "downloading"
    program.store.run("UPDATE requests SET state = 'done'")
    assert (await page.get("/api/book/c:1234")).json()["has"] == {"comic": "https://comics.example"}
    assert (await page.post("/api/settings/test/mylar")).json() == {"text": "Mylar3 0123456789ab"}


@pytest.mark.parametrize(("before", "after"), [("", "Paused"), ("Paused", "Paused"), ("Active", "Active")])
async def test_mylar_forgets_what_nobody_wants(program, comics, world, ada, before, after):
    """What the household collected before the request goes on."""
    (book,) = await comics.search("little nemo")
    world.comic = before
    await comics.ask(ada, book)
    assert world.comic == "Active" and state(program)[0] == "downloading"
    await comics.cancel(1)
    assert world.comic == after and state(program)[0] == "cancelled"
    await comics.ask(ada, book)
    assert world.comic == "Active"


async def test_a_cancelled_comic_is_paused_later(program, comics, world, ada, clock):
    (book,) = await comics.search("little nemo")
    await comics.ask(ada, book)
    world.comic = "Loading"
    await comics.cancel(1)
    assert world.comic == "Loading"
    world.comic, world.broken["mylar"] = "Active", 502
    await comics.watch()
    world.broken.clear()
    await comics.watch()
    assert world.comic == "Paused"
    world.comic = "Active"                  # somebody wakes it up in Mylar3 itself
    await comics.watch()
    assert world.comic == "Active"


async def test_a_new_wish_takes_over_a_cancelled_one(program, comics, world, ada):
    (book,) = await comics.search("little nemo")
    await comics.ask(ada, book)
    world.comic = "Loading"
    await comics.cancel(1)
    await comics.ask(ada, book)
    world.comic = "Active"
    await comics.watch()
    assert world.comic == "Active"
    await comics.cancel(2)
    assert world.comic == "Paused"
