import pytest

from gleeman.releases import Preferences, Release, Wanted, judge, rank

MB = 1_000_000
WORLDS = Wanted("audiobook", "The War of the Worlds", ("H. G. Wells",), minutes=391)
PRINCESS = Wanted("ebook", "A Princess of Mars", ("Edgar Rice Burroughs",), "Barsoom", "1")
GODS = Wanted("ebook", "The Gods of Mars", ("Edgar Rice Burroughs",), "Barsoom", "2")
RETURN = Wanted("ebook", "The Return of Sherlock Holmes", ("Arthur Conan Doyle",), "Sherlock Holmes", "6")
OZ = Wanted("ebook", "Oz: The Emerald City", ("L. Frank Baum",), "Oz", "6")


def usenet(name, size=1, **more):
    return Release(name, int(size * MB), "usenet", "News", **more)


def torrent(name, size=1, seeders=10, **more):
    return Release(name, int(size * MB), "torrent", "Torrents", seeders, **more)


@pytest.mark.parametrize("wanted, name, size", [
    (WORLDS, "H.G.Wells-The.War.of.the.Worlds.Unabridged.M4B.64kbps-GRP", 190),
    (WORLDS, "Wells, H.G. - The War of the Worlds [Audiobook] MP3", 180),
    (WORLDS, "War of the Worlds by H. G. Wells (narrated by A. Reader) [m4b]", 180),
    (WORLDS, "[1/20] - \"The War of the Worlds - H G Wells.nzb\" yEnc (1/1)", 180),
    (PRINCESS, "Edgar Rice Burroughs - [Barsoom 01] - A Princess of Mars (retail) (epub)", 1),
    (PRINCESS, "Edgar Rice Burroughs - Barsoom 01 - A Princess of Mars.epub", 1),
    (PRINCESS, "A Princess of Mars (Barsoom #1) by Edgar Rice Burroughs EPUB", 1),
    (GODS, "Burroughs, Edgar Rice - Barsoom 02 - Gods of Mars.mobi", 1),
    (RETURN, "Arthur Conan Doyle - The Return of Sherlock Holmes (azw3)", 1),
    (OZ, "L. Frank Baum - The Emerald City of Oz.epub", 1),
    (Wanted("ebook", "Nineteen Eighty-Four", ("George Orwell",)), "George Orwell - 1984 (retail) (epub)", 1),
    (Wanted("ebook", "Emma", ("Jane Austen",)), "Jane Austen - Emma (epub)", 1),
])
def test_the_wanted_book(wanted, name, size):
    assert judge(usenet(name, size), wanted).reason == ""


@pytest.mark.parametrize("wanted, name, size, reason", [
    (Wanted("ebook", "iOS 6 Programming Cookbook", ("Ada Writer",)), "iOS 7 Programming Cookbook - Ada Writer (epub)", 1, "another title"),
    (Wanted("ebook", "The Outer Rim Archives Vol2", ("Ada Writer",)), "The Outer Rim Archives Vol3 - Ada Writer (epub)", 1, "another title"),
    (WORLDS, "H. G. Wells - The Time Machine (Unabridged) M4B", 190, "another title"),
    (WORLDS, "Jeff Wayne - The War of the Worlds MP3", 190, "by someone else: Jeff Wayne"),
    (WORLDS, "H. G. Wells - The War of the Worlds (BBC Radio Drama) MP3", 190, "a dramatization"),
    (WORLDS, "H. G. Wells - The War of the Worlds (Abridged) MP3", 190, "abridged"),
    (WORLDS, "H. G. Wells - The War of the Worlds Unabridged MP3", 40, "too small for 6 h 31 min"),
    (WORLDS, "H. G. Wells - The War of the Worlds (epub)", 1, "an ebook"),
    (WORLDS, "H. G. Wells - Der Krieg der Welten Hörbuch", 190, "another title"),
    (WORLDS, "H. G. Wells - The War of the Worlds GERMAN Audiobook MP3", 190, "another language"),
    (WORLDS, "The War of the Worlds 2005 1080p BluRay x264 H G Wells", 9000, "neither a book nor an audiobook"),
    (PRINCESS, "Edgar Rice Burroughs - [Barsoom 02] - The Gods of Mars (epub)", 1, "another title"),
    (PRINCESS, "Edgar Rice Burroughs - A Princess of Mars (unabridged) m4b", 300, "an audiobook"),
    (RETURN, "Arthur Conan Doyle - The Memoirs of Sherlock Holmes (epub)", 1, "another title"),
    (Wanted("ebook", "Emma", ("Jane Austen",)), "Alexander McCall Smith - Emma (epub)", 1, "by someone else: Alexander McCall Smith"),
    (Wanted("ebook", "Emma", ("Jane Austen",)), "Emma (epub)", 1, "the author is not named"),
    (Wanted("ebook", "Frankenstein", ("Mary Shelley",)), "Mary Shelley - Frankenstein and the Critics (epub)", 1, "another title: Frankenstein and the Critics"),
])
def test_other_things(wanted, name, size, reason):
    assert judge(usenet(name, size), wanted).reason == reason


