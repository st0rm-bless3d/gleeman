import os
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import media
import pytest

from gleeman import importer
from gleeman.checks import Contents, read_epub
from gleeman.importer import clean, corrected_epub, package, place, store_audiobook, store_ebook

GODS = {"title": "The Gods of Mars", "authors": ["Edgar Rice Burroughs"], "narrators": ["A. Reader"], "series": "Barsoom", "number": "2", "year": 1918, "asin": "B000000002",
        "about": "Mars & more", "publisher": "", "language": "en"}
DC = "{http://purl.org/dc/elements/1.1/}"


@pytest.mark.parametrize("text, name", [
    ("Frankenstein: Or, the Modern Prometheus", "Frankenstein - Or, the Modern Prometheus"), ("What? A/B <Test>", "What AB Test"), ("..", ""), ("Dr. No.", "Dr. No"),
    ("ä" * 200, "ä" * 90),
])
def test_clean(text, name):
    assert clean(text) == name


@pytest.mark.parametrize("template, expected", [
    ("{author}/{title}", "Edgar Rice Burroughs/The Gods of Mars"),
    ("{author}/{series}/{number} - {title} ({year})", "Edgar Rice Burroughs/Barsoom/2 - The Gods of Mars (1918)"),
    ("{author}/{title} [{unknown}]", "Edgar Rice Burroughs/The Gods of Mars"),
    ("../../{title}", "The Gods of Mars"),
])
def test_place(template, expected):
    assert place(template, GODS) == Path(expected)


def test_a_book_without_a_series_leaves_no_gap():
    assert place("{author}/{series}/{number} - {title}", GODS | {"series": "", "number": ""}) == Path("Edgar Rice Burroughs/The Gods of Mars")
    assert place("{author}/{title}", GODS | {"title": "???"}) == Path("Edgar Rice Burroughs/Untitled")
    assert place("{author}/{title}", GODS | {"authors": ["../../etc"]}).parts == ("....etc", "The Gods of Mars")


def test_a_torrent_goes_on_sharing_its_files(tmp_path):
    files = [media.mp3(tmp_path / "download" / f"{number}.mp3", 100) for number in (1, 2)]
    library = tmp_path / "library"
    library.mkdir()
    folder = store_audiobook(Contents(files, "mp3"), library, "{author}/{title}", GODS, cover=b"picture")
    assert sorted(path.name for path in folder.iterdir()) == ["1.mp3", "2.mp3", "cover.jpg", "metadata.opf"]
    assert os.path.samefile(files[0], folder / "1.mp3")             # no second copy on the disk
    assert [path.name for path in library.iterdir()] == ["Edgar Rice Burroughs"]


def test_the_name_of_a_single_file(tmp_path):
    file = media.m4b(tmp_path / "download" / "x-gods-mars.m4b", 500)
    library = tmp_path / "library"
    library.mkdir()
    folder = store_audiobook(Contents([file], "m4b"), library, "{author}/{title}", GODS)
    assert (folder / "The Gods of Mars.m4b").is_file() and file.exists()


def test_another_file_system(tmp_path, monkeypatch):
    """A hard link does not work there, so the file is copied."""
    def refuse(*_):
        raise OSError(18, "Invalid cross-device link")
    monkeypatch.setattr(importer.os, "link", refuse)
    file = media.mp3(tmp_path / "download" / "1.mp3", 100)
    library = tmp_path / "library"
    library.mkdir()
    folder = store_audiobook(Contents([file], "mp3"), library, "{title}", GODS)
    assert file.read_bytes() == (folder / "The Gods of Mars.mp3").read_bytes()
    assert len(list(folder.iterdir())) == 2


def test_parts_with_the_same_name(tmp_path):
    files = [media.mp3(tmp_path / "CD1" / "01.mp3", 10), media.mp3(tmp_path / "CD2" / "01.mp3", 20)]
    folder = store_audiobook(Contents(files, "mp3"), tmp_path, "{title}", GODS)
    assert sorted(path.name for path in folder.glob("*.mp3")) == ["001 01.mp3", "002 01.mp3"]
    files = [media.mp3(tmp_path / "CD" / name, 10) for name in ("Who.mp3", "Who?.mp3")]
    folder = store_audiobook(Contents(files, "mp3"), tmp_path, "{title}", GODS)
    assert folder.name == "The Gods of Mars (2)" and sorted(path.name for path in folder.glob("*.mp3")) == ["001 Who.mp3", "002 Who.mp3"]


def test_nothing_remains_of_a_failed_attempt(tmp_path, monkeypatch):
    file = media.mp3(tmp_path / "download" / "1.mp3", 100)
    library = tmp_path / "library"
    library.mkdir()

    def full(*_):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(importer, "package", full)
    with pytest.raises(OSError, match="No space"):
        store_audiobook(Contents([file], "mp3"), library, "{author}/{title}", GODS)
    assert file.exists() and not [path for path in library.iterdir() if path.name.startswith(".")]


