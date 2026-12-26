import time

import httpx
import pytest
from world import recording, work

from gleeman.catalog import _plain, from_audible, links_for, merge
from gleeman.libraries import Owned

pytestmark = pytest.mark.anyio


async def test_one_entry_for_each_book(program, world):
    world.recordings = [recording("B000000001", "Dracula", "Bram Stoker", 930), recording("B000000002", "Dracula (Unabridged)", "Bram Stoker", 1010),
                        recording("B000000003", "Dracula's Guest", "Bram Stoker", 60)]
    world.works = [work("OL1W", "Dracula", "Bram Stoker", 1897), work("OL2W", "The Lair of the White Worm", "Bram Stoker", 1911)]
    found = await program.catalog.search("dracula")
    assert [book["title"] for book in found] == ["Dracula", "Dracula's Guest"]
    assert found[0]["lengths"] == [930, 1010] and found[0]["work"] == "OL1W" and found[0]["year"] == 1897 and found[0]["audiobook"]


@pytest.mark.parametrize("more", [
    {"language": "german"}, {"format_type": "abridged"}, {"content_delivery_type": "PodcastParent"}, {"title": "Summary of Dracula"}, {"subtitle": "A Study Guide"},
    {"title": "Dracula, Carmilla: 2 Books Collection Set"}, {"content_type": "Performance"},
])
async def test_what_is_not_the_book(program, world, more):
    world.recordings = [recording("B000000001", "Dracula", "Bram Stoker") | more]
    assert await program.catalog.search("dracula") == []


async def test_names_as_people_write_them(program, world):
    world.recordings = [recording("B000000001", "Dracula", "Bram Stoker ., A. Smith - introduction"), recording("B000000002", "Carmilla", "Sheridan Le Fanu - editor")]
    assert [(await program.catalog.search(title))[0]["authors"] for title in ("dracula", "carmilla")] == [["Bram Stoker"], ["Sheridan Le Fanu"]]


async def test_one_catalogue_is_enough(program, world):
    world.recordings = [recording("B000000001", "Dracula", "Bram Stoker")]
    world.broken["openlibrary.org"] = httpx.ConnectError
    assert [book["title"] for book in await program.catalog.search("dracula")] == ["Dracula"]
    world.broken["api.audible.com"] = 404
    with pytest.raises(httpx.HTTPError):
        await program.catalog.search("emma")


async def test_books_nobody_recorded(program, world):
    world.works = [work("OL2W", "The Lair of the White Worm", "Bram Stoker", 1911)]
    (found,) = await program.catalog.search("lair of the white worm")
    assert not found["audiobook"] and found["id"] == "w:OL2W"
    assert (await program.catalog.book("w:OL2W"))["about"] == "From the library."


async def test_search_by_number(program, world):
    world.works = [work("OL1W", "Dracula", "Bram Stoker", 1897, isbn=["9780141439846"])]
    assert [book["title"] for book in await program.catalog.search("978-0-14-143984-6")] == ["Dracula"]


async def test_initials_without_points(program, world):
    asked = []
    program.catalog._recordings = lambda **query: asked.append(query["keywords"]) or _nothing()
    await program.catalog.search("hg wells time machine")
    assert asked[0] == "h. g. wells time machine"


async def _nothing():
    return []


async def test_a_series_in_reading_order(program, world):
    parts = [("B000000003", "The Warlord of Mars", "3"), ("B000000001", "A Princess of Mars", "1"), ("B000000002", "The Gods of Mars", "2")]
    world.recordings = [recording(asin, title, "Edgar Rice Burroughs", series=[{"asin": "B00SERIES1", "title": "Barsoom Series", "sequence": place}]) for asin, title, place in parts]
    world.recordings.append(recording("B00SERIES1", "Barsoom", "Edgar Rice Burroughs", content_type="Series", relationships=[
        {"asin": asin, "relationship_to_product": "child", "sequence": place, "sort": place} for asin, _, place in parts]))
    found = await program.catalog.series("B00SERIES1")
    assert [(book["number"], book["title"], book["series"]) for book in found] == [("1", "A Princess of Mars", "Barsoom"), ("2", "The Gods of Mars", "Barsoom"), ("3", "The Warlord of Mars", "Barsoom")]
    assert await program.catalog.series("../../etc") == []


