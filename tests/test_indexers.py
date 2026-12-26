import httpx
import pytest
from world import Offer

from gleeman.indexers import Trouble, questions, trouble
from gleeman.releases import Preferences, Wanted

pytestmark = pytest.mark.anyio
WORLDS = Wanted("audiobook", "The War of the Worlds", ("H. G. Wells",), minutes=391)
NAME = "H. G. Wells - The War of the Worlds [Audiobook] MP3"


def nothing(_):
    pass


@pytest.mark.parametrize("wanted, asked", [
    (Wanted("ebook", "Bright Skies - Thirtieth Annual Collection", ("Ada Grey",), "Bright Skies"), [("bright skies 30 grey", None), ("bright skies 30", 7000)]),
    (WORLDS, [("the war of the worlds wells", None), ("the war of the worlds", 3030)]),
    (Wanted("ebook", "Gulliver's Travels", ("Jonathan Swift",)), [("gulliver's travels swift", None), ("gullivers travels swift", None), ("gulliver's travels", 7000)]),
    (Wanted("ebook", "Around the World in Eighty Days", ("Jules Verne",)),
     [("around the world in eighty days verne", None), ("around the world in 80 days verne", None), ("around the world in eighty days", 7000)]),
    (Wanted("ebook", "Barsoom: The Gods of Mars", ("Edgar Rice Burroughs",), "Barsoom"), [("the gods of mars burroughs", None), ("the gods of mars", 7000)]),
    (Wanted("ebook", "Kim", ("Rudyard Kipling",)), [("kim kipling", None)]),           # three letters alone would find everything
])
def test_questions(wanted, asked):
    assert questions(wanted) == asked


async def test_only_sources_with_books_are_asked(program, world):
    world.offers = [Offer(NAME, 180_000_000, nothing)]
    verdicts, silent = await program.prowlarr.search(WORLDS, Preferences())
    assert [verdict.release.indexer for verdict in verdicts if verdict.fits] == ["News"] and not silent
    assert {source for source, _, _ in world.asked} == {1, 2}                               # not the one for films, nor the one that is switched off


async def test_the_next_question_only_when_nothing_fits(program, world):
    wanted = Wanted("audiobook", "Journey to the Centre of the Earth", ("Jules Verne",), minutes=480)
    world.offers = [Offer("Journey to the Centre of the Earth Unabridged MP3", 200_000_000, nothing)]         # the author is missing in the name
    verdicts, _ = await program.prowlarr.search(wanted, Preferences())
    assert verdicts[0].fits
    asked = [(text, category) for source, text, category in world.asked if source == 1]
    assert asked == [("journey to the centre of the earth verne", ""), ("journey to the centre of the earth", "3030")]
    world.asked.clear()
    world.offers.append(Offer("Jules Verne - Journey to the Centre of the Earth MP3", 200_000_000, nothing))
    await program.prowlarr.search(wanted, Preferences())
    assert len([text for source, text, _ in world.asked if source == 1]) == 1


async def test_a_slow_source_is_left_alone_for_half_an_hour(program, world, clock):
    world.offers = [Offer(NAME, 180_000_000, nothing)]
    world.broken["source 2"] = httpx.ReadTimeout
    verdicts, silent = await program.prowlarr.search(WORLDS, Preferences())
    assert verdicts[0].fits and silent == ["Torrents"]
    world.asked.clear()
    await program.prowlarr.search(WORLDS, Preferences())
    assert {source for source, _, _ in world.asked} == {1}
    del world.broken["source 2"]
    clock.go(minutes=31)
    assert (await program.prowlarr.search(WORLDS, Preferences()))[1] == []


async def test_no_answer_at_all_is_a_problem(program, world):
    world.broken |= {"source 1": 500, "source 2": 500}
    with pytest.raises(Trouble, match="None of the sources answered"):
        await program.prowlarr.search(WORLDS, Preferences())
    world.broken = {"prowlarr": httpx.ConnectError}
    with pytest.raises(Trouble, match="Prowlarr cannot be reached"):
        await program.prowlarr.search(WORLDS, Preferences())


async def test_audiobook_bay_invents_its_seeders(program, world, monkeypatch):
    world.offers = [Offer(NAME, 180_000_000, nothing, torrent=True, seeders=1)]
    sources = await program.prowlarr.sources()
    assert (await program.prowlarr._ask(sources[1], "worlds", None))[0].seeders == 1
    bay = type(sources[1])(2, "AudioBook Bay", "torrent")
    assert (await program.prowlarr._ask(bay, "worlds", None))[0].seeders is None


def test_problems_never_show_an_address():
    request = httpx.Request("GET", "http://prowlarr/download?apikey=secret-key")
    errors = [httpx.HTTPStatusError(f"Client error for url {request.url}", request=request, response=httpx.Response(code, request=request)) for code in (401, 404, 500)]
    errors += [httpx.ConnectError(str(request.url)), httpx.ReadTimeout(str(request.url)), ValueError(str(request.url)), RuntimeError(str(request.url))]
    texts = [str(trouble("Prowlarr", error)) for error in errors]
    assert not any("secret-key" in text or "http" in text for text in texts)
    assert texts[:2] == ["Prowlarr refuses the key or password.", "Prowlarr answers with error 404."]


async def test_a_name_without_end_is_cut_off(program, world):
    """Reading a title costs far more than its length, and a source can send one of any size."""
    world.offers = [Offer(f"H. G. Wells - The War of the Worlds MP3 {'-' * 20_000}", 180_000_000, nothing)]
    verdicts, _ = await program.prowlarr.search(WORLDS, Preferences())
    assert [len(verdict.release.name) for verdict in verdicts] == [500]


async def test_bad_rows_do_not_discard_the_other_results(program, monkeypatch):
    source = (await program.prowlarr.sources())[0]
    row = {"title": NAME, "size": 190_000_000, "downloadUrl": "http://prowlarr/download"}

    async def search(*args, **query):
        return [None, row | {"size": 2**64}, row | {"grabs": -1}, row | {"protocol": "unknown"}, row]

    monkeypatch.setattr(program.prowlarr, "_get", search)
    (release,) = await program.prowlarr._ask(source, "worlds", None)
    assert release.name == NAME and release.protocol == source.protocol
