"""Relay one catalogue sample without sending the reader's headers to the publisher."""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from gleeman.catalog import Book, Catalog
from gleeman.words import title_key, words

AUDIBLE = "samples.audible.com"
APPLE = "audio-ssl.itunes.apple.com"
LIMIT = 12 * 1024 * 1024


async def _open(http: httpx.AsyncClient, url: httpx.URL, host: str, span: str = "") -> httpx.Response:
    headers = {"Accept-Encoding": "identity"}
    if span:
        headers["Range"] = span
    for _ in range(5):
        if url.scheme != "https" or url.host != host or url.port is not None or url.userinfo:
            break
        request = httpx.Request("GET", url, headers=headers)
        reply = await http.send(request, auth=None, stream=True, follow_redirects=False)
        if reply.next_request is None and reply.headers.get("content-encoding", "identity") == "identity":
            return reply
        await reply.aclose()
        if reply.next_request is None:
            break
        url = reply.next_request.url
    raise ValueError("Unexpected sample address or encoding")


def _matches(book: Book, result: dict[str, Any]) -> bool:
    title = result.get("collectionName") or result.get("trackName") or ""
    if not isinstance(title, str) or title_key(title) != title_key(book["title"]):
        return False
    artist = result.get("artistName")
    if not isinstance(artist, str) or not any(words(name) == words(artist) for name in book["authors"]):
        return False
    if not book["narrators"]:
        return True
    # Some listings name the reader only in the description. A shared title and author cannot distinguish voices.
    credit = result.get("narratorName") or result.get("narrator") or result.get("narrators")
    if isinstance(credit, list):
        credit = " ".join(name for name in credit if isinstance(name, str))
    if not credit and isinstance(description := result.get("description"), str):
        match = re.search(r"\b(?:read by|narrated by|narrator:)\s+([^<\n]+)", re.sub("<[^<>]*>", " ", description), re.I)
        credit = match[1] if match else ""
    if not isinstance(credit, str):
        return False
    names = f" {' '.join(words(credit))} "
    return all(f" {' '.join(words(name))} " in names for name in book["narrators"])


async def _apple(catalog: Catalog, book: Book) -> str:
    """Ask for a preview only on play, and only for this recording."""
    if not book["authors"]:
        return ""
    region = catalog.settings["books.region"]
    query = {"media": "audiobook", "term": f"{book['title']} {book['authors'][0]}", "country": "GB" if region == "uk" else region.upper(), "limit": 10}
    reply = await _open(catalog.http, httpx.URL("https://itunes.apple.com/search", params=query), "itunes.apple.com")
    try:
        if reply.status_code != 200:
            return ""
        data = bytearray()
        async for piece in reply.aiter_bytes():
            if len(data) + len(piece) > 1_000_000:
                return ""
            data.extend(piece)
        found = json.loads(data)
        if not isinstance(found, dict) or not isinstance(found.get("results"), list):
            return ""
        for item in found["results"]:
            if isinstance(item, dict) and isinstance(item.get("previewUrl"), str) and _matches(book, item):
                return str(item["previewUrl"])
        return ""
    finally:
        await reply.aclose()


def _response(reply: httpx.Response, host: str, span: str) -> Response:
    kind = reply.headers.get("content-type", "").split(";")[0].lower()
    if kind in ("application/octet-stream", ""):
        kind = "audio/mpeg" if host == AUDIBLE else "audio/mp4"
    kind = {"audio/x-m4a": "audio/mp4", "audio/m4a": "audio/mp4", "audio/mp3": "audio/mpeg"}.get(kind, kind)
    if kind not in ("audio/mpeg", "audio/mp4"):
        raise ValueError("No audio")

    headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    length = int(reply.headers.get("content-length", "0"))
    if reply.status_code == 206:
        match = re.fullmatch(r"bytes (\d{1,12})-(\d{1,12})/(\d{1,12})", reply.headers.get("content-range", ""))
        if not match or not span:
            raise ValueError("Missing byte range")
        start, end, total = map(int, match.groups())
        first, last = span[6:].split("-")
        wanted = int(first) if first else max(0, total - int(last))
        if not wanted == start <= end < total <= LIMIT or (first and last and end > int(last)):
            raise ValueError("Invalid byte range")
        if length and length != end - start + 1:
            raise ValueError("Wrong number of bytes")
        headers["Content-Range"] = match[0]
        length = end - start + 1
    elif reply.status_code != 200:
        raise ValueError("No sample")
    if not 0 <= length <= LIMIT:
        raise ValueError("Sample too large")
    if length:
        headers["Content-Length"] = str(length)
    return StreamingResponse(_audio(reply), reply.status_code, headers, kind)


async def _audio(reply: httpx.Response) -> AsyncIterator[bytes]:
    try:
        async with asyncio.timeout(45):
            size = 0
            async for piece in reply.aiter_bytes():
                size += len(piece)
                if size > LIMIT:
                    break
                yield piece
    except (httpx.HTTPError, TimeoutError):
        return  # The stream has already started.
    finally:
        await reply.aclose()


async def sample(catalog: Catalog, identity: str, request: Request) -> Response:
    """Only one range at a time. Safari asks for two bytes before it starts playing."""
    span = ",".join(request.headers.getlist("range"))
    if span and not re.fullmatch(r"bytes=(?:\d{1,12}-\d{0,12}|-\d{1,12})", span):
        return Response(status_code=416)
    try:
        async with asyncio.timeout(15):
            book = await catalog.preview(identity)
            if not book or not book.get("audiobook"):
                raise ValueError("No recording")
            address, host = book.get("sample_url"), AUDIBLE
            if not address:
                address, host = await _apple(catalog, book), APPLE
            if not isinstance(address, str) or not address:
                raise ValueError("No sample")
            reply = await _open(catalog.http, httpx.URL(address), host, span)
            if reply.status_code == 416:
                await reply.aclose()
                return Response(status_code=416)
            try:
                return _response(reply, host, span)
            except ValueError:
                await reply.aclose()
                raise
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
        raise HTTPException(404, "No sample.") from None
