"""Hand releases to a download program and ask how they are doing."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import re
import shutil
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from gleeman import NAME
from gleeman.config import Settings
from gleeman.indexers import Gone, Trouble, trouble

LARGEST = 40_000_000        # bytes of a .torrent or .nzb file
PATIENCE = 600              # seconds to get one, however slowly it comes


@dataclass
class Parcel:
    """What a source hands out: a magnet link, or the content of a .torrent or .nzb file."""
    kind: str               # magnet, torrent or nzb
    name: str
    data: bytes = b""
    link: str = ""
    hash: str = ""


@dataclass
class State:
    status: str             # downloading, waiting (paused or in a queue), stuck (the program has a problem of its own), done or failed
    progress: float = 0.0
    path: str = ""
    reason: str = ""        # why it waits, is stuck, or failed


def _end(data: bytes, at: int) -> int:
    """Where the bencoded value that begins at this place ends."""
    if data[at:at + 1] == b"i":
        return data.index(b"e", at) + 1
    if data[at:at + 1] in (b"l", b"d"):
        at += 1
        while data[at:at + 1] != b"e":
            at = _end(data, at)
        return at + 1
    colon = data.index(b":", at, at + 12)
    if not data[at:colon].isdigit():        # int() also takes "-3", and the reading would go back and forth for ever
        raise ValueError
    end = colon + 1 + int(data[at:colon])
    if end > len(data):
        raise ValueError
    return end


def torrent_hash(data: bytes) -> str:
    """The info hash of a .torrent file."""
    try:
        if data[:1] != b"d":
            raise ValueError
        at, info = 1, b""
        while data[at:at + 1] != b"e":
            if not data[at:at + 1].isdigit():
                raise ValueError
            value = _end(data, at)
            end = _end(data, value)
            if data[at:value] == b"4:info":
                if info or data[value:value + 1] != b"d":
                    raise ValueError
                info = data[value:end]
            at = end
        if info and at == len(data) - 1:
            # Version 2 torrents without the old piece list are known by the shortened SHA-256.
            return hashlib.sha1(info, usedforsecurity=False).hexdigest() if b"6:pieces" in info else hashlib.sha256(info).hexdigest()[:40]
    except (ValueError, IndexError, RecursionError):
        pass
    raise Gone("The source sent a damaged torrent file.")


def magnet_hash(link: str) -> str:
    found = re.search(r"urn:btih:([0-9a-fA-F]{40}|[A-Za-z2-7]{32})", link)
    if not found:
        raise Gone("The source sent a magnet link without a usable hash.")
    text = found.group(1)
    return text.lower() if len(text) == 40 else base64.b32decode(text.upper()).hex()


async def _public(url: httpx.URL) -> bool:
    """Whether a name leads to the internet, and not to a device at home."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(url.host, url.port or url.scheme, type=socket.SOCK_STREAM)
    except OSError:
        raise Trouble("The source cannot be reached.") from None
    return all(ipaddress.ip_address(entry[4][0]).is_global for entry in found)


async def fetch(http: httpx.AsyncClient, link: str, protocol: str, name: str, source: str) -> Parcel:
    """Load a release's file. Prowlarr answers some links with a redirect to a magnet link or to a Usenet site. Raises Gone when another try makes no sense, and Trouble when it does."""
    try:
        base = httpx.URL(source)
        async with asyncio.timeout(PATIENCE):     # every search waits for this
            for hops in range(6):
                if protocol == "torrent" and link.startswith("magnet:"):
                    return Parcel("magnet", name, link=link, hash=magnet_hash(link))
                url = httpx.URL(link)
                if url.userinfo or url.scheme not in ("http", "https"):
                    raise Gone("The download address is outside Prowlarr.")
                if (url.scheme, url.netloc) == (base.scheme, base.netloc):
                    if not url.path.startswith(base.path.rstrip("/") + "/") or ".." in url.path.split("/"):
                        raise Gone("The download address is outside Prowlarr.")
                elif protocol != "usenet" or not hops or not await _public(url):      # Prowlarr sends us to the Usenet site itself. A torrent site would see the address of this house.
                    raise Gone("The download address is outside Prowlarr.")
                async with http.stream("GET", url, timeout=httpx.Timeout(20, read=150), follow_redirects=False) as answer:
                    if answer.is_redirect:
                        link = urljoin(link, answer.headers["location"])
                        _ = urlsplit(link).port    # raises for an address that no connection can go to
                        continue
                    if answer.status_code in (404, 410):
                        raise Gone("The source does not have it any more.")
                    answer.raise_for_status()
                    content = bytearray()
                    async for part in answer.aiter_bytes():
                        if len(content) + len(part) > LARGEST:
                            raise Gone("The source sent a file that is far too large.")
                        content.extend(part)
                    data = bytes(content)
                if protocol == "torrent":
                    return Parcel("torrent", name, data=data, hash=torrent_hash(data))
                if b"<nzb" not in data[:4000]:
                    raise Trouble("The source sent something else than an NZB file. Perhaps its daily limit is reached.")
                return Parcel("nzb", name, data=data)
    except TimeoutError:
        raise Trouble("The source did not answer in time.") from None
    except ValueError:
        raise Gone("The source sent an address that makes no sense.") from None
    except (httpx.HTTPError, httpx.InvalidURL, KeyError) as error:
        raise trouble("The source", error) from None
    raise Trouble("The source sent us round in circles.")


