# API

This is the full brief for building an app on RetroHarbor: how to connect, every route a token can use, the exact response shapes, and behavior that is easy to get wrong.

RetroHarbor's web app runs on a JSON API that your own apps and scripts can use too. It is a preview, so routes can change between releases. Read [the release notes](https://github.com/dvanwinkle/retroharbor/releases) before updating.

## Tokens

Create a token under **Settings → API tokens** and send it with every request:

```sh
curl -H "Authorization: Bearer $TOKEN" "https://games.example.org/api/v1/library?page=0"
```

- **Read** tokens use the GET routes below. They can see player names, requests and play time, so treat them as private.
- **Read and manage** tokens also use the POST routes. Each such call is audited.
- A token is shown once, and the server keeps only its hash. Store it in the phone's keychain or a secret store, never in source control or a URL. Revoke it in Settings and it stops working right away.
- Use the address you open RetroHarbor with. Requests for any other host are refused. Web pages on other sites cannot call the API, because the server sends no CORS headers.
- Tokens cannot manage accounts, passwords, IGDB credentials, play rules or other tokens. They cannot pair, set up, approve or revoke handhelds, or restore saves. They cannot download game files.

POST bodies are JSON unless noted. Errors return `{"detail": "..."}` with 401 for an unknown or revoked token, 403 for something the token may not do, 404 for something unknown, 409 for a conflict and 422 for invalid input. `/openapi.json` lists every route, including ones tokens cannot use. All paths below start with `/api/v1`.

## Read

| Route | Returns |
| --- | --- |
| `GET /library?page=0` | 40 games a page, with `matched`, totals, platforms, collections and the latest scan. Filter with `q`, `platform` (display name), `shelf` (collection ID) and `health` (`present`, `missing` or `copies`). `sort` is `title` or `platform`. Without `page` it returns every game. |
| `GET /games/{id}` | One game with its details, number of copies and collection IDs in `shelves` |
| `GET /covers/{id}` | A game's PNG cover, or 404 |
| `GET /collections` | Collections with their game IDs |
| `GET /wants` | The want list in `items`. Each `state` is `waiting`, `arrived` or `sent`. |
| `GET /find?q=&system=&sort=&page=0` | IGDB games for the library's systems, marked `owned` and `wanted`. `sort` is `name`, `popular` or `newest`. |
| `GET /find/systems` | Values for `system` |
| `GET /find/cover/{cover}` | The cover named by a found or wanted game |
| `GET /devices` | Handhelds, whether they are online, and their last sync |
| `GET /inbox` | Files waiting or recently filed |
| `GET /family` | Players, their handhelds and requests |
| `GET /policies` | Play rules and today's reported seconds |
| `GET /saves` | Save versions and restores, without contents |
| `GET /igdb` | Lookup status and matches to review |
| `GET /firmware` | BIOS file states |

## Manage

| Route | Body | Does |
| --- | --- | --- |
| `POST /scan` | none | Queues a library scan |
| `POST /collections` | `{"name": "Trip", "games": ["<id>"]}` | Creates a collection |
| `POST /collections/{id}` | `{"name": "...", "add": [], "remove": []}`, all optional | Edits a collection and syncs handhelds using it |
| `POST /devices/{id}/assign` | `{"collection": 1}` or `null` | Sends a collection to a handheld |
| `POST /wants` | `{"id": <IGDB ID>, "system": ""}` | Adds a game to the want list |
| `POST /wants/{id}/arrival` | `{"collection": 1}` or `null` | Chooses where it goes when it arrives |
| `POST /wants/{id}/remove` | none | Takes it off the list |
| `POST /inbox/upload?name=Game.gb` | the file's bytes | Uploads one game to the inbox, up to 4 GB. A name already in the inbox is a 409. |
| `POST /inbox/check` | none | Checks the inbox now |
| `POST /inbox/{id}` | `{"action": "add", "system": "gb"}` or `{"action": "remove"}` | Files a waiting game, or permanently deletes the inbox file |
| `POST /requests/{person}/{offer}/{action}` | none | `approved` or `declined` |
| `POST /fulfillment/{offer}` | `{"game": "<id>"}` | Links a library game to an approved request |
| `POST /share` | `{"people": [1], "collection": 1}` or a `title` | Shares games with players |
| `POST /policies/{person}/extend` | none | Adds 15 minutes of play time |
| `POST /platforms` | `{"source": "...", "label": "Game Boy"}` | Renames a platform. `source` is a key of `mappings` in `/library`. |
| `POST /igdb/match` | none | Looks up new games |
| `POST /igdb/review/{game}` | `{"match": <IGDB ID>}` or `null` | Settles an uncertain match |

## Building an app

