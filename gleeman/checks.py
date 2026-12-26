"""Look into downloaded files: is this the wanted book, complete and readable?"""

from __future__ import annotations

import logging
import os
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import mutagen

from gleeman.releases import AUDIO, DRAMATIZED, NOISE, SMALL, Wanted, _Reader, different_volume
from gleeman.words import full_title, last_name, main_title, same_person, words

log = logging.getLogger("gleeman.checks")
SOUND = {".m4b", ".m4a", ".mp3", ".opus", ".ogg", ".flac", ".aac", ".wma"}
TEXT = {".epub": 9, ".kepub": 9, ".azw3": 7, ".kfx": 6, ".mobi": 5, ".azw": 5, ".fb2": 3, ".pdf": 2}
PACKED = {".rar", ".7z", ".zip", ".r00", ".001"}
DC = ".//{http://purl.org/dc/elements/1.1/}"
COMMON = {
    "en": "the and that was with his her you for not had but they she have from this were what there",
    "de": "der die und das nicht ich sie ist mit war auf den ein eine sich dem es hatte wie auch",
    "fr": "les des est que une dans pas pour elle vous qui avec plus son mais était nous sur ses cette",
    "es": "que los las una por con para había pero como más estaba sus del ella era todo cuando muy sin",
    "it": "che non una per con era sono della più anche come aveva alla gli nel suo questo perché dei quando",
    "nl": "het een van dat niet zijn voor maar met haar hij was ook aan naar had werd bij nog wat",
    "pt": "que não uma com para ele ela mais como mas você seu sua estava isso muito quando dos tinha foi",
    "sv": "och att det som han hon inte med var för jag den hade till sig honom ett men från henne",
    "da": "og det at han hun ikke som med var for jeg den til havde sig men der af ham blev",
    "no": "og det at han hun ikke som med var for jeg den til hadde seg men der av ham ble",
    "pl": "nie się jest na że do było jak ale tak jego był tym czy jej już przez może tylko sobie",
}
WORD_SETS = {code: frozenset(text.split()) for code, text in COMMON.items()}


class Refused(Exception):
    """These files are not the wanted book. The text says why."""


@dataclass
class Contents:
    files: list[Path]
    format: str = ""
    minutes: float = 0


def _files(place: Path) -> list[Path]:
    """The files of a download. Raises OSError when a part of it may not be read, which says nothing about the release."""
    if place.is_symlink():
        raise Refused("the download is a symbolic link")
    if place.is_file():
        found = [place]
    elif place.is_dir():
        # Path.rglob passes over a folder that it may not enter.
        every = (Path(folder, name) for folder, _, names in os.walk(place, onerror=_stop) for name in names)
        found = sorted((path for path in every if path.is_file() and not path.is_symlink() and not path.name.startswith("._")), key=lambda path: natural(str(path)))
    else:
        raise Refused("the download is not where the download program says")
    for path in found:
        if path.suffix.lower() in SOUND or path.suffix.lower() in TEXT:
            path.open("rb").close()
    return found


def _stop(error: OSError) -> None:
    raise error


