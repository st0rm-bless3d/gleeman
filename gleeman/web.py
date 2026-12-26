"""The web page and its interface for programs."""

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from gleeman import AGENT, NAME, VERSION, news, notify
from gleeman.accounts import Accounts, User
from gleeman.catalog import Book, Catalog, key_of, links_for, load_cover, merge, same_work
from gleeman.comics import Comics
from gleeman.config import Settings, Wrong
from gleeman.desk import KINDS, OPEN, Desk
from gleeman.downloaders import NAMES, client
from gleeman.indexers import Prowlarr, Trouble, trouble
from gleeman.libraries import Audiobookshelf, CalibreWeb, Shelves
from gleeman.samples import sample
from gleeman.store import SESSION_LIFETIME, Store
from gleeman.words import counted

log = logging.getLogger("gleeman.web")
PAGES = Path(__file__).with_name("web")
COOKIE = NAME.lower()
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin"}


class Program:
    """All parts, connected with each other."""

    def __init__(self, folder: Path, environment: dict[str, str] | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.folder = folder
        self.store = Store(folder / f"{NAME.lower()}.db")
        self.settings = Settings(self.store, environment)
        self.http = httpx.AsyncClient(headers={"User-Agent": AGENT}, trust_env=False, transport=transport, timeout=30, limits=httpx.Limits(max_connections=40))
        self.accounts = Accounts(self.store, self.settings)
        self.catalog = Catalog(self.http, self.store, self.settings)
        self.prowlarr = Prowlarr(self.http, self.settings)
        self.shelves = Shelves(self.http, self.settings)
        self.calibreweb = CalibreWeb(self.settings, transport)
        self.desk = Desk(self.http, self.store, self.settings, self.catalog, self.prowlarr, self.shelves, self.calibreweb)
        self.comics = Comics(self.http, self.store, self.settings, self.desk)

    async def watch_comics(self) -> None:
        while True:
            if self.comics.ready:
                try:
                    await self.comics.refresh()
                    for row in await self.comics.watch():
                        self.desk.tell_readers(row, "Your comic is here", row["title"])
                except Exception:
                    log.exception("The comics could not be checked")
            await asyncio.sleep(60)


# What the page may send

class Login(BaseModel):
    name: str = Field(max_length=100)
    password: str = Field(max_length=500)


class Me(BaseModel):
    old: str = Field("", max_length=500)
    password: str | None = Field(None, max_length=500)
    notify: str | None = Field(None, max_length=500)
    shelf: str | None = Field(None, max_length=10, pattern=r"^\d*$")


class Ask(BaseModel):
    recording: str = Field("", max_length=40)
    book: str = Field(max_length=40)
    kinds: list[str] = Field(max_length=2)
    again: bool = False
    reader: str = Field("", max_length=100, description="An administrator asks in the name of this member")


class Answer(BaseModel):
    reason: str = Field("", max_length=300)
    release: int = 0


class Which(BaseModel):
    book: str = Field(max_length=40)


class Follow(BaseModel):
    what: str
    name: str = Field(max_length=200)
    key: str = Field("", max_length=40)
    kinds: list[str] = Field(default_factory=list, max_length=2)


class NewUser(BaseModel):
    name: str = Field(max_length=100)
    password: str = Field("", max_length=500)
    role: str = "member"
    trusted: bool = False


class ChangedUser(BaseModel):
    password: str | None = Field(None, max_length=500)
    role: str | None = None
    trusted: bool | None = None
    shelf: str | None = Field(None, max_length=10, pattern=r"^\d*$")
    notify: str | None = Field(None, max_length=500)


class Name(BaseModel):
    name: str = Field(max_length=100)


def create(program: Program, work: bool = True) -> FastAPI:
    accounts, catalog, desk, settings, store = program.accounts, program.catalog, program.desk, program.settings, program.store
    shelves, comics, calibreweb = program.shelves, program.comics, program.calibreweb

    @contextlib.asynccontextmanager
    async def life(_: FastAPI) -> AsyncIterator[None]:
        tasks = [asyncio.create_task(desk.run()), asyncio.create_task(program.watch_comics())] if work else []
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await program.http.aclose()

    app = FastAPI(title=NAME, version=VERSION, lifespan=life, docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
    app.state.program = program

    @app.middleware("http")
    async def guard(request: Request, handle: Any) -> Response:
        # Another site must not act in the name of somebody who is signed in here.
        if request.method not in ("GET", "HEAD") and request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            return JSONResponse({"error": "This request comes from another site."}, 403)
        answer: Response = await handle(request)
        for name, value in HEADERS.items():
            answer.headers.setdefault(name, value)
        # Browsers ask each time whether a file of the page has changed, so that an update never mixes old and new files.
        answer.headers.setdefault("Cache-Control", "no-store" if request.url.path.startswith("/api/") else "no-cache")
        return answer

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> Response:
        # Validation errors can include the entire submitted account form.
        return JSONResponse({"error": "Check the request fields.", "detail": [{"loc": item["loc"], "type": item["type"]} for item in error.errors()]}, 422)

    @app.exception_handler(Wrong)
    async def wrong(_: Request, error: Wrong) -> Response:
        detail = error.args[0] if error.args else "Something is wrong."
        return JSONResponse({"error": "Look at the marked fields.", "fields": detail} if isinstance(detail, dict) else {"error": detail}, 422)

    @app.exception_handler(HTTPException)
    async def refused(_: Request, error: HTTPException) -> Response:
        return JSONResponse({"error": error.detail}, error.status_code)

    @app.exception_handler(httpx.HTTPError)
    @app.exception_handler(Trouble)
    async def failed(_: Request, error: Exception) -> Response:
        return JSONResponse({"error": str(trouble("The catalogue", error))}, 502)

    # Who asks

    def somebody(request: Request) -> User | None:
        if key := request.headers.get("x-api-key"):
            return accounts.by_key(key)
        header, address = settings["access.header"], request.client.host if request.client else ""
        names = request.headers.getlist(header) if header else []
        if len(names) == 1 and (user := accounts.by_proxy(names[0], address)):         # a second one may come from the visitor
            return user
        return accounts.by_session(request.cookies.get(COOKIE, ""))

    def visitor(request: Request) -> str:
        return accounts.visitor(request.client.host if request.client else "", ",".join(request.headers.getlist("x-forwarded-for")))

    # Without "async" these would run in other threads, and the database belongs to one.
    async def member(request: Request) -> User:
        if user := somebody(request):
            return user
        raise HTTPException(401, "Sign in first.")

    async def administrator(request: Request) -> User:
        user = await member(request)
        if user["role"] != "admin":
            raise HTTPException(403, "Only an administrator may do this.")
        return user

    Member = Annotated[User, Depends(member)]
    Admin = Annotated[User, Depends(administrator)]

    def signed_in(request: Request, user: User) -> Response:
        answer = JSONResponse({"name": user["name"]})
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        answer.set_cookie(COOKIE, accounts.start(user), max_age=SESSION_LIFETIME, httponly=True, samesite="lax", secure=secure)
        return answer

    @app.get("/health")
    async def health() -> dict[str, Any]:
        store.value("SELECT 1")
        return {"status": "ok", "trouble": len(desk.trouble | shelves.trouble)}

    @app.get("/api/me")
    async def me(request: Request) -> dict[str, Any]:
        user = somebody(request)
        if user is None:
            return {"name": NAME, "version": VERSION, "first": accounts.empty and not (settings["access.header"] and settings["access.admins"]), "user": None}
        waiting = store.value("SELECT count(*) FROM requests WHERE state = 'asked'") if user["role"] == "admin" else 0
        return {"name": NAME, "version": VERSION, "first": False, "waiting": waiting, "trouble": len(desk.trouble | shelves.trouble) if user["role"] == "admin" else 0,
                "kinds": {kind: desk.able(kind) for kind in KINDS}, "comics": comics.ready, "both": settings["requests.both"],
                "user": {"id": user["id"], "name": user["name"], "role": user["role"], "trusted": bool(user["trusted"]) or user["role"] == "admin", "notify": bool(user["notify"]), "shelf": user["shelf"] if calibreweb.ready else None, "password": bool(user["password"])}}

    @app.post("/api/setup")
    async def setup(request: Request, body: Login) -> Response:
        if not accounts.empty:
            raise HTTPException(403, "There is an administrator already.")
        if settings["access.header"] and settings["access.admins"]:
            raise HTTPException(403, "The administrators sign in through the proxy.")
        return signed_in(request, await accounts.create(body.name, body.password or " ", "admin", True, first=True))

    @app.post("/api/login")
    async def login(request: Request, body: Login) -> Response:
        return signed_in(request, await accounts.login(body.name, body.password, visitor(request)))

    @app.post("/api/logout")
    async def logout(request: Request) -> Response:
        accounts.end(request.cookies.get(COOKIE, ""))
        answer = JSONResponse({})
        answer.delete_cookie(COOKIE)
        return answer

    @app.patch("/api/me")
    async def change_me(request: Request, user: Member, body: Me) -> dict[str, Any]:
        if body.password is not None:
            if not user["password"]:
                raise Wrong("This account signs in without a password.")
            await accounts.login(user["name"], body.old, "own")
            store.change("users", user["id"], password=await accounts.hash(body.password))
            accounts.end_others(user["id"], request.cookies.get(COOKIE, ""))
        if body.notify is not None:
            store.change("users", user["id"], notify=notify.check(body.notify, user["role"] == "admin", settings["notify.admins"]))
        if body.shelf is not None:
            store.change("users", user["id"], shelf=body.shelf)
        return {}

    @app.post("/api/me/test")
    async def test_me(user: Member) -> dict[str, Any]:
        if not user["notify"]:
            raise Wrong("Save an address first.")
        try:
            await notify.send(program.http, notify.check(user["notify"], user["role"] == "admin", settings["notify.admins"]), NAME, "Messages about your books will arrive here.")
        except httpx.HTTPError as error:
            raise Wrong(str(trouble("The service", error))) from None
        return {}

    @app.get("/api/me/shelves")
    async def my_shelves(user: Member) -> list[dict[str, str]]:
        """The shelves in Calibre-Web that a Kobo reader may synchronise."""
        if not calibreweb.ready:
            return []
        try:
            return [{"id": number, "name": name} for number, name in (await calibreweb.shelves(user["name"])).items()]
        except (Trouble, httpx.HTTPError) as error:
            raise Wrong(str(trouble("Calibre-Web", error))) from None

    @app.post("/api/me/shelf")
    async def shelve(user: Member, body: Which) -> dict[str, Any]:
        """Put an ebook that the household has on the reader's shelf."""
        found = await catalog.book(body.book)
        owned = shelves.find("ebook", found) if found else None
        if owned is None or not user["shelf"] or not calibreweb.ready:
            raise Wrong("This book cannot be put on your shelf.")
        try:
            await calibreweb.put(user["name"], user["shelf"], owned.id)
        except (Trouble, httpx.HTTPError, ValueError) as error:
            raise Wrong(str(trouble("Calibre-Web", error))) from None
        return {}

    # Books

    def dress(books: list[Book], user: User) -> list[Book]:
        """Say for each book what the household has and what somebody asked for."""
        marks = ", ".join("?" * len(OPEN))
        rows = store.all(f"SELECT id, kind, key, state, progress, book, EXISTS (SELECT 1 FROM readers WHERE request = requests.id AND user = ?) AS mine FROM requests WHERE state IN ({marks})", user["id"], *OPEN)
        asked = [(row, json.loads(row["book"])) for row in rows]
        found = []
        for original in books:
            book: Book = {**{name: value for name, value in original.items() if name not in ("lengths", "readers", "editions", "sample_url", "recordings")}, "has": {}, "asked": {}}
            book["sample"] = bool(original.get("sample_url"))
            if book["id"].startswith("c:"):
                have, total = comics.here.get(book["id"], (0, 0))
                if row := next((row for row, _ in asked if row["key"] == book["id"]), None):
                    book["asked"]["comic"] = {name: row[name] for name in ("id", "state", "progress", "mine")}
                elif have or store.one("SELECT 1 FROM requests WHERE kind = 'comic' AND key = ? AND state = 'done'", book["id"]):
                    book["has"]["comic"] = settings["kavita.link"]
                    book["part"] = f"{have} of {counted(total, 'issue')}" if have < total else ""
            else:
                key = key_of(original)
                for kind in KINDS:
                    if owned := shelves.find(kind, original):
                        book["has"][kind] = owned.link
                    row = next((row for row, other in asked if row["kind"] == kind and (row["key"] == key or same_work(book, other))), None)
                    if row:
                        book["asked"][kind] = {name: row[name] for name in ("id", "state", "progress", "mine")}
                        if kind == "audiobook":
                            book["asked"][kind]["recording"] = json.loads(row["book"]).get("recording")
            if len(original.get("recordings", [])) > 1:
                book["recordings"] = [{key: value for key, value in edition.items() if key != "sample_url"} for edition in original["recordings"]]
            found.append(book)
        return found

    searches: dict[tuple[int, str], asyncio.Task[Any]] = {}
    recent: dict[int, deque[float]] = {}

    async def lookup(reader: int, request: Request, q: str, phase: str) -> Any:
        """Cancel upstream HTTP calls when this browser searches for something else or leaves."""
        async def work() -> Any:
            if phase == "quick":
                async with asyncio.timeout(2):
                    return await catalog.quick(q)
            await shelves.ready()
            return await catalog.search(q)

        now = time.monotonic()
        times = recent.setdefault(reader, deque(maxlen=120))
        if len(times) == times.maxlen and now - times[0] < 60:
            raise HTTPException(429, "Give the catalogue a moment.")
        times.append(now)
        browser = (reader, request.headers.get("user-agent", ""))
        if previous := searches.get(browser):
            previous.cancel()
        task = searches[browser] = asyncio.create_task(work())
        try:
            while not task.done():
                if await request.is_disconnected():
                    task.cancel()
                    break
                await asyncio.wait([task], timeout=0.05)
            if task.cancelled() or task.cancelling():
                raise HTTPException(409, "The search has changed.")
            return task.result()
        finally:
            if searches.get(browser) is task:
                searches.pop(browser)
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    @app.get("/api/search")
    async def search(user: Member, q: str) -> list[Book]:
        if len(q.strip()) < 2:
            return []
        await shelves.ready()
        return dress(await catalog.search(q), user)

    @app.get("/api/search/{phase}")
    async def matches(user: Member, request: Request, phase: str, q: str) -> dict[str, Any]:
        q = " ".join(q.split())[:200]
        if phase not in ("local", "quick", "full"):
            raise HTTPException(404, "Unknown search.")
        if len(q) < 2:
            return {"books": [], "links": [], "complete": True}
        suggestions = catalog.cached_quick(q)
        complete = catalog.cached(q)
        if phase == "full" and complete is None:
            complete = await lookup(user["id"], request, q, phase)
        if complete is None and phase == "quick" and suggestions is None:
            try:
                suggestions = await lookup(user["id"], request, q, phase)
            except (TimeoutError, httpx.HTTPError, ValueError, KeyError):
                pass        # the full search can still answer
        books = complete if complete is not None else catalog.known(q, shelves.books)
        links = links_for(q, books, suggestions[1] if suggestions else [])
        return {"books": dress(books, user), "links": links, "complete": complete is not None}

    @app.get("/api/news")
    async def latest(user: Member, request: Request, reader: str | None = None, limit: int = 12) -> list[Book]:
        """Recent and upcoming books from the daily check. Only an administrator's key can select another reader."""
        if reader is not None:
            if user["role"] != "admin" or not request.headers.get("x-api-key"):
                raise HTTPException(403, "Only an administrator's key can select a reader.")
            user = store.one("SELECT * FROM users WHERE name = ?", reader.strip()) or {}
            if not user:
                raise HTTPException(404, "There is no account with this name.")
        result = []
        count = max(1, min(limit, 100))
        for book in dress(news.books(store, user["id"]), user):
            if "audiobook" in book["has"] or book["has"] and book["because"]["what"] != "narrator":
                continue
            item = {field: book[field] for field in ("id", "title", "authors", "narrators", "audiobook", "released", "has", "asked", "because")}
            result.append(item | {"cover": "/api/cover/" + book["id"] if book["cover"] else "", "sample": book["sample"]})
            if len(result) == count:
                break
        return result

    @app.get("/api/shelves")
    async def names(_: Member) -> list[dict[str, str]]:
        return await catalog.shelves()

    @app.get("/api/shelf")
    async def shelf(user: Member, category: str = "", order: str = "popular") -> list[Book]:
        await shelves.ready()
        return dress(await catalog.shelf(category, order), user)

    @app.get("/api/series/{identity}")
    async def series(user: Member, identity: str) -> list[Book]:
        await shelves.ready()
        return dress(await catalog.series(identity), user)

    @app.get("/api/author")
    async def author(user: Member, name: str) -> list[Book]:
        await shelves.ready()
        return dress(await catalog.by_author(name), user)

    @app.get("/api/narrator")
    async def narrator(user: Member, name: str) -> list[Book]:
        await shelves.ready()
        recordings = await catalog.by_narrator(name)
        return dress(catalog._remember(merge(recordings, [])), user)

    @app.get("/api/book/{identity}")
    async def book(user: Member, identity: str) -> Book:
        found = store.recall("book:" + identity) if identity.startswith("c:") else await catalog.details(identity)
        if found is None:
            raise HTTPException(404, "This book is unknown.")
        await shelves.ready()
        return dress([found], user)[0]

    @app.get("/api/comics")
    async def find_comics(user: Member, q: str) -> list[Book]:
        if not comics.ready or len(q.strip()) < 2:
            return []
        try:
            return dress(await comics.search(q), user)
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise trouble("Mylar3", error) from None

    @app.get("/api/sample/{identity}")
    async def listen(_: Member, identity: str, request: Request) -> Response:
        return await sample(catalog, identity, request)

    @app.get("/api/cover/{identity}")
    async def cover(_: Member, identity: str) -> Response:
        """Covers come through this server: the browser of a reader talks to nobody else."""
        name = re.sub(r"[^\w]", "-", identity)[:40]
        file = program.folder / "covers" / name
        if not file.is_file():
            found = store.recall("book:" + identity)
            data = await load_cover(program.http, found["cover"]) if found and found.get("cover") else b""
            if not data:
                raise HTTPException(404, "There is no cover.")
            file.parent.mkdir(exist_ok=True)
            part = file.with_suffix(".part")
            part.write_bytes(data)
            os.replace(part, file)
        return FileResponse(file, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=2592000"})

    # Requests

    def listed(row: dict[str, Any], user: User) -> dict[str, Any]:
        book = json.loads(row["book"])
        readers = store.all("SELECT u.id, u.name FROM readers r JOIN users u ON u.id = r.user WHERE r.request = ? ORDER BY r.created", row["id"])
        return {**{name: row[name] for name in ("id", "kind", "title", "author", "state", "note", "progress", "created", "changed", "finished", "link")},
                "next": row["next"] if row["state"] in ("missing", "wanted") else 0, "book": book["id"], "narrators": book.get("narrators") if row["kind"] == "audiobook" and book.get("recording") else [], "cover": bool(book.get("cover")), "series": book.get("series") or "", "number": book.get("number") or "",
                "mine": any(reader["id"] == user["id"] for reader in readers), "readers": [reader["name"] for reader in readers] if user["role"] == "admin" else []}

    def allowed(number: int, user: User) -> dict[str, Any]:
        row = desk.show(number)
        if user["role"] != "admin" and not store.one("SELECT 1 FROM readers WHERE request = ? AND user = ?", number, user["id"]):
            raise HTTPException(404, "This request does not exist.")
        return row

    @app.post("/api/requests")
    async def ask(user: Member, body: Ask) -> list[dict[str, Any]]:
        who = user
        if body.reader:
            if user["role"] != "admin":
                raise HTTPException(403, "Only an administrator may ask for somebody else.")
            who = store.one("SELECT * FROM users WHERE name = ?", body.reader.strip()) or {}
            if not who:
                raise Wrong({"reader": "There is no account with this name."})
            who["trusted"] = 1          # the administrator has said yes already
        found = store.recall("book:" + body.book) if body.book.startswith("c:") else await catalog.book(body.book)
        if found is None:
            raise HTTPException(404, "This book is unknown.")
        if body.book.startswith("c:"):
            return [listed(await comics.ask(who, found), user)]
        if body.recording:
            choice = next((entry for entry in found.get("recordings", []) if entry["id"] == body.recording), None)
            if not choice or "audiobook" not in body.kinds or len(found["recordings"]) < 2:
                raise Wrong("This recording is unavailable. Open the book again.")
            found = dict(found)
            found.update(recording=choice["id"], narrators=choice["narrators"], minutes=choice["minutes"], dramatized=choice["dramatized"])
        rows = await desk.ask(who, found, body.kinds or ["ebook"], body.again and user["role"] == "admin")
        return [listed(row, user) for row in rows]

    @app.get("/api/requests")
    async def requests(user: Member, state: str = "", everyone: bool = False, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        states = {"open": OPEN, "done": ("done", "declined", "cancelled")}.get(state) or tuple(name for name in state.split(",") if name)
        where, values = ["1"], list[Any]()
        if states:
            where.append(f"state IN ({', '.join('?' * len(states))})")
            values += states
        if not everyone or user["role"] != "admin":
            where.append("id IN (SELECT request FROM readers WHERE user = ?)")
            values.append(user["id"])
        rows = store.all(f"SELECT * FROM requests WHERE {' AND '.join(where)} ORDER BY state = 'asked' DESC, changed DESC, id DESC LIMIT ? OFFSET ?", *values, max(1, min(500, limit)), max(0, offset))
        return [listed(row, user) for row in rows]

    @app.get("/api/requests/{number}")
    async def request_(user: Member, number: int) -> dict[str, Any]:
        row = allowed(number, user)
        found = listed(row, user) | {"events": store.all("SELECT at, text FROM events WHERE request = ? ORDER BY id DESC LIMIT 60", number)}
        if user["role"] == "admin":
            found["place"] = row["place"]
            found["releases"] = desk.releases(number)
            found["grabs"] = store.all("SELECT name, size, protocol, indexer, client, state, progress, started, ended, reason FROM grabs WHERE request = ? ORDER BY id DESC", number)
        return found

    @app.post("/api/requests/{number}/{action}")
    async def act(user: Member, number: int, action: str, body: Answer) -> dict[str, Any]:
        row = allowed(number, user)
        if action == "cancel":
            others = store.value("SELECT count(*) FROM readers WHERE request = ? AND user != ?", number, user["id"])
            if others and user["role"] != "admin":          # somebody else waits for it too
                store.run("DELETE FROM readers WHERE request = ? AND user = ?", number, user["id"])
                return {}
            await (comics if row["kind"] == "comic" else desk).cancel(number)
            return {}
        if user["role"] != "admin":
            raise HTTPException(403, "Only an administrator may do this.")
        if action == "approve":
            desk.approve(number)
            if row["kind"] == "comic":
                await comics.start(number)
        elif action == "decline":
            desk.decline(number, body.reason)
        elif action == "retry":
            await desk.retry(number)
        elif action == "search":
            await desk.look(number)
        elif action == "take":
            await desk.take(number, body.release)
        else:
            raise HTTPException(404, "There is no such action.")
        return listed(desk.show(number), user)

    # Following

    @app.get("/api/follows")
    async def follows(user: Member) -> list[dict[str, Any]]:
        return [row | {"kinds": row["kinds"].split(",") if row["kinds"] else []} for row in store.all("SELECT id, what, name, key, kinds, created FROM follows WHERE user = ? ORDER BY name", user["id"])]

    @app.post("/api/follows")
    async def follow(user: Member, body: Follow) -> dict[str, Any]:
        return {"id": await desk.follow(user, body.what, body.name.strip(), body.key, body.kinds)}

    @app.delete("/api/follows/{number}")
    async def unfollow(user: Member, number: int) -> dict[str, Any]:
        store.run("DELETE FROM follows WHERE id = ? AND user = ?", number, user["id"])
        return {}

    # Administration

    @app.get("/api/settings")
    async def shown(_: Admin) -> dict[str, Any]:
        return settings.shown()

    @app.put("/api/settings")
    async def save(_: Admin, request: Request) -> dict[str, Any]:
        body = await request.json()
        if not isinstance(body, dict):
            raise Wrong("Send the settings as an object.")
        if "notify.admins" in body:
            notify.check(str(body["notify.admins"]))
        settings.save(body)
        shelves.read = 0.0
        comics.read = -1e9
        desk.trouble.clear()
        store.run("UPDATE requests SET next = 0 WHERE state = 'wanted'")
        desk.wake.set()
        return settings.shown()

    @app.post("/api/settings/test/{service}")
    async def test(admin: Admin, service: str) -> dict[str, str]:
        try:
            if service == "prowlarr":
                return {"text": await program.prowlarr.test()}
            if service in ("usenet", "torrent"):
                return {"text": await client(program.http, settings, service).test()}
            if service == "audiobookshelf":
                return {"text": await Audiobookshelf(program.http, settings).test()}
            if service == "calibreweb":
                return {"text": f"Calibre-Web knows you and shows {counted(len(await calibreweb.shelves(admin['name'])), 'shelf', 'shelves')}."}
            if service == "mylar":
                return {"text": await comics.test()}
            if service == "notify":
                await notify.send(program.http, settings["notify.admins"], NAME, "Messages for administrators will arrive here.")
                return {"text": "Sent."}
            if service == "folders":
                return {"text": await asyncio.to_thread(folders)}
        except (Trouble, httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError) as error:
            names = {"usenet": NAMES.get(settings["usenet.type"], "The Usenet program"), "torrent": NAMES.get(settings["torrent.type"], "The torrent program"), "notify": "The service", "calibreweb": "Calibre-Web"}
            raise Wrong(str(trouble(names.get(service, service.capitalize()), error))) from None
        raise HTTPException(404, "There is no such service.")

    def folders() -> str:
        said = []
        for kind in KINDS:
            if name := settings[f"{kind}s.folder"]:
                folder = Path(name)
                if not folder.is_dir():
                    raise Trouble(f"{name} does not exist here.")
                probe = folder / f".{NAME.lower()}-test"
                try:
                    probe.mkdir()
                    probe.rmdir()
                except OSError as error:
                    raise Trouble(f"{name} cannot be written: {error.strerror}.") from None
                said.append(f"{name} is writable")
        if name := settings["calibre.folder"]:
            if not (Path(name) / "metadata.db").is_file():
                raise Trouble(f"There is no metadata.db in {name}.")
            said.append("the Calibre library is there")
        return (", ".join(said) or "No folder is set") + "."

    @app.get("/api/status")
    async def status(_: Admin) -> dict[str, Any]:
        counts = {row["state"]: row["count"] for row in store.all("SELECT state, count(*) AS count FROM requests GROUP BY state")}
        return {"trouble": desk.trouble | shelves.trouble, "counts": counts, "owned": {kind: sum(book.kind == kind for book in shelves.books) for kind in KINDS}, "version": VERSION}

    @app.get("/api/users")
    async def users(_: Admin) -> list[dict[str, Any]]:
        return [row | {"trusted": bool(row["trusted"]), "password": bool(row["password"])} for row in store.all(
            "SELECT id, name, role, trusted, password != '' AS password, created, seen, (SELECT count(*) FROM readers WHERE user = users.id) AS requests FROM users ORDER BY name")]

    @app.post("/api/users")
    async def new_user(_: Admin, body: NewUser) -> dict[str, Any]:
        return {"id": (await accounts.create(body.name, body.password, body.role, body.trusted))["id"]}

    @app.patch("/api/users/{number}")
    async def change_user(admin: Admin, number: int, body: ChangedUser) -> dict[str, Any]:
        user = accounts.get(number)
        if user is None:
            raise HTTPException(404, "This account does not exist.")
        if body.notify is not None:
            store.change("users", number, notify=notify.check(body.notify, user["role"] == "admin", settings["notify.admins"]))
        if body.role is not None:
            if body.role not in ("admin", "member"):
                raise Wrong("Choose admin or member.")
            if number == admin["id"] and body.role != "admin":
                raise Wrong("You cannot take the administration from yourself.")
            store.change("users", number, role=body.role)
            if body.role != "admin":        # members have no page to see or remove keys
                store.run("DELETE FROM keys WHERE user = ?", number)
        if body.trusted is not None:
            store.change("users", number, trusted=int(body.trusted))
        if body.shelf is not None:
            store.change("users", number, shelf=body.shelf)
        if body.password:
            store.change("users", number, password=await accounts.hash(body.password))
            accounts.end_others(number)
        return {}

    @app.delete("/api/users/{number}")
    async def remove_user(admin: Admin, number: int) -> dict[str, Any]:
        if number == admin["id"]:
            raise Wrong("You cannot remove yourself.")
        store.run("DELETE FROM users WHERE id = ?", number)
        return {}

    @app.get("/api/keys")
    async def keys(user: Admin) -> list[dict[str, Any]]:
        return store.all("SELECT rowid AS id, name, created, seen FROM keys WHERE user = ? ORDER BY created", user["id"])

    @app.post("/api/keys")
    async def new_key(user: Admin, body: Name) -> dict[str, str]:
        return {"key": accounts.make_key(user["id"], body.name)}

    @app.delete("/api/keys/{number}")
    async def remove_key(user: Admin, number: int) -> dict[str, Any]:
        store.run("DELETE FROM keys WHERE rowid = ? AND user = ?", number, user["id"])
        return {}

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    async def nothing(rest: str) -> Response:
        return JSONResponse({"error": "There is no such address."}, 404)

    app.mount("/", StaticFiles(directory=PAGES, html=True), name="web")
    return app