async def test_an_author_with_the_announced_books_first(program, world):
    def rated(number):
        return {"rating": {"overall_distribution": {"average_rating": 4, "num_ratings": number}}}
    world.recordings = [recording("B000000001", "Little known", "Ann Lee", **rated(3)), recording("B000000002", "Famous", "Ann Lee", **rated(9000)),
                        recording("B000000003", "Announced", "Ann Lee", release_date="2099-01-01", **rated(0)), recording("B000000004", "Another", "Ann Leeson")]
    assert [book["title"] for book in await program.catalog.by_author("Ann Lee")] == ["Announced", "Famous", "Little known"]


async def test_unfinished_last_word_and_a_complete_match(program, world):
    world.recordings = [recording("B000000001", "Hail Mallow", "Iso Lee"), recording("B000000002", "Hail March", "Iso Lee"),
                        recording("B000000003", "The Earthworm", "Iso Lee")]

    async def candidates(**query):
        return [from_audible(item) for item in world.recordings]

    program.catalog._recordings = candidates
    assert [book["title"] for book in await program.catalog.search("hail ma")] == ["Hail Mallow", "Hail March"]
    assert [book["title"] for book in await program.catalog.search("hail m")] == ["Hail Mallow", "Hail March"]
    assert [book["title"] for book in await program.catalog.search("hail mallow")] == ["Hail Mallow"]
    assert [book["title"] for book in await program.catalog.search("ea")] == ["The Earthworm"]


async def test_one_extra_call_for_the_leading_ebook(program, world):
    world.works = [work(f"OL{index}W", title, "Ian Birch", 1995) for index, title in enumerate(["Night Pines", "Night Pines at Sea", "Night Pines Above"])]
    calls = []

    async def candidates(**query):
        calls.append(query)
        if "title" in query:
            return [from_audible(recording("B000000001", "Night Pines", "Ian Birch"))]
        return []

    program.catalog._recordings = candidates
    books = await program.catalog.search("Night Pines")
    assert len(calls) == 2 and books[0]["audiobook"] and len(books) == 3


async def test_the_library_and_remembered_searches_work_offline(program, world):
    library = [Owned("ebook", "test", "Cold Light", ("Ian Birch",))]
    (local,) = program.catalog.known("cold li", library)
    assert (await program.catalog.book(local["id"]))["title"] == "Cold Light"
    world.recordings = [recording("B000000001", "White Light", "Ian Birch")]
    (book,) = await program.catalog.search("White Light")
    world.calls.clear()
    assert {entry["title"] for entry in program.catalog.known("bir", library)} == {"Cold Light", "White Light"}
    assert program.catalog.cached("WHITE light") == [book]
    assert not world.calls


async def test_suggestions_use_one_batch_and_match_the_reader(program, world, monkeypatch):
    world.recordings = [recording(f"B{index:09d}", title, "Ian Birch", narrators=[{"name": reader}])
                        for index, (title, reader) in enumerate([("Blue Pines", "Aya Ross"), ("Blue Creek", "Aya Ross"), ("Red Oaks", "Aya Stone")])]
    rows = [{"__component_type": "AsinRow", "product_metadata": {"asin": item["asin"], "author_name": {"value": "Ian Birch"}}} for item in world.recordings]
    rows += [{"__component_type": "AsinRow", "product_metadata": {"asin": "B000000009", "number_of_children": 1, "author_name": {"value": "Ian Birch"}}},
             {"__component_type": "AsinRow", "product_metadata": {"asin": "B000000008"}},
             {"__component_type": "AuthorItemV2", "person_metadata": {"name": {"value": "Aya Rossiter"}}},
             {"__component_type": "CollectionRowItem", "title": {"value": "Aya Rose"}, "series_asin": "B000000007"}]
    calls = []

    async def audible(url, **query):
        calls.append(query)
        if url.endswith("/searchsuggestions"):
            return {"model": {"items": [{"model": row} for row in rows]}}
        assert set(query["asins"].split(",")) == {item["asin"] for item in world.recordings}
        return {"products": world.recordings}

    monkeypatch.setattr(program.catalog, "_json", audible)
    books, links = await program.catalog.quick("aya ro")
    assert [book["title"] for book in books] == ["Blue Pines", "Blue Creek"]
    assert {link["name"] for link in links} == {"Aya Ross", "Aya Rossiter", "Aya Rose"}
    assert not links_for("the pines", books)
    assert await program.catalog.quick("Aya Ro") == (books, links)
    assert len(calls) == 2

    async def none(**query):
        return []

    monkeypatch.setattr(program.catalog, "_recordings", none)
    assert await program.catalog.search("aya ro") == books