def _message(text: Any) -> str:
    """Addresses in a download error can contain credentials."""
    return re.split(r"(?:https?|magnet):", str(text), maxsplit=1, flags=re.I)[0].rstrip(" -")[:150]


def _file_name(parcel: Parcel) -> str:
    return re.sub(r"[^\w .,()\[\]'&+-]+", " ", parcel.name).strip()[:150] or "book"


class Client:
    """What all download programs have in common."""
    service = ""
    protocol = ""

    def __init__(self, http: httpx.AsyncClient, settings: Settings):
        self.http, self.settings = http, settings
        self.url = settings[f"{self.protocol}.url"]
        self.user, self.password = settings[f"{self.protocol}.user"], settings[f"{self.protocol}.password"]
        self.category = settings[f"{self.protocol}.category"]

    async def test(self) -> str:
        raise NotImplementedError

    async def add(self, parcel: Parcel) -> str:
        """Start a download. Returns the name under which the program knows it."""
        raise NotImplementedError

    async def states(self, handles: Iterable[str]) -> dict[str, State]:
        """The state of each download the program still knows."""
        raise NotImplementedError

    async def remove(self, handle: str, files: bool) -> None:
        raise NotImplementedError

    async def _sweep(self, place: str, name: str) -> None:
        """Usenet programs forget a complete download but leave its files, so remove the folder or the single file that has the name of the download."""
        path = Path(self.settings.local_path(place))
        if not self.settings.safe_download(path):
            return
        its = re.compile(re.escape(name) + r"(?:[ ._(#-]{1,3}\d{1,3}\)?)?")          # both add a number when the name exists already
        if name.casefold() == self.category.casefold():
            return
        for own in (path, path.parent) if len(re.findall(r"\w+", name)) > 1 else (path,):        # "complete" may be the folder of all downloads
            if len(name) > 2 and len(own.parts) > 2 and its.fullmatch(own.stem if own.is_file() else own.name) and (own == path or self.settings.safe_download(own)):
                if own.is_file():
                    own.unlink()
                else:
                    await asyncio.to_thread(shutil.rmtree, own, ignore_errors=True)
                return


class QBittorrent(Client):
    service, protocol = "qBittorrent", "torrent"
    STATES = {"error": ("stuck", "qBittorrent reports an error, often a full disk or missing rights"), "missingFiles": ("stuck", "qBittorrent misses the files"),
              "pausedDL": ("waiting", "paused in qBittorrent"), "stoppedDL": ("waiting", "paused in qBittorrent"), "queuedDL": ("waiting", "in the queue of qBittorrent"),
              "moving": ("downloading", ""), "checkingUP": ("downloading", ""), "checkingResumeData": ("downloading", "")}

    async def _call(self, path: str, **more: Any) -> httpx.Response:
        for again in (True, False):
            answer = await self.http.request("POST" if "data" in more else "GET", f"{self.url}/api/v2/{path}", timeout=30, headers={"Referer": self.url}, **more)
            if answer.status_code != 403 or not again:
                break
            login = await self.http.post(f"{self.url}/api/v2/auth/login", data={"username": self.user, "password": self.password}, timeout=20, headers={"Referer": self.url})
            if login.status_code >= 400 or login.text.strip() == "Fails.":
                raise Trouble("qBittorrent refuses the user name or password.")
        if answer.status_code != 409:           # "409 Conflict": it knows this torrent already
            answer.raise_for_status()
        return answer

    async def test(self) -> str:
        return f"qBittorrent {(await self._call('app/version')).text.strip().lstrip('v')}"

    async def add(self, parcel: Parcel) -> str:
        data = {"category": self.category, "paused": "false", "stopped": "false"}
        if self.settings["torrent.folder"]:
            data |= {"savepath": self.settings["torrent.folder"], "autoTMM": "false"}
        if parcel.kind == "magnet":
            await self._call("torrents/add", data=data | {"urls": parcel.link})
        else:
            await self._call("torrents/add", data=data, files={"torrents": (_file_name(parcel) + ".torrent", parcel.data, "application/x-bittorrent")})
        return parcel.hash

    async def states(self, handles: Iterable[str]) -> dict[str, State]:
        rows = (await self._call("torrents/info", params={"hashes": "|".join(handles)})).json()
        found = {}
        for row in rows:
            status, reason = self.STATES.get(row["state"]) or ("done" if row["progress"] >= 1 else "downloading", "")
            found[row["hash"]] = State(status, row["progress"], row.get("content_path") or f"{row['save_path'].rstrip('/')}/{row['name']}", reason)
        return found

    async def remove(self, handle: str, files: bool) -> None:
        await self._call("torrents/delete", data={"hashes": handle, "deleteFiles": "true" if files else "false"})


