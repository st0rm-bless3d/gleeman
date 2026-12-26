import asyncio
import sqlite3

import httpx
import pytest
from conftest import turn
from test_desk import EMMA, GOOD, WORLDS
from world import recording

from gleeman.catalog import from_library
from gleeman.libraries import Owned
from gleeman.web import create

pytestmark = pytest.mark.anyio
PASSWORD = "correct horse"


async def sign_in(page, name="ada", first=True):
    answer = await page.post("/api/setup" if first else "/api/login", json={"name": name, "password": PASSWORD})
    assert answer.status_code == 200, answer.text
    return answer


@pytest.fixture
async def member(program, page):
    """A second browser, of somebody who is no administrator."""
    await sign_in(page)
    await page.post("/api/users", json={"name": "bob", "password": PASSWORD})
    async with httpx.AsyncClient(transport=page._transport, base_url="http://books.example") as browser:
        await sign_in(browser, "bob", first=False)
        yield browser


# Who asks

async def test_the_first_visit(page):
    assert (await page.get("/api/me")).json() == {"name": "Gleeman", "version": "1.2.0", "first": True, "user": None}
    cookie = (await sign_in(page)).headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    assert (await page.get("/api/me")).json()["user"]["role"] == "admin"
    assert (await page.post("/api/setup", json={"name": "eve", "password": PASSWORD})).status_code == 403


async def test_the_cookie_behind_https(page):
    answer = await page.post("/api/setup", json={"name": "ada", "password": PASSWORD}, headers={"X-Forwarded-Proto": "https"})
    assert "secure" in answer.headers["set-cookie"].lower()


async def test_nothing_without_a_sign_in(program, page):
    paths = [(method, route.path) for route in create(program, work=False).routes for method in getattr(route, "methods", None) or [] if route.path.startswith("/api/")]
    assert len(paths) > 40
    for method, path in paths:
        if method != "HEAD" and path not in ("/api/me", "/api/login", "/api/logout", "/api/setup", "/api/openapi.json", "/api/{rest:path}"):
            answer = await page.request(method, path.replace("{number}", "1").replace("{identity}", "x").replace("{action}", "cancel").replace("{service}", "x"), json={})
            assert answer.status_code == 401, (method, path)


async def test_what_only_administrators_may_do(program, member):
    for method, path in [("GET", "/api/settings"), ("PUT", "/api/settings"), ("GET", "/api/users"), ("POST", "/api/users"), ("DELETE", "/api/users/1"), ("GET", "/api/status"),
                         ("GET", "/api/keys"), ("POST", "/api/keys"), ("POST", "/api/settings/test/prowlarr"), ("PATCH", "/api/users/2")]:
        assert (await member.request(method, path, json={"name": "x", "role": "admin"})).status_code == 403, path
    assert (await member.get("/api/me")).json()["user"]["role"] == "member"


async def test_wrong_passwords(page, clock):
    await sign_in(page)
    page.cookies.clear()
    wrong = {"name": "ada", "password": "wrong"}
    for _ in range(5):
        assert (await page.post("/api/login", json=wrong)).json()["error"] == "The name or the password is wrong."
    right = {"name": "ada", "password": PASSWORD}
    assert "Too many attempts" in (await page.post("/api/login", json=right)).json()["error"]
    assert (await page.post("/api/login", json={"name": "eve", "password": "wrong"})).json()["error"] == "The name or the password is wrong."      # like a real name
    clock.go(seconds=6)
    assert (await page.post("/api/login", json=right)).status_code == 200


async def test_a_new_password_ends_the_other_sessions(program, member, page):
    async with httpx.AsyncClient(transport=page._transport, base_url="http://books.example") as other:
        await sign_in(other, "bob", first=False)
        assert (await member.patch("/api/me", json={"password": "another horse", "old": "wrong"})).status_code == 422
        assert (await member.patch("/api/me", json={"password": "short", "old": PASSWORD})).json()["fields"] == {"password": "Use at least 8 characters."}
        assert (await member.patch("/api/me", json={"password": "another horse", "old": PASSWORD})).status_code == 200
        assert (await member.get("/api/me")).json()["user"] and not (await other.get("/api/me")).json()["user"]
    await member.post("/api/logout")
    assert not (await member.get("/api/me")).json()["user"]