async def test_narrator_credits_and_release_order(program, monkeypatch):
    async def audible(**query):
        assert query["narrator"] == "Aya Ross" and query["products_sort_by"] == "-ReleaseDate"
        return {"products": [recording("B000000001", "Old", "Ian Birch", narrators=[{"name": "Aya Ross"}]),
                             recording("B000000002", "New", "Ian Birch", narrators=[{"name": "Aya Ross"}, {"name": "Li Fox"}], release_date="2099-10-20"),
                             recording("B000000003", "Other", "Ian Birch", narrators=[{"name": "Aya Rossiter"}])]}

    monkeypatch.setattr(program.catalog, "_audible", audible)
    assert [book["title"] for book in await program.catalog.by_narrator("Aya Ross")] == ["New", "Old"]


def test_the_better_known_recording_gives_its_name():
    def heard(asin, title, ratings, **more):
        return from_audible(recording(asin, title, "Tana French", rating={"overall_distribution": {"average_rating": 4, "num_ratings": ratings}}, **more))
    placed = {"series": [{"asin": "B00SERIES2", "title": "Cal Hooper", "sequence": "1"}]}
    (found,) = merge([heard("B000000001", "Searcher", 100), heard("B000000002", "The Searcher", 9000, subtitle="A Novel", **placed)], [])
    assert (found["asin"], found["title"], found["subtitle"], found["series"], found["series_id"], found["number"]) == ("B000000002", "The Searcher", "A Novel", "Cal Hooper", "B00SERIES2", "1")
    (found,) = merge([heard("B000000001", "Searcher", 100, **placed), heard("B000000002", "The Searcher", 9000)], [])
    assert (found["title"], found["series"], found["number"]) == ("The Searcher", "Cal Hooper", "1")          # the series stays when it names none


@pytest.mark.parametrize(("years", "expected"), [((1815, 1790), 1815), ((0, 1964), 0)])
def test_the_best_known_record_counts(years, expected):
    def entry(identity, year, **more):
        return {"id": identity, "asin": "", "work": "", "title": "Emma", "subtitle": "", "authors": ["Jane Austen"], "narrators": [], "series": "", "series_id": "", "number": "", "also": [], "released": "",
                "year": year, "minutes": 0, "lengths": [], "language": "en", "cover": "", "rating": 0, "ratings": 0, "about": "", "publisher": "", "audiobook": False} | more
    recording = entry("a:1", 2016, audiobook=True, lengths=[960])
    known, adapted = entry("w:1", years[0], work="OL1W", readers=1400, editions=2000), entry("w:2", years[1], work="OL2W", readers=1, editions=3, subtitle="Adapted for schools", cover="x")
    (found,) = merge([recording], [adapted, known])
    assert (found["id"], found["work"], found["year"], found["subtitle"], found["cover"]) == ("a:1", "OL1W", expected, "", "x")


def test_a_description_made_of_brackets_is_read_at_once():
    """Anybody can edit the descriptions of Open Library."""
    start = time.monotonic()
    _plain("<" * 100_000)
    assert time.monotonic() - start < 5


@pytest.mark.parametrize("suffixes", [(", Book 1", " (Volume 30)"), ("", "")])
async def test_numbered_siblings_stay_separate(program, world, ada, suffixes):
    world.recordings = [recording(f"B{number:09d}", "Copper Skies" + suffix, "Ada Grey", series=[] if suffix else [{"title": "Copper Skies", "sequence": str(number)}])
                        for number, suffix in zip((1, 30), suffixes, strict=True)]
    found = await program.catalog.search("Copper Skies")
    assert len(found) == 2
    for book in found:
        await program.desk.ask(ada, book, ["ebook"])
    assert program.store.value("SELECT count(*) FROM requests") == 2
