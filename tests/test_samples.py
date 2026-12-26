import json

import httpx
import pytest
from test_web import sign_in
from world import recording

from gleeman import samples
from gleeman.catalog import from_audible

pytestmark = pytest.mark.anyio
PATH = "/api/sample/a:B000000001"
CLIP = "https://samples.audible.com/clip.mp3"


@pytest.fixture
async def book(program, page):
    await sign_in(page)

    def save(url=CLIP, **changes):
        item = recording("B000000001", "Six Rainy Months", "Ann Spring", narrators=[{"name": "Bea Stone"}])
        program.store.keep("book:a:B000000001", from_audible(item) | {"sample_url": url} | changes, 60)
    return save


async def test_seek_in_a_sample(page, book, world, monkeypatch):
    book()

    def clip(request, path):
        assert "cookie" not in request.headers
        assert request.headers["range"] == "bytes=0-1"
        if path == "/clip.mp3":
            return httpx.Response(302, headers={"Location": "/first.mp3"})
        return httpx.Response(206, content=b"ab", headers={"Content-Type": "application/octet-stream", "Content-Range": "bytes 0-1/100"})

    monkeypatch.setattr(world, "_samples_audible_com", clip, raising=False)
    answer = await page.get(PATH, headers={"Range": "bytes=0-1"})
    assert answer.status_code == 206 and answer.content == b"ab"
    assert answer.headers["content-type"] == "audio/mpeg"
    assert answer.headers["content-range"] == "bytes 0-1/100" and answer.headers["content-length"] == "2"
    assert answer.headers["accept-ranges"] == "bytes" and answer.headers["cache-control"] == "no-store"
    assert (await page.get(PATH, headers={"Range": "bytes=0-1,4-"})).status_code == 416
    monkeypatch.setattr(world, "_samples_audible_com", lambda *_: httpx.Response(206, content=b"ab", headers={"Content-Range": "bytes 2-3/100"}))
    assert (await page.get(PATH, headers={"Range": "bytes=0-1"})).status_code == 404


async def test_trust_only_the_sample_host_on_every_hop(page, book, world, monkeypatch):
    for address in ("https://samples.audible.com.example/clip", "https://samples.audible.com:444/clip", "http://samples.audible.com/clip"):
        book(address)
        assert (await page.get(PATH)).status_code == 404
    book()
    monkeypatch.setattr(world, "_samples_audible_com", lambda *_: httpx.Response(302, headers={"Location": "//elsewhere.example/clip"}), raising=False)
    assert (await page.get(PATH)).status_code == 404
    assert sum("samples.audible.com" in call for call in world.calls) == 1


async def test_missing_sample(page, book, world, monkeypatch):
    book("")
    monkeypatch.setattr(world, "_itunes_apple_com", lambda *_: {"results": []}, raising=False)
    assert (await page.get(PATH)).status_code == 404
    book("", audiobook=False)
    assert (await page.get(PATH)).status_code == 404
    assert world.calls.count("GET itunes.apple.com/search") == 1


async def test_sample_size_limit_with_and_without_a_length(page, book, world, monkeypatch):
    book()
    monkeypatch.setattr(samples, "LIMIT", 4)
    monkeypatch.setattr(world, "_samples_audible_com", lambda *_: httpx.Response(200, content=b"12345"), raising=False)
    assert (await page.get(PATH)).status_code == 404

    class Pieces(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"1234"
            yield b"5"
            pytest.fail("Still downloading")

    monkeypatch.setattr(world, "_samples_audible_com", lambda *_: httpx.Response(200, stream=Pieces()))
    assert (await page.get(PATH)).content == b"1234"


async def test_preview_of_this_recording_only(page, book, world, monkeypatch):
    book("")
    result = {"collectionName": "Six Rainy Months (Unabridged)", "artistName": "Ann Spring", "description": "Read by Bea Stone",
              "previewUrl": "https://audio-ssl.itunes.apple.com/right.m4a"}
    others = [result | wrong | {"previewUrl": "https://audio-ssl.itunes.apple.com/other.m4a"} for wrong in
              ({"collectionName": "Seven Rainy Months"}, {"artistName": "Ann Winter"}, {"description": "Read by Bea Snow"}, {"description": ""})]
    monkeypatch.setattr(world, "_itunes_apple_com", lambda *_: {"results": [*others, result]}, raising=False)
    monkeypatch.setattr(world, "_audio_ssl_itunes_apple_com", lambda _, path: httpx.Response(200, content=path.encode(), headers={"Content-Type": "audio/x-m4a"}), raising=False)
    answer = await page.get(PATH)
    assert answer.content == b"/right.m4a" and answer.headers["content-type"] == "audio/mp4"
    result["previewUrl"] = "https://elsewhere.example/other.m4a"
    assert (await page.get(PATH)).status_code == 404


async def test_choose_only_a_recording_of_this_book(page, book, program, world):
    world.recordings = [
        recording("B000000001", "Rainfall", "Iva Black", 450, narrators=[{"name": "Lia Frost"}]),
        recording("B000000002", "Rainfall (Dramatized Adaptation)", "Iva Black", 160, narrators=[{"name": "Penn Carr"}],
                  sample_url=CLIP, release_date="2021-02-17"),
        recording("B000000003", "Rainfall", "Iva Black", 300, narrators=[{"name": "Virtual Voice"}]),
    ]
    search = await page.get("/api/search", params={"q": "Rainfall"})
    assert "sample_url" not in search.text
    (book,) = search.json()
    primary, cast = (await page.get(f"/api/book/{book['id']}")).json()["recordings"]
    assert primary["id"] == book["id"] and cast["year"] == 2021
    assert (await program.catalog.preview(cast["id"]))["sample_url"] == CLIP
    ask = {"book": book["id"], "kinds": ["audiobook"]}
    assert (await page.post("/api/requests", json=ask | {"recording": "a:B000000003"})).status_code == 422
    (row,) = (await page.post("/api/requests", json=ask | {"recording": cast["id"]})).json()
    assert row["narrators"] == ["Penn Carr"]
    saved = json.loads(program.desk.show(row["id"])["book"])
    assert saved["recording"] == cast["id"] and saved["minutes"] == 160 and saved["dramatized"]
    assert (await page.get(f"/api/book/{book['id']}")).json()["asked"]["audiobook"]["recording"] == cast["id"]


async def test_a_shelf_with_only_one_of_two_voices(page, book, world):
    book()
    world.recordings = [
        recording("B000000002", "Six Rainy Months", "Ann Spring", 270, narrators=[{"name": "Lily Cobble"}]),
        recording("B000000003", "Six Rainy Months", "Ann Spring", 305, language="french"),
        recording("B000000004", "Six Rainy Months", "Sam Candle", 305),
    ]
    details = (await page.get("/api/book/a:B000000001")).json()
    assert [edition["id"] for edition in details["recordings"]] == ["a:B000000001", "a:B000000002"]
    assert not any("itunes" in call for call in world.calls)