async def test_other_sites_cannot_act_for_somebody(page):
    await sign_in(page)
    assert (await page.post("/api/follows", json={"what": "author", "name": "x", "kinds": []}, headers={"Sec-Fetch-Site": "cross-site"})).status_code == 403
    assert (await page.get("/api/me", headers={"Sec-Fetch-Site": "cross-site"})).status_code == 200


async def test_a_sign_in_proxy(program, page):
    program.settings.save({"access.header": "Remote-User", "access.proxies": ["10.0.0.0/8"], "access.admins": ["ada"]})
    app = create(program, work=False)

    async def who(name, address):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=(address, 1)), base_url="http://books.example") as browser:
            return (await browser.get("/api/me", headers={"Remote-User": name})).json()["user"]
    assert (await who("ada", "10.1.2.3"))["role"] == "admin"
    assert (await who("carl", "10.1.2.3"))["role"] == "member"
    assert await who("ada", "192.168.1.9") is None                          # anybody could send this header
    assert await who("<script>", "10.1.2.3") is None


async def test_keys_for_programs(program, page):
    await sign_in(page)
    key = (await page.post("/api/keys", json={"name": "home page"})).json()["key"]
    page.cookies.clear()
    assert (await page.get("/api/requests", headers={"X-Api-Key": key})).status_code == 200
    assert (await page.get("/api/requests", headers={"X-Api-Key": key[:-1]})).status_code == 401
    assert key not in str(program.store.all("SELECT * FROM keys"))          # only its digest is kept
    (row,) = (await page.get("/api/keys", headers={"X-Api-Key": key})).json()
    await page.delete(f"/api/keys/{row['id']}", headers={"X-Api-Key": key})
    assert (await page.get("/api/requests", headers={"X-Api-Key": key})).status_code == 401


async def test_people(page, member, program):
    users = {row["name"]: row for row in (await page.get("/api/users")).json()}
    assert users["bob"]["password"] is True                                 # whether there is one, not the password
    number = users["bob"]["id"]
    await page.patch(f"/api/users/{number}", json={"trusted": True})
    assert program.accounts.get(number)["trusted"] == 1
    assert (await page.patch(f"/api/users/{users['ada']['id']}", json={"role": "member"})).status_code == 422
    assert (await page.delete(f"/api/users/{users['ada']['id']}")).status_code == 422
    assert (await page.post("/api/users", json={"name": "BOB"})).json()["fields"] == {"name": "This name is taken."}
    await page.delete(f"/api/users/{number}")
    assert not (await member.get("/api/me")).json()["user"]


# Settings

async def test_secrets_stay_inside(program, page):
    await sign_in(page)
    text = (await page.get("/api/settings")).text
    assert not any(secret in text for secret in ("prowlarr-key", "sabnzbd-key", "torrent-password", "shelf-key"))
    shown = (await page.get("/api/settings")).json()
    assert shown["prowlarr.key"] == {"value": True, "kind": "secret", "choices": [], "fixed": True}


async def test_wrong_settings_are_marked(page):
    await sign_in(page)
    answer = await page.put("/api/settings", json={"mylar.url": "ftp://x", "releases.patience": 1, "prowlarr.url": "http://other", "nonsense": 1, "kavita.link": "https://comics.example"})
    assert answer.status_code == 422
    assert set(answer.json()["fields"]) == {"mylar.url", "releases.patience", "prowlarr.url", "nonsense"}
    assert (await page.get("/api/settings")).json()["kavita.link"]["value"] == ""           # all or nothing


@pytest.mark.parametrize("service, said", [
    ("prowlarr", "Prowlarr 2.6.5, 2 sources: News, Torrents"), ("usenet", "SABnzbd 5.2.0"), ("torrent", "qBittorrent 5.3.1"), ("audiobookshelf", "Audiobookshelf, 1 library"),
])
async def test_the_test_buttons(page, world, service, said):
    await sign_in(page)
    assert (await page.post(f"/api/settings/test/{service}")).json() == {"text": said}
    world.broken[{"usenet": "sabnzbd", "torrent": "qbittorrent"}.get(service, service)] = httpx.ConnectError
    answer = await page.post(f"/api/settings/test/{service}")
    assert answer.status_code == 422 and answer.json()["error"].endswith("cannot be reached.") and "secret-key" not in answer.text


