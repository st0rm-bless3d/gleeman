"""The page in a real browser, on a phone and on a computer. It is left out where there is no browser."""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from datetime import date

import httpx
import pytest
import uvicorn
from conftest import turn
from test_desk import BOOK, GOOD, SHORT
from world import Offer, recording, work

from gleeman.web import create

web = pytest.importorskip("playwright.async_api")
pytestmark = pytest.mark.anyio
PASSWORD = "correct horse"
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}
COMPUTER = {"viewport": {"width": 1280, "height": 860}}
# What a reader stumbles over: something sticks out at the side, or something to press has no name.
FAULTS = """() => {
  const found = [];
  for (const box of [document.documentElement, ...document.querySelectorAll("dialog, main, .request, .field, .kind")])
    if (box.checkVisibility() && box.scrollWidth > box.clientWidth + 1) found.push(`${box.tagName}.${box.className} is ${box.scrollWidth - box.clientWidth} px too wide`);
  for (const item of document.querySelectorAll("a, button, input, select, textarea, summary")) {
    const labels = [...(item.labels ?? []), ...item.querySelectorAll("[aria-label]")];
    const name = [item.getAttribute("aria-label"), item.innerText, ...labels.map((label) => label.getAttribute("aria-label") ?? label.innerText)].join("");
    if (item.checkVisibility() && !name.trim()) found.push(`no name: ${item.outerHTML.slice(0, 150)}`);
  }
  return found;
}"""


class Reader:
    """Somebody with a browser."""

    def __init__(self, page, address):
        self.page, self.address, self.said = page, address, []
        page.on("console", lambda message: self.said.append(message.text) if message.type in ("error", "warning") else None)
        page.on("pageerror", lambda error: self.said.append(str(error)))

    async def look(self):
        await web.expect(self.page.locator(".wait, .ghost, [aria-busy=true]")).to_have_count(0)
        faults = self.said + await self.page.evaluate(FAULTS)
        assert not faults, (self.page.url, faults)

    async def open(self, path=""):
        await self.page.goto(f"{self.address}/{path}")
        await self.page.reload()                # the same address with another part behind the # is no new page
        await self.look()

    async def press(self, name, role="button"):
        await self.page.get_by_role(role, name=name, exact=isinstance(name, str)).first.click()
        await self.look()

    async def write(self, name, text):
        await self.page.get_by_label(name, exact=True).first.fill(text)

    async def sees(self, *texts):
        for text in texts:
            await web.expect(self.page.get_by_text(text).filter(visible=True).first).to_be_visible()

    async def enter(self, name, button="Sign in"):
        await self.write("Name", name)
        await self.write("Password", PASSWORD)
        await self.press(button)


@pytest.fixture
async def address(program):
    """The page on a port of this machine."""
    server = uvicorn.Server(uvicorn.Config(create(program, work=False), host="127.0.0.1", port=0, log_level="warning", lifespan="off"))
    running = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    await running


@pytest.fixture
async def visit(address):
    """Opens the page for somebody with their own browser."""
    async with web.async_playwright() as tool:
        for channel in (None, "chrome"):
            try:
                browser = await tool.chromium.launch(channel=channel)
                break
            except web.Error:
                continue
        else:
            assert "CI" not in os.environ, "The tests need a browser."
            pytest.skip("There is no browser.")

        @asynccontextmanager
        async def visit(size=COMPUTER):
            window = await browser.new_context(**size)
            window.set_default_timeout(10_000)
            reader = Reader(await window.new_page(), address)
            await reader.open()
            yield reader
            await window.close()

        yield visit
        await browser.close()


@pytest.fixture
def books(world):
    mars = [("B00MARS001", "A Princess of Mars", "1"), ("B00MARS002", "The Gods of Mars", "2")]
    world.recordings = [recording("B000000001", "The War of the Worlds", "H. G. Wells", 391), recording("B000000002", "The Time Machine", "H. G. Wells", 210), recording("B000000003", "The Invisible Man", "H. G. Wells", 320),
                        recording("B000000004", "The Island of Doctor Moreau", "H. G. Wells", 270, release_date="2099-03-04"),
                        *(recording(asin, title, "Edgar Rice Burroughs", series=[{"asin": "B00SERIES1", "title": "Barsoom", "sequence": place}]) for asin, title, place in mars),
                        recording("B00SERIES1", "Barsoom", "Edgar Rice Burroughs", content_type="Series", relationships=[
                            {"asin": asin, "relationship_to_product": "child", "sequence": place, "sort": place} for asin, _, place in mars])]
    world.works = [work("OL1W", "Emma", "Jane Austen", 1815)]
    world.offers = [GOOD, SHORT, BOOK, Offer("H. G. Wells - The War of the Worlds - German Edition MP3", GOOD.size, GOOD.make)]


