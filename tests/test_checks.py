import time
import zipfile

import media
import pytest

from gleeman.checks import Refused, audiobook, ebook, guess_language, natural, read_epub
from gleeman.releases import Wanted

WORLDS = Wanted("audiobook", "The War of the Worlds", ("H. G. Wells",), minutes=391)
EMMA = Wanted("ebook", "Emma", ("Jane Austen",))


# Audiobooks

def test_one_file(tmp_path):
    media.m4b(tmp_path / "wotw.m4b", 393)
    found = audiobook(tmp_path, WORLDS)
    assert [path.name for path in found.files] == ["wotw.m4b"] and found.format == "m4b" and round(found.minutes) == 393


def test_the_parts_in_their_order(tmp_path):
    for number in range(1, 13):
        media.mp3(tmp_path / f"CD {1 + number // 7}" / f"Part {number}.mp3", 391 / 12)
    assert [path.stem for path in audiobook(tmp_path, WORLDS).files] == [f"Part {number}" for number in range(1, 13)]


@pytest.mark.parametrize("minutes, reason", [(97, "it lasts 1.6 hours and the book 6.5 hours"), (1200, "it lasts 20.0 hours, much longer than the book with 6.5 hours")])
def test_the_wrong_length(tmp_path, minutes, reason):
    media.mp3(tmp_path / "book.mp3", minutes)
    with pytest.raises(Refused, match=reason):
        audiobook(tmp_path, WORLDS)


@pytest.mark.parametrize("minutes, reason", [(97, "it lasts 1.6 hours and the book 6.5 hours"), (1200, "much longer than the book with 6.5 hours")])
def test_the_refusal_names_the_length_of_the_book(tmp_path, minutes, reason):
    """Not that of another edition, even when that one is nearer."""
    media.mp3(tmp_path / "book.mp3", minutes)
    with pytest.raises(Refused, match=reason):
        audiobook(tmp_path, WORLDS, [180, 391, 900])


def test_every_published_recording_counts(tmp_path):
    media.mp3(tmp_path / "book.mp3", 423)
    with pytest.raises(Refused):
        audiobook(tmp_path, WORLDS, [360])
    assert audiobook(tmp_path, WORLDS, [360, 420]).files


def test_the_right_book_of_a_collection(tmp_path):
    media.m4b(tmp_path / "1 The Time Machine" / "time.m4b", 209)
    media.m4b(tmp_path / "2 The War of the Worlds" / "worlds.m4b", 391)
    media.m4b(tmp_path / "3 The Invisible Man" / "invisible.m4b", 380)              # nearly as long
    assert [path.name for path in audiobook(tmp_path, WORLDS).files] == ["worlds.m4b"]


def test_a_file_for_each_book_in_one_folder(tmp_path):
    media.mp3(tmp_path / "Wells - The Time Machine.mp3", 209)
    media.mp3(tmp_path / "Wells - The War of the Worlds.mp3", 391)
    assert [path.name for path in audiobook(tmp_path, WORLDS).files] == ["Wells - The War of the Worlds.mp3"]


def test_the_same_book_in_two_formats(tmp_path):
    media.mp3(tmp_path / "mp3" / "The War of the Worlds.mp3", 391)
    media.m4b(tmp_path / "m4b" / "The War of the Worlds.m4b", 391)
    assert audiobook(tmp_path, WORLDS).format == "m4b"


def test_what_is_no_audiobook(tmp_path):
    with pytest.raises(Refused, match="not where the download program says"):
        audiobook(tmp_path / "nowhere", WORLDS)
    (tmp_path / "read.nfo").write_text("x")
    with pytest.raises(Refused, match="no sound file"):
        audiobook(tmp_path, WORLDS)
    (tmp_path / "book.rar").write_bytes(b"x")
    with pytest.raises(Refused, match="still packed"):
        audiobook(tmp_path, WORLDS)
    (tmp_path / "book.mp3").write_bytes(b"no sound" * 100)
    with pytest.raises(Refused, match="damaged"):
        audiobook(tmp_path, WORLDS)


def test_a_radio_play(tmp_path):
    media.mp3(tmp_path / "The War of the Worlds (BBC Radio Drama).mp3", 391)
    with pytest.raises(Refused, match="dramatization"):
        audiobook(tmp_path, WORLDS)


