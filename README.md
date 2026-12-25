# Gleeman

One page where a household asks for ebooks, audiobooks and comics, and finds them on
the shelf.

Somebody looks for a book and presses "Ask for it". Gleeman searches your indexers
through Prowlarr, hands the best release to your download program, looks inside what
arrives, and files it for Audiobookshelf, Calibre-Web or any other library that reads
folders. If the file is the wrong one, it takes the next release.

![The start page: popular books, and on each cover whether the household has it](docs/start.webp)

## What it does

- **It shows books, not releases.** Search by title, author or ISBN. Browse what is
  popular, new or coming, a series in reading order, or everything by an author. Each
  cover says whether the household has the ebook or the audiobook, or is getting it.
- **It checks what arrives.** An audiobook has to last as long as the published
  recording. An ebook has to open, be in your language and be the right book. Samples,
  packed archives and files with copy protection never reach the library.
- **It goes on by itself.** The next release follows a wrong or failed one within a
  minute. A torrent without progress makes room after 15 minutes. What nobody offers
  today is searched again: after an hour, after six hours, daily for a week, and then
  every week.
- **It says why.** Each request keeps its history and every release that was found,
  with the reason why it was not taken. You can still take one by hand.
- **It follows authors and series** and asks for their new books when they come out.
- **Comics** go to [Mylar3](https://github.com/mylar3/mylar3) from the same page.
- **Kobo readers fill themselves.** New ebooks go to each reader's own shelf in
  Calibre-Web, and the Kobo synchronises that shelf.
- **Everybody hears when their book is there**, through ntfy, Discord, Gotify,
  Telegram or a program of your own.
- **Members ask, administrators approve.** A trusted member needs no approval.

![A book, the requests of a household, and why three of five releases do not fit](docs/phone.webp)

It comes without any source. Your Prowlarr decides where it searches, and you decide
what you may download.

## Start

You need [Prowlarr](https://github.com/Prowlarr/Prowlarr) and at least one of these:

| Usenet | Torrents |
|---|---|
| SABnzbd, NZBGet | qBittorrent, Transmission, Deluge |

```yaml
services:
  gleeman:
    image: ghcr.io/st0rm-bless3d/gleeman:latest
    container_name: gleeman
    restart: unless-stopped
    user: "1000:1000"                 # the owner of your library
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    environment:
      TZ: America/New_York
    ports:
      - "8270:8270"
    volumes:
      - ./gleeman:/data               # its database; must exist and belong to the same user
      - /path/to/media:/media         # downloads and library together, see "Folders"
```

Open `http://your-server:8270`. The first visitor creates the account of the
administrator and lands on the settings page. Every connection there has a button
"Test" that says what is still wrong.

### Folders

Mount one folder that holds both the downloads and the library:

```
/path/to/media
├── downloads
├── audiobooks
└── ebooks
```

Then a finished torrent is linked into the library. It takes no additional space and
goes on seeding. A Usenet download is moved. With two separate mounts, even of the same
disk, both would have to be copied.

If your download program knows the folder under another name, say so in the settings
under "Paths": `/downloads=/media/downloads`.

A linked file is one file with two names. A program that changes tags inside your
library changes what the torrent shares, too.

### Download programs

- **SABnzbd:** create the category you enter in the settings (`books` unless you change
  it). It must not have a script that moves the files.
- **Deluge:** switch on the plugin "Label" for the category. Without it, downloads work
  but carry no label.
- Finished torrents stay in the torrent program and follow its own seeding limits.

### Libraries

- **[Audiobookshelf](https://www.audiobookshelf.org):** with an API key of an
  administrator, the page knows which audiobooks exist, and the book appears there within
  seconds. Each book gets a folder with a `metadata.opf` and a cover.
- **[Calibre-Web](https://github.com/janeczku/calibre-web) and
  [Calibre-Web Automated](https://github.com/crocodilestick/Calibre-Web-Automated):** let
  the ebooks go to the import folder of Calibre-Web Automated, and mount the Calibre
  library read-only so that the page knows which ebooks exist.
- **Other libraries** that read folders work without a connection. Without one, the page
  knows only the books it has fetched itself.

An EPUB with a wrong title or author gets the right one, and the series if it lacks it.

## How it chooses

1. **Is it the book?** The name has to contain the title and the author. Another part of
   the series, a summary, another language, an abridged version and a dramatization are
   refused. "80 Days" and "Eighty Days" are the same.
2. **Is it plausible?** 90 MB cannot hold eleven hours.
3. **Which one is best?** Usenet comes before torrents unless you choose otherwise. After
   that count the format, the bit rate, the number of seeders and how often others took
   it. A single book comes before a collection.
4. **Is the download right?** The files are opened and measured. If they fail, the reason
   appears in the history, and the next release has its turn.

## Settings

Everything can be set on the page. Every setting can also come from the environment, as
`GLEEMAN_` and its name in capitals: `prowlarr.url` is `GLEEMAN_PROWLARR_URL`. With `_FILE`
at the end, the value is read from that file. A setting from the environment cannot be
changed on the page.

| Setting | Default | |
|---|---|---|
| `prowlarr.url`, `prowlarr.key` | | Prowlarr's address and API key |
| `usenet.type`, `.url`, `.key`, `.user`, `.password` | | `sabnzbd` with a key, or `nzbget` with a user and password |
| `torrent.type`, `.url`, `.user`, `.password` | | `qbittorrent`, `transmission` or `deluge` |
| `usenet.category`, `torrent.category` | `books` | |
| `torrent.folder` | | Where the torrent program saves, as it sees the folder itself |
| `paths` | | `/their/path=/our/path`, separated by commas |
| `audiobooks.folder`, `ebooks.folder` | | Where the books go |
| `audiobooks.names`, `ebooks.names` | `{author}/{title}` | Folder of each book, with `{author}`, `{title}`, `{series}`, `{number}`, `{year}` and `{narrator}` |
| `audiobookshelf.url`, `.key`, `.link` | | The link is the address for readers when it differs |
| `calibre.folder` | | The Calibre library with its `metadata.db` |
| `calibreweb.url`, `.link`, `.header` | | The header is the one of "Allow Reverse Proxy Authentication" in Calibre-Web. It is needed for Kobo shelves |
| `mylar.url`, `mylar.key`, `kavita.link` | | Mylar3, and where the comics are read |
| `books.language` | `en` | `en`, `de`, `fr`, `es`, `it`, `nl`, `pt`, `sv`, `da`, `no`, `pl` or `ja` |
| `books.region` | `us` | The Audible catalogue: `us`, `uk`, `ca`, `au`, `in`, `de`, `fr`, `es`, `it` or `jp` |
| `releases.prefer` | `usenet` | `usenet`, `torrent` or `neither` |
| `releases.smallest` | `40` | Audiobooks below this bit rate are taken only when nothing else is there |
| `releases.patience` | `15` | Minutes a torrent may stand still |
| `releases.dramatized`, `releases.pdf` | off | Accept dramatizations or PDF files |
| `requests.both` | off | Whoever asks for a book gets both formats |
| `requests.limit` | `0` | Open requests per member, 0 for any number |
| `requests.never` | | Titles, series or authors that are never fetched. `audiobook:name` means only the audiobook |
| `notify.admins` | | Where new requests and problems are reported |
| `access.header`, `access.proxies`, `access.admins` | | Sign-in through a proxy, see below |

`GLEEMAN_DATA` is the folder of the database (`/data`), `GLEEMAN_PORT` the port (`8270`)
and `GLEEMAN_LOG` the level of the log (`INFO`).

### Sign-in through a proxy

Authelia, Authentik and others can sign people in before they reach the page. Enter the
header with the name, for example `Remote-User`, and the address of your proxy, for example
`172.18.0.0/16`. The header counts only when it comes from that address. Accounts appear by
themselves, and those listed in `access.admins` are administrators.

If Gleeman stands behind any other reverse proxy, enter its address in `access.proxies` as
well. After five wrong passwords a visitor has to wait, and Gleeman can then tell the
visitors apart.

### Messages

| Service | Address |
|---|---|
| ntfy | `https://ntfy.sh/my-topic` |
| Discord | the webhook of a channel |
| Gotify | `https://gotify.example.com/message?token=…` |
| Telegram | `tgram://bot-token/chat-id` |
| your own program | `json+https://example.com/hook`, for administrators only |

Members can use ntfy.sh, Discord, Telegram, and the server in `notify.admins`. The messages
come from Gleeman's machine, so a free choice would let them reach others in your network.

### For other programs

Create a key under "API keys" and send it in the header `X-Api-Key`. The description of all
calls is at `/api/openapi.json`. This asks for a book:

```console
$ curl -H "X-Api-Key: $KEY" "http://your-server:8270/api/search?q=frankenstein"
$ curl -H "X-Api-Key: $KEY" -H "Content-Type: application/json" \
    -d '{"book": "a:B002V8MIBI", "kinds": ["audiobook"]}' http://your-server:8270/api/requests
```

With `"reader": "alex"`, an administrator's key asks in the name of that member. `/health`
answers without a key and counts the current troubles, for a program that watches yours.

### A forgotten password

```console
$ docker exec -it gleeman python -m gleeman password alex
```

## What leaves your network

- What you type into the search goes to Audible's catalogue and to
  [Open Library](https://openlibrary.org). Neither needs an account.
- Titles and authors go to your indexers through Prowlarr.
- Covers come through Gleeman. The browser of a reader talks to nobody else.

Passwords are stored as scrypt hashes. The keys of the connected programs are in
`gleeman.db`, which only its owner can read.

## Requirements

It uses about 55 MB of memory. The image is 141 MB and runs on 64-bit Intel, AMD and ARM
processors. Tested with Prowlarr 2.6, SABnzbd 5.2, NZBGet 26.3, qBittorrent 5.3,
Transmission 4.1, Deluge 2.2, Audiobookshelf 2.39 and Calibre-Web Automated 4.0.

## Other programs

- [Bindery](https://github.com/vavallee/bindery) also fetches ebooks and audiobooks. It
  manages a whole library, imports from Readarr and has more catalogues, sources and
  sign-in methods.
- [ReadMeABook](https://github.com/kikootwo/ReadMeABook) is made for audiobooks in Plex
  or Audiobookshelf.
- [AudioBookRequest](https://github.com/markbeep/AudioBookRequest) takes requests for
  audiobooks and leaves the filing to other programs.
- [LazyLibrarian](https://gitlab.com/LazyLibrarian/LazyLibrarian) also covers magazines
  and comics.

Gleeman is for a household that wants one small page to ask on, and the right book at the
end.

## Without Docker

It needs Python 3.12 or later: `pip install -r requirements.txt`, then
`GLEEMAN_DATA=./data python -m gleeman`.

The tests bring their own services and books: `pip install pytest`, then
`python -m pytest`. With `pip install playwright` and Chrome they also walk through the
page.

## Built with

[FastAPI](https://fastapi.tiangolo.com), [Uvicorn](https://uvicorn.dev),
[HTTPX](https://www.python-httpx.org), [Mutagen](https://github.com/quodlibet/mutagen)
(GPL 2.0 or later) and icons from [Lucide](https://lucide.dev) (ISC). The covers in the
pictures are from [Standard Ebooks](https://standardebooks.org), which gives them to the
public domain.

## License

[MIT](LICENSE). The parts above keep their own licenses.