async def test_the_folders(page, program, tmp_path):
    await sign_in(page)
    assert "is writable" in (await page.post("/api/settings/test/folders")).json()["text"]
    (tmp_path / "ebooks").rmdir()
    assert "does not exist here" in (await page.post("/api/settings/test/folders")).json()["error"]


# Books and requests

async def test_from_the_search_to_the_shelf(program, page, world):
    await sign_in(page)
    world.recordings = [recording("B000000001", "The War of the Worlds", "H. G. Wells", 391)]
    world.offers = [GOOD]
    (book,) = (await page.get("/api/search", params={"q": "war of the worlds"})).json()
    assert book["has"] == {} and book["asked"] == {}
    (row,) = (await page.post("/api/requests", json={"book": book["id"], "kinds": ["audiobook"]})).json()
    assert (row["state"], row["mine"]) == ("wanted", True)
    await turn(program)
    (book,) = (await page.get("/api/search", params={"q": "war of the worlds"})).json()
    assert book["asked"]["audiobook"]["state"] == "downloading"
    world.finish()
    await turn(program)
    assert (await page.get(f"/api/book/{book['id']}")).json()["has"] == {"audiobook": "https://listen.example/item/item-1"}
    answer = await page.post("/api/requests", json={"book": book["id"], "kinds": ["audiobook"]})
    assert answer.status_code == 422 and "already" in answer.json()["error"]


async def test_a_request_shows_everything_but_the_links(program, page, world):
    await sign_in(page)
    world.offers = [GOOD]
    await program.desk.ask(program.accounts.get(1), WORLDS, ["audiobook"])
    await turn(program)
    answer = await page.get("/api/requests/1")
    assert answer.json()["releases"][0]["name"] == GOOD.name and answer.json()["grabs"][0]["client"] == "SABnzbd"
    assert "secret-key" not in answer.text and "guid" not in answer.text


async def test_requests_of_others(program, page, member, world):
    await program.desk.ask(program.accounts.get(1), WORLDS, ["audiobook"])
    await program.desk.ask(program.accounts.get(2), EMMA, ["ebook"])
    assert [row["title"] for row in (await member.get("/api/requests", params={"everyone": True})).json()] == ["Emma"]
    assert (await member.get("/api/requests/1")).status_code == 404
    assert (await member.post("/api/requests/1/cancel", json={})).status_code == 404
    assert (await member.post("/api/requests/2/approve", json={})).status_code == 403
    assert len((await page.get("/api/requests", params={"everyone": True})).json()) == 2
    row = (await member.get("/api/requests/2")).json()
    assert "releases" not in row and row["readers"] == []


async def test_leaving_a_shared_request(program, page, member):
    await program.desk.ask(program.accounts.get(2), WORLDS, ["audiobook"])
    await program.desk.ask(program.accounts.get(1), WORLDS, ["audiobook"])
    await member.post("/api/requests/1/cancel", json={})
    assert program.desk.show(1)["state"] == "wanted" and (await member.get("/api/requests")).json() == []


async def test_messages_only_to_safe_addresses(page, member, world):
    assert (await member.patch("/api/me", json={"notify": "json+http://10.0.0.1/x"})).status_code == 422
    assert (await member.patch("/api/me", json={"notify": "ntfy"})).status_code == 422
    assert (await member.patch("/api/me", json={"notify": "https://ntfy.sh/bob"})).status_code == 200
    await member.post("/api/me/test")
    assert world.messages[-1]["topic"] == "bob"
    home = "http://ha.example:8123/api/webhook/"
    assert (await page.patch("/api/users/2", json={"notify": home + "bob"})).status_code == 422
    await page.put("/api/settings", json={"notify.admins": home + "ada"})
    assert (await page.patch("/api/users/2", json={"notify": home + "bob"})).status_code == 200
    assert (await member.patch("/api/users/2", json={"notify": home + "bob"})).status_code == 403


async def test_only_a_number_names_a_shelf(member):
    assert (await member.patch("/api/me", json={"shelf": "x"})).status_code == 422
    assert (await member.patch("/api/me", json={"shelf": "7"})).status_code == 200


