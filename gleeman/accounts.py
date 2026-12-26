"""Who is asking: accounts with a password, a sign-in proxy, or an API key."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import re
import secrets
import time
from typing import Any

from gleeman.config import Settings, Wrong
from gleeman.store import SESSION_LIFETIME, Store

User = dict[str, Any]
COST = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}
SHORTEST = 8


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, dklen=32, **COST)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{base64.b64encode(salt).decode()}${base64.b64encode(_scrypt(password, salt)).decode()}"


def fits(password: str, stored: str) -> bool:
    salt, _, value = stored.partition("$")
    try:
        return hmac.compare_digest(_scrypt(password, base64.b64decode(salt)), base64.b64decode(value))
    except ValueError:
        return False


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Accounts:
    def __init__(self, store: Store, settings: Settings):
        self.store, self.settings = store, settings
        self.failures: dict[str, tuple[int, float]] = {}
        self.work = asyncio.Semaphore(2)            # each check needs 32 MB for a moment
        self.nobody = hash_password(secrets.token_hex())

    def get(self, number: int) -> User | None:
        return self.store.one("SELECT * FROM users WHERE id = ?", number)

    @property
    def empty(self) -> bool:
        return not self.store.value("SELECT count(*) FROM users")

    async def create(self, name: str, password: str, role: str = "member", trusted: bool = False, first: bool = False) -> User:
        name = re.sub(r"\s+", " ", name).strip()
        if not re.fullmatch(r"[\w .@+-]{1,60}", name):
            raise Wrong({"name": "Use letters, digits and . @ + - for the name."})
        if role not in ("admin", "member"):
            raise Wrong({"role": "Choose admin or member."})
        stored = await self.hash(password) if password else ""
        if first and not self.empty:
            raise Wrong("There is an administrator already.")
        if self.store.one("SELECT id FROM users WHERE name = ?", name):
            raise Wrong({"name": "This name is taken."})
        number = self.store.add("users", name=name, password=stored, role=role, trusted=int(trusted), created=time.time())
        user = self.get(number)
        assert user
        return user

    async def hash(self, password: str) -> str:
        if len(password) < SHORTEST or len(password) > 500:
            raise Wrong({"password": f"Use at least {SHORTEST} characters."})
        async with self.work:
            return await asyncio.to_thread(hash_password, password)

    async def login(self, name: str, password: str, address: str) -> User:
        """Raises Wrong. After five failures the wait doubles each time, for this name from this address."""
        key = f"{address}|{name.strip().lower()[:60]}"
        self._wait(key)
        user = self.store.one("SELECT * FROM users WHERE name = ?", name.strip())
        async with self.work:
            self._wait(key)             # others may have failed while this one stood in line
            good = await asyncio.to_thread(fits, password[:500], (user or {}).get("password") or self.nobody)
        count, _ = self.failures.get(key, (0, 0.0))
        if not good or user is None or not user["password"]:
            if len(self.failures) > 5000:
                self.failures = {other: value for other, value in self.failures.items() if value[1] > time.monotonic() - 3600}
            self.failures[key] = (count + 1, time.monotonic() + (min(900, 5 * 2 ** (count - 4)) if count >= 4 else 0))
            raise Wrong("The name or the password is wrong.")
        self.failures.pop(key, None)
        return user

    def _wait(self, key: str) -> None:
        until = self.failures.get(key, (0, 0.0))[1]
        if until > time.monotonic():
            raise Wrong(f"Too many attempts. Try again in {until - time.monotonic():.0f} seconds.")

    def start(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.store.add("sessions", token=digest(token), user=user["id"], created=now, seen=now)
        return token

    def end(self, token: str) -> None:
        self.store.run("DELETE FROM sessions WHERE token = ?", digest(token))

    def end_others(self, user: int, token: str = "") -> None:
        self.store.run("DELETE FROM sessions WHERE user = ? AND token != ?", user, digest(token))

    def by_session(self, token: str) -> User | None:
        return self._by("sessions", token)

    def by_key(self, token: str) -> User | None:
        return self._by("keys", token)

    def _by(self, table: str, token: str) -> User | None:
        if not token:
            return None
        row = self.store.one(f"SELECT u.*, t.seen AS last FROM {table} t JOIN users u ON u.id = t.user WHERE t.token = ?", digest(token))
        if not row:
            return None
        now = time.time()
        age = now - row.pop("last")
        if table == "sessions" and age >= SESSION_LIFETIME:
            self.end(token)
            return None
        if age > 300:
            self.store.run(f"UPDATE {table} SET seen = ? WHERE token = ?", now, digest(token))
            self.store.change("users", row["id"], seen=now)
        return row

    def proxy(self, address: str) -> bool:
        """Is this one of the proxies in the settings?"""
        try:
            return any(ipaddress.ip_address(address) in ipaddress.ip_network(network) for network in self.settings["access.proxies"])
        except ValueError:
            return False

    def visitor(self, address: str, forwarded: str) -> str:
        """The address of the visitor. Each proxy adds the one it saw at the end, and only what a known proxy says counts."""
        for before in reversed(forwarded.split(",")):
            if not self.proxy(address):
                break
            try:
                address = str(ipaddress.ip_address(before.strip()))
            except ValueError:
                break
        return address

    def by_proxy(self, name: str, address: str) -> User | None:
        """The user a sign-in proxy names. Counts only when the connection comes from one of the proxies in the settings."""
        name = name.strip()
        if not self.proxy(address) or not re.fullmatch(r"[\w .@+-]{1,60}", name):
            return None
        user = self.store.one("SELECT * FROM users WHERE name = ?", name)
        admin = name.lower() in {entry.lower() for entry in self.settings["access.admins"]}
        if user is None:
            role = "admin" if admin or (self.empty and not self.settings["access.admins"]) else "member"
            user = self.get(self.store.add("users", name=name, role=role, trusted=int(admin), created=time.time(), seen=time.time()))
        elif admin and user["role"] != "admin":
            self.store.change("users", user["id"], role="admin")
            user["role"] = "admin"
        return user

    def make_key(self, user: int, name: str) -> str:
        token = secrets.token_hex(20)
        self.store.add("keys", token=digest(token), user=user, name=name.strip()[:60] or "key", created=time.time())
        return token
