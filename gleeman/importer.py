"""Put checked files into the library, with their right title, author and series."""

from __future__ import annotations

import errno
import logging
import os
import re
import secrets
import shutil
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from gleeman import NAME
from gleeman.checks import Contents, read_epub
from gleeman.words import full_title, same_person, title_key

log = logging.getLogger("gleeman.importer")
Book = dict[str, Any]


def clean(text: str) -> str:
    """A name that every file system accepts."""
    text = re.sub(r"\s*:\s*", " - ", text)
    text = re.sub(r"[\x00-\x1f/\\*?\"<>|]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" -_,").rstrip(".").strip()
    while len(text.encode()) > 180:
        text = text[:-1].rstrip()
    return "" if text in ("", ".", "..") else text


def place(template: str, book: Book) -> Path:
    """The folder of a book inside the library, for a template like "{author}/{series}/{number} - {title}"."""
    values = {"author": (book["authors"] or ["Unknown"])[0], "title": full_title(book["title"]), "series": book.get("series") or "", "number": book.get("number") or "",
              "year": str(book.get("year") or ""), "narrator": (book.get("narrators") or [""])[0]}

    def fill(match: re.Match[str]) -> str:
        return clean(values.get(match.group(1), "")) or ("Untitled" if match.group(1) == "title" else "")
    parts = [clean(re.sub(r"\(\s*\)|\[\s*\]", "", re.sub(r"\{([^{}]*)\}", fill, part))) for part in template.split("/")]
    return Path(*(part for part in parts if part)) if any(parts) else Path(clean(full_title(book["title"])) or "Untitled")


def _destination(library: Path, template: str, book: Book) -> Path:
    folder = library
    for part in place(template, book).parts:
        folder /= part
        if folder.is_symlink():
            raise OSError("A library folder is a symbolic link.")
    return folder


def _free(folder: Path) -> Path:
    """The folder itself, or "Title (2)" when it holds something already."""
    for number in range(1, 100):
        other = folder if number == 1 else folder.with_name(f"{folder.name} ({number})")
        if not other.is_symlink() and (not other.exists() or other.is_dir() and not any(other.iterdir())):
            return other
    raise FileExistsError(folder)


def transfer(source: Path, target: Path) -> None:
    """Make a hard link, so that the download stays complete until the book is filed, and a torrent goes on sharing. Where that is impossible, copy, and never show a half file."""
    try:
        os.link(source, target)
        return
    except OSError as error:
        if error.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES, errno.EOPNOTSUPP, errno.EMLINK, errno.ENOSYS):
            raise
    part = target.with_name(f".{secrets.token_hex(8)}.part")
    try:
        shutil.copyfile(source, part)
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def tidy(library: Path) -> None:
    """Remove what a stop in the wrong moment left behind."""
    for work in library.glob(f".{NAME.lower()}-*"):
        if work.is_dir() and time.time() - work.stat().st_mtime > 3600:
            shutil.rmtree(work, ignore_errors=True)


def _element(tag: str, text: str, **attributes: str) -> str:
    return f"<{tag}{''.join(f' {name.replace('_', ':')}={quoteattr(value)}' for name, value in attributes.items())}>{escape(text)}</{tag}>"


def _series(book: Book) -> list[str]:
    if not book.get("series"):
        return []
    found = [f"<meta name=\"calibre:series\" content={quoteattr(book['series'])}/>"]
    if re.fullmatch(r"\d+(\.\d+)?", book.get("number") or ""):
        found.append(f"<meta name=\"calibre:series_index\" content={quoteattr(book['number'])}/>")
    return found


def package(book: Book) -> bytes:
    """A metadata.opf, which Audiobookshelf and Calibre read."""
    lines = [_element("dc:title", full_title(book["title"])),
             *(_element("dc:creator", author, opf_role="aut") for author in book["authors"]),
             *(_element("dc:creator", narrator, opf_role="nrt") for narrator in book.get("narrators") or []),
             *(_element(f"dc:{name}", str(value)) for name, value in (("publisher", book.get("publisher")), ("date", book.get("year")), ("language", book.get("language")),
                                                                    ("description", book.get("about"))) if value),
             *([_element("dc:identifier", book["asin"], opf_scheme="ASIN")] if book.get("asin") else []), *_series(book)]
    return ("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<package xmlns=\"http://www.idpf.org/2007/opf\" version=\"2.0\">\n"
            "  <metadata xmlns:dc=\"http://purl.org/dc/elements/1.1/\" xmlns:opf=\"http://www.idpf.org/2007/opf\">\n    "
            + "\n    ".join(lines) + "\n  </metadata>\n</package>\n").encode()