async def test_members_cannot_reach_machines_at_home_through_messages(program, page, member, world):
    for address in ("http://192.168.1.1/admin", "https://gotify.example/message?token=x", "http://ntfy.sh/bob", "https://ntfy.sh:8443/bob", "https://discord.com.example/api/webhooks/1/x"):
        assert (await member.patch("/api/me", json={"notify": address})).status_code == 422
    program.settings.save({"notify.admins": "http://somewhere.example:8080/admins"})
    assert (await member.patch("/api/me", json={"notify": "http://somewhere.example:8080/bob"})).status_code == 200
    assert (await member.patch("/api/me", json={"notify": "http://somewhere.example/bob"})).status_code == 422
    program.settings.save({"notify.admins": ""})                     # what was allowed once is asked again before each message
    calls = len(world.calls)
    assert (await member.post("/api/me/test")).status_code == 422
    program.desk.tell_readers(finished(program), "Your book is here", "x")
    await asyncio.gather(*program.desk.messages)
    assert len(world.calls) == calls


def finished(program):
    number = program.store.add("requests", kind="ebook", book="{}", key="x", title="x", author="", state="done", created=1, changed=1)
    program.store.add("readers", request=number, user=2, created=1)
    return program.desk.show(number)


async def test_wrong_passwords_of_one_visitor_do_not_lock_out_another(program, page):
    await sign_in(page)
    program.settings.save({"access.proxies": ["10.0.0.0/8"]})
    app = create(program, work=False)

    async def login(password, client, *seen):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=(client, 1)), base_url="http://books.example") as browser:
            return (await browser.post("/api/login", json={"name": "ada", "password": password}, headers={"X-Forwarded-For": ", ".join(seen)})).status_code
    for number in range(7):
        await login("wrong", "10.1.2.3", f"1.1.1.{number}", "203.0.113.5")      # what the visitor wrote there does not count
    assert await login(PASSWORD, "10.1.2.3", "203.0.113.5") == 422
    assert await login(PASSWORD, "10.1.2.3", "203.0.113.6") == 200
    assert await login(PASSWORD, "10.1.2.3", "203.0.113.6", "10.9.9.9") == 200
    for _ in range(7):
        await login("wrong", "198.51.100.7", "203.0.113.8")                     # not a known proxy, so only its own address counts
    assert await login(PASSWORD, "198.51.100.7", "203.0.113.9") == 422


async def test_a_program_of_the_administrator_is_not_for_members(program, page, member):
    for known, wanted in [("json+http://ha.example:8123/api/webhook/x", "http://ha.example:8123/api/webhook/y"), ("https://home.example/ntfy/admins", "https://home.example/other/y"),
                          ("https://home.example/gotify/message?token=x", "https://home.example/message?token=y")]:
        program.settings.save({"notify.admins": known})
        assert (await member.patch("/api/me", json={"notify": wanted})).status_code == 422, known
    assert (await member.patch("/api/me", json={"notify": "https://home.example/gotify/message?token=y"})).status_code == 200


async def test_many_passwords_at_once(program, page):
    await sign_in(page)
    answers = await asyncio.gather(*(page.post("/api/login", json={"name": "ada", "password": f"wrong {number}"}) for number in range(20)))
    said = [answer.json()["error"] for answer in answers]
    assert sum("Too many" in text for text in said) >= 13
    program.accounts.failures |= {f"x|{number}": (1, 0.0) for number in range(6000)}
    await page.post("/api/login", json={"name": "eve", "password": "wrong"})
    assert "Too many" in (await page.post("/api/login", json={"name": "ada", "password": PASSWORD})).json()["error"]


async def test_the_proxy_says_a_name_once(program, page):
    await sign_in(page)
    program.settings.save({"access.header": "Remote-User", "access.proxies": ["10.0.0.0/8"]})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create(program, work=False), client=("10.1.2.3", 1)), base_url="http://books.example") as browser:
        assert (await browser.get("/api/me", headers=[("Remote-User", "carl")])).json()["user"]["name"] == "carl"
        assert (await browser.get("/api/me", headers=[("Remote-User", "ada"), ("Remote-User", "carl")])).json()["user"] is None
        for number in range(7):         # some proxies add a line of their own instead of continuing the visitor's
            await browser.post("/api/login", json={"name": "ada", "password": "wrong"}, headers=[("X-Forwarded-For", f"1.1.1.{number}"), ("X-Forwarded-For", "203.0.113.5")])
        answer = await browser.post("/api/login", json={"name": "ada", "password": PASSWORD}, headers=[("X-Forwarded-For", "203.0.113.5")])
        assert "Too many" in answer.json()["error"]


