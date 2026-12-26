"""Tell people about their books through the service they already use."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

import httpx

from gleeman import NAME
from gleeman.config import Wrong

HELP = "Write an address like https://ntfy.sh/my-topic, a Discord or Home Assistant webhook, https://gotify.example/message?token=…, tgram://bot-token/chat-id or json+https://example/hook."


PUBLIC = ("ntfy.sh", "discord.com", "discordapp.com")


def _server(address: str) -> tuple[str, str | None, int | None, str]:
    """The server, and the folder on it: behind one name there may be other programs."""
    if not address.startswith(("http://", "https://")):
        return "", None, None, ""
    url = httpx.URL(address)
    return url.scheme, url.host, url.port, url.path.rpartition("/")[0]


def check(address: str, admin: bool = True, known: str = "") -> str:
    """The address itself, or a reason why it cannot work.

    This server sends the messages, so a member could reach machines at home that only it can see. Members may
    use the public services, and the server in the address `known` that an administrator chose.
    """
    address = address.strip()
    if address.startswith("json+") and not admin:
        raise Wrong("Only administrators may choose an address for programs.")
    if address and not re.fullmatch(r"(?:json\+)?https?://[^/\s]+/\S+|tgram://[^/\s]+/\S+", address):
        raise Wrong(HELP)
    if address.startswith(("http", "json+")):
        try:
            web = address.removeprefix("json+")
            parts = urlsplit(web)
            url = httpx.URL(web)
            default = 443 if url.scheme == "https" else 80
            if not url.host or url.host != parts.hostname or (url.port or default) != (parts.port or default):
                raise Wrong(HELP)
            if not admin and (url.fragment or url.path.endswith("/") or url.path != parts.path or "\\" in parts.path or "%" in parts.path):
                raise Wrong(HELP)
        except (ValueError, httpx.InvalidURL):
            raise Wrong(HELP) from None
        if not admin and not (url.scheme == "https" and url.host in PUBLIC and url.port is None) and _server(address) != _server(known):
            raise Wrong("Members may use ntfy.sh, Discord, Telegram, or the server that the administrators get their messages from.")
    return address


async def send(http: httpx.AsyncClient, address: str, title: str, text: str, link: str = "") -> None:
    """Raises httpx.HTTPError when the message did not get through."""
    if not address:
        return
    parts = urlsplit(address)
    if parts.scheme == "tgram":
        body = {"chat_id": parts.path.strip("/"), "text": f"{title}\n{text}\n{link}".strip()}
        answer = await http.post(f"https://api.telegram.org/bot{parts.netloc}/sendMessage", json=body, timeout=20)
    elif address.startswith("json+") or "/api/webhook/" in parts.path:       # the second is Home Assistant
        answer = await http.post(address.removeprefix("json+"), json={"source": NAME, "title": title, "text": text, "link": link}, timeout=20)
    elif "/api/webhooks/" in parts.path and (parts.hostname or "").endswith(("discord.com", "discordapp.com")):
        answer = await http.post(address, json={"username": NAME, "embeds": [{"title": title, "description": text, **({"url": link} if link else {})}]}, timeout=20)
    elif parts.path.endswith("/message") and "token" in parse_qs(parts.query):
        extras = {"extras": {"client::notification": {"click": {"url": link}}}} if link else {}
        answer = await http.post(address, json={"title": title, "message": text, "priority": 5, **extras}, timeout=20)
    else:       # ntfy
        base, _, topic = parts.path.rpartition("/")
        host = parts._replace(path=base, query="", fragment="").geturl()
        answer = await http.post(host, json={"topic": topic, "title": title, "message": text, "tags": ["books"], **({"click": link} if link else {})}, timeout=20)
    answer.raise_for_status()