@pytest.mark.parametrize("size", [PHONE, COMPUTER], ids=["phone", "computer"])
async def test_from_the_first_visit_to_the_shelf(program, world, books, visit, size):
    async with visit(size) as ada:
        await ada.sees("Create the account of the administrator")
        await ada.enter("ada", "Create")
        await ada.sees("Settings", "Prowlarr knows the indexers and asks them all.", "0 ebooks and 0 audiobooks in the library")
        await ada.press("Test")
        await ada.sees(re.compile("2 of the sources know books|2 sources"))

        # Finding a book and asking for it
        await ada.press("Find", "link")
        await ada.sees("The Time Machine")
        await ada.write("Search", "war of the worlds")
        await ada.page.keyboard.press("Enter")
        await ada.press(re.compile("The War of the Worlds"), "link")
        await ada.sees("read by A. Reader", "6 h 31 min", "More by H. G. Wells")
        await ada.press("Ask for the audiobook")
        await ada.sees("Asked. The search has begun.", "Searching")

        # The first release is much too short, and the second one is right
        await turn(program)
        world.finish()
        await turn(program)
        await turn(program)
        await ada.open("#/requests")
        await ada.sees("Download begins")
        await ada.press(re.compile("The War of the Worlds"), "link")
        await ada.sees(re.compile("it lasts 1.6 hours and the book 6.5 hours"), "Asked for the audiobook.")
        await ada.page.locator("summary").click()
        await ada.look()
        await ada.sees("3 releases, 1 fits", "another language")
        world.finish()
        await turn(program)
        await ada.open("#/requests?state=done")
        await ada.sees(re.compile("In the library since"))
        await ada.press(re.compile("The War of the Worlds"), "link")
        await ada.page.locator("summary").press("Enter")
        await ada.sees("Take")
        await ada.look()
        await ada.open("#/?q=war+of+the+worlds&book=a:B000000001")
        await ada.sees("In the library")
        assert await ada.page.get_by_role("link", name="Open").get_attribute("href") == "https://listen.example/item/item-1"
        await ada.page.keyboard.press("Escape")
        await web.expect(ada.page.locator("dialog")).to_have_count(0)


@pytest.mark.parametrize("size", [PHONE, COMPUTER], ids=["phone", "computer"])
async def test_all_other_pages(program, world, books, visit, size):
    program.settings.save({"mylar.url": "http://mylar", "mylar.key": "mylar-key"})
    async with visit(size) as ada:
        await ada.enter("ada", "Create")
        await ada.open("#/")
        await ada.press("Coming")
        await ada.sees("March 2099", "The Island of Doctor Moreau")
        await ada.press("New")
        await ada.sees("No well-known book has come out here lately.")

        await ada.open("#/author/H.%20G.%20Wells")
        await ada.press("Follow")
        await ada.sees("New books by H. G. Wells are asked for by themselves.")
        await ada.open("#/series/B00SERIES1?name=Barsoom")
        await ada.sees("A Princess of Mars", "The Gods of Mars")
        await ada.press("Ask for all 2 missing audiobooks")
        await ada.sees("Asked for 2 audiobooks.")
        await ada.press("Following", "link")
        await ada.press("Stop following H. G. Wells")
        await ada.sees("You follow nobody yet")

        await ada.open("#/?q=little+nemo")
        await ada.sees("Nothing found for “little nemo”")
        await ada.press("Comics")
        await ada.press(re.compile("Little Nemo"), "link")
        await ada.sees("3 issues", "1905")
        await ada.press("Ask for the comic")
        await ada.press("Close")

        program.settings.save({"notify.admins": "https://ntfy.sh/updates"})
        await ada.open("#/settings")
        messages = ada.page.locator("form", has_text="Messages for administrators")
        await messages.get_by_role("button", name="Remove").click()
        await ada.look()
        assert not program.settings["notify.admins"]
        await ada.write("Lowest bit rate", "5000")
        await ada.page.locator("form", has_text="Lowest bit rate").get_by_role("button", name="Save").click()
        await ada.sees("Choose a number from 0 to 320.")
        ada.said.clear()                        # the browser itself reports the refusal
        await ada.write("Name of the program", "home page")
        await ada.press("New key")
        await ada.sees("Copy it now, it is shown only once:")

        await ada.press("ada", "link")
        await ada.write("Address", "https://ntfy.sh/ada")
        await ada.press("Save")
        await ada.press("Test")
        await ada.sees("Sent.")
        assert world.messages[-1]["topic"] == "ada"
        await ada.press("Sign out")
        await web.expect(ada.page.get_by_role("button", name="Sign in")).to_be_visible()


