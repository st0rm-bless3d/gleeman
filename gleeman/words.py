"""Compare titles and names the way people write them."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache

ARTICLES = frozenset("a an the der die das ein eine le la les un une el los las il lo".split())
UNITS = {word: number for number, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {word: 10 * number for number, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
MANY = {"hundred": 100, "thousand": 1000}
EDITION = re.compile(r"(?:\b(?:an? (?:novel|novella|memoir|thriller|romance|story|short story)|(?:unabridged|special|deluxe|collector'?s|anniversary|illustrated|"
                     r"revised|expanded|international|movie tie-in|kindle|paperback|hardcover) edition|unabridged|tie-in)|,? book \d+$|,? #\d+$)(?!\w)", re.I)
SPLIT = re.compile(r"\s*(?::|\s[-–—]\s|[(\[{])\s*")


def counted(number: int, one: str, many: str = "") -> str:
    """"1 file" or "3 files"."""
    return f"{number} {one if number == 1 else many or one + 's'}"


def sentence(text: str) -> str:
    """With a capital at the start, unless the first word is a name like "qBittorrent"."""
    return text[:1].upper() + text[1:] if text.split(" ", 1)[0].islower() else text


def plain(text: str) -> str:
    """Lower-case text without accents."""
    text = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("ø", "o").replace("ß", "ss"))
    return "".join(char for char in text if not unicodedata.combining(char)).lower()


def words(text: str) -> list[str]:
    """Lower-case words without accents, apostrophes and punctuation. Numbers become digits."""
    text = re.sub(r"['’‘`´]|(?<=\d),(?=\d{3}(?!\d))", "", plain(text)).replace("&", " and ")
    return _digits(re.findall(r"[^\W_]+", text))


def _below_hundred(text: list[str], at: int) -> tuple[int, int]:
    """The number that begins at this place, and where it ends."""
    word, following = (text[at:at + 2] + ["", ""])[:2]
    if word in TENS:
        more = UNITS.get(following, 0)
        return (TENS[word] + more, at + 2) if 0 < more < 10 else (TENS[word], at + 1)
    return (UNITS[word], at + 1) if word in UNITS else (0, at)


def _digits(text: list[str]) -> list[str]:
    """"thirty nine" is "39", "twenty thousand" is "20000", "hundred and one" is "101" and "nineteen eighty four" is "1984"."""
    found, at = [], 0
    while at < len(text):
        value, end = _below_hundred(text, at)
        if end == at and text[at].isdigit() and text[at + 1:at + 2] and text[at + 1] in MANY:
            value, end = int(text[at]), at + 1
        if text[end:end + 1] and text[end] in MANY:
            value, end = (value if end > at else 1) * MANY[text[end]], end + 1
            rest, after = _below_hundred(text, end + (text[end:end + 1] == ["and"]))
            value, end = (value + rest, after) if rest else (value, end)
        elif value in (18, 19, 20) and (second := _below_hundred(text, end))[0] >= 10:
            value, end = 100 * value + second[0], second[1]
        found.append(str(value) if end > at else text[at])
        at = max(end, at + 1)
    return found


def spoken(text: str) -> str:
    """The words as people type them into a search: "The Seven Husbands", "Ender's Game"."""
    return " ".join(re.findall(r"[^\W_]+(?:'[^\W_]+)*", re.sub(r"[’‘`´]", "'", plain(text))))


@lru_cache(8192)        # joining a long list compares every title with every other
def main_title(title: str) -> str:
    """The title without subtitle, series and edition: "Dune: A Novel (Dune Chronicles, 1)" is "Dune"."""
    first = SPLIT.split(title.strip(), maxsplit=1)[0].strip()
    return first or title.strip(" ()[]{}")


def subtitle(title: str) -> str:
    return title.strip()[len(main_title(title)):].strip(" :-–—()[]{}")


def without_article(text: list[str]) -> list[str]:
    return text[1:] if len(text) > 1 and text[0] in ARTICLES else text


@lru_cache(8192)
def full_title(title: str) -> str:
    """The title without edition notes, and without what stands in brackets unless that names the book: "Ascendancy (Book II: Greater Good)"."""
    title = re.sub(r"\s*[(\[{](?:(?:book|part|volume|vol\.?)\s+\w+\s*[:,–-]\s*([^()\[\]{}]+)|[^()\[\]{}]*)[)\]}]", lambda match: f": {match.group(1)}" if match.group(1) else " ", title, flags=re.I).strip() or title
    return re.sub(r"[\s:,–—-]+$", "", re.sub(r"\s{2,}", " ", EDITION.sub(" ", title))).strip() or title.strip()


@lru_cache(8192)
def title_key(title: str) -> str:
    """Two editions of a book have the same key: "The Searcher: A Novel" and "Searcher"."""
    return " ".join(without_article(words(full_title(title))))


def last_name(author: str) -> str:
    """The word by which a name is recognised: "J. K. Rowling", "Rowling, J.K." and "Rowling" are the same."""
    parts = _name(author)
    return parts[-1] if parts else ""


def _name(author: str) -> list[str]:
    """The words of a name in spoken order, without titles."""
    if "," in author and len(words(author.split(",")[0])) <= 3 and not re.search(r",\s*(?:jr|sr|ii|iii|phd|md|ph\.d)", author, re.I):
        family, _, given = author.partition(",")
        author = f"{given} {family}"
    return [word for word in words(author) if word not in ("jr", "sr", "ii", "iii", "iv", "phd", "md", "dr", "prof", "sir")]


def same_person(ours: str, theirs: str) -> bool:
    """The same family name, and first names that do not contradict each other: "T.J. Klune" and "TJ Klune", not "Frank" and "Brian Herbert"."""
    one, other = _name(ours), _name(theirs)
    if not one or not other or one[-1] != other[-1]:
        return "".join(one) == "".join(other) != ""
    return len(one) == 1 or len(other) == 1 or one[0][0] == other[0][0]


def same_author(ours: Iterable[str], theirs: Iterable[str]) -> bool:
    theirs = list(theirs)
    return any(same_person(one, other) for one in ours for other in theirs)


def same_book(title: str, authors: Iterable[str], other_title: str, other_authors: Iterable[str], series: Iterable[str] = ()) -> bool:
    """Whether two records mean the same book. "Sapiens" and "Sapiens: A Brief History" do, "Dune" and "Dune: House Atreides" do not."""
    authors, other_authors = list(authors), list(other_authors)
    if title_key(title) != title_key(other_title):
        short, long = sorted((title, other_title), key=lambda text: len(title_key(text)))
        if main_title(full_title(short)) != full_title(short) or title_key(main_title(long)) != title_key(short) or len(words(subtitle(full_title(long)))) < 3:
            return False
        if title_key(short) in {title_key(name) for name in series}:
            return False            # The part after the colon tells the books of a series apart.
    if authors and other_authors:
        return same_author(authors, other_authors)
    return len(title_key(title).split()) >= 3
