"""Tell people about their books through the service they already use."""

from __future__ import annotations

import logging
import re
from urllib.parse import parse_qs, urlsplit

import httpx

from gleeman import NAME
from gleeman.config import Wrong

log = logging.getLogger("gleeman.notify")
HELP = "Write an address like https://ntfy.sh/my-topic, a Discord webhook, https://gotify.example/message?token=…, tgram://bot-token/chat-id or json+https://example/hook."


PUBLIC = ("ntfy.sh", "discord.com", "discordapp.com")


def _server(address: str) -> tuple[str, str | None, int | None, str]:
    """The server, and the folder on it: behind one name there may be other programs."""
    parts = urlsplit(address)
    return parts.scheme, parts.hostname, parts.port, parts.path.rpartition("/")[0]


def check(address: str, admin: bool = True, known: str = "") -> str:
    """The address itself, or a reason why it cannot work.

    This server sends the messages, so a member could reach machines at home that only it can see. Members may
    use the public services, and the server in the address `known` that an administrator chose.
    """
    address = address.strip()
    if address.startswith("json+") and not admin:
        raise Wrong("Only administrators may choose an address for programs.")
    if address and not re.match(r"(?:json\+)?https?://[^/\s]+/\S+|tgram://[^/\s]+/\S+", address):
        raise Wrong(HELP)
    if address.startswith(("http", "json+")):
        try:
            web = address.removeprefix("json+")
            _ = urlsplit(web).port          # raises for "host:abc" and "host:99999"
            httpx.URL(web)
        except (ValueError, httpx.InvalidURL):
            raise Wrong(HELP) from None
        scheme, host, port, _ = _server(address)
        if not admin and _server(address) != _server(known) and not (scheme == "https" and host in PUBLIC and port in (None, 443)):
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
    elif address.startswith("json+"):
        answer = await http.post(address[5:], json={"source": NAME, "title": title, "text": text, "link": link}, timeout=20)
    elif "/api/webhooks/" in parts.path and (parts.hostname or "").endswith(("discord.com", "discordapp.com")):
        answer = await http.post(address, json={"username": NAME, "embeds": [{"title": title, "description": text, **({"url": link} if link else {})}]}, timeout=20)
    elif parts.path.endswith("/message") and "token" in parse_qs(parts.query):
        extras = {"extras": {"client::notification": {"click": {"url": link}}}} if link else {}
        answer = await http.post(address, json={"title": title, "message": text, "priority": 5, **extras}, timeout=20)
    else:       # ntfy
        base, _, topic = address.rpartition("/")
        host = base if not parts.password and not parts.username else f"{parts.scheme}://{parts.hostname}{f':{parts.port}' if parts.port else ''}"
        auth = (parts.username or "", parts.password or "") if parts.username or parts.password else httpx.USE_CLIENT_DEFAULT
        answer = await http.post(host, json={"topic": topic, "title": title, "message": text, "tags": ["books"], **({"click": link} if link else {})}, auth=auth, timeout=20)
    answer.raise_for_status()