def test_links_are_ignored(tmp_path):
    secret = media.mp3(tmp_path / "outside" / "secret.mp3", 391)
    place = tmp_path / "download"
    place.mkdir()
    (place / "book.mp3").symlink_to(secret)
    with pytest.raises(Refused, match="no sound file"):
        audiobook(place, WORLDS)


def test_natural_order():
    assert sorted(["Part 10", "Prologue", "part 2", "Part 1"], key=natural) == ["Part 1", "part 2", "Part 10", "Prologue"]


# Ebooks

def test_an_epub(tmp_path):
    media.epub(tmp_path / "x.epub", "Emma", "Jane Austen")
    assert ebook(tmp_path, EMMA).format == "epub"


def test_the_best_format(tmp_path):
    media.epub(tmp_path / "Emma.epub", "Emma", "Jane Austen")
    media.mobi(tmp_path / "Emma.mobi", "Emma", "Jane Austen")
    (tmp_path / "Emma.pdf").write_bytes(b"%PDF-1.4" + bytes(9000))
    assert ebook(tmp_path, EMMA).files[0].name == "Emma.epub"
    (tmp_path / "Emma.epub").write_bytes(b"damaged" * 2000)
    assert ebook(tmp_path, EMMA).files[0].name == "Emma.mobi"


def test_only_a_pdf(tmp_path):
    (tmp_path / "Emma.pdf").write_bytes(b"%PDF-1.4" + bytes(9000))
    with pytest.raises(Refused, match="only a PDF"):
        ebook(tmp_path, EMMA)
    assert ebook(tmp_path, EMMA, pdf=True).format == "pdf"


def test_careless_details_inside(tmp_path):
    media.epub(tmp_path / "x.epub", "Unknown", "Unknown")
    assert ebook(tmp_path, EMMA)
    media.epub(tmp_path / "x.epub", "austen_final2", "Scanner", "Emma, by Jane Austen. " + media.prose())
    assert ebook(tmp_path, EMMA)


@pytest.mark.parametrize("make, reason", [
    (lambda path: media.epub(path, "Persuasion", "Somebody Else"), 'it is "Persuasion" by Somebody Else'),
    (lambda path: media.epub(path, "Emma", "Jane Austen", media.prose(media.GERMAN)), "another language"),
    (lambda path: media.epub(path, "Emma", "Jane Austen", more={"META-INF/rights.xml": "<x/>"}), "locked with DRM"),
    (lambda path: media.epub(path, "Emma", "Jane Austen", more={"META-INF/encryption.xml": '<x a="http://ns.adobe.com/adept"/>'}), "locked with DRM"),
    (lambda path: media.epub(path, "Emma", "Jane Austen", details='<!ENTITY a "b">'), "damaged"),
    (lambda path: path.write_bytes(b"x" * 5000), "damaged"),
    (lambda path: path.write_bytes(b""), "almost empty"),
])
def test_ebooks_to_refuse(tmp_path, make, reason):
    make(tmp_path / "Emma.epub")
    with pytest.raises(Refused, match=reason):
        ebook(tmp_path, EMMA)


def test_fonts_may_be_encrypted(tmp_path):
    media.epub(tmp_path / "x.epub", "Emma", "Jane Austen", more={"META-INF/encryption.xml": '<x Algorithm="http://www.idpf.org/2008/embedding"/>'})
    assert ebook(tmp_path, EMMA)


def test_an_epub_that_would_fill_the_memory(tmp_path):
    details = "<dc:title>Emma</dc:title><dc:creator>Jane Austen</dc:creator>" + " " * 6_000_000
    with pytest.raises(Refused, match="damaged"):
        read_epub(media.epub(tmp_path / "x.epub", "Emma", "Jane Austen", details=details))


def test_a_cut_off_epub(tmp_path):
    whole = media.epub(tmp_path / "x.epub", "Emma", "Jane Austen")
    whole.write_bytes(whole.read_bytes()[:-3000])
    with pytest.raises(Refused, match="damaged"):
        ebook(tmp_path, EMMA)