def corrected_epub(source: Path, target: Path, book: Book) -> bool:
    """Write a copy with the right title, authors and series. False when the file is right already."""
    title, authors, _ = read_epub(source)
    right = title_key(title) == title_key(book["title"]) and bool(authors) and all(any(same_person(author, other) for other in book["authors"]) for author in authors)
    with zipfile.ZipFile(source) as old:
        container = ET.fromstring(old.read("META-INF/container.xml")).find(".//{*}rootfile")
        name = container.get("full-path", "") if container is not None else ""
        data = old.read(name).decode("utf-8-sig")
        series = [] if "calibre:series" in data or "belongs-to-collection" in data else _series(book)
        if right and not series:
            return False
        # Change the text and leave everything else in the file as its maker wrote it.
        prefix = found.group(1) if (found := re.search(r'xmlns:([\w-]+)\s*=\s*["\']http://purl\.org/dc/elements/1\.1/["\']', data)) else "dc"
        new = list(series)
        if not right:
            # The patterns stop at the next "<", so that a crafted file cannot keep the program busy.
            old_ones = re.compile(rf"<{prefix}:(title|creator)\b([^<>]*?)(?:/>|>[^<]*</{prefix}:\1>)\s*")
            ids = {identity.group(1) for match in old_ones.finditer(data) if (identity := re.search(r'\bid\s*=\s*["\']([^"\']+)', match.group(2)))}
            # What is said about an old title or author goes with it.
            data = re.sub(r'<(meta|opf:meta)\b[^<>]*?\brefines\s*=\s*["\']#([^"\'<>]*)["\'][^<>]*?(?:/>|>[^<]*</\1>)\s*',
                          lambda match: "" if match.group(2) in ids else match.group(0), data)
            data = old_ones.sub("", data)
            new = [_element(f"{prefix}:title", full_title(book["title"])), *(_element(f"{prefix}:creator", author) for author in book["authors"]), *new]
        opening = re.search(r"<(?:\w+:)?dc-metadata\b[^<>]*>", data) or re.search(r"<(?:\w+:)?metadata\b[^<>]*>", data)
        if opening is None:
            return False
        if opening.group(0).startswith("<opf:"):
            new = [line.replace("<meta ", "<opf:meta ", 1) for line in new]
        data = f"{data[:opening.end()]}\n    {chr(10).join(new)}{data[opening.end():]}"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as copy:
            for entry in sorted(old.infolist(), key=lambda item: item.filename != "mimetype"):
                there = zipfile.ZipInfo(entry.filename)
                there.compress_type = zipfile.ZIP_STORED if entry.filename == "mimetype" else zipfile.ZIP_DEFLATED
                if entry.filename == name:
                    copy.writestr(there, data.encode())
                elif entry.is_dir():
                    copy.writestr(there, b"")
                else:
                    with old.open(entry) as one, copy.open(there, "w") as other:
                        shutil.copyfileobj(one, other)
    seen, people, _ = read_epub(target)       # it has to be as good as the one before
    if title_key(seen) != title_key(book["title"]) or not people:
        raise ValueError("the changed file does not read as it should")
    return True


def store_audiobook(contents: Contents, library: Path, template: str, book: Book, cover: bytes = b"") -> Path:
    """Build the folder beside its final place and rename it, so that the library never sees half a book."""
    folder = _free(_destination(library, template, book))
    folder.parent.mkdir(parents=True, exist_ok=True)
    work = library / f".{NAME.lower()}-{secrets.token_hex(6)}"
    work.mkdir()
    try:
        (work / "metadata.opf").write_bytes(package(book))
        if cover:
            (work / "cover.jpg").write_bytes(cover)
        names = [clean(path.stem) or "Part" for path in contents.files] if len(contents.files) > 1 else [clean(full_title(book["title"])) or "Untitled"]
        numbered = len({path.parent for path in contents.files}) > 1 or len({name.lower() for name in names}) < len(names)
        for number, (path, name) in enumerate(zip(contents.files, names, strict=True), 1):
            transfer(path, work / f"{f'{number:03d} ' if numbered else ''}{name}{path.suffix.lower()}")
        if folder.is_dir():
            folder.rmdir()
        os.rename(work, folder)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return folder


def store_ebook(contents: Contents, library: Path, template: str, book: Book) -> Path:
    source = contents.files[0]
    folder = _destination(library, template, book) if template.strip() else library
    folder.mkdir(parents=True, exist_ok=True)
    name = clean(f"{full_title(book['title'])} - {(book['authors'] or ['Unknown'])[0]}")
    suffix = ".epub" if source.suffix.lower() == ".kepub" else source.suffix.lower()
    target = folder / (name + suffix)
    for number in range(2, 100):
        if not target.exists():
            break
        target = folder / f"{name} ({number}){suffix}"
    if source.suffix.lower() == ".epub":
        part = target.with_name(f".{secrets.token_hex(8)}.part")
        try:
            if corrected_epub(source, part, book):
                os.replace(part, target)
                return target
        except Exception as error:      # an unusual file is still a good book
            log.info("The details inside %s stay as they are: %s", source.name, type(error).__name__)
        finally:
            part.unlink(missing_ok=True)
    transfer(source, target)
    return target