def test_a_volume_number_in_the_name_must_be_the_right_one():
    assert judge(usenet("Edgar Rice Burroughs - Barsoom 03 (epub)"), Wanted("ebook", "Barsoom", ("Edgar Rice Burroughs",), "Barsoom", "1")).reason


@pytest.mark.parametrize("series, number", [("", ""), ("The Year's Best Science Fiction", "30"), ("Annual Stories", "")])
def test_ordinal_collection_needs_its_own_volume(series, number):
    title = "The Year's Best Science Fiction"
    wanted = Wanted("ebook", f"{title} - Thirtieth Annual Collection", ("Ada Writer",), series, number)
    for ending in ("30", "030 epub", "Vol. 30", "- 30th Annual Collection", "- Thirtieth Annual Collection"):
        assert judge(usenet(f"Ada Writer - {title} {ending} (epub)"), wanted).fits, ending
    for ending in ("01", "01 epub", "(Book 1)", "- 31st Annual Collection", "- First Annual Collection", "01 - Thirtieth Annual Collection", ""):
        assert not judge(usenet(f"Ada Writer - {title} {ending} (epub)"), wanted).fits, ending


def test_numbered_releases_must_agree_even_when_the_title_matches():
    wanted = Wanted("ebook", "The Outer Rim", ("Ada Writer",), "New Worlds", "02")
    for name in ("The Outer Rim 01 epub", "New Worlds 01 - The Outer Rim", "The Outer Rim (Book 01)", "[Vol. 1] - The Outer Rim"):
        assert not judge(usenet(f"Ada Writer - {name} (epub)"), wanted).fits, name
    assert judge(usenet("Ada Writer - New Worlds 02 - The Outer Rim (epub)"), wanted).fits


def test_collections_count_only_when_the_book_is_in_them():
    pack = "Edgar Rice Burroughs - Barsoom series books 1-5 (epub)"
    assert judge(usenet(pack, 6), GODS).collection
    assert judge(usenet(pack, 6), Wanted("ebook", "John Carter of Mars", ("Edgar Rice Burroughs",), "Barsoom", "11")).reason == "another title"
    single = usenet("Edgar Rice Burroughs - Barsoom 02 - The Gods of Mars (epub)")
    assert rank([usenet(pack, 6), single], GODS)[0].release == single


def test_the_file_format_says_more_than_the_category():
    book = "Jane Austen - Persuasion"
    wanted = Wanted("ebook", "Persuasion", ("Jane Austen",))
    assert judge(usenet(f"{book} epub", categories=(3030,)), wanted).fits
    assert judge(usenet(book, 300, categories=(7020,)), wanted).reason == "an audiobook"
    assert judge(usenet(f"{book} Audiobook", 2, categories=(3030,)), wanted).fits           # an advertisement in the name of a small file


def test_preferences():
    news, shared = usenet("H. G. Wells - The War of the Worlds MP3 64kbps", 190), torrent("H. G. Wells - The War of the Worlds M4B 128kbps", 370, 500)
    assert rank([shared, news], WORLDS)[0].release == news
    assert rank([shared, news], WORLDS, Preferences(prefer="torrent"))[0].release == rank([shared, news], WORLDS, Preferences(prefer="neither"))[0].release == shared
    doubtful = usenet("H. G. Wells - The War of the Worlds Collection MP3 32kbps", 94)
    assert rank([shared, doubtful], WORLDS)[0].release == shared
    drama = usenet("H. G. Wells - The War of the Worlds (Full Cast) MP3", 190)
    assert judge(drama, WORLDS, Preferences(dramatized=True)).fits
    pdf, mobi = usenet("Jane Austen - Emma (pdf)"), usenet("Jane Austen - Emma (mobi)")
    assert rank([pdf, mobi], Wanted("ebook", "Emma", ("Jane Austen",)))[0].release == mobi


def test_torrents_without_sources_come_last():
    names = "H. G. Wells - The War of the Worlds MP3 64kbps"
    dead, unknown, alive = torrent(names, 190, 0), torrent(names, 191, None), torrent(names, 192, 30)
    assert [verdict.release for verdict in rank([dead, unknown, alive], WORLDS)] == [alive, unknown, dead]


def test_the_size_gives_the_bit_rate():
    verdict = judge(usenet("H. G. Wells - The War of the Worlds MP3", 188), WORLDS)
    assert verdict.kbps == 64
    small = judge(usenet("H. G. Wells - The War of the Worlds MP3 32kbps", 94), WORLDS)
    assert small.fits and small.score < verdict.score