def test_a_chapter_is_missing(tmp_path):
    whole = media.epub(tmp_path / "whole.epub", "Emma", "Jane Austen")
    with zipfile.ZipFile(whole) as old, zipfile.ZipFile(tmp_path / "Emma.epub", "w") as new:
        for name in old.namelist():
            if not name.endswith(".xhtml"):
                new.writestr(name, old.read(name))
    whole.unlink()
    with pytest.raises(Refused, match="damaged"):
        ebook(tmp_path, EMMA)


def test_a_chapter_made_to_stall_the_reader(tmp_path):
    """Finding tags must cost the same for every character. Python does nothing else meanwhile, so one file would stop the whole program."""
    media.epub(tmp_path / "x.epub", "Emma", "Jane Austen", more={"OEBPS/one part.xhtml": "<style " * 8000 + "<" * 60_000})
    start = time.monotonic()
    assert ebook(tmp_path, EMMA)
    assert time.monotonic() - start < 5


def test_only_the_start_of_a_huge_chapter_is_read(tmp_path):
    book = media.epub(tmp_path / "x.epub", "Emma", "Jane Austen", text="word " * 2_000_000)
    assert len(read_epub(book)[2]) < 6_000_000


def test_mobi(tmp_path):
    media.mobi(tmp_path / "x.mobi", "Emma", "Jane Austen")
    assert ebook(tmp_path, EMMA).format == "mobi"
    media.mobi(tmp_path / "x.mobi", "Emma", "Jane Austen", locked=True)
    with pytest.raises(Refused, match="DRM"):
        ebook(tmp_path, EMMA)
    data = bytearray(media.mobi(tmp_path / "x.mobi", "Emma", "Jane Austen").read_bytes())
    data[86:90] = (900_000).to_bytes(4, "big")          # its last part should begin here
    (tmp_path / "x.mobi").write_bytes(data)
    with pytest.raises(Refused, match="cut off"):
        ebook(tmp_path, EMMA)


def test_the_right_book_of_a_pack(tmp_path):
    media.epub(tmp_path / "Jane Austen - Persuasion.epub", "Persuasion", "Jane Austen")
    media.epub(tmp_path / "Jane Austen - Emma.epub", "Emma", "Jane Austen")
    assert ebook(tmp_path, EMMA).files[0].name == "Jane Austen - Emma.epub"
    (tmp_path / "Jane Austen - Emma.epub").rename(tmp_path / "Jane Austen - Sanditon.epub")
    with pytest.raises(Refused, match="not in this collection"):
        ebook(tmp_path, EMMA)


def test_languages():
    assert guess_language(media.prose(count=400)) == "en"
    assert guess_language(media.prose(media.GERMAN, 400)) == "de"
    assert guess_language("too short") == ""


def test_a_link_is_not_a_download(tmp_path):
    source = media.epub(tmp_path / "original.epub", "Emma", "Jane Austen")
    link = tmp_path / "download.epub"
    link.symlink_to(source)
    with pytest.raises(Refused):
        ebook(link, EMMA)


def test_epub_metadata_cannot_declare_entities(tmp_path):
    root = '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
    data = " " * 5100 + '<!DOCTYPE container [<!ENTITY label "sample">]>' + root
    book = media.epub(tmp_path / "copy.epub", "Emma", "Jane Austen", more={"META-INF/container.xml": data})
    with pytest.raises(Refused):
        read_epub(book)


def test_epub_skips_ambiguous_archive_names(tmp_path):
    book = media.epub(tmp_path / "copy.epub", "Emma", "Jane Austen", more={"../other": "test"})
    with pytest.raises(Refused):
        read_epub(book)


def test_mobi_only_reads_the_metadata_record(tmp_path, monkeypatch):
    book = media.mobi(tmp_path / "test.mobi", "Emma", "Jane Austen")

    def whole_file(_):
        pytest.fail("read the entire book")

    monkeypatch.setattr(type(book), "read_bytes", whole_file)
    assert ebook(book, EMMA).format == "mobi"


def test_another_volume_is_not_relabelled(tmp_path):
    book = media.epub(tmp_path / "volume.epub", "Copper Skies, Book 1", "Ada Grey")
    with pytest.raises(Refused, match="different volume"):
        ebook(book, Wanted("ebook", "Copper Skies 30", ("Ada Grey",)))
