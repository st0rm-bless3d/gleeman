import httpx
import pytest

from gleeman.config import Settings, Wrong
from gleeman.notify import check, send
from gleeman.store import Store


def settings(**environment):
    return Settings(Store(":memory:"), environment)


def test_where_a_setting_comes_from(tmp_path):
    (tmp_path / "key").write_text("from a file\n")
    found = settings(GLEEMAN_RELEASES_PATIENCE="30", GLEEMAN_PROWLARR_KEY_FILE=str(tmp_path / "key"), GLEEMAN_REQUESTS_NEVER="Emma, audiobook:Dracula", GLEEMAN_REQUESTS_BOTH="yes")
    assert (found["releases.patience"], found["prowlarr.key"], found["requests.never"], found["requests.both"]) == (30, "from a file", ["Emma", "audiobook:Dracula"], True)
    assert found["releases.smallest"] == 40
    found.save({"releases.smallest": "64"})
    assert found["releases.smallest"] == 64
    with pytest.raises(Wrong):
        found.save({"releases.patience": 60})           # the environment wins


def test_a_wrong_value_in_the_environment_stops_the_start():
    with pytest.raises(SystemExit, match="GLEEMAN_PROWLARR_URL"):
        settings(GLEEMAN_PROWLARR_URL="prowlarr:9696")


@pytest.mark.parametrize("key, value, kept", [
    ("prowlarr.url", "http://prowlarr:9696/ ", "http://prowlarr:9696"), ("paths", "/downloads=/data/dl\n/x/ = /y/", [["/downloads", "/data/dl"], ["/x", "/y"]]),
    ("access.proxies", "172.18.0.5, 10.0.0.0/8", ["172.18.0.5/32", "10.0.0.0/8"]), ("releases.pdf", True, True), ("books.region", "de", "de"),
])
def test_right_values(key, value, kept):
    found = settings()
    found.save({key: value})
    assert found[key] == kept


@pytest.mark.parametrize("key, value", [
    ("prowlarr.url", "http://user:password@prowlarr"), ("prowlarr.url", "javascript:alert(1)"), ("prowlarr.key", "a\nb"), ("paths", "downloads=/x"), ("access.proxies", "everybody"),
    ("releases.pdf", "maybe"), ("books.region", "mars"), ("releases.patience", "soon"), ("requests.never", 5),
])
def test_wrong_values(key, value):
    with pytest.raises(Wrong):
        settings().save({key: value})


def test_the_place_of_a_download():
    found = settings(GLEEMAN_PATHS="/downloads=/data/dl, /downloads/books=/books, /=/all")
    assert found.local_path("/downloads/a b/x") == "/data/dl/a b/x"
    assert found.local_path("/downloads/books/x") == "/books/x"             # the longest one counts
    assert found.local_path("/downloads2/x") == "/all/downloads2/x"
    assert settings().local_path("/as/it/is") == "/as/it/is"


def test_the_database_belongs_to_its_owner(tmp_path):
    Store(tmp_path / "new" / "x.db")
    assert (tmp_path / "new" / "x.db").stat().st_mode & 0o777 == 0o600
    store = Store(tmp_path / "new" / "x.db")
    store.run("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="newer version"):
        Store(tmp_path / "new" / "x.db")


def test_half_a_change_is_none():
    store = Store(":memory:")
    with pytest.raises(ZeroDivisionError), store:
        store.add("users", name="ada", created=1)
        1 / 0  # noqa: B018
    assert store.value("SELECT count(*) FROM users") == 0


# Messages

@pytest.mark.anyio
@pytest.mark.parametrize("address, body", [
    ("https://ntfy.sh/books", {"topic": "books", "title": "Title", "message": "Text", "tags": ["books"], "click": "https://x.example"}),
    ("https://discord.com/api/webhooks/1/abc", {"path": "/api/webhooks/1/abc", "username": "Gleeman", "embeds": [{"title": "Title", "description": "Text", "url": "https://x.example"}]}),
    ("tgram://123:abc/-42", {"path": "/bot123:abc/sendMessage", "chat_id": "-42", "text": "Title\nText\nhttps://x.example"}),
    ("json+https://somewhere.example/hook", {"path": "/hook", "source": "Gleeman", "title": "Title", "text": "Text", "link": "https://x.example"}),
    ("https://somewhere.example/api/webhook/abc", {"path": "/api/webhook/abc", "source": "Gleeman", "title": "Title", "text": "Text", "link": "https://x.example"}),
    ("https://somewhere.example/message?token=abc", {"path": "/message", "title": "Title", "message": "Text", "priority": 5, "extras": {"client::notification": {"click": {"url": "https://x.example"}}}}),
])
async def test_each_kind_of_message(world, address, body):
    async with httpx.AsyncClient(transport=httpx.MockTransport(world.handle)) as http:
        await send(http, check(address), "Title", "Text", "https://x.example")
    assert world.messages == [body]


@pytest.mark.parametrize("address", ["ntfy.sh/books", "https://ntfy.sh", "ftp://x/y", "tgram://token"])
def test_addresses_that_cannot_work(address):
    with pytest.raises(Wrong):
        check(address)


def test_a_members_topic_stays_in_the_configured_folder():
    known = "https://notify.example/books/admin"
    with pytest.raises(Wrong):
        check("https://notify.example/books/..", False, known)
    with pytest.raises(Wrong):
        check("https://notify.example/books/%2Fother", False, known)
    assert check("https://notify.example/books/reader", False, known)
