"""Everything the program talks to, in memory. The answers have the form that the real services gave."""

import base64
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import httpx
import media

from gleeman.downloaders import torrent_hash

MB = 1_000_000


def recording(asin: str, title: str, author: str, minutes: int = 300, **more: Any) -> dict[str, Any]:
    """An entry of Audible's catalogue."""
    return {"asin": asin, "title": title, "authors": [{"name": name} for name in author.split(", ")], "narrators": [{"name": "A. Reader"}], "runtime_length_min": minutes,
            "language": "english", "format_type": "unabridged", "content_type": "Product", "content_delivery_type": "MultiPartBook", "release_date": "2020-05-05",
            "product_images": {"500": f"https://m.media-amazon.com/images/{asin}._SL500_.jpg"}, "publisher_summary": "<p>A book.</p>",
            "rating": {"overall_distribution": {"average_rating": 4.4, "num_ratings": 900}}} | more


def work(key: str, title: str, author: str, year: int, **more: Any) -> dict[str, Any]:
    """An entry of Open Library's catalogue."""
    return {"key": f"/works/{key}", "title": title, "author_name": [author], "first_publish_year": year, "language": ["eng"], "cover_i": 12, "edition_count": 40,
            "ratings_average": 4.1, "ratings_count": 80, "readinglog_count": 900} | more


@dataclass
class Offer:
    """A release at one of the sources, and what comes out of its download."""
    name: str
    size: int
    make: Callable[[Path], object]
    torrent: bool = False
    category: int = 3030
    seeders: int = 20
    grabs: int = 5
    magnet: bool = False
    answer: httpx.Response | None = None        # what the source sends instead of the file


@dataclass
class Job:
    """A download in one of the programs."""
    handle: str
    name: str
    folder: str
    progress: float = 0.0
    state: str = "running"          # running, paused, error, done or failed
    said: str = ""