class Transmission(Client):
    service, protocol = "Transmission", "torrent"
    session = ""

    async def _call(self, method: str, **arguments: Any) -> dict[str, Any]:
        address = self.url if self.url.endswith("/rpc") else f"{self.url}/transmission/rpc"
        for _ in range(2):
            answer = await self.http.post(address, json={"method": method, "arguments": arguments}, timeout=30, headers={"X-Transmission-Session-Id": self.session},
                                          auth=(self.user, self.password) if self.user else httpx.USE_CLIENT_DEFAULT)
            if answer.status_code != 409:
                break
            self.session = answer.headers.get("X-Transmission-Session-Id", "")
        answer.raise_for_status()
        body = answer.json()
        if body.get("result") != "success":
            raise Trouble(f"Transmission refuses: {_message(body.get('result'))}")
        return body.get("arguments") or {}

    async def test(self) -> str:
        return f"Transmission {(await self._call('session-get', fields=['version']))['version']}"

    async def add(self, parcel: Parcel) -> str:
        what: dict[str, Any] = {"filename": parcel.link} if parcel.kind == "magnet" else {"metainfo": base64.b64encode(parcel.data).decode()}
        if self.settings["torrent.folder"]:
            what["download-dir"] = self.settings["torrent.folder"]
        added = await self._call("torrent-add", labels=[self.category] if self.category else [], **what)
        return (added.get("torrent-added") or added.get("torrent-duplicate") or {}).get("hashString") or parcel.hash

    async def states(self, handles: Iterable[str]) -> dict[str, State]:
        fields = ["hashString", "name", "downloadDir", "percentDone", "leftUntilDone", "metadataPercentComplete", "error", "errorString", "status"]
        found = {}
        for row in (await self._call("torrent-get", ids=list(handles), fields=fields)).get("torrents", []):
            complete = row["metadataPercentComplete"] >= 1 and row["leftUntilDone"] == 0 and row["status"] not in (1, 2)
            status, reason = ("done", "") if complete else ("waiting", "paused in Transmission") if row["status"] == 0 else ("waiting", "in the queue of Transmission") if row["status"] == 3 else ("downloading", "")
            if row["error"] == 3 and not complete:      # errors 1 and 2 come from the tracker and often pass; 3 is a local one
                status, reason = "stuck", f"Transmission reports: {_message(row['errorString'])}"
            found[row["hashString"]] = State(status, row["percentDone"], f"{row['downloadDir'].rstrip('/')}/{row['name']}", reason)
        return found

    async def remove(self, handle: str, files: bool) -> None:
        await self._call("torrent-remove", ids=[handle], **{"delete-local-data": files})


