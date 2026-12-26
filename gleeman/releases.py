"""Read the names of releases and decide which one is the wanted book."""

from __future__ import annotations

import difflib
import math
import re
from dataclasses import dataclass

from gleeman.words import TENS, UNITS, full_title, last_name, main_title, subtitle, words

SMALL = frozenset("a an the and of".split())
AUDIO = frozenset("m4b mp3 m4a aac flac opus ogg aax aaxc audiobook audiobooks audio unabridged unabr abridged abr kbps narrated narrator nmr audible "
                  "horbuch hoerbuch ungekurzt gekurzt livre audiolibro audiolivre luisterboek ljudbok".split())
EBOOK = frozenset("epub mobi azw azw3 kfx pdf ebook ebooks kindle html htm lit fb2 djvu rtf txt doc docx".split())
FORMATS = {"ebook": {"epub": 30, "kepub": 30, "azw3": 20, "kfx": 15, "mobi": 12, "azw": 10, "fb2": 0, "pdf": -20, "html": -30, "htm": -30, "lit": -30,
                     "djvu": -30, "rtf": -30, "txt": -30, "doc": -30, "docx": -30},
           "audiobook": {"m4b": 30, "m4a": 15, "opus": 15, "mp3": 12, "aac": 10, "ogg": 8, "flac": 5, "aax": -60, "aaxc": -60}}
OTHER_KINDS = frozenset("1080p 720p 2160p 480p x264 x265 h264 h265 bluray webrip dvdrip bdrip hdtv remux xvid hevc soundtrack ost comic comics cbz magazine".split())
# Words that say something about the file and nothing about the book.
NOISE = AUDIO | EBOOK | frozenset(
    "retail repost req reup reupload repack fixed fix proper nzb rar zip par2 yenc new released release uk us usa eng english en read by with cover covers "
    "novel version v1 v2 v3 v4 v5 v6 64k 32k 96k 128k 192k 320k 48k 56k 80k kbit kb kbs vbr abook abooks chapterized chapters chapterised complete full "
    "bestseller download free scan scanned ocr drm drmfree calibre isbn mb gb bitrate bit rate hz khz mono stereo disc cd cds disk tape".split())
PLACES = frozenset("book books bk vol volume part series no nr chronicles trilogy saga cycle".split())
GENRES = frozenset("fantasy fiction thriller thrillers mystery romance romantic sci fi scifi sf horror historical history young adult ya nonfiction non biography memoir literary "
                   "literature contemporary paranormal urban litrpg crime suspense adventure humor humour children childrens kids classic classics self help novella "
                   "translator narrator author various multi miok".split())
LANGUAGES = {
    "en": "english eng",
    "de": "german deutsch ger deu germany horbuch hoerbuch ungekurzt gekurzt",
    "fr": "french francais fre fra vf truefrench livre audiolivre",
    "es": "spanish espanol spa esp castellano latino audiolibro",
    "it": "italian italiano ita",
    "nl": "dutch nederlands nederlandse nld luisterboek",
    "pt": "portuguese portugues por ptbr brazilian brasil",
    "pl": "polish polski pol",
    "sv": "swedish svenska swe ljudbok",
    "da": "danish dansk dan lydbog",
    "no": "norwegian norsk nor lydbok",
    "fi": "finnish suomi fin",
    "cs": "czech cesky cze",
    "hu": "hungarian magyar hun",
    "ro": "romanian romana rum",
    "tr": "turkish turkce tur",
    "ru": "russian rus",
    "ja": "japanese jpn",
    "zh": "chinese chi",
    "ko": "korean kor",
    "hi": "hindi",
    "ar": "arabic",
}
LANGUAGE_OF = {word: code for code, text in LANGUAGES.items() for word in text.split()}
SHORT_CODES = frozenset("ger deu fre fra spa esp ita por pol swe dan nor fin cze hun rum tur rus jpn chi kor nld eng vf".split())
OTHER_SCRIPT = re.compile(r"[Ͱ-῿぀-힯一-鿿]")
PREFERRED = 40              # what the preferred kind of source is worth: more than a better format, less than a doubt about the content
DRAMATIZED = re.compile(r"\b(?:dramati[sz](?:ed|ation)|graphic ?audio|full[ -]cast|radio (?:drama|play|show)|bbc radio|audio drama|horspiel|hoerspiel)\b", re.I)
SEVERAL = re.compile(r"\b(?:books?|bks?|vols?|volumes?|parts?|titles?|novels?)?\s*#?(\d{1,3})\s*(?:-|–|to|thru|through|&|and)\s*#?(\d{1,3})\b", re.I)
COLLECTION = re.compile(r"\b(?:collection|collected|omnibus|box ?set|boxed set|boxset|bundle|trilogy|tetralogy|quartet|anthology|saga|(?:complete|entire|whole) (?:\w+ )?(?:series|works|novels)|"
                        r"series (?:complete|collection)|megapack|siterip|\d+ (?:books|audiobooks|ebooks|novels))\b", re.I)
