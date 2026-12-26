# Gleeman

Book requests for a household: ebooks, audiobooks and comics.

![Start page](docs/start.webp)

- Search or browse books and ask for one
- Searches your indexers through Prowlarr
- Opens every download: wrong book, wrong language, too short or damaged means it takes the next release
- Files into Audiobookshelf, Calibre-Web or plain folders
- Follows authors, series and narrators
- Fills Kobo shelves in Calibre-Web
- Comics through Mylar3
- Approval for members, messages by ntfy, Discord, Gotify or Telegram

![Book, requests and refused releases](docs/phone.webp)

## New in 1.2.0

Start typing a title, author, series or narrator. Results appear after two letters. Press Enter to search comics.

Tap a narrator to see their recordings. **Follow** sends one message on release day to your notification address, even when several recordings come out. Casts of more than five are skipped. Following an author or series still requests new books.

**New for you** shows recent and upcoming books from your follows. It covers the past 90 days and the next 60, and skips books already in the library.

![A narrator’s recordings and samples](docs/narrator.webp)

## New in 1.1.0

Tap play on a cover to hear the narrator. Open the book to compare recordings and ask for the one you like. Gleeman looks for that narrator and checks the running time after download. It streams the sample through your server without saving it. If Audible has no sample, pressing play searches Apple for a matching preview.

![Choosing a narrator on a phone](docs/sample.webp)

## Changes in 1.0.2

- Numbered collections match ordinals and digits. Catalog results, manual selection and ebook checks keep volumes apart.
- Another edition of an owned book shows as in the library.
- After refusing a recording, Gleeman skips other posts with the same name and size rounded to the nearest MB for that request.
- Administrators can choose **Take** on a finished request. To start a new request for an owned book, send `again: true` to `POST /api/requests`.
- Members can use a private notification server only in the folder the administrator selected.
- Sessions expire after 60 days of inactivity. Account and settings responses show whether a notification address is set. Validation errors omit submitted values. Download errors omit service URLs.
- A malformed indexer result no longer discards the other releases.
- File downloads stay on the configured Prowlarr server. Torrent links can still redirect to magnets. Gleeman refuses truncated torrent files.
- EPUB checks reject duplicate or unsafe archive paths and XML document types. MOBI checks read only the header and metadata record.
- Filing and cleanup skip downloads reached through symbolic links or parent directory references. Use separate download and library folders.
- Library covers use the same host and size limits as covers on the page, including after redirects.

## Install

Needs [Prowlarr](https://github.com/Prowlarr/Prowlarr) and one of SABnzbd, NZBGet, qBittorrent, Transmission or Deluge.

```yaml
services:
  gleeman:
    image: ghcr.io/st0rm-bless3d/gleeman:latest
    container_name: gleeman
    restart: unless-stopped
    user: "1000:1000"
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    environment:
      TZ: America/New_York
    ports:
      - "8270:8270"
    volumes:
      - ./gleeman:/data           # must exist and belong to the user above
      - /path/to/media:/media     # downloads and library in one mount, for hard links
```

Open `http://your-server:8270`. The first account is the administrator.

- Create the download category first (`books`). In SABnzbd it must not have a script.
- Deluge needs the "Label" plugin for the category.
- If the download program sees other paths, set `paths`, for example `/downloads=/media/downloads`.
- Calibre-Web Automated: point `ebooks.folder` at its import folder and mount the Calibre library read-only.

## Settings

Set them on the page, or as `GLEEMAN_PROWLARR_URL` for `prowlarr.url`. `_FILE` at the end reads a file.

| Setting | Default | |
|---|---|---|
| `prowlarr.url`, `.key` | | |
| `usenet.type`, `.url`, `.key`, `.user`, `.password` | | `sabnzbd` or `nzbget` |
| `torrent.type`, `.url`, `.user`, `.password` | | `qbittorrent`, `transmission` or `deluge` |
| `usenet.category`, `torrent.category` | `books` | |
| `torrent.folder` | | Save path as the torrent program sees it |
| `paths` | | `/their/path=/our/path`, comma-separated |
| `audiobooks.folder`, `ebooks.folder` | | |
| `audiobooks.names`, `ebooks.names` | `{author}/{title}` | Also `{series}`, `{number}`, `{year}`, `{narrator}` |
| `audiobookshelf.url`, `.key`, `.link` | | Administrator's API key |
| `calibre.folder` | | Library with `metadata.db` |
| `calibreweb.url`, `.link`, `.header` | | Reverse proxy header, for Kobo shelves |
| `mylar.url`, `.key`, `kavita.link` | | |
| `books.language` | `en` | `en` `de` `fr` `es` `it` `nl` `pt` `sv` `da` `no` `pl` `ja` |
| `books.region` | `us` | Audible: `us` `uk` `ca` `au` `in` `de` `fr` `es` `it` `jp` |
| `releases.prefer` | `usenet` | `usenet`, `torrent` or `neither` |
| `releases.smallest` | `40` | kbit/s; lower only if nothing else exists |
| `releases.patience` | `15` | Minutes a torrent may stand still |
| `releases.dramatized`, `releases.pdf` | off | |
| `requests.both` | off | Always fetch ebook and audiobook |
| `requests.limit` | `0` | Open requests per member |
| `requests.never` | | Titles, series or authors to refuse; `audiobook:name` for audiobooks only |
| `notify.admins` | | See below |
| `access.header`, `.proxies`, `.admins` | | See below |

Environment only: `GLEEMAN_DATA` (`/data`), `GLEEMAN_PORT` (`8270`), `GLEEMAN_LOG` (`INFO`).

**Reverse proxy.** Put its address in `access.proxies`.

**Single sign-on** (Authelia, Authentik). Also set `access.header`, for example `Remote-User`. It only counts from `access.proxies`. Accounts are created on first visit.

**Messages.** `https://ntfy.sh/topic`, a Discord webhook, `https://gotify.example.com/message?token=…`, `tgram://bot-token/chat-id`, or `json+https://…` (administrators only). Use **Remove** to clear a saved address.

**API.** Create a key on the page and send it as `X-Api-Key`. Calls are listed at `/api/openapi.json`, health at `/health`.

**Lost password.** `docker exec -it gleeman python -m gleeman password <name>`

`GET /api/news?limit=12` returns the reader's newest releases first, with covers and sample availability. An administrator's key can add `reader=NAME`. Use the same key for `/api/cover/{id}` and `/api/sample/{id}`.

## Privacy

After two letters, Audible receives the words typed so far. Searches go to Audible's catalogue, [Open Library](https://openlibrary.org) and your indexers.

## Development

Python 3.12: `pip install -r requirements.txt pytest`, `python -m pytest`, `GLEEMAN_DATA=./data python -m gleeman`.

## License

[MIT](LICENSE). Uses [Mutagen](https://github.com/quodlibet/mutagen) (GPL-2.0-or-later), [FastAPI](https://fastapi.tiangolo.com), [HTTPX](https://www.python-httpx.org) and [Lucide](https://lucide.dev) icons. Covers in the pictures: [Standard Ebooks](https://standardebooks.org).
