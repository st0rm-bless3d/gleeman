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
- Approval for members, messages by ntfy, Discord, Gotify, Telegram or Home Assistant

![Book, requests and refused releases](docs/phone.webp)

## New in 1.2.0

1.2.1 loads Usenet files again when Prowlarr redirects to the site, and gives up sooner on a small torrent that stands still.

- Results appear while you type a title, author, series or narrator.
- Tap play on a cover to hear the narrator. Open the book to compare recordings and ask for the one you like: Gleeman looks for that narrator and checks the running time after the download. Samples come from Audible or Apple through your server and are not saved.
- Tap a narrator to see their recordings. **Follow** sends one message on the day something new comes out. Recordings with more than five readers are skipped.
- **New for you** shows what your authors, series and narrators released in the past 90 days and what comes in the next 60.
- Messages can go to Home Assistant. With `link` set they open the book in Gleeman.

![Choosing a narrator on a phone](docs/sample.webp) ![A narrator’s recordings and samples](docs/narrator.webp)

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
| `link` | | Address of this page, for links in messages |
| `access.header`, `.proxies`, `.admins` | | See below |

Environment only: `GLEEMAN_DATA` (`/data`), `GLEEMAN_PORT` (`8270`), `GLEEMAN_LOG` (`INFO`).

**Reverse proxy.** Put its address in `access.proxies`.

**Single sign-on** (Authelia, Authentik). Also set `access.header`, for example `Remote-User`. It only counts from `access.proxies`. Accounts are created on first visit.

**Messages.** `https://ntfy.sh/topic`, a Discord webhook, `https://gotify.example.com/message?token=…`, `tgram://bot-token/chat-id`, a Home Assistant webhook like `http://homeassistant:8123/api/webhook/<id>`, or `json+https://…` (administrators only). In Home Assistant the automation gets `trigger.json.title`, `.text` and `.link`. Members can use a private server once `notify.admins` points to it. **Remove** clears a saved address.

**API.** Create a key on the page and send it as `X-Api-Key`. Calls are listed at `/api/openapi.json`, health at `/health`. An administrator's key can read the news of another reader: `GET /api/news?reader=NAME`.

**Lost password.** `docker exec -it gleeman python -m gleeman password <name>`

## Privacy

From the second letter on, Audible's catalogue receives what you type. Searches also go to [Open Library](https://openlibrary.org) and your indexers.

## Development

Python 3.12: `pip install -r requirements.txt pytest`, `python -m pytest`, `GLEEMAN_DATA=./data python -m gleeman`.

## License

[MIT](LICENSE). Uses [Mutagen](https://github.com/quodlibet/mutagen) (GPL-2.0-or-later), [FastAPI](https://fastapi.tiangolo.com), [HTTPX](https://www.python-httpx.org) and [Lucide](https://lucide.dev) icons. Covers in the pictures: [Standard Ebooks](https://standardebooks.org).