SEGMENT = re.compile(r"\s+[-–—~|]+\s*|\s*[-–—~|]+\s+|[\[\](){}<>|~:;\"“”/\\]+|\bby\b|,\s+", re.I)
ORDINALS = dict(zip("zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split(), UNITS, strict=True))
ORDINALS.update({word[:-1] + "ieth": word for word in TENS})
ORDINAL = re.compile(rf"\b({'|'.join(ORDINALS)})\b|\b(\d{{1,3}})(?:st|nd|rd|th)\b")
PLACE = r"(?:book|bk|band|buch|vol|volume|part|pt|no|nr|number|tome|libro)\s*"
NUMBERED = re.compile(rf"\b(?:{PLACE})?(\d{{1,3}})\b(?! (?:kbps|kbit|k|kb|mb|gb|khz|hz|edition)\b)")
VOLUME = re.compile(rf"\b(?:{PLACE}(\d{{1,3}})\b|(\d{{1,3}})(?=$| (?:annual|collection)\b))")


@dataclass(frozen=True)
class Wanted:
    kind: str                       # "ebook" or "audiobook"
    title: str
    authors: tuple[str, ...] = ()
    series: str = ""
    number: str = ""                # its place in the series
    minutes: int = 0                # length of the published recording
    language: str = "en"
    subtitle: str = ""
    also: tuple[str, ...] = ()      # other names of the series
    narrators: tuple[str, ...] = ()
    chosen: bool = False            # the reader asked for a particular recording
    other_narrators: tuple[str, ...] = ()
    dramatized: bool = False

    def voice(self, text: str) -> int:
        """Does a name mention the chosen narrator (1), another (-1), or neither (0)?"""
        if not self.chosen:
            return 0
        name = f" {' '.join(words(text))} "

        def mentions(person: str) -> bool:
            parts = words(person)
            return bool(parts) and f" {' '.join(parts)} " in name

        if any(mentions(person) for person in self.other_narrators if person not in self.narrators and person not in self.authors):
            return -1
        return int(any(mentions(person) for person in self.narrators if person not in self.authors))


@dataclass(frozen=True)
class Release:
    name: str
    size: int
    protocol: str                   # "usenet" or "torrent"
    indexer: str = ""
    seeders: int | None = None
    grabs: int | None = None
    categories: tuple[int, ...] = ()
    link: str = ""
    key: str = ""


@dataclass(frozen=True)
class Preferences:
    prefer: str = "usenet"          # which protocol wins between equals
    dramatized: bool = False
    pdf: bool = False
    smallest_kbps: int = 40


@dataclass
class Verdict:
    release: Release
    reason: str = ""                # why it does not fit; empty when it does
    score: float = 0.0
    format: str = ""
    kbps: int = 0
    collection: bool = False

    @property
    def fits(self) -> bool:
        return not self.reason


def _tidy(name: str) -> str:
    """Scene names use dots and underscores for spaces, and Usenet posts count their parts."""
    name = re.sub(r"[\[(]\d+/\d+[\])]|\b\d+ ?of ?\d+\b|\byenc\b|\baka [^-–([]+", " ", name, flags=re.I)
    name = re.sub(r"\.(?=(?:nzb|rar|zip|epub|mobi|azw3?|pdf|m4b|mp3)\b)", " ", name, flags=re.I)
    if name.count(" ") < 0.5 * (name.count(".") + name.count("_")):
        name = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", name)
    return re.sub(r"\s+", " ", name.replace("_", " ")).strip()


def _core(text: list[str]) -> list[str]:
    return [word for word in text if word not in SMALL]


def _title_words(text: str) -> list[str]:
    """Treat 'thirty-first', '31st' and '031' alike without changing catalog keys."""
    text = ORDINAL.sub(lambda match: match[2] or ORDINALS[match[1]], text.lower())
    return [word.lstrip("0") or "0" if word.isdigit() else word for word in words(text)]


def volume(title: str) -> str:
    """The volume marked in the title, including an annual collection's ordinal."""
    found = VOLUME.search(" ".join(_title_words(title)))
    return found[1] or found[2] if found else ""


def _series(name: str) -> list[str]:
    text = _core(_title_words(main_title(name)))
    return text[:-1] if len(text) > 1 and text[-1] in ("series", "trilogy", "saga", "cycle", "novels") else text


def _spoken(text: list[str], title: list[str]) -> bool:
    if text == title:
        return True
    ours, theirs = " ".join(title), " ".join(text)
    if re.findall(r"\d+", ours) != re.findall(r"\d+", theirs):
        return False
    return len(ours) >= 12 and abs(len(ours) - len(theirs)) <= 2 and difflib.SequenceMatcher(None, ours, theirs).ratio() >= 0.94


class _Reader:
    """The parts of a release name, compared with one wanted book."""

    def __init__(self, wanted: Wanted):
        self.wanted = wanted
        title = full_title(wanted.title)
        first, second = _core(_title_words(main_title(title))) or words(main_title(title)), _core(_title_words(subtitle(title)))
        self.series = _series(wanted.series)
        self.is_series = bool(self.series) and first == self.series
        self.volume = volume(wanted.title) or volume(wanted.subtitle) or (first[-1] if first and first[-1].isdigit() and second else "")
        self.main = first[:-1] if first and first[-1] == self.volume else first
        self.number = re.sub(r"^0+(?=\d)", "", wanted.number.strip()) or self.volume or ("1" if self.is_series and not second else "")
        # "Zodiac Academy: The Awakening" may be filed under "The Awakening", but never under "Zodiac Academy" alone.
        self.titles = [first + second] if first or second else []
        if second and not self.volume and (len(second) > 1 or self.is_series):
            self.titles.append(second)
        if first and second and (self.volume or not self.is_series):
            self.titles.append(first)
        self.second = second
        self.authors = [words(author) for author in wanted.authors]
        self.last_names = {last_name(author) for author in wanted.authors} - {""}
        self.known = {word for text in (wanted.subtitle, wanted.series, *wanted.also, *wanted.authors, *wanted.narrators) for word in words(text)} | set(second)

    def names_author(self, name: list[str]) -> bool:
        return bool(self.last_names & set(name)) or any(len(last) > 6 and last in "".join(name) for last in self.last_names)

    def _drop_authors(self, text: list[str]) -> list[str]:
        for author in sorted(self.authors, key=len, reverse=True):
            for names in (author, author[-1:] + author[:-1]):
                for start in range(len(text) - len(names) + 1):
                    if names and text[start:start + len(names)] == names:
                        before, after = text[:start], text[start + len(names):]
                        return self._drop_authors(before + after if not before or not after else before)
        return text

    def parts(self, segments: list[str]) -> list[list[str]]:
        return [_core(self._drop_authors(_title_words(raw))) for raw in segments]

    def different_volume(self, parts: list[list[str]]) -> bool:
        """An explicit volume disagreement cannot be overridden by a matching subtitle."""
        if not self.number:
            return False
        for part in parts:
            for prefix in (self.main, self.series):
                if prefix and part[:len(prefix)] == prefix:
                    part = part[len(prefix):]
                    break
            else:
                if not NUMBERED.fullmatch(" ".join(part)):
                    continue
            if (number := NUMBERED.match(" ".join(part))) and number[1] != self.number:
                return True
        return False

    def title_in(self, segments: list[str]) -> tuple[str, str]:
        """("exact", ""), ("other", the longer title) or ("", "")."""
        parts = self.parts(segments)
        if self.different_volume(parts):
            return "", ""
        other = ""
        for place, raw in enumerate(segments):
            text = parts[place]
            follows = parts[place + 1] if place + 1 < len(parts) else []
            for title in self.titles:
                found = self._title_in(text, title, follows)
                if found == "exact":
                    if title != self.titles[0] and self.second and not self._named(segments, self.second) and (stranger := self.stranger(segments[place + 1:place + 2])):
                        other = f"{raw.strip()}: {stranger}"
                        continue
                    if self.is_series and title == self.series and (stranger := self.stranger(segments)):
                        other = stranger
                        continue
                    return "exact", ""
                if found == "other":
                    other = other or raw.strip()
        return ("other", other) if other else ("", "")

    @staticmethod
    def _named(segments: list[str], text: list[str]) -> bool:
        return " ".join(text) in " ".join(_core(_title_words(" ".join(segments))))

    def _title_in(self, core: list[str], title: list[str], follows: list[str]) -> str:
        length = len(title)
        for start in range(len(core) - length + 1):
            if not _spoken(core[start:start + length], title):
                continue
            before, after = core[:start], core[start + length:]
            numbers = [match[1] for match in (NUMBERED.fullmatch(" ".join(before[-1:])), NUMBERED.match(" ".join(after or follows))) if match]
            if self.volume and self.volume not in title and self.volume not in numbers:
                return "other"
            if any(number != (self.number or "1") for number in numbers) and (self.number or title == self.series or not self.series):
                return "other"
            # Everything after the first word about the file belongs to the file.
            cut = next((place for place, word in enumerate(after) if word in NOISE or re.fullmatch(r"(?:19|20)\d\d|\d+(?:kbps|kbit|k|kb|mb)", word)), len(after))
            return "other" if any(not self._explained(word) for word in before + after[:cut]) else "exact"
        return ""

    def _explained(self, word: str) -> bool:
        return word in self.known or word in NOISE or word in PLACES or re.fullmatch(r"\d+(?:kbps|kbit|k|kb|mb|gb|khz|hz|cbr|vbr)?", word) is not None

    def stranger(self, segments: list[str]) -> str:
        """A part of the name that is neither the title nor about the file: another author, or another title."""
        title = {word for text in self.titles for word in text}
        for raw in segments:
            text = _title_words(raw)
            left = [word for word in text if not self._explained(word) and word not in SMALL and word not in title and word not in GENRES]
            if len(left) >= 2 or len(text) - len(SMALL & set(text)) == 1 and left and len(left[0]) > 3:
                return raw.strip()
        return ""

    def language(self, name: list[str]) -> str:
        """Another language that the name mentions more often than the wanted title does."""
        own = words(self.wanted.title) + words(self.wanted.series) + [word for author in self.authors for word in author]
        for word in set(name):
            code = LANGUAGE_OF.get(word)
            if code and code != self.wanted.language and name.count(word) > own.count(word):
                # "Ger" and "Por" are codes only among the technical words, and "Dan" or "Nor" are ordinary ones.
                if word in SHORT_CODES and not (word in ("ger", "deu", "fre", "fra", "ita", "spa", "swe", "rus", "nld", "jpn", "kor", "vf") and len(name) > 3):
                    continue
                return code
        return ""


def _kind(name: list[str], release: Release, wanted: Wanted) -> str:
    """What the release is: "ebook", "audiobook", "other", or "" when that is unknown."""
    found = set(name)
    if found & OTHER_KINDS or "cbr" in found and not found & AUDIO or any(2000 <= number < 3000 or 5000 <= number < 6000 or 4000 <= number < 5000 for number in release.categories):
        return "other"
    megabytes = release.size / 1e6
    audio, ebook = bool(found & AUDIO), bool(found & EBOOK)
    if audio != ebook:
        # "Audiobook" in the name of a 3 MB file is an advertisement.
        return "audiobook" if audio and (megabytes > 15 or not release.size) else "ebook" if ebook and megabytes < 400 else "ebook" if megabytes < 15 else "audiobook"
    if any(number == 3030 for number in release.categories):
        return "audiobook" if megabytes > 15 or not release.size else "ebook"
    if any(3000 <= number < 4000 for number in release.categories):
        return "audiobook" if megabytes > 60 else ""
    if any(7000 <= number < 8000 for number in release.categories):
        return "ebook" if megabytes < 60 else "audiobook"
    return "ebook" if 0 < megabytes < 15 else "audiobook" if megabytes > 60 else ""


def different_volume(name: str, wanted: Wanted) -> bool:
    reader = _Reader(wanted)
    return reader.different_volume(reader.parts(SEGMENT.split(_tidy(name))))


def judge(release: Release, wanted: Wanted, preferences: Preferences = Preferences(), reader: _Reader | None = None) -> Verdict:
    """Whether a release is the wanted book, and how good it is."""
    reader = reader or _Reader(wanted)
    result = Verdict(release)
    tidy = _tidy(release.name)
    name = words(tidy)
    segments = [part for part in SEGMENT.split(tidy) if part and part.strip()]
    match, longer = reader.title_in(segments)
    numbers = SEVERAL.search(re.sub(r"\b(?:19|20)\d\d\b", " ", tidy))
    lowest, highest = (int(numbers.group(1)), int(numbers.group(2))) if numbers else (0, 0)
    several = 0 <= lowest < highest <= 60
    own_words = " ".join(words(f"{wanted.title} {wanted.series}"))
    # "The Thrawn Trilogy, Book 3" is one book.
    collection = several or any(" ".join(words(found.group(0))) not in own_words and not re.match(r"[\s,\])-]*(?:book|bk|vol|part|#)?\s*#?\d", tidy[found.end():], re.I)
                                for found in COLLECTION.finditer(tidy))
    if match != "exact":
        in_series = reader.series and " ".join(reader.series) in " ".join(_core(name)) and collection and reader.names_author(name)
        if several and in_series and reader.number.isdigit() and lowest <= int(reader.number) <= highest:
            result.collection = True
        else:
            result.reason = "another title" if match != "other" else "another language" if reader.language(name) else f"another title: {longer}"
            return result
    if not reader.names_author(name) and reader.last_names:
        if stranger := reader.stranger(segments):
            result.reason = f"by someone else: {stranger}"
            return result
        if len(reader.titles[0]) < 3:
            result.reason = "the author is not named"
            return result
        result.score -= 25
    if OTHER_SCRIPT.search(release.name) and len(OTHER_SCRIPT.findall(release.name)) >= 4 and wanted.language not in ("ru", "ja", "zh", "ko", "ar", "hi", "el", "uk", "bg"):
        result.reason = "another language"
        return result
    if reader.language(name):
        result.reason = "another language"
        return result
    kind = _kind(name, release, wanted)
    if kind != wanted.kind:
        result.reason = {"ebook": "an ebook", "audiobook": "an audiobook", "other": "neither a book nor an audiobook"}.get(kind, "not clear what it is")
        return result
    result.format = next((word for word in name if word in FORMATS[wanted.kind]), "")
    if wanted.kind == "audiobook":
        _judge_sound(result, wanted, preferences, tidy, name)
    else:
        _judge_text(result, preferences)
    if result.reason:
        return result
    if collection and match == "exact" and not several:
        result.score -= 20
    if several:
        result.collection = True
    if result.collection:
        result.score -= 60
    if reader.stranger(segments):
        result.score -= 10
    _judge_source(result, preferences)
    return result


def _judge_sound(result: Verdict, wanted: Wanted, preferences: Preferences, tidy: str, name: list[str]) -> None:
    release = result.release
    voice = wanted.voice(tidy)
    if voice < 0:
        result.reason = "another narrator"
        return
    if voice:
        result.notes.append("chosen narrator")
        result.score += 80
    if not wanted.dramatized and not preferences.dramatized and DRAMATIZED.search(tidy) and not DRAMATIZED.search(wanted.title):
        result.reason = "a dramatization"
        return
    if {"abridged", "abr"} & set(name) and not {"unabridged", "unabr"} & set(name):
        result.reason = "abridged"
        return
    said = re.search(r"\b(\d{2,3})\s*k(?:bps|bit|b/s|bs)?\b", tidy, re.I)
    result.kbps = int(said.group(1)) if said and 16 <= int(said.group(1)) <= 512 else 0
    if wanted.minutes and release.size and not result.collection:
        real = release.size * 8 / 1000 / (wanted.minutes * 60)
        if real < 20:
            result.reason = f"too small for {wanted.minutes // 60} h {wanted.minutes % 60} min"
            return
        if real > 700 and result.format != "flac":
            result.score -= 40
        result.kbps = result.kbps or round(real)
    if result.kbps:
        kbps = result.kbps
        result.score += -30 if kbps < preferences.smallest_kbps else 0 if kbps < 60 else 12 if kbps <= 130 else 8 if kbps <= 200 else 2
    result.score += FORMATS["audiobook"].get(result.format, 5)


def _judge_text(result: Verdict, preferences: Preferences) -> None:
    if result.format in ("pdf", "djvu") and not preferences.pdf:
        result.score -= 20
    result.score += FORMATS["ebook"].get(result.format, 5)
    if "retail" in words(result.release.name):
        result.score += 8


def _judge_source(result: Verdict, preferences: Preferences) -> None:
    release = result.release
    result.score += PREFERRED if release.protocol == preferences.prefer else 0
    if release.protocol == "torrent":
        result.score += -18 if release.seeders is None else -60 if release.seeders == 0 else min(15, 3 * math.log2(release.seeders + 1))
    if release.grabs:
        result.score += min(6, math.log2(release.grabs + 1))


def rank(releases: list[Release], wanted: Wanted, preferences: Preferences = Preferences()) -> list[Verdict]:
    """All verdicts, the best release first."""
    reader = _Reader(wanted)
    verdicts = [judge(release, wanted, preferences, reader) for release in releases]
    return sorted(verdicts, key=lambda verdict: (verdict.fits, verdict.score), reverse=True)