def natural(text: str) -> list[tuple[int, int, str]]:
    """Sort "Part 2" before "Part 10"."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.lower()) for part in re.split(r"(\d+)", text) if part]


def _length(path: Path) -> float:
    try:
        sound = mutagen.File(path)
        return float(sound.info.length) if sound is not None and sound.info else 0.0
    except Exception as error:      # mutagen raises many kinds of errors for damaged files
        log.info("%s cannot be read: %s", path.name, type(error).__name__)
        return 0.0


def _near(minutes: float, lengths: Iterable[int]) -> bool:
    return any(0.9 <= minutes / length <= 1.12 for length in lengths if length)


def _span(seconds: float) -> str:
    return f"{seconds / 3600:.1f} hours" if seconds >= 3600 else f"{seconds / 60:.0f} minutes"


def audiobook(place: Path, wanted: Wanted, lengths: Iterable[int] = ()) -> Contents:
    """The sound files that make up the wanted recording. A collection may hold more than one book."""
    lengths = [length for length in lengths if length]
    if wanted.chosen or not lengths:
        lengths = [wanted.minutes] if wanted.minutes else []
    every = _files(place)
    sound = [path for path in every if path.suffix.lower() in SOUND]
    if not sound:
        packed = any(path.suffix.lower() in PACKED for path in every)
        raise Refused("the files are still packed" if packed else "there is no sound file in it")
    if wanted.other_narrators:
        sound = [path for path in sound if wanted.voice(str(path.relative_to(place.parent))) >= 0]
        if not sound:
            raise Refused("another narrator")
    groups: dict[tuple[Path, str], list[Path]] = {}
    for path in sound:
        folder = path.parent
        # "CD 1" and "CD 2" are parts of one book.
        while folder != place and re.fullmatch(r"(?:cd|disc|disk|part|side|teil)?[\s_-]*\d{1,2}", folder.name, re.I):
            folder = folder.parent
        groups.setdefault((folder, path.suffix.lower()), []).append(path)
    measured = {key: (files, sum(_length(path) for path in files) / 60) for key, files in groups.items()}
    whole = [(files, minutes) for files, minutes in measured.values() if minutes > 0]
    if not whole:
        raise Refused("the sound files are damaged")
    if lengths:
        fitting = [(files, minutes) for files, minutes in whole if _near(minutes, lengths)]
        if not fitting:         # the parts lie in folders with names of their own
            for suffix in {path.suffix.lower() for path in sound}:
                together = [group for (_, kind), group in measured.items() if kind == suffix]
                if len(together) > 1 and _near(total := sum(minutes for _, minutes in together), lengths):
                    fitting.append((sorted((path for files, _ in together for path in files), key=lambda path: natural(str(path))), total))
        if not fitting:         # one file for each book of a series, side by side in one folder
            fitting = [([path], minutes) for path in sound for minutes in (_length(path) / 60,) if _near(minutes, lengths) and _names(path.stem, wanted)]
        if not fitting:
            files, minutes = max(whole, key=lambda group: group[1])
            target = wanted.minutes or min(lengths, key=lambda length: abs(length - minutes))
            if minutes < target:
                raise Refused(f"it lasts {_span(minutes * 60)} and the book {_span(target * 60)}")
            raise Refused(f"it lasts {_span(minutes * 60)}, much longer than the book with {_span(target * 60)}")
        fitting.sort(key=lambda group: (_names(str(group[0][0].relative_to(place.parent)), wanted), group[0][0].suffix.lower() == ".m4b", -len(group[0])), reverse=True)
        files, minutes = fitting[0]
    else:
        named = [group for group in whole if len(whole) > 1 and _names(str(group[0][0].relative_to(place)), wanted)]
        files, minutes = max(named or whole, key=lambda group: (group[1], group[0][0].suffix.lower() == ".m4b"))
        if minutes < 20:
            raise Refused(f"it lasts only {_span(minutes * 60)}")
    if not wanted.dramatized and DRAMATIZED.search(" ".join(path.name for path in files[:3])) and not DRAMATIZED.search(wanted.title):
        raise Refused("it is a dramatization")
    return Contents(files, files[0].suffix.lower().lstrip("."), minutes)


def _names(text: str, wanted: Wanted) -> bool:
    """Whether a path contains the title."""
    title = " ".join(words(main_title(full_title(wanted.title))))
    return title in " ".join(words(text.replace("/", " ")))


def ebook(place: Path, wanted: Wanted, pdf: bool = False) -> Contents:
    """The best readable file of the wanted book."""
    every = _files(place)
    texts = [path for path in every if path.suffix.lower() in TEXT and (pdf or path.suffix.lower() != ".pdf")]
    if not texts:
        if any(path.suffix.lower() in PACKED for path in every):
            raise Refused("the files are still packed")
        raise Refused("there is only a PDF in it" if any(path.suffix.lower() == ".pdf" for path in every) else "there is no ebook in it")
    if len({path.stem.lower() for path in texts}) > 1:      # a pack of several books
        reader = _Reader(wanted)
        texts = [path for path in texts if reader.title_in(re.split(r"\s+-\s+|[()\[\]]", path.stem))[0] == "exact"]
        if not texts:
            raise Refused("the wanted book is not in this collection")
    reasons = []
    for path in sorted(texts, key=lambda path: (TEXT[path.suffix.lower()], path.stat().st_size), reverse=True):
        try:
            _read(path, wanted)
            return Contents([path], path.suffix.lower().lstrip("."))
        except Refused as error:
            reasons.append(str(error))
        except Exception as error:      # a damaged file may fail in any way
            log.info("%s cannot be read: %s", path.name, type(error).__name__)
            reasons.append("the file is damaged")
    raise Refused(reasons[0])


def _read(path: Path, wanted: Wanted) -> None:
    kind = path.suffix.lower()
    if path.stat().st_size < 3000:
        raise Refused("the file is almost empty")
    if kind in (".epub", ".kepub"):
        title, authors, text = read_epub(path)
    elif kind in (".mobi", ".azw", ".azw3"):
        title, authors, text = read_mobi(path)
    else:
        if kind == ".pdf":
            with path.open("rb") as file:
                if not file.read(1024).lstrip().startswith(b"%PDF-"):
                    raise Refused("the file is damaged")
        return
    language = guess_language(text)
    if language and language != wanted.language and wanted.language in WORD_SETS:
        raise Refused("it is in another language")
    if title and different_volume(title, wanted):
        raise Refused("it is a different volume")
    if title and authors and wanted.authors and not _agrees(title, authors, text, wanted):
        raise Refused(f"it is \"{title[:60]}\" by {authors[0][:40]}")


def _agrees(title: str, authors: list[str], text: str, wanted: Wanted) -> bool:
    """Whether a file calls itself the wanted book. Careless makers leave "Unknown" in the details, so the first pages count too."""
    ours = set(words(main_title(full_title(wanted.title)))) - NOISE - SMALL
    if ours & set(words(title)) or any(same_person(one, other) for one in wanted.authors for other in authors):
        return True
    if set(words(title)) <= AUDIO | NOISE | {"unknown", "untitled", "title", "microsoft", "word"}:
        return True
    pages = " ".join(words(text[:20_000]))
    return any(last_name(author) in pages for author in wanted.authors) and " ".join(words(main_title(full_title(wanted.title)))) in pages


def read_epub(path: Path) -> tuple[str, list[str], str]:
    """Title, authors and some text. Raises Refused when the file is damaged or locked."""
    with zipfile.ZipFile(path) as book:
        if sum(entry.file_size for entry in book.infolist()) > 2_000_000_000:
            raise Refused("the file is far too large when unpacked")
        names = set(book.namelist())
        if len(names) != len(book.infolist()) or any(name.startswith("/") or ".." in name.split("/") or "\\" in name for name in names):
            raise Refused("the archive has ambiguous paths")
        if "META-INF/encryption.xml" in names and re.search(rb"adept|kindle|fairplay|lcp", _small(book, "META-INF/encryption.xml"), re.I) or "META-INF/rights.xml" in names or "META-INF/sinf.xml" in names:
            raise Refused("the file is locked with DRM")
        place, data = epub_package(book)
        package = _xml(data)
        if book.testzip():
            raise Refused("the file is damaged")
        title, *_ = [_said(entry) for entry in package.iterfind(DC + "title")] or [""]
        authors = [_said(entry) for entry in package.iterfind(DC + "creator")]
        items = {item.get("id"): item.get("href", "") for item in package.iterfind(".//{*}manifest/{*}item")}
        spine = [items.get(entry.get("idref"), "") for entry in package.iterfind(".//{*}spine/{*}itemref")]
        text = ""
        found = 0
        for href in spine:
            name = _inside(place, href)
            if name not in names:
                continue
            found += 1
            if len(text) < 200_000:
                # No "<" inside a tag, and a block that never closes runs to the end: so each character is looked at once, and no file
                # can keep the program busy. A chapter of many megabytes is not read to its end.
                page = book.open(name).read(5_000_000).decode("utf-8", "replace")
                text += " " + re.sub(r"<[^<>]+>", " ", re.sub(r"<(style|script|head)\b[^<>]*(?<!/)>.*?(?:</\1>|\Z)", " ", page, flags=re.S | re.I))
        if not found:
            raise Refused("the file is damaged")
    return title, [author for author in authors if author], text


def _said(entry: ET.Element) -> str:
    return "".join(entry.itertext()).strip()


class _Metadata(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise Refused("the file is damaged")


def _xml(data: bytes) -> ET.Element:
    return ET.fromstring(data, parser=ET.XMLParser(target=_Metadata()))


def _small(book: zipfile.ZipFile, name: str) -> bytes:
    try:
        if book.getinfo(name).file_size > 5_000_000:
            raise Refused("the file is damaged")
        return book.read(name)
    except KeyError:
        raise Refused("the file is damaged") from None


def epub_package(book: zipfile.ZipFile) -> tuple[str, bytes]:
    root = _xml(_small(book, "META-INF/container.xml")).find(".//{*}rootfile")
    name = root.get("full-path", "") if root is not None else ""
    return name, _small(book, name)


def _inside(package: str, href: str) -> str:
    """A path inside the book, seen from the package file."""
    from urllib.parse import unquote
    parts: list[str] = []
    for part in (PurePosixPath(package).parent / unquote(href.split("#")[0])).parts:
        if part == ".." and parts:
            parts.pop()
        elif part != "..":
            parts.append(part)
    return "/".join(parts)


def read_mobi(path: Path) -> tuple[str, list[str], str]:
    with path.open("rb") as file:
        header = file.read(78)
        if header[60:68] not in (b"BOOKMOBI", b"TEXtREAd"):
            raise Refused("the file is damaged")
        count = struct.unpack_from(">H", header, 76)[0]
        records = file.read(8 * count)
        size = path.stat().st_size
        starts = [offset for offset, _ in struct.iter_unpack(">II", records)]
        if not starts or len(starts) != count or starts[-1] > size:
            raise Refused("the file is cut off")
        length = (starts[1] if count > 1 else size) - starts[0]
        if not 0 < length <= 5_000_000:
            raise Refused("the file is damaged")
        file.seek(starts[0])
        data = file.read(length)
    if struct.unpack_from(">H", data, 12)[0] == 2:
        raise Refused("the file is locked with DRM")
    title, authors = "", []
    if header[60:68] == b"BOOKMOBI" and data[16:20] == b"MOBI":
        length, flags = struct.unpack_from(">I", data, 20)[0], struct.unpack_from(">I", data, 128)[0]
        at, size = struct.unpack_from(">II", data, 84)
        title = data[at:at + size].decode("utf-8", "replace")
        if flags & 0x40 and data[16 + length:20 + length] == b"EXTH":
            place = 16 + length + 12
            for _ in range(struct.unpack_from(">I", data, 24 + length)[0]):
                kind, size = struct.unpack_from(">II", data, place)
                value = data[place + 8:place + size].decode("utf-8", "replace")
                title = value if kind == 503 else title
                authors += [value] if kind == 100 else []
                place += max(8, size)
    return title, authors, ""


def guess_language(text: str) -> str:
    """The language of a longer text, or "" when that is not clear."""
    found = Counter(re.findall(r"[^\W\d_]+", text[2000:200_000].lower()))
    total = sum(found.values())
    if total < 500:
        return ""
    shares = sorted(((sum(found[word] for word in known) / total, code) for code, known in WORD_SETS.items()), reverse=True)
    (first, code), (second, _) = shares[0], shares[1]
    # Danish and Norwegian look the same to this simple count.
    return code if first > 0.08 and (first > 1.4 * second or {code, shares[1][1]} == {"da", "no"}) else ""