- Ask for the server address and a token on first run. Check them with `GET /collections`: 200 means both work, 401 means the token is wrong or revoked, and 403 with `Invalid origin` means the address is not the one the server is set up for. An HTML page or a redirect means a proxy's sign-in is in the way.
- Require HTTPS, keep the token in the platform's secure storage, and send it only to that address. Do not follow redirects to another host with it.
- Do not send an `Origin` header. Native HTTP clients do not, but a web view or browser fetch does, and POST is then refused.
- Send `Content-Type: application/json` with a JSON body. Routes marked "none" need no body.
- A token does not say whether it can manage. Treat a 403 with `This token is read-only` as the answer and hide the editing controls.
- `detail` is written for people, so show it as it is. Do not match on its text beyond the cases above.
- Nothing is pushed. Refresh when the screen opens or is pulled down. While a scan, inbox check or sync is running, poll every few seconds and stop when it settles.
- Responses are sent with `Cache-Control: no-store`, so keep covers in the app's own cache, keyed by game ID or cover name.
- Load cover images with the Authorization header. A plain image URL gets 401.
- Accept unknown fields and unknown state values, since both may be added.

## Response shapes

Times are Unix seconds in UTC. A game ID is 64 lowercase hex characters, and handheld, save version and restore IDs are strings. Every other ID is an integer. IGDB IDs, in wants and Find games, are not library game IDs.

### Game

From `/games/{id}`, and `games` in `/library`:

```json
{
  "id": "ef584403f19a277feb01d3cdccf2395bde6c575f4cab8d683733cc10ebdd1133",
  "title": "Star Quest",
  "description": "Synthetic.",
  "genre": "Puzzle",
  "year": 1994,
  "developer": "Example",
  "publisher": "Example",
  "players": 2,
  "rating": "E",
  "cover": 0,
  "platform": "Game Boy",
  "copies": 1,
  "shelves": [1]
}
```

Everything from `description` to `rating` can be null. `cover` is 0 or 1; ask `/covers/{id}` only when it is 1. `copies` is 0 when the file is missing.

### Library page

`GET /library?page=0`:

```json
{
  "total": 1,
  "missing": 0,
  "duplicates": 0,
  "matched": 1,
  "games": [],
  "platforms": { "Game Boy": 1 },
  "mappings": { "Game Boy": "Game Boy" },
  "collections": [{ "id": 1, "name": "Trip", "games": [] }],
  "job": { "id": 1, "state": "complete", "attempts": 1, "message": "1 files indexed", "started": 1798016279 },
  "endpoint": "https://games.example.org",
  "firmware": []
}
```

`matched` counts games that fit the filters, so the last page is `ceil(matched / 40) - 1`. `total`, `missing`, `duplicates` and `platforms` ignore the filters. With `page` set, `games` inside `collections` is always empty: use `GET /collections`. `job` is null before the first scan, and its `state` is `queued`, `running`, `complete` or `failed`.

### Collections

`GET /collections`:

```json
[{ "id": 1, "name": "Trip", "games": ["ef58…1133"] }]
```

Creating or editing returns `{"id": 1}`. Names are unique. An edit that a handheld using the collection cannot accept is refused with 409 and changes nothing, for example removing its last game. Collections cannot be deleted.

### Want list

`GET /wants`:

```json
{
  "items": [
    {
      "id": 7,
      "name": "Moon",
      "year": 1995,
      "cover": "co1abc",
      "systems": ["Game Boy"],
      "collection": 1,
      "state": "waiting",
      "file": "",
      "detail": ""
    }
  ],
  "collections": [{ "id": 1, "name": "Trip", "devices": ["Handheld"] }]
}
```

`id` is the IGDB ID. `state` is `waiting` for a file, `arrived` in the library, or `sent` to the chosen collection. `collection` is null when the game should only stay in the library. `file` is the library file name once it arrives. `detail` says why it could not be sent yet. `year` and `cover` can be null. `collections` lists the choices for `/wants/{id}/arrival` and the handhelds each one reaches. A sent game's destination can no longer change (404).

### Find games

`GET /find?q=moon`:

```json
{
  "games": [
    {
      "id": 7,
      "name": "Moon",
      "summary": "A synthetic adventure.",
      "year": 1995,
      "genres": [],
      "developer": "",
      "systems": ["Game Boy"],
      "cover": "co1abc",
      "wanted": true,
      "owned": []
    }
  ],
  "more": false
}
```

There is no total: load the next page while `more` is true. `owned` names the systems it is already in the library for. A text search ignores `sort`. Wait about 350 ms after typing before searching, because the server makes at most four IGDB requests a second for everyone. Without IGDB credentials this returns 409, and 502 when IGDB fails.