class World:
    THERE = "/downloads"            # the download programs' own name for the folder

    def __init__(self, folder: Path):
        self.downloads = folder / "downloads"
        self.offers: list[Offer] = []
        self.jobs: dict[str, Job] = {}
        self.recordings: list[dict[str, Any]] = []
        self.works: list[dict[str, Any]] = []
        self.library: list[dict[str, Any]] = []         # what Audiobookshelf shows
        self.issues: list[str] = []                     # what Mylar3 has of a comic
        self.comic = ""                                 # and whether it looks for more: Active, Paused or Loading
        self.comics = [{"comicid": "1234", "name": "Little Nemo", "comicyear": "1905", "publisher": "Herald", "issues": "3", "deck": " ", "description": "<p>He dreams.</p>",
                        "comicimage": "https://comicvine.gamespot.com/a/uploads/scale_large/x.jpg"}, {"comicid": None, "name": "broken"}]
        self.shelved: list[tuple[str, str]] = []        # who put which book on a shelf of Calibre-Web
        self.messages: list[dict[str, Any]] = []        # what arrived on somebody's phone
        self.asked: list[tuple[int, str, str]] = []     # questions to the sources
        self.calls: list[str] = []
        self.broken: dict[str, int | type[httpx.TransportError]] = {}       # services that answer with an error or not at all

    def handle(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        self.calls.append(f"{request.method} {host}{path}")
        problem = self.broken.get(host) or self.broken.get(host + path)
        if isinstance(problem, int):
            return httpx.Response(problem)
        if problem:
            raise problem("The key in this text is secret-key", request=request)
        answer = getattr(self, "_" + re.sub(r"\W", "_", host))(request, path)
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    # The sources

    def _prowlarr(self, request: httpx.Request, path: str) -> Any:
        query = request.url.params
        if path == "/download":
            offer = self.offers[int(query["id"])]
            if offer.answer is not None:
                return offer.answer
            if offer.magnet:
                return httpx.Response(301, headers={"location": f"magnet:?xt=urn:btih:{torrent_hash(media.torrent(offer.name))}&dn=x"})
            return httpx.Response(200, content=media.torrent(offer.name) if offer.torrent else media.nzb(offer.name))
        if request.headers.get("x-api-key") != "prowlarr-key":
            return httpx.Response(401)
        books, films = {"categories": [{"id": 3000}, {"id": 7000}]}, {"categories": [{"id": 2000}]}
        if path == "/api/v1/indexer":
            return [{"id": 1, "name": "News", "enable": True, "protocol": "usenet", "capabilities": books}, {"id": 2, "name": "Torrents", "enable": True, "protocol": "torrent", "capabilities": books},
                    {"id": 3, "name": "Films", "enable": True, "protocol": "torrent", "capabilities": films}, {"id": 4, "name": "Old", "enable": False, "protocol": "usenet", "capabilities": books}]
        if path == "/api/v1/search":
            source, asked = int(query["indexerIds"]), query["query"].lower()
            self.asked.append((source, asked, query.get("categories", "")))
            if problem := self.broken.get(f"source {source}"):
                if isinstance(problem, int):
                    return httpx.Response(problem)
                raise problem("too slow", request=request)
            return [{"title": offer.name, "size": offer.size, "protocol": "torrent" if offer.torrent else "usenet", "grabs": offer.grabs, "guid": f"guid-{number}",
                     "categories": [{"id": offer.category}], "downloadUrl": f"http://prowlarr/download?id={number}&apikey=secret-key", **({"seeders": offer.seeders} if offer.torrent else {})}
                    for number, offer in enumerate(self.offers)
                    if offer.torrent == (source == 2) and set(re.findall(r"\w+", asked)) <= set(re.findall(r"\w+", offer.name.lower()))]
        return {"version": "2.6.5"}

    # The download programs

    def _start(self, handle: str, name: str) -> Job:
        folder = self.downloads / name
        return self.jobs.setdefault(handle, Job(handle, name, f"{self.THERE}/{folder.name}"))

    def finish(self, state: str = "done", said: str = "") -> None:
        """Every running download ends."""
        for job in self.jobs.values():
            if job.state == "running":
                job.progress, job.state, job.said = 1.0, state, said
                offer = next((offer for offer in self.offers if job.name in (offer.name, torrent_hash(media.torrent(offer.name)))), None)
                if offer and state == "done":
                    offer.make(self.downloads / job.name)

    def _remove(self, handle: str, files: bool) -> None:
        job = self.jobs.pop(handle, None)
        if job and files:
            for path in sorted((self.downloads / job.name).rglob("*"), reverse=True):
                path.unlink() if path.is_file() else path.rmdir()
            if (self.downloads / job.name).is_dir():
                (self.downloads / job.name).rmdir()

    def _sabnzbd(self, request: httpx.Request, _: str) -> Any:
        form = _form(request)
        if form["apikey"] != "sabnzbd-key":
            return httpx.Response(403, text="API Key Incorrect")
        if form["mode"] == "version":
            return {"version": "5.2.0"}
        if form["mode"] == "get_cats":
            return {"categories": ["*", "books"]}
        if form["mode"] == "addfile":
            return {"status": True, "nzo_ids": [self._start(f"nzo-{len(self.jobs) + 1}", form["nzbname"]).handle]}
        queue = form["mode"] == "queue"
        jobs = [job for job in self.jobs.values() if (job.state in ("running", "paused")) == queue]
        if form.get("name") == "delete":            # leaves the files of a complete download
            found = any(job.handle == form["value"] for job in jobs)
            if found:
                self._remove(form["value"], queue)
            return {"status": found}
        chosen = [job for job in jobs if job.handle in form["nzo_ids"].split(",")]
        if queue:
            return {"queue": {"paused": False, "slots": [{"nzo_id": job.handle, "status": "Paused" if job.state == "paused" else "Downloading", "percentage": str(int(100 * job.progress))} for job in chosen]}}
        return {"history": {"slots": [{"nzo_id": job.handle, "name": job.name, "status": "Completed" if job.state == "done" else "Failed", "storage": job.folder if job.state == "done" else "",
                                       "fail_message": job.said} for job in chosen]}}

    def _nzbget(self, request: httpx.Request, _: str) -> Any:
        if request.headers.get("authorization") != "Basic " + base64.b64encode(b"reader:nzbget-password").decode():
            return httpx.Response(401)
        call = json.loads(request.content)
        method, values = call["method"], call["params"]
        result: Any = True
        if method == "version":
            result = "26.3"
        elif method == "append":
            assert len(values) == 11 and b"<nzb" in base64.b64decode(values[1])
            result = int(self._start(str(len(self.jobs) + 1), values[0].removesuffix(".nzb")).handle)
        elif method == "status":
            result = {"DownloadPaused": False}
        elif method == "listgroups":
            result = [{"NZBID": int(job.handle), "Status": "PAUSED" if job.state == "paused" else "DOWNLOADING", "FileSizeHi": 1, "FileSizeLo": 0, "RemainingSizeHi": 0,
                       "RemainingSizeLo": int((1 - job.progress) * 2**32) % 2**32} for job in self.jobs.values() if job.state in ("running", "paused")]
        elif method == "history":
            result = [{"NZBID": int(job.handle), "Name": job.name, "Status": "SUCCESS/HEALTH" if job.state == "done" else job.said, "DestDir": job.folder, "FinalDir": ""}
                      for job in self.jobs.values() if job.state in ("done", "failed")]
        elif method == "editqueue":
            job = self.jobs.get(str(values[2][0]))
            result = bool(job) and (values[0] == "GroupFinalDelete") == (job is not None and job.state in ("running", "paused"))
            if result:
                self._remove(str(values[2][0]), values[0] == "GroupFinalDelete")
        return {"version": "1.1", "id": 1, "result": result}

    def _qbittorrent(self, request: httpx.Request, path: str) -> Any:
        form = _form(request)
        if path == "/api/v2/auth/login":
            good = form == {"username": "reader", "password": "torrent-password"}
            return httpx.Response(204, headers={"set-cookie": "QBT_SID_8080=signed-in; path=/"}) if good else httpx.Response(401)
        if "signed-in" not in request.headers.get("cookie", ""):
            return httpx.Response(403, text="Forbidden")
        if path == "/api/v2/app/version":
            return httpx.Response(200, text="v5.3.1")
        if path == "/api/v2/torrents/add":
            handle = _hash(form)
            if handle in self.jobs:
                return httpx.Response(409, text="Conflict")
            self._start(handle, form.get("file name", handle).removesuffix(".torrent"))
            return httpx.Response(200, text="Ok.")
        if path == "/api/v2/torrents/delete":
            self._remove(form["hashes"], form["deleteFiles"] == "true")
            return httpx.Response(200)
        states = {"running": "downloading", "paused": "stoppedDL", "error": "error", "done": "stalledUP"}
        return [{"hash": job.handle, "name": job.name, "progress": job.progress, "state": states[job.state], "save_path": self.THERE, "content_path": job.folder}
                for job in self.jobs.values() if job.handle in request.url.params["hashes"].split("|")]

    def _transmission(self, request: httpx.Request, _: str) -> Any:
        if request.headers.get("x-transmission-session-id") != "session":
            return httpx.Response(409, headers={"x-transmission-session-id": "session"})
        call = json.loads(request.content)
        method, values, result = call["method"], call["arguments"], {}
        if method == "session-get":
            result = {"version": "4.1.5 (004527f8d1)"}
        elif method == "torrent-add":
            handle = _hash({"urls": values["filename"]} if "filename" in values else {"torrents": base64.b64decode(values["metainfo"])})
            result = {"torrent-duplicate" if handle in self.jobs else "torrent-added": {"hashString": handle}}
            self._start(handle, handle)
        elif method == "torrent-get":
            result = {"torrents": [{"hashString": job.handle, "name": job.name, "downloadDir": self.THERE, "percentDone": job.progress, "leftUntilDone": int(1000 * (1 - job.progress)),
                                    "metadataPercentComplete": 1.0, "error": 3 if job.state == "error" else 0, "errorString": job.said,
                                    "status": {"running": 4, "paused": 0, "error": 0, "done": 6}[job.state]} for job in self.jobs.values() if job.handle in values["ids"]]}
        elif method == "torrent-remove":
            self._remove(values["ids"][0], values["delete-local-data"])
        return {"arguments": result, "result": "success"}

    def _deluge(self, request: httpx.Request, _: str) -> Any:
        call = json.loads(request.content)
        method, values, result = call["method"], call["params"], None
        if method == "auth.login":
            good = values == ["torrent-password"]
            return httpx.Response(200, json={"result": good, "error": None, "id": 1}, headers={"set-cookie": "_session_id=signed-in; path=/json"} if good else {})
        if "signed-in" not in request.headers.get("cookie", ""):
            return {"result": None, "error": {"message": "Not authenticated", "code": 1}, "id": 1}
        if method == "web.connected":
            result = True
        elif method == "daemon.get_version":
            result = "2.2.0"
        elif method == "core.get_enabled_plugins":
            result = ["Label"]
        elif method == "label.get_labels":
            result = ["books"]
        elif method in ("core.add_torrent_file", "core.add_torrent_magnet"):
            result = _hash({"urls": values[0]} if method.endswith("magnet") else {"torrents": base64.b64decode(values[1])})
            self._start(result, result)
        elif method == "core.get_torrents_status":
            states = {"running": "Downloading", "paused": "Paused", "error": "Error", "done": "Seeding"}
            result = {job.handle: {"name": job.name, "save_path": self.THERE, "progress": 100 * job.progress, "is_finished": job.state == "done", "state": states[job.state], "message": job.said or "OK"}
                      for job in self.jobs.values() if job.handle in values[0]["id"]}
        elif method == "core.remove_torrent":
            self._remove(*values)
        return {"result": result, "error": None, "id": 1}

    # The libraries

    def _audiobookshelf(self, request: httpx.Request, path: str) -> Any:
        if request.headers.get("authorization") != "Bearer shelf-key":
            return httpx.Response(401)
        if path == "/api/libraries":
            return {"libraries": [{"id": "lib", "mediaType": "book", "folders": [{"fullPath": "/audiobooks"}], "settings": {"disableWatcher": False}}, {"id": "pod", "mediaType": "podcast", "folders": []}]}
        if path == "/api/me":
            return {"username": "root", "type": "root"}
        if path == "/api/watcher/update":
            _, _, author, title, _ = json.loads(request.content)["path"].split("/")
            self.owns(title, author, 300)
            return httpx.Response(200)
        assert path == "/api/libraries/lib/items"
        return {"results": self.library}

    def owns(self, title: str, author: str, minutes: float, **metadata: str) -> None:
        self.library.append({"id": f"item-{len(self.library) + 1}", "path": f"/audiobooks/{author}/{title}",
                             "media": {"numTracks": 1, "duration": minutes * 60, "metadata": {"title": title, "authorName": author, **metadata}}})

    def _calibre_web(self, request: httpx.Request, path: str) -> Any:
        # A Python web server, and with it Calibre-Web, reads a header as Latin-1.
        name = next(value for key, value in request.headers.raw if key.lower() == b"x-remote-user").decode("latin-1")
        if path.startswith("/shelf/add/"):
            assert request.headers["x-csrftoken"] == "token" and request.headers["x-requested-with"] == "XMLHttpRequest"
            self.shelved.append((name, path.rsplit("/", 1)[-1]))
            return httpx.Response(204)
        if name not in ("ada", "bob", "Zoë"):
            return httpx.Response(302, headers={"location": "/login"})
        return httpx.Response(200, text=f'<input type="hidden" name="csrf_token" value="token"><a id="top_user" href="/me"><span></span> <span>{name}</span></a>'
                                        '<a href="/shelf/7"><span class="glyphicon"></span> Kobo &amp; more (3)</a>')

    def _mylar(self, request: httpx.Request, _: str) -> Any:
        query = request.url.params
        if query["apikey"] != "mylar-key":
            return {"success": False, "error": {"code": 460, "message": "Incorrect API key"}}
        if query["cmd"] == "findComic":
            return self.comics
        if query["cmd"] == "getIndex":
            return {"success": True, "data": [{"id": "1234", "name": "Little Nemo"}]}
        if query["cmd"] == "getComic":
            return {"success": True, "data": {"comic": [{"name": "Little Nemo", "status": self.comic}] if self.comic else [], "issues": [{"status": status} for status in self.issues]}}
        if query["cmd"] in ("pauseComic", "resumeComic"):
            self.comic = "Paused" if query["cmd"] == "pauseComic" else "Active"
            return httpx.Response(200, text="OK")
        if query["cmd"] == "addComic":
            if self.comic:
                return {"success": False, "error": {"code": 460, "message": "It is there already"}}
            self.comic = "Active"
        return {"success": True, "data": {"current_version": "0123456789abcdef"} if query["cmd"] == "getVersion" else "OK"}

    # The catalogues

    def _api_audible_com(self, request: httpx.Request, path: str) -> Any:
        query = request.url.params
        if path.endswith("/categories"):
            return {"categories": [{"id": "18580606011", "name": "Mystery"}, {"id": "18580491011", "name": "Erotica"}]}
        if identity := re.search(r"/products/(\w+)$", path):
            return {"product": next((entry for entry in self.recordings if entry["asin"] == identity.group(1)), {})}
        if "asins" in query:
            return {"products": [entry for entry in self.recordings if entry["asin"] in query["asins"].split(",")]}
        if int(query.get("page", 0)):
            return {"products": []}
        asked = " ".join(query.get(name, "") for name in ("keywords", "title", "author"))
        return {"products": [entry for entry in self.recordings if entry["content_type"] != "Series" and _within(asked, entry["title"], *(person["name"] for person in entry["authors"]))]}

    def _openlibrary_org(self, request: httpx.Request, path: str) -> Any:
        if path.startswith("/works/"):
            return {"description": {"value": "From the library.\n----------\nMore"}}
        asked = request.url.params["q"]
        if asked.startswith(("isbn:", "key:")):
            return {"docs": [entry for entry in self.works if entry["key"] == asked[4:] or asked[5:] in entry.get("isbn", [])]}
        return {"docs": [entry for entry in self.works if _within(asked, entry["title"], *entry["author_name"])]}

    def _m_media_amazon_com(self, request: httpx.Request, _: str) -> httpx.Response:
        return httpx.Response(200, content=b"\xff\xd8\xff" + bytes(3000), headers={"content-type": "image/jpeg"})

    _comicvine_gamespot_com = _m_media_amazon_com

    # Messages

    def _ntfy_sh(self, request: httpx.Request, _: str) -> Any:
        self.messages.append(json.loads(request.content))
        return {}

    def _somewhere_example(self, request: httpx.Request, path: str) -> Any:
        self.messages.append({"path": path, **json.loads(request.content)})
        return {}

    _discord_com = _api_telegram_org = _somewhere_example


def _within(asked: str, *texts: str) -> bool:
    return set(re.findall(r"\w+", asked.lower())) <= set(re.findall(r"\w+", " ".join(texts).lower()))


def _hash(form: dict[str, Any]) -> str:
    return re.search(r"btih:(\w+)", form["urls"]).group(1) if "urls" in form else torrent_hash(form["torrents"])


def _form(request: httpx.Request) -> dict[str, Any]:
    """The fields of a form, and the file in it."""
    if not request.headers.get("content-type", "").startswith("multipart/"):
        return dict(parse_qsl(request.content.decode(), keep_blank_values=True))
    found: dict[str, Any] = {}
    mark = b"--" + request.headers["content-type"].split("boundary=")[1].encode()
    for part in request.content.split(mark)[1:-1]:
        head, _, body = part.strip(b"\r\n").partition(b"\r\n\r\n")
        name = re.search(r'name="([^"]*)"', head.decode())[1]
        if file := re.search(r'filename="([^"]*)"', head.decode()):
            found |= {name: body, "file name": file.group(1)}
        else:
            found[name] = body.decode()
    return found