async def test_the_first_visitor_through_a_proxy_with_known_administrators(program, page):
    program.settings.save({"access.header": "Remote-User", "access.proxies": ["10.0.0.0/8"], "access.admins": ["ada"]})
    assert not (await page.get("/api/me")).json()["first"]
    assert (await page.post("/api/setup", json={"name": "eve", "password": PASSWORD})).status_code == 403
    assert program.accounts.by_proxy("carl", "10.1.2.3")["role"] == "member" and program.accounts.by_proxy("ada", "10.1.2.3")["role"] == "admin"


async def test_a_former_administrator_loses_keys(program, page, member):
    await page.patch("/api/users/2", json={"role": "admin"})
    key = (await member.post("/api/keys", json={"name": "x"})).json()["key"]
    await page.patch("/api/users/2", json={"role": "member"})
    assert program.accounts.by_key(key) is None


async def test_an_account_without_a_password_gets_none(program, page, member):
    program.store.run("UPDATE users SET password = '' WHERE id = 2")
    assert (await member.patch("/api/me", json={"password": PASSWORD})).status_code == 422


async def test_asking_for_somebody_else(program, page, member, world):
    world.recordings = [recording("B000000001", "The War of the Worlds", "H. G. Wells", 391)]
    book = (await page.get("/api/search", params={"q": "war of the worlds"})).json()[0]
    body = {"book": book["id"], "kinds": ["audiobook"], "reader": "bob"}
    assert (await member.post("/api/requests", json=body)).status_code == 403
    assert (await page.post("/api/requests", json=body | {"reader": "nobody"})).status_code == 422
    (row,) = (await page.post("/api/requests", json=body)).json()
    assert row["state"] == "wanted" and row["readers"] == ["bob"] and not row["mine"]
    assert [event["text"] for event in (await member.get("/api/requests/1")).json()["events"]] == ["Asked for the audiobook."]


async def test_an_administrator_chooses_a_shelf(program, page, member):
    assert (await page.patch("/api/users/2", json={"shelf": "x"})).status_code == 422
    assert (await page.patch("/api/users/2", json={"shelf": "7"})).status_code == 200 and program.accounts.get(2)["shelf"] == "7"


async def test_health_counts_troubles(program, page):
    program.desk.trouble["search"] = "Prowlarr cannot be reached."
    assert (await page.get("/health")).json() == {"status": "ok", "trouble": 1}


@pytest.mark.parametrize("address", ["https://ntfy.sh:abc/bob", "https://[nowhere/bob", "https://ntfy.sh:99999/bob", "json+http://hook:x/y"])
async def test_an_address_that_nothing_can_be_sent_to(page, address):
    await sign_in(page)
    assert (await page.patch("/api/me", json={"notify": address})).status_code == 422
    assert (await page.patch("/api/me", json={"notify": "tgram://123456:ABC-def/789"})).status_code == 200


async def test_covers_come_through_this_server(program, page, world):
    await sign_in(page)
    program.store.keep("book:a:B000000001", WORLDS, 60)
    program.store.keep("book:a:B000000009", WORLDS | {"cover": "http://10.0.0.1/secret"}, 60)
    program.store.keep("book:a:B000000008", WORLDS | {"cover": "https://m.media-amazon.com.evil.example/x.jpg"}, 60)
    for _ in range(2):
        answer = await page.get("/api/cover/a:B000000001")
        assert answer.status_code == 200 and answer.headers["content-type"] == "image/jpeg"
    assert sum("media-amazon" in call for call in world.calls) == 1             # the second time from the disk
    for other in ("a:B000000009", "a:B000000008", "a:unknown", "..%2f..%2fgleeman.db"):
        assert (await page.get(f"/api/cover/{other}")).status_code == 404
    assert not any("10.0.0.1" in call or "evil" in call for call in world.calls)


async def test_the_page_itself(page):
    answer = await page.get("/")
    assert answer.status_code == 200 and "<script" in answer.text
    assert "default-src 'self'" in answer.headers["content-security-policy"] and answer.headers["cache-control"] == "no-cache"
    assert (await page.get("/api/me")).headers["cache-control"] == "no-store"
    assert (await page.get("/api/nothing")).status_code == 404
    assert (await page.get("/health")).json() == {"status": "ok", "trouble": 0}


