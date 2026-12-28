import asyncio
import hashlib

import httpx
import media
import pytest

from gleeman import downloaders
from gleeman.downloaders import Parcel, client, fetch, magnet_hash, torrent_hash
from gleeman.indexers import Gone, Trouble

pytestmark = pytest.mark.anyio
TORRENTS = {"qbittorrent": "reader", "transmission": "", "deluge": ""}


@pytest.fixture(params=["qbittorrent", "transmission", "deluge", "sabnzbd", "nzbget"])
def downloads(request, environment):
    """Every download program once, with a parcel for it."""
    kind = request.param
    if kind in TORRENTS:
        environment |= {"GLEEMAN_TORRENT_TYPE": kind, "GLEEMAN_TORRENT_URL": f"http://{kind}", "GLEEMAN_TORRENT_USER": TORRENTS[kind]}
        data = media.torrent("Emma")
        return "torrent", Parcel("torrent", "Emma", data, hash=torrent_hash(data))
    environment |= {"GLEEMAN_USENET_TYPE": kind, "GLEEMAN_USENET_URL": f"http://{kind}", "GLEEMAN_USENET_USER": "reader", "GLEEMAN_USENET_PASSWORD": "nzbget-password"}
    return "usenet", Parcel("nzb", "Emma", media.nzb("Emma"))


async def test_the_way_of_a_download(downloads, program, world):
    protocol, parcel = downloads
    downloader = client(program.http, program.settings, protocol)
    assert downloader.service.lower() in (await downloader.test()).lower()
    handle = await downloader.add(parcel)
    job = world.jobs[handle]
    assert (await downloader.states([handle]))[handle].status == "downloading"

    job.progress = 0.25
    assert (await downloader.states([handle]))[handle].progress == 0.25
    job.state = "paused"
    paused = (await downloader.states([handle]))[handle]
    assert paused.status == "waiting" and paused.reason == f"paused in {downloader.service}"

    job.state, job.progress = "done", 1.0
    done = (await downloader.states([handle, "0" * 40]))
    assert list(done) == [handle] and done[handle].status == "done"
    assert done[handle].path == f"/downloads/{job.name}"

    await downloader.remove(handle, files=True)
    assert not world.jobs and await downloader.states([handle]) == {}
    await downloader.remove(handle, files=True)                 # it is gone already


async def test_the_same_torrent_twice(downloads, program, world):
    protocol, parcel = downloads
    if protocol == "torrent":
        downloader = client(program.http, program.settings, protocol)
        magnet = Parcel("magnet", "Emma", link=f"magnet:?xt=urn:btih:{parcel.hash}", hash=parcel.hash)
        assert await downloader.add(magnet) == await downloader.add(parcel) == parcel.hash
        assert len(world.jobs) == 1


async def test_a_wrong_password(downloads, program, environment):
    protocol, _ = downloads
    kind = environment[f"GLEEMAN_{protocol.upper()}_TYPE"]
    program.settings.fixed |= {f"{protocol}.password": "wrong", "usenet.key": "wrong"}
    if kind != "transmission":          # the pretended one has no password
        with pytest.raises((Trouble, httpx.HTTPStatusError)):
            await client(program.http, program.settings, protocol).test()


@pytest.fixture
def nzbget(environment):
    environment |= {"GLEEMAN_USENET_TYPE": "nzbget", "GLEEMAN_USENET_URL": "http://nzbget", "GLEEMAN_USENET_USER": "reader", "GLEEMAN_USENET_PASSWORD": "nzbget-password"}


@pytest.mark.parametrize("said, status, reason", [
    ("FAILURE/HEALTH", "failed", "the news servers do not have all of its parts"),
    ("FAILURE/PAR", "failed", "it is damaged and cannot be repaired"),
    ("WARNING/PASSWORD", "failed", "it is locked with a password"),
    ("DELETED/DUPE", "failed", "NZBGet reports deleted/dupe"),
    ("WARNING/SPACE", "stuck", "NZBGet has no space left"),
    ("WARNING/SCRIPT", "done", ""),             # a script of the user failed, and the files are there
])
async def test_the_words_of_nzbget(nzbget, program, world, said, status, reason):
    downloader = client(program.http, program.settings, "usenet")
    handle = await downloader.add(Parcel("nzb", "Emma", media.nzb("Emma")))
    world.jobs[handle].state, world.jobs[handle].said = "failed", said
    state = (await downloader.states([handle]))[handle]
    assert (state.status, state.reason) == (status, reason)


async def test_the_words_of_sabnzbd(program, world):
    downloader = client(program.http, program.settings, "usenet")
    handle = await downloader.add(Parcel("nzb", "Emma", media.nzb("Emma")))
    world.jobs[handle].state, world.jobs[handle].said = "failed", "Aborted, cannot be completed - https://sabnzbd.org/not-complete"
    assert (await downloader.states([handle]))[handle].reason == "the news servers do not have all of its parts"


@pytest.mark.parametrize("name", ["books", "complete"])
async def test_the_folder_of_all_downloads_stays(program, world, name):
    """A download with the name of the folder it lies in."""
    file, other = world.downloads / name / "x.epub", world.downloads / name / "Emma Bovary" / "y.epub"
    media.epub(other, "Emma Bovary", "Somebody")
    await client(program.http, program.settings, "usenet")._sweep(str(file), name)
    await client(program.http, program.settings, "usenet")._sweep(str(world.downloads), world.downloads.name)
    assert other.exists()