def test_the_details_for_the_library():
    details = ET.fromstring(package(GODS))
    said = [(entry.tag.replace(DC, ""), entry.text) for entry in details.iter() if entry.tag.startswith(DC)]
    assert ("title", "The Gods of Mars") in said and ("creator", "Edgar Rice Burroughs") in said and ("description", "Mars & more") in said
    assert {entry.get("name"): entry.get("content") for entry in details.iter() if entry.get("name")} == {"calibre:series": "Barsoom", "calibre:series_index": "2"}


# The details inside an EPUB

def test_wrong_details_are_corrected(tmp_path):
    old = media.epub(tmp_path / "old.epub", "", "", details='<dc:title id="t">scan_0142</dc:title><meta refines="#t" property="title-type">main</meta><dc:creator>Scanner</dc:creator><dc:language>en</dc:language>')
    assert corrected_epub(old, tmp_path / "new.epub", GODS)
    title, authors, _ = read_epub(tmp_path / "new.epub")
    assert (title, authors) == ("The Gods of Mars", ["Edgar Rice Burroughs"])
    with zipfile.ZipFile(old) as before, zipfile.ZipFile(tmp_path / "new.epub") as after:
        assert after.infolist()[0].filename == "mimetype" and after.infolist()[0].compress_type == zipfile.ZIP_STORED
        assert sorted(after.namelist()) == sorted(before.namelist())
        assert all(after.read(name) == before.read(name) for name in before.namelist() if not name.endswith(".opf"))
        details = after.read("OEBPS/content.opf").decode()
    assert "scan_0142" not in details and "title-type" not in details and 'content="Barsoom"' in details and "<dc:language>en</dc:language>" in details


def test_right_details_stay(tmp_path):
    old = media.epub(tmp_path / "old.epub", "Gods of Mars", "Burroughs, Edgar Rice")
    assert not corrected_epub(old, tmp_path / "new.epub", GODS | {"series": ""})
    assert corrected_epub(old, tmp_path / "new.epub", GODS)             # only the series is added
    assert read_epub(tmp_path / "new.epub")[:2] == ("Gods of Mars", ["Burroughs, Edgar Rice"])


def test_details_made_to_stall_the_writer(tmp_path):
    many = "".join(f'<dc:creator id="c{number}">x</dc:creator><meta refines="#c{number}" property="role">aut</meta>' for number in range(5000))
    old = media.epub(tmp_path / "old.epub", "", "", details=many + "<dc:creator/>" * 20_000)
    start = time.monotonic()
    assert corrected_epub(old, tmp_path / "new.epub", GODS)
    assert time.monotonic() - start < 5
    assert read_epub(tmp_path / "new.epub")[:2] == ("The Gods of Mars", ["Edgar Rice Burroughs"])


def test_an_ebook_in_the_library(tmp_path):
    file = media.epub(tmp_path / "download" / "x.epub", "The Gods of Mars", "Edgar Rice Burroughs")
    library = tmp_path / "library"
    target = store_ebook(Contents([file], "epub"), library, "{author}/{title}", GODS)
    assert target == library / "Edgar Rice Burroughs" / "The Gods of Mars" / "The Gods of Mars - Edgar Rice Burroughs.epub"
    again = store_ebook(Contents([file], "epub"), library, "{author}/{title}", GODS)
    assert again.name == "The Gods of Mars - Edgar Rice Burroughs (2).epub"
    assert store_ebook(Contents([file], "epub"), library, "", GODS).parent == library           # the folder that Calibre-Web Automated empties
    assert not list(library.rglob("*.part"))


def test_an_unusual_epub_goes_in_as_it_is(tmp_path):
    file = tmp_path / "x.epub"
    file.write_bytes(b"unusual")
    assert store_ebook(Contents([file], "epub"), tmp_path / "library", "", GODS).read_bytes() == b"unusual"


def test_a_template_that_says_nothing(tmp_path):
    """No series, so the folder would be the library itself."""
    file = media.mp3(tmp_path / "download" / "1.mp3", 100)
    library = tmp_path / "library"
    media.mp3(library / "other" / "2.mp3", 100)
    for template in ("{narrator}", ""):
        folder = store_audiobook(Contents([file], "mp3"), library, template, GODS | {"narrators": []})
        assert folder.parent == library and folder.name.startswith("The Gods of Mars")


def test_what_a_stop_left_behind(tmp_path):
    old, new, book = tmp_path / ".gleeman-1", tmp_path / ".gleeman-2", tmp_path / "Emma"
    for folder in (old, new, book):
        folder.mkdir()
    os.utime(old, (1, 1))
    os.utime(book, (1, 1))
    importer.tidy(tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == [".gleeman-2", "Emma"]


def test_filing_stays_in_the_library(tmp_path):
    library, outside = tmp_path / "library", tmp_path / "elsewhere"
    library.mkdir()
    outside.mkdir()
    (library / GODS["authors"][0]).symlink_to(outside, target_is_directory=True)
    source = media.mp3(tmp_path / "download.mp3", 100)
    with pytest.raises(OSError):
        store_audiobook(Contents([source], "mp3"), library, "{author}/{title}", GODS)
    assert not list(outside.iterdir())