async def test_the_catalogues_are_away(page, world):
    await sign_in(page)
    world.broken |= {"api.audible.com": 404, "openlibrary.org": 404}
    answer = await page.get("/api/search", params={"q": "emma"})
    assert answer.status_code == 502 and answer.json() == {"error": "The catalogue cannot be reached."}


async def test_unknown_books_and_requests(page):
    await sign_in(page)
    assert (await page.post("/api/requests", json={"book": "a:B0NOTHING0", "kinds": ["ebook"]})).status_code == 404
    assert (await page.post("/api/requests/99/retry", json={})).status_code == 422
    assert (await page.get("/api/book/x")).status_code == 404


async def test_an_administrator_answers(program, page, member, world):
    await program.desk.ask(program.accounts.get(2), WORLDS, ["audiobook"])
    await program.desk.ask(program.accounts.get(2), EMMA, ["ebook"])
    assert (await page.get("/api/me")).json()["waiting"] == 2
    assert (await page.post("/api/requests/1/approve", json={})).json()["state"] == "wanted"
    answer = (await page.post("/api/requests/2/decline", json={"reason": "Later"})).json()
    assert (answer["state"], answer["note"], answer["readers"]) == ("declined", "Later", ["bob"])
    world.offers = [GOOD]
    await page.post("/api/requests/1/search", json={})
    (release,) = (await page.get("/api/requests/1")).json()["releases"]
    assert (await page.post("/api/requests/1/take", json={"release": release["id"]})).json()["state"] == "downloading"
    assert (await page.post("/api/requests/1/cancel", json={})).json() == {}
    assert (await page.post("/api/requests/1/retry", json={})).json()["state"] == "wanted"
    assert (await page.post("/api/requests/1/explode", json={})).status_code == 404
    assert (await page.get("/api/status")).json()["counts"] == {"wanted": 1, "declined": 1}
    assert [row["state"] for row in (await page.get("/api/requests", params={"state": "done", "everyone": True})).json()] == ["declined"]


async def test_the_first_page(page, world):
    await sign_in(page)

    def rated(number, **more):
        return {"rating": {"overall_distribution": {"average_rating": 4, "num_ratings": number}}} | more
    world.recordings = [recording("B000000001", "Loved", "Ann Lee", **rated(5000)), recording("B000000002", "Unknown", "Bea May", **rated(3)),
                        recording("B000000003", "Announced", "Cat Fox", **rated(0, release_date="2099-01-01"))]
    assert (await page.get("/api/shelves")).json() == [{"id": "", "name": "All"}, {"id": "18580606011", "name": "Mystery"}]
    assert [book["title"] for book in (await page.get("/api/shelf")).json()] == ["Loved"]
    assert [book["title"] for book in (await page.get("/api/shelf", params={"order": "soon"})).json()] == ["Announced"]
    assert (await page.get("/api/shelf", params={"category": "../x"})).json() == []
    assert [book["title"] for book in (await page.get("/api/author", params={"name": "Ann Lee"})).json()] == ["Loved"]


async def test_following(page, world):
    await sign_in(page)
    world.recordings = [recording("B000000001", "The First", "Ann Lee")]
    number = (await page.post("/api/follows", json={"what": "author", "name": " Ann Lee ", "kinds": ["ebook", "audiobook"]})).json()["id"]
    (row,) = (await page.get("/api/follows")).json()
    assert (row["name"], row["kinds"]) == ("Ann Lee", ["ebook", "audiobook"])
    await page.delete(f"/api/follows/{number}")
    assert (await page.get("/api/follows")).json() == []


async def test_new_settings_count_at_once(program, page, world):
    await sign_in(page)
    program.desk.trouble["search"] = "old"
    assert (await page.put("/api/settings", json={"notify.admins": "https://ntfy.sh/admins"})).status_code == 200
    assert (await page.post("/api/settings/test/notify")).json() == {"text": "Sent."} and world.messages[0]["topic"] == "admins"
    assert program.desk.trouble == {} and program.desk.wake.is_set()
    assert (await page.put("/api/settings", json={"notify.admins": "nonsense"})).status_code == 422
    assert (await page.put("/api/settings", json=["x"])).status_code == 422