async def test_usenet_programs_leave_files_behind(program, world):
    """SABnzbd forgets a complete download but not its files."""
    downloader = client(program.http, program.settings, "usenet")
    handle = await downloader.add(Parcel("nzb", "Emma", media.nzb("Emma")))
    world.jobs[handle].state = "done"
    folder, other = world.downloads / "Emma", world.downloads / "Emma Bovary"
    media.epub(folder / "emma.epub", "Emma", "Jane Austen")
    media.epub(other / "x.epub", "Emma Bovary", "Somebody")
    await downloader.remove(handle, files=True)
    assert not folder.exists() and other.exists()


async def test_never_remove_a_folder_that_holds_a_library(program, world, tmp_path):
    downloader = client(program.http, program.settings, "usenet")
    for place in (tmp_path, tmp_path / "audiobooks"):
        await downloader._sweep(str(place), place.name)
    assert (tmp_path / "audiobooks").is_dir()


# What the sources send

def test_hashes():
    first, second = media.torrent("Emma"), media.torrent("Emma", second=True)
    info = first[first.index(b"4:info") + 6:-1]
    assert torrent_hash(first) == hashlib.sha1(info).hexdigest()
    assert torrent_hash(second) == hashlib.sha256(second[second.index(b"4:info") + 6:-1]).hexdigest()[:40]
    assert magnet_hash("magnet:?xt=urn:btih:" + "AB" * 20) == "ab" * 20
    assert magnet_hash("magnet:?xt=urn:btih:MFRGGZDFMZTWQ2LKNNWG23TPOBYXE43U&dn=x") == b"abcdefghijklmnopqrst".hex()         # the older way of writing
    for damaged in (b"", b"<html>", first[:60], b"d" * 5000):
        with pytest.raises(Gone):
            torrent_hash(damaged)
    with pytest.raises(Gone):
        magnet_hash("magnet:?xt=urn:sha1:x")


def test_a_torrent_file_that_would_be_read_for_ever():
    """A length below zero sends the reading backwards, and anybody can put such a file on a public tracker."""
    with pytest.raises(Gone, match="damaged"):
        torrent_hash(b"d1:a-3:xxxxxxxxxxxxe")


@pytest.mark.parametrize("answer, problem, text", [
    (httpx.Response(404), Gone, "does not have it any more"),
    (httpx.Response(500), Trouble, "answers with error 500"),
    (httpx.Response(200, text="Daily limit reached"), Trouble, "daily limit"),
    (httpx.Response(302, headers={"location": "/again"}), Trouble, "round in circles"),
    (httpx.Response(302, headers={"location": "http://[nowhere"}), Gone, "makes no sense"),
    (httpx.Response(302, headers={"location": "http://source:99999/"}), Gone, "makes no sense"),
])
async def test_sources_that_send_something_else(answer, problem, text):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: answer)) as http:
        with pytest.raises(problem, match=text) as caught:
            await fetch(http, "http://source/download", "usenet", "Emma", "http://source")
    assert type(caught.value) is problem


async def test_a_source_that_sends_without_end(monkeypatch):
    """Each part arrives in time and the whole never does. All searches would wait for it."""
    monkeypatch.setattr(downloaders, "PATIENCE", 0.2, raising=False)

    async def drip():
        for _ in range(100):
            await asyncio.sleep(0.02)
            yield b"<"
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=drip()))) as http:
        with pytest.raises(Trouble, match="did not answer in time"):
            await fetch(http, "http://source/download", "usenet", "Emma", "http://source")


async def test_a_redirect_to_a_magnet_link():
    link = "magnet:?xt=urn:btih:" + "ab" * 20
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(301, headers={"location": link}))) as http:
        parcel = await fetch(http, "http://source/download", "torrent", "Emma", "http://source")
    assert (parcel.kind, parcel.link, parcel.hash) == ("magnet", link, "ab" * 20)


@pytest.mark.parametrize("protocol, address, works", [
    ("usenet", "93.184.215.14", True), ("usenet", "192.168.1.1", False), ("usenet", "127.0.0.1", False), ("torrent", "93.184.215.14", False)])
async def test_redirects_away_from_prowlarr(monkeypatch, protocol, address, works):
    """Prowlarr sends us to the Usenet site itself, unless it is told to load the file for us."""
    calls = []

    def respond(request):
        calls.append(request.url.host)
        return httpx.Response(200, content=media.nzb("Test")) if len(calls) > 1 else httpx.Response(302, headers={"location": "https://site.example/api?t=get"})

    async def lookup(*_, **__):
        return [(2, 1, 6, "", (address, 443))]
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        if works:
            assert (await fetch(http, "http://source/download", protocol, "Test", "http://source")).kind == "nzb"
        else:
            with pytest.raises(Gone):
                await fetch(http, "http://source/download", protocol, "Test", "http://source")
    assert calls == (["source", "site.example"] if works else ["source"])


async def test_a_release_address_that_never_was_prowlarrs():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=media.nzb("Test")))) as http:
        with pytest.raises(Gone):
            await fetch(http, "https://site.example/download", "usenet", "Test", "http://source")


async def test_untrusted_download_paths(program, world):
    own = world.downloads / "Test Book"
    own.mkdir()
    file = own / "keep.txt"
    file.touch()
    await client(program.http, program.settings, "usenet")._sweep(str(world.downloads / ".." / world.downloads.name / own.name), own.name)
    assert file.exists()


def test_truncated_torrent_after_metadata():
    with pytest.raises(Gone):
        torrent_hash(media.torrent("Sky")[:-1])


async def test_download_errors_leave_addresses_out_of_history(program, world):
    downloader = client(program.http, program.settings, "usenet")
    handle = await downloader.add(Parcel("nzb", "Test", media.nzb("Test")))
    world.jobs[handle].state, world.jobs[handle].said = "failed", "Rejected by HTTPS://service.example/private"
    state = (await downloader.states([handle]))[handle]
    assert "service.example" not in state.reason and state.reason