async def test_a_member_asks_and_the_administrator_answers(program, world, books, visit):
    async with visit() as ada, visit(PHONE) as bob:
        await ada.enter("ada", "Create")
        await ada.open("#/settings")
        await ada.page.locator("form", has=ada.page.get_by_role("button", name="Add")).get_by_label("Name").fill("bob")
        await ada.page.locator("form", has=ada.page.get_by_role("button", name="Add")).get_by_label("Password").fill(PASSWORD)
        await ada.press("Add")

        await bob.open()
        await bob.enter("bob")
        await web.expect(bob.page.get_by_role("link", name="Settings")).to_have_count(0)
        for title in ("The Time Machine", "The Invisible Man"):
            await bob.open()
            await bob.press(re.compile(title), "link")
            await bob.press("Ask for the audiobook")
            await bob.sees("Asked. Somebody has to approve it.", "Waits for approval")

        await ada.open("#/requests")
        await ada.press("Approve")
        await ada.sees(re.compile("is being searched"))
        ada.page.once("dialog", lambda box: asyncio.ensure_future(box.accept("We have three of them.")))
        await ada.press("Decline")
        await bob.open("#/requests?state=done")
        await bob.sees("We have three of them.")
        await bob.open("#/requests")
        await bob.sees("Approved.")
        ada.page.once("dialog", lambda box: asyncio.ensure_future(box.accept()))
        await ada.open("#/settings")
        await ada.press("Remove bob")
        await bob.page.reload()
        await web.expect(bob.page.get_by_role("button", name="Sign in")).to_be_visible()


async def test_listen_and_choose_a_recording_on_a_phone(world, visit, monkeypatch):
    def reading(number, title, name, minutes):
        return recording(f"B{number:09}", title, "Lena Vale", minutes, narrators=[{"name": name}], sample_url=f"https://samples.audible.com/{number}.mp3")

    world.recordings = [reading(1, "The Glass Tide", "Iris Lowe", 395), reading(2, "The Glass Tide", "Evan North", 447), reading(3, "Salt Lanterns", "Maia Reed", 280)]
    # Forty seconds of silence, with enough frames for the browser to seek.
    silence = (b"\xff\xfb\x90\x00" + bytes(413)) * 1532
    monkeypatch.setattr(world, "_samples_audible_com", lambda *_: httpx.Response(200, content=silence, headers={"Content-Type": "audio/mpeg"}), raising=False)
    async with visit() as ada, visit(PHONE) as bob:
        await ada.enter("ada", "Create")
        await ada.page.request.post(f"{ada.address}/api/users", data={"name": "bob", "password": PASSWORD})
        await bob.open()
        await bob.enter("bob")
        page = bob.page
        await bob.write("Search", "Lena Vale")
        await page.keyboard.press("Enter")
        await bob.sees("The Glass Tide")
        await bob.press("Play sample of Salt Lanterns")
        await bob.press("Pause sample of Salt Lanterns")
        await bob.press("Play sample of Salt Lanterns")
        await bob.press("Play sample of The Glass Tide")
        await page.wait_for_function("""() => [...document.querySelectorAll('.sample')].some(button => parseFloat(button.style.getPropertyValue('--played')) > 0)""")
        await web.expect(page.get_by_role("button", name="Play sample of Salt Lanterns")).to_be_visible()

        await bob.press(re.compile("The Glass Tide"), "link")
        sheet = page.get_by_role("dialog")
        await web.expect(sheet.locator(".listening .sample")).to_have_accessible_name(re.compile("Pause"))
        await bob.press("Forward 15 seconds")
        await web.expect(sheet.locator(".listening time")).to_have_text(re.compile("−0:2[0-5]"))
        await sheet.get_by_role("button", name=re.compile("Evan North")).first.click()
        await web.expect(sheet.locator(".listening .sample")).to_have_accessible_name(re.compile("Pause"))
        await bob.press("Ask for the audiobook")
        await bob.sees("Waits for approval")
        await bob.press("Close")
        await bob.press("Requests", "link")
        await bob.sees("The Glass Tide", "Evan North")