async def test_the_shelf_of_a_reader(program, page, world, tmp_path):
    with sqlite3.connect(tmp_path / "metadata.db") as db:
        db.executescript("""CREATE TABLE books(id INTEGER PRIMARY KEY, title TEXT, path TEXT); CREATE TABLE authors(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE books_authors_link(book INTEGER, author INTEGER); CREATE TABLE data(book INTEGER, format TEXT);
            INSERT INTO authors VALUES(1, 'Jane Austen'); INSERT INTO books VALUES(31, 'Emma', 'x'); INSERT INTO books_authors_link VALUES(31, 1); INSERT INTO data VALUES(31, 'EPUB');""")
    await sign_in(page)
    assert (await page.get("/api/me/shelves")).json() == []
    await page.put("/api/settings", json={"calibre.folder": str(tmp_path), "calibreweb.url": "http://calibre-web", "calibreweb.header": "X-Remote-User"})
    assert (await page.post("/api/settings/test/calibreweb")).json()["text"].startswith("Calibre-Web knows you")
    assert (await page.get("/api/me/shelves")).json() == [{"id": "7", "name": "Kobo & more"}]
    program.store.keep("book:a:B000000002", EMMA, 60)
    await program.shelves.ready()
    assert (await page.post("/api/me/shelf", json={"book": "a:B000000002"})).status_code == 422          # no shelf chosen yet
    await page.patch("/api/me", json={"shelf": "7"})
    assert (await page.post("/api/me/shelf", json={"book": "a:B000000002"})).status_code == 200
    assert world.shelved == [("ada", "31")]


async def test_an_administrator_can_choose_another_copy(program, page, member, world):
    world.offers = [GOOD]
    world.owns(WORLDS["title"], WORLDS["authors"][0], WORLDS["minutes"])
    program.store.keep("book:" + WORLDS["id"], WORLDS, 60)
    ask = {"book": WORLDS["id"], "kinds": ["audiobook"], "again": True}
    assert (await member.post("/api/requests", json=ask)).status_code == 422
    (row,) = (await page.post("/api/requests", json=ask)).json()
    assert row["state"] == "wanted"
    number = row["id"]
    program.desk.change(number, "done", finished=100, progress=1, place="old", link="old")
    path = f"/api/requests/{number}"
    await page.post(path + "/search", json={})
    (release,) = (await page.get(path)).json()["releases"]
    choice = {"release": release["id"]}
    assert (await member.post(path + "/take", json=choice)).status_code == 404
    answer = await page.post(path + "/take", json=choice)
    assert answer.status_code == 200
    changed = answer.json()
    assert (changed["id"], changed["state"], changed["finished"], changed["progress"], changed["link"]) == (number, "downloading", 0, 0, "")
    assert not program.desk.show(number)["place"] and len(world.jobs) == 1


async def test_a_dormant_session_cannot_be_renewed_before_cleanup(page, clock):
    await sign_in(page)
    clock.go(days=61)
    assert (await page.get("/api/me")).json()["user"] is None


async def test_validation_errors_omit_the_submitted_fields(page):
    answer = await page.post("/api/login", json={"password": "sample input"})
    assert answer.status_code == 422
    assert "sample input" not in answer.text


async def test_notification_addresses_are_write_only(page):
    await sign_in(page)
    address = "https://ntfy.sh/synthetic-topic"
    await page.put("/api/settings", json={"notify.admins": address})
    await page.patch("/api/me", json={"notify": address})
    assert (await page.get("/api/settings")).json()["notify.admins"]["value"] is True
    assert (await page.get("/api/me")).json()["user"]["notify"] is True


async def test_filed_covers_follow_the_same_rules_as_page_covers(program, monkeypatch):
    calls = []

    def respond(request):
        calls.append(request.url.host)
        if len(calls) == 1:
            return httpx.Response(302, headers={"Location": "https://elsewhere.example/image.jpg"})
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=b"x" * 3000)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        monkeypatch.setattr(program.desk, "http", http)
        assert not await program.desk._cover(WORLDS)
        assert calls == ["m.media-amazon.com"]