`GET /find/systems` returns `{"configured": true, "systems": [{"folder": "gb", "name": "Game Boy"}]}`. Use `folder` as `system` in `/find` and `POST /wants`.

### Handhelds

`GET /devices`:

```json
[
  {
    "id": "d1",
    "person": 1,
    "name": "Handheld",
    "state": "approved",
    "seen": 1798016279,
    "version": "v0.1.0",
    "free": 1000000000,
    "revision": 2,
    "applied": 1,
    "report": "queued",
    "report_detail": "",
    "online": 1
  }
]
```

`state` is `pending`, `approved` or `revoked`. `online` is 0 or 1, and `free` is in bytes. `person`, `seen`, `version` and `free` can be null. `report` is empty, `queued`, `downloading`, `deferred`, `applied` or `failed`, with the reason in `report_detail`. The handheld is up to date when `applied` equals `revision`.

Assigning returns `{"revision": 2}` and only queues the sync. A handheld fetches it when it is next on, so say "queued", not "synced". Assigning `null` makes the handheld remove the games RetroHarbor put there, so confirm it first. A player's handheld accepts only games approved for that player (403).

### Inbox

`GET /inbox` and `POST /inbox/check`:

```json
{
  "writable": true,
  "igdb": true,
  "folders": ["gb"],
  "dats": [{ "system": "gb", "games": 1200 }],
  "items": [
    {
      "id": 1,
      "name": "disc.iso",
      "size": 4,
      "state": "held",
      "system": "",
      "source": "",
      "dump": "unchecked",
      "target": "",
      "detail": "Choose which system this game is for.",
      "game": null,
      "title": null,
      "details": "",
      "changed": 1798016280
    }
  ]
}
```

- `state`: `ready` is being processed, `held` needs a decision explained in `detail`, `duplicate` is already in the library, `ignored` is not a usable game file, and `filed` is done.
- `system` and `target` are library folders and paths. Offer `folders` as choices when `system` is empty.
- `dump`: `good` matches a DAT, `unknown` does not, and `unchecked` means there is no DAT for the system. It can be empty.
- `game` and `title` appear after the scan that follows filing.
- `details`: `matched`, `review`, `none`, `sidecar` for the owner's own metadata, or empty while pending.

Hide uploads when `writable` is false. Send the raw file as the body, not a multipart form, and URL-encode `name`. A proxy in front of the server may allow far less than 4 GB, so show its 413 as "too large to upload here".

### Players and requests

`GET /family`:

```json
{
  "people": [{ "id": 1, "name": "junior", "role": "child" }],
  "devices": [{ "id": "d1", "name": "Handheld", "person": 1, "revision": 0 }],
  "requests": [
    { "person": 1, "offer": 1, "name": "junior", "title": "Future", "status": "pending", "game": null }
  ],
  "waiting": [{ "id": 1, "title": "Future" }]
}
```

`role` is `child` or `standard`. `name` in a request is the player's name, and `status` is `pending`, `approved`, `declined` or `cancelled`. Decide one with its `person` and `offer`, while `status` is `pending`; a second decision is a 409. A null `game` means the library has no file for it yet, and `waiting` lists approved titles that need one.

`GET /policies`:

```json
[
  {
    "person": 1,
    "rules": {
      "daily": 60,
      "weekly": 420,
      "start": 7,
      "school": 20,
      "weekend": 21,
      "esrb": "E",
      "pegi": "3",
      "unknown": false,
      "allow": [],
      "deny": []
    },
    "revision": 1,
    "extension": 0,
    "devices": [{ "name": "Handheld", "policy_received": 0, "today": 0 }]
  }
]
```

`daily` and `weekly` are minutes. `start`, `school` and `weekend` are UTC hours. `extension` is when the extra time ends. `today` is seconds. RetroHarbor does not enforce these limits on real handhelds yet, so an app must not present them as working parental controls.

### Other reads

- `GET /saves`: `{"versions": [{"id", "person", "game", "name", "sha", "created", "size", "title", "device"}], "restores": [{"id", "version", "state", "device"}]}`
- `GET /igdb`: `{"configured", "running", "error", "counts", "review": [{"game", "title", "platform", "candidates": [{"id", "name", "year"}]}]}`. `counts` maps `matched`, `review` and `none` to numbers and leaves out zeros.
- `GET /firmware`: `[{"platform", "name", "sha", "state"}]`

## Suggested first version

1. Connection screen with address, token and a check.
2. Library with search, platform filter, paging, covers and a game page.
3. Want list, with Find games to add to it.
4. Collections: create, add and remove games, and send to a handheld with its sync state.
5. Requests to approve or decline, for household owners.

Build against a local server with made-up games, as the [README](../README.md) describes, not the owner's live library. Never put a real address or token in source control, logs or test fixtures.