class Deluge(Client):
    service, protocol = "Deluge", "torrent"

    async def _call(self, method: str, *values: Any) -> Any:
        for again in (True, False):
            answer = await self.http.post(f"{self.url}/json", json={"method": method, "params": list(values), "id": 1}, timeout=30)
            answer.raise_for_status()
            body = answer.json()
            error = body.get("error") or {}
            # 1 means "sign in first", 2 "unknown method", which is what Deluge says while its web page has no connection to the daemon.
            if error.get("code") not in (1, 2) or not again:
                break
            if not (await self._raw("auth.login", self.password)):
                raise Trouble("Deluge refuses the password.")
            if not await self._raw("web.connected"):
                hosts = await self._raw("web.get_hosts")
                if not hosts:
                    raise Trouble("Deluge's web page is not connected to its daemon.")
                await self._raw("web.connect", hosts[0][0])
        if error:
            raise Trouble(f"Deluge refuses: {_message(error.get('message'))}")
        return body.get("result")

    async def _raw(self, method: str, *values: Any) -> Any:
        answer = await self.http.post(f"{self.url}/json", json={"method": method, "params": list(values), "id": 1}, timeout=30)
        answer.raise_for_status()
        return answer.json().get("result")

    async def test(self) -> str:
        return f"Deluge {await self._call('daemon.get_version')}"

    async def add(self, parcel: Parcel) -> str:
        options = {"add_paused": False, **({"download_location": self.settings["torrent.folder"]} if self.settings["torrent.folder"] else {})}
        if not await self._call("core.get_torrents_status", {"id": [parcel.hash]}, ["name"]):
            if parcel.kind == "magnet":
                await self._call("core.add_torrent_magnet", parcel.link, options)
            else:
                await self._call("core.add_torrent_file", _file_name(parcel) + ".torrent", base64.b64encode(parcel.data).decode(), options)
        if self.category and "Label" in (await self._call("core.get_enabled_plugins") or []):
            label = re.sub(r"[^a-z0-9_-]", "-", self.category.lower())
            if label not in (await self._call("label.get_labels") or []):
                await self._call("label.add", label)
            await self._call("label.set_torrent", parcel.hash, label)
        return parcel.hash

    async def states(self, handles: Iterable[str]) -> dict[str, State]:
        rows = await self._call("core.get_torrents_status", {"id": list(handles)}, ["name", "save_path", "progress", "is_finished", "state", "message"]) or {}
        found = {}
        for handle, row in rows.items():
            if row:
                status, reason = {"Error": ("stuck", f"Deluge reports: {_message(row['message'])}"), "Paused": ("waiting", "paused in Deluge"), "Queued": ("waiting", "in the queue of Deluge")}.get(row["state"], ("downloading", ""))
                if row["is_finished"] and row["state"] not in ("Checking", "Moving", "Error"):
                    status, reason = "done", ""
                found[handle] = State(status, row["progress"] / 100, f"{row['save_path'].rstrip('/')}/{row['name']}", reason)
        return found

    async def remove(self, handle: str, files: bool) -> None:
        await self._call("core.remove_torrent", handle, files)


class Sabnzbd(Client):
    service, protocol = "SABnzbd", "usenet"

    async def _call(self, mode: str, files: Any = None, **query: Any) -> dict[str, Any]:
        address = self.url if self.url.endswith("/api") else f"{self.url}/api"
        form = {"mode": mode, "output": "json", "apikey": self.settings["usenet.key"], **query}
        answer = await self.http.post(address, data=form, files=files, timeout=60)
        answer.raise_for_status()
        body = answer.json()
        if body.get("status") is False and query.get("name") != "delete":       # it is only gone already
            raise Trouble(f"SABnzbd refuses: {_message(body.get('error') or 'no reason given')}")
        return body

    async def test(self) -> str:
        version = (await self._call("version"))["version"]
        categories = (await self._call("get_cats"))["categories"]
        if self.category and self.category not in categories:
            raise Trouble(f"SABnzbd {version} works, but it has no category named {self.category}. Add it in SABnzbd.")
        return f"SABnzbd {version}"

    async def add(self, parcel: Parcel) -> str:
        body = await self._call("addfile", files={"name": (_file_name(parcel) + ".nzb", parcel.data, "application/x-nzb")}, cat=self.category or "*", nzbname=_file_name(parcel))
        if not body.get("nzo_ids"):
            raise Trouble("SABnzbd did not take the file; it may know it already.")
        return body["nzo_ids"][0]

    async def states(self, handles: Iterable[str]) -> dict[str, State]:
        names = ",".join(handles)
        found = {}
        queue = (await self._call("queue", nzo_ids=names, limit=500))["queue"]
        for row in queue["slots"]:
            paused = queue.get("paused") or row.get("status") == "Paused"
            found[row["nzo_id"]] = State("waiting" if paused else "downloading", float(row.get("percentage") or 0) / 100, reason="paused in SABnzbd" if paused else "")
        for row in (await self._call("history", nzo_ids=names, limit=500))["history"]["slots"]:
            status = {"Completed": "done", "Failed": "failed"}.get(row["status"], "downloading")
            said = _message(row.get("fail_message") or "")
            found[row["nzo_id"]] = State(status, 1.0, row.get("storage") or "", "the news servers do not have all of its parts" if "cannot be completed" in said else said)
        return {handle: state for handle, state in found.items() if handle in set(names.split(","))}

    async def remove(self, handle: str, files: bool) -> None:
        await self._call("queue", name="delete", value=handle, del_files=int(files))
        row = next((row for row in (await self._call("history", nzo_ids=handle, limit=500))["history"]["slots"] if row["nzo_id"] == handle), None)
        await self._call("history", name="delete", value=handle, del_files=int(files), archive=0)
        if files and row:
            await self._sweep(row.get("storage") or "", row["name"])