async def test_news_for_a_reader_requires_the_administrators_key(program, page, member, world, monkeypatch):
    from datetime import date

    world.recordings = [recording("B000000123", "Small Waves", "Ann Lee", release_date=date.today().isoformat(), sample_url="https://samples.audible.com/book.mp3")]
    answer = await member.post("/api/follows", json={"what": "narrator", "name": "A. Reader"})
    assert answer.status_code == 200
    assert (await member.get("/api/follows")).json()[0]["kinds"] == []
    assert (await page.get("/api/news")).json() == []
    assert (await member.get("/api/news?reader=ada")).status_code == 403
    assert (await page.get("/api/news?reader=bob")).status_code == 403
    key = (await page.post("/api/keys", json={"name": "shelf"})).json()["key"]
    page.cookies.clear()
    headers = {"X-Api-Key": key}
    assert (await page.get("/api/news?reader=nobody", headers=headers)).status_code == 404
    world.calls.clear()
    answer = await page.get("/api/news?reader=bob&limit=1", headers=headers)
    assert not world.calls
    assert answer.json() == (await member.get("/api/news")).json() == [
        {"id": "a:B000000123", "title": "Small Waves", "authors": ["Ann Lee"], "narrators": ["A. Reader"], "audiobook": True, "released": date.today().isoformat(),
         "cover": "/api/cover/a:B000000123", "sample": True, "has": {}, "asked": {}, "because": {"what": "narrator", "name": "A. Reader"}}]
    assert (await page.get("/api/cover/a:B000000123", headers=headers)).status_code == 200
    monkeypatch.setattr(world, "_samples_audible_com", lambda *_: httpx.Response(200, content=b"abc", headers={"Content-Type": "audio/mpeg"}), raising=False)
    assert (await page.get("/api/sample/a:B000000123", headers=headers)).content == b"abc"
    assert (await page.get("/api/news?reader=bob", headers={"X-Api-Key": "invalid"})).status_code == 401
    for kind, left in (("ebook", 1), ("audiobook", 0)):        # a narrator is news until the audiobook is here
        program.shelves.books = [Owned(kind, "test", "Small Waves", ("Ann Lee",))]
        program.shelves.by_word, program.shelves.by_asin = program.shelves._index(program.shelves.books)
        assert len((await member.get("/api/news")).json()) == left


async def test_new_search_cancels_the_old_catalogue_request(program, page, monkeypatch):
    await sign_in(page)
    started, stopped = asyncio.Event(), asyncio.Event()

    async def delayed(text):
        if text == "slow":
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                stopped.set()
        return []

    monkeypatch.setattr(program.catalog, "search", delayed)
    old = asyncio.create_task(page.get("/api/search/full?q=slow"))
    await asyncio.wait_for(started.wait(), 2)
    assert (await page.get("/api/search?q=fast")).status_code == 200
    assert (await page.get("/api/search/full?q=fast", headers={"User-Agent": "another phone"})).status_code == 200
    assert not stopped.is_set()
    assert (await page.get("/api/search/full?q=fast")).status_code == 200
    assert (await old).status_code == 409 and stopped.is_set()


async def test_typeahead_reuses_an_answer_and_limits_catalogue_calls(program, page, member, world):
    world.recordings = [recording("B000000004", "Little Sky", "Mia Rain")]
    (book,) = (await member.get("/api/search?q=little+sky")).json()
    world.calls.clear()
    assert (await member.get("/api/search/local?q=li")).json()["books"] == [book]
    assert (await member.get("/api/search/local?q=little+sky")).json()["complete"]
    assert (await member.get("/api/search/quick?q=little+sky")).json()["books"] == [book]
    assert not world.calls
    for number in range(120):
        await member.get(f"/api/search/full?q=word+{number}")
    assert (await member.get("/api/search/full?q=other")).status_code == 429
    assert (await page.get("/api/search/full?q=other")).status_code == 200


async def test_an_ebook_shows_its_recording_when_it_is_opened(program, page, world):
    await sign_in(page)
    book = from_library({"key": "/works/OL7W", "title": "Quiet Hills", "author_name": ["Ann Lee"]}, "en")
    program.catalog._remember([book])
    world.recordings = [recording("B000000007", "Quiet Hills", "Ann Lee")]
    opened = (await page.get("/api/book/w:OL7W")).json()
    assert opened["id"] == "a:B000000007" and opened["audiobook"]
    world.calls.clear()
    assert (await page.get("/api/book/w:OL7W")).json()["id"] == "a:B000000007"
    assert not world.calls