@pytest.mark.parametrize("size", [PHONE | {"color_scheme": "light"}, COMPUTER | {"color_scheme": "dark"}], ids=["phone-light", "computer-dark"])
async def test_a_member_finds_and_follows_a_narrator(program, ada, world, visit, monkeypatch, size):
    await program.accounts.create("bob", PASSWORD)
    world.recordings = [recording("B000000012", "Summer Glass", "Lena Vale", narrators=[{"name": "Iris Lowe"}],
                                  release_date=date.today().isoformat(), sample_url="https://samples.audible.com/12.mp3")]
    audible = world._api_audible_com

    def catalogue(request, path):
        if path.endswith("/searchsuggestions"):
            row = {"__component_type": "AsinRow", "product_metadata": {"asin": "B000000012", "author_name": {"value": "Lena Vale"}}}
            return {"model": {"items": [{"model": row}]}}
        return audible(request, path)

    monkeypatch.setattr(world, "_api_audible_com", catalogue)
    silence = (b"\xff\xfb\x90\x00" + bytes(413)) * 1532
    monkeypatch.setattr(world, "_samples_audible_com", lambda *_: httpx.Response(200, content=silence, headers={"Content-Type": "audio/mpeg"}), raising=False)
    async with visit(size) as bob:
        await bob.enter("bob")
        page = bob.page
        await page.get_by_label("Search", exact=True).press_sequentially("iris lo")
        await web.expect(page.get_by_role("link", name=re.compile("Iris Lowe.*narrator", re.I))).to_be_visible()
        await bob.press(re.compile("Summer Glass"), "link")
        sheet = page.get_by_role("dialog")
        await sheet.get_by_role("button", name="Play sample of Summer Glass").click()
        await page.wait_for_function("""() => parseFloat(document.querySelector('dialog .sample').style.getPropertyValue('--played')) > 0""")
        await bob.look()
        await sheet.get_by_role("link", name="Iris Lowe").click()
        await web.expect(page.get_by_role("heading", name="Iris Lowe")).to_be_visible()
        await bob.press("Follow")
        await web.expect(page.get_by_role("button", name="Stop following")).to_be_visible()
        await bob.press(re.compile("Summer Glass"), "link")
        await bob.press("Ask for the audiobook")
        await bob.sees("Waits for approval")
        await bob.press("Close")
        await bob.press("Following", "link")
        await bob.sees("Iris Lowe", "Release alerts")
        await bob.press("Find", "link")
        await bob.sees("New for you", "Summer Glass")


async def test_late_results_leave_the_last_query_and_its_cover_in_place(program, world, visit):
    world.recordings = [recording("B000000011", "Glass Bay", "Mae Ford"), recording("B000000012", "Glass Birds", "Mae Ford")]
    await program.catalog.search("glass")
    async with visit(PHONE) as ada:
        await ada.enter("ada", "Create")
        await ada.open("#/")
        page = ada.page
        # A proxy can answer from its buffer even after the browser has cancelled its request.
        await page.evaluate("""() => {
          const ask = window.fetch;
          window.fetch = async (path, options) => {
            if (!path.includes('api/search/')) return ask(path, options);
            const text = new URL(path, location.href).searchParams.get('q');
            if (text === 'glass b' && path.includes('/full')) {
              window.slow = true;
              await new Promise(resolve => { window.finish = resolve; });
              const old = await ask('api/search?q=birds');
              const answer = Response.json({ books: await old.json(), links: [], complete: true });
              window.delivered = true;
              return answer;
            }
            return ask(path, options);
          };
        }""")
        field = page.get_by_label("Search", exact=True)
        await field.fill("glass b")
        await page.wait_for_function("() => window.slow")
        await ada.sees("Glass Bay")
        image = await page.get_by_role("link", name=re.compile("Glass Bay")).locator(".cover").element_handle()
        await field.press("a")
        await web.expect(page.locator(".grid .card")).to_have_count(1)
        await web.expect(page.locator(".results [role=status]")).to_have_text("1 result")
        await page.wait_for_function("() => !document.querySelector('[aria-busy=true]')")
        await page.evaluate("window.finish()")
        await page.wait_for_function("() => window.delivered")
        await web.expect(field).to_be_focused()
        await web.expect(field).to_have_value("glass ba")
        await ada.sees("Glass Bay")
        assert await image.evaluate("image => image.isConnected")
        await web.expect(page.get_by_text("Glass Birds")).to_have_count(0)
        await page.reload()
        await web.expect(field).to_have_value("glass ba")
        await ada.sees("Glass Bay")
        await page.go_back()
        await web.expect(field).to_have_value("")
        await ada.look()
        assert "q=" not in page.url