class Nzbget(Client):
    service, protocol = "NZBGet", "usenet"
    REASONS = {"HEALTH": "the news servers do not have all of its parts", "PAR": "it is damaged and cannot be repaired", "UNPACK": "it cannot be unpacked", "PASSWORD": "it is locked with a password",
               "MANUAL": "it was removed from NZBGet", "SPACE": "NZBGet has no space left", "MOVE": "NZBGet cannot move the finished files"}

    async def _call(self, method: str, *values: Any) -> Any:
        answer = await self.http.post(f"{self.url}/jsonrpc", content=json.dumps({"method": method, "params": list(values), "id": 1}), timeout=60,
                                      headers={"Content-Type": "application/json"}, auth=(self.user, self.password) if self.user else httpx.USE_CLIENT_DEFAULT)
        answer.raise_for_status()
        body = answer.json()
        if body.get("error"):
            raise Trouble(f"NZBGet refuses: {_message(body['error'].get('message'))}")
        return body["result"]

    async def test(self) -> str:
        return f"NZBGet {await self._call('version')}"

    async def add(self, parcel: Parcel) -> str:
        head = [_file_name(parcel) + ".nzb", base64.b64encode(parcel.data).decode(), self.category, 0, False, False, "", 0, "FORCE"]
        try:
            number = await self._call("append", *head, False, [])       # since version 25 with "AutoCategory"
        except Trouble:
            number = await self._call("append", *head, [])
        if number <= 0:
            raise Trouble("NZBGet did not take the file.")
        return str(number)

    async def states(self, handles: Iterable[str]) -> dict[str, State]:
        wanted, found = set(handles), {}
        stopped = (await self._call("status")).get("DownloadPaused")
        for row in await self._call("listgroups", 0):
            size = row["FileSizeHi"] * 2**32 + row["FileSizeLo"]
            left = row["RemainingSizeHi"] * 2**32 + row["RemainingSizeLo"]
            paused = stopped or row.get("Status") == "PAUSED"
            found[str(row["NZBID"])] = State("waiting" if paused else "downloading", (size - left) / size if size else 0, reason="paused in NZBGet" if paused else "")
        for row in await self._call("history", False):
            result, _, part = row["Status"].partition("/")
            # A failed script of the user says nothing about the files.
            status = "done" if result == "SUCCESS" or part == "SCRIPT" else "stuck" if part in ("SPACE", "MOVE") else "failed"
            found[str(row["NZBID"])] = State(status, 1.0, row.get("FinalDir") or row.get("DestDir") or "", "" if status == "done" else self.REASONS.get(part, f"NZBGet reports {row['Status'].lower()}"))
        return {handle: state for handle, state in found.items() if handle in wanted}

    async def remove(self, handle: str, files: bool) -> None:
        await self._call("editqueue", "GroupFinalDelete", "", [int(handle)])
        row = next((row for row in await self._call("history", False) if str(row["NZBID"]) == handle), None)
        await self._call("editqueue", "HistoryFinalDelete" if files else "HistoryDelete", "", [int(handle)])
        if files and row:
            await self._sweep(row.get("FinalDir") or row.get("DestDir") or "", row["Name"])


KINDS: dict[str, type[Client]] = {"qbittorrent": QBittorrent, "transmission": Transmission, "deluge": Deluge, "sabnzbd": Sabnzbd, "nzbget": Nzbget}
NAMES = {name: kind.service for name, kind in KINDS.items()}


def client(http: httpx.AsyncClient, settings: Settings, protocol: str) -> Client:
    kind = settings[f"{protocol}.type"]
    if not kind or not settings[f"{protocol}.url"]:
        raise Trouble(f"No program for {protocol} downloads is set up in {NAME}.")
    return KINDS[kind](http, settings)
