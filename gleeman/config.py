"""Settings: from the environment, from the settings page, or the default."""

from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from gleeman import NAME
from gleeman.store import Store


class Wrong(ValueError):
    """A value the user has to correct. The text is shown to them."""


@dataclass(frozen=True)
class Field:
    kind: str = "text"              # text, secret, url, choice, number, switch, words, pairs, networks
    default: Any = ""
    choices: tuple[str, ...] = ()
    low: float = 0
    high: float = 1e9


FIELDS: dict[str, Field] = {
    "prowlarr.url": Field("url"),
    "prowlarr.key": Field("secret"),
    "usenet.type": Field("choice", "", ("", "sabnzbd", "nzbget")),
    "usenet.url": Field("url"),
    "usenet.key": Field("secret"),
    "usenet.user": Field(),
    "usenet.password": Field("secret"),
    "usenet.category": Field(default="books"),
    "torrent.type": Field("choice", "", ("", "qbittorrent", "transmission", "deluge")),
    "torrent.url": Field("url"),
    "torrent.user": Field(),
    "torrent.password": Field("secret"),
    "torrent.category": Field(default="books"),
    "torrent.folder": Field(),
    "paths": Field("pairs", []),
    "audiobooks.folder": Field(),
    "audiobooks.names": Field(default="{author}/{title}"),
    "ebooks.folder": Field(),
    "ebooks.names": Field(default="{author}/{title}"),
    "audiobookshelf.url": Field("url"),
    "audiobookshelf.key": Field("secret"),
    "audiobookshelf.link": Field("url"),
    "calibre.folder": Field(),
    "calibreweb.url": Field("url"),
    "calibreweb.link": Field("url"),
    "calibreweb.header": Field(),
    "mylar.url": Field("url"),
    "mylar.key": Field("secret"),
    "kavita.link": Field("url"),
    "books.language": Field("choice", "en", ("en", "de", "fr", "es", "it", "nl", "pt", "sv", "da", "no", "pl", "ja")),
    "books.region": Field("choice", "us", ("us", "uk", "ca", "au", "in", "de", "fr", "es", "it", "jp")),
    "releases.prefer": Field("choice", "usenet", ("usenet", "torrent", "neither")),
    "releases.pdf": Field("switch", False),
    "releases.dramatized": Field("switch", False),
    "releases.smallest": Field("number", 40, low=0, high=320),
    "releases.patience": Field("number", 15, low=2, high=1440),
    "requests.both": Field("switch", False),
    "requests.limit": Field("number", 0, low=0, high=1000),
    "requests.never": Field("words", []),
    "link": Field("url"),
    "notify.admins": Field("secret"),
    "access.header": Field(),
    "access.proxies": Field("networks", []),
    "access.admins": Field("words", []),
}


def _check(key: str, value: Any) -> Any:
    field = FIELDS[key]
    if field.kind in ("text", "secret"):
        if not isinstance(value, str) or len(value) > 2000 or any(ord(char) < 32 for char in value):
            raise Wrong("This is not a usable text.")
        return value.strip()
    if field.kind == "url":
        value = str(value).strip().rstrip("/")
        parts = urlsplit(value)
        if value and (parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment):
            raise Wrong("Write an address like http://prowlarr:9696.")
        if parts.username or parts.password:
            raise Wrong("Put the user name and password into their own fields.")
        return value
    if field.kind == "choice":
        if value not in field.choices:
            raise Wrong(f"Choose one of {', '.join(choice or 'none' for choice in field.choices)}.")
        return value
    if field.kind == "number":
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise Wrong("This is not a number.") from None
        if not field.low <= number <= field.high:
            raise Wrong(f"Choose a number from {field.low:g} to {field.high:g}.")
        return int(number) if number == int(number) else number
    if field.kind == "switch":
        if isinstance(value, str) and value.lower() in ("true", "yes", "on", "1", "false", "no", "off", "0", ""):
            return value.lower() in ("true", "yes", "on", "1")
        if not isinstance(value, bool):
            raise Wrong("This is either on or off.")
        return value
    if isinstance(value, str):
        value = [part.strip() for part in value.replace("\n", ",").split(",") if part.strip()]
    if not isinstance(value, list):
        raise Wrong("This is not a list.")
    if field.kind == "pairs":
        pairs = [part.split("=", 1) if isinstance(part, str) else part for part in value]
        if any(not isinstance(pair, list) or len(pair) != 2 or not all(str(path).strip().startswith("/") for path in pair) for pair in pairs):
            raise Wrong("Write each line as /path/of/the/downloader=/path/here.")
        return [[str(path).strip().rstrip("/") or "/" for path in pair] for pair in pairs]
    if field.kind == "networks":
        try:
            return [str(ipaddress.ip_network(str(part).strip(), strict=False)) for part in value]
        except ValueError:
            raise Wrong("Write addresses like 172.18.0.5 or 172.18.0.0/16.") from None
    return [str(part).strip()[:200] for part in value if str(part).strip()]


