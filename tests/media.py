"""Tiny files that look like long recordings and real ebooks."""

import random
import struct
import zipfile
from pathlib import Path

ENGLISH = ["It was the best of evenings, and she had not thought that they would be there with him before the rain began.",
           "He said that the house was his, but her brother knew that it had been sold to them for a small sum.",
           "You have not seen the river, she told him, for you were asleep when we passed it in the night."]
GERMAN = ["Es war der beste Abend, und sie hatte nicht gedacht, dass er schon da sein würde, als der Regen begann.",
          "Er sagte, das Haus sei seines, aber ihr Bruder wusste, dass es für eine kleine Summe verkauft war.",
          "Du hast den Fluss nicht gesehen, sagte sie zu ihm, denn du warst auf dem Weg in der Nacht nicht wach."]


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def mp3(path: Path, minutes: float) -> Path:
    """One frame whose Xing header counts the frames of the whole recording."""
    frame = b"\xff\xfb\x90\x00" + bytes(32) + b"Xing" + struct.pack(">III", 3, round(minutes * 60 * 44100 / 1152), 417)
    return _write(path, frame.ljust(417, b"\0") * 3)


def flac(path: Path, minutes: float) -> Path:
    samples = round(minutes * 60 * 44100)
    info = struct.pack(">HH", 4096, 4096) + bytes(6) + struct.pack(">Q", 44100 << 44 | 1 << 41 | 15 << 36 | samples) + bytes(16)
    return _write(path, b"fLaC" + b"\x80" + len(info).to_bytes(3, "big") + info)


def m4b(path: Path, minutes: float) -> Path:
    def atom(name: bytes, *parts: bytes) -> bytes:
        data = b"".join(parts)
        return struct.pack(">I", 8 + len(data)) + name + data
    length = atom(b"mdhd", struct.pack(">IIIIIHH", 0, 0, 0, 1000, round(minutes * 60_000), 0, 0))
    kind = atom(b"hdlr", struct.pack(">II", 0, 0) + b"soun" + bytes(12) + b"\0")
    return _write(path, atom(b"ftyp", b"M4B \0\0\0\0mp42isom") + atom(b"moov", atom(b"trak", atom(b"mdia", length, kind))))


def prose(sentences: list[str] = ENGLISH, count: int = 300) -> str:
    choose = random.Random(4)
    return " ".join(choose.choice(sentences) for _ in range(count))


def epub(path: Path, title: str, author: str, text: str | None = None, details: str = "", more: dict[str, str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    details = details or f"<dc:title>{title}</dc:title><dc:creator opf:role=\"aut\">{author}</dc:creator><dc:language>en</dc:language>"
    files = {
        "META-INF/container.xml": '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                                  '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        "OEBPS/content.opf": '<?xml version="1.0" encoding="utf-8"?>\n<package xmlns="http://www.idpf.org/2007/opf" version="3.0">\n'
                             f'  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">{details}</metadata>\n'
                             '  <manifest><item id="one" href="one%20part.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="one"/></spine>\n</package>',
        "OEBPS/one part.xhtml": f"<html><head><title>x</title></head><body><p>{prose() if text is None else text}</p></body></html>", **(more or {})}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as book:
        book.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        for name, data in files.items():
            book.writestr(name, data)
        book.writestr("OEBPS/picture.bin", random.Random(1).randbytes(6000))
    return path


def mobi(path: Path, title: str, author: str, locked: bool = False) -> Path:
    details = b"".join(struct.pack(">II", kind, 8 + len(text)) + text for kind, text in ((100, author.encode()), (503, title.encode())))
    exth = b"EXTH" + struct.pack(">II", 12 + len(details), 2) + details
    head = bytearray(16 + 232)
    struct.pack_into(">H", head, 12, 2 if locked else 0)
    head[16:20] = b"MOBI"
    struct.pack_into(">I", head, 20, 232)
    struct.pack_into(">II", head, 84, 0, 0)
    struct.pack_into(">I", head, 128, 0x40)
    first = 78 + 8 * 2
    second = first + len(head) + len(exth)
    start = b"book".ljust(60, b"\0") + b"BOOKMOBI" + bytes(8) + struct.pack(">H", 2) + struct.pack(">IIII", first, 0, second, 0)
    return _write(path, start + bytes(head) + exth + bytes(5000))


def _bencode(value: object) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(map(_bencode, value)) + b"e"
    assert isinstance(value, dict)
    return b"d" + b"".join(_bencode(key) + _bencode(value[key]) for key in sorted(value)) + b"e"


def torrent(name: str, second: bool = False) -> bytes:
    """The content of a .torrent file, of version 2 when wanted."""
    kind: dict[bytes, object] = {b"meta version": 2, b"file tree": {}} if second else {b"pieces": bytes(20), b"length": 1000}
    return _bencode({b"announce": b"http://tracker.example/announce", b"info": {b"name": name.encode(), b"piece length": 16384, **kind}})


def nzb(name: str) -> bytes:
    return f'<?xml version="1.0"?>\n<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"><file subject="{name}"></file></nzb>'.encode()