class Settings:
    def __init__(self, store: Store, environment: dict[str, str] | None = None):
        self.store = store
        environment = dict(os.environ) if environment is None else environment
        self.fixed: dict[str, Any] = {}
        for key in FIELDS:
            name = f"{NAME.upper()}_{key.replace('.', '_').upper()}"
            text = environment.get(name)
            if not text and environment.get(name + "_FILE"):
                with open(environment[name + "_FILE"], encoding="utf-8") as file:
                    text = file.read().strip()
            if text:
                try:
                    self.fixed[key] = _check(key, text)
                except Wrong as error:
                    raise SystemExit(f"{name}: {error}") from None
        self.saved: dict[str, Any] = {}
        self.load()

    def load(self) -> None:
        self.saved = {row["key"]: json.loads(row["value"]) for row in self.store.all("SELECT * FROM settings") if row["key"] in FIELDS}

    def __getitem__(self, key: str) -> Any:
        return self.fixed.get(key, self.saved.get(key, FIELDS[key].default))

    def save(self, values: dict[str, Any]) -> None:
        wrong, right = {}, {}
        for key, value in values.items():
            if key not in FIELDS:
                wrong[key] = "This setting does not exist."
            elif key in self.fixed:
                wrong[key] = "This setting comes from the environment."
            else:
                try:
                    right[key] = _check(key, value)
                except Wrong as error:
                    wrong[key] = str(error)
        if wrong:
            raise Wrong(wrong)
        with self.store:
            for key, value in right.items():
                self.store.run("INSERT OR REPLACE INTO settings VALUES(?, ?)", key, json.dumps(value))
        self.load()

    def shown(self) -> dict[str, Any]:
        """For the settings page: a secret only tells whether it is set."""
        return {key: {"value": bool(self[key]) if field.kind == "secret" else self[key], "kind": field.kind, "choices": field.choices, "fixed": key in self.fixed}
                for key, field in FIELDS.items()}

    def local_path(self, path: str) -> str:
        """The path of a download as this program sees it."""
        for there, here in sorted(self["paths"], key=lambda pair: len(pair[0]), reverse=True):
            if path == there or path.startswith(there.rstrip("/") + "/"):
                return here.rstrip("/") + path[len(there.rstrip("/")):]
        return path

    def safe_download(self, path: Path) -> bool:
        """Never follow a download into a library or through a symbolic link."""
        if not path.is_absolute() or ".." in path.parts:
            return False
        try:
            if any(part.is_symlink() for part in (*reversed(path.parents), path)):
                return False
        except OSError:
            return False
        roots = [Path(root) for _, root in self["paths"]]
        if any(root.is_relative_to(path) for root in roots):
            return False
        for key in ("ebooks.folder", "audiobooks.folder", "calibre.folder"):
            if not self[key]:
                continue
            library = Path(self[key]).resolve()
            if library.is_relative_to(path):
                return False
            # Calibre's database may be beside an explicitly mapped download folder.
            if key == "calibre.folder" and any(root != library and root.is_relative_to(library) and path.is_relative_to(root) for root in roots):
                continue
            if path.is_relative_to(library):
                return False
        return True
