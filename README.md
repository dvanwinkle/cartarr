# Cartarr

[![Test and publish](https://github.com/dvanwinkle/cartarr/actions/workflows/ci.yml/badge.svg)](https://github.com/dvanwinkle/cartarr/actions/workflows/ci.yml)

Cartarr is a self-hosted companion to RetroHarbor for acquiring **authorized homebrew**. It matches waiting requests against local ZIP archives and verifies cartridges before inbox delivery. Prowlarr and RDTClient are optional. RetroHarbor handles filing, collections and devices.

**Alpha.** Start in preview. The integration tests use simulated services. Check your versions, mounts and permissions before enabling live actions.

![Cartarr Wanted view with synthetic games](docs/preview.png)

## Local ZIP archives

Start with the [archive setup and recovery guide](docs/ARCHIVES.md), [source configuration](archives.example.json) and [Portainer Swarm example](portainer.archive.yaml). The first scan runs in preview. Open **Archives** for inventory and **Wanted** for ranked cartridge choices.

## External provider setup

For a prebuilt container see [Portainer and rollback](docs/PORTAINER.md). For a source build on Docker Compose, run these commands in a fresh clone.

```sh
umask 077
cp .env.example .env
mkdir -p /tmp/cartarr-preview/completed /tmp/cartarr-preview/inbox
# Set UI_PASSWORD to a unique password of at least 12 characters.
# Set DOWNLOAD_PATH and INBOX_PATH to the two absolute paths above.
docker compose config --quiet
docker compose up --build -d
```

Open http://127.0.0.1:7879 and sign in as **admin** with UI_PASSWORD. Keep the console private. Basic authentication needs loopback, an SSH tunnel or a trusted HTTPS proxy. Avoid proxy request-body logging. For a remote host run `ssh -L 7879:127.0.0.1:7879 user@server`.

1. In **Settings**, enter the exact HTTPS origin of RetroHarbor without /api/v1, a read token, the Prowlarr address and API key, and comma-separated torrent indexer IDs. Use addresses reachable from the container. Prefer HTTPS. Plain HTTP exposes credentials on the network. For private CAs mount a PEM trust bundle read-only and set SSL_CERT_FILE to its container path.
2. **Test connections** reads collections, wants and configured indexers. **Save & sync** starts polling. Preview sends waiting titles to allowed indexers and stores local results. It skips RDTClient and all delivery. Defaults are one minute per sync and six hours per search, up to 20 automatic searches per poll.
3. Open **Wanted → Releases**. Search by an alternate title, block unwanted hashes, or approve a candidate. Verify redistribution rights and the 40-digit v1 BTIH with the developer. Select the system and matching DAT edition, or enter the developer’s SHA-256 of the **uncompressed cartridge**. An indexer listing cannot establish permission.
4. In live mode the next sync can automatically submit matching releases. Only a waiting IGDB ID, approved system and exact torrent hash qualify. URL-only, tracker-dependent and v2-only torrents are unsupported. RDTClient may send the hash to a third party.
5. Use **Queue** for progress and inbox status. A download that has not reached delivery can be canceled and retried from **Details**. **History** shows the last 200 changes from a 5,000-event log. Only arrived or sent confirms a want. A held item needs attention in RetroHarbor.

## Configuration and delivery

The host controls ENABLE_LIVE (default false), DOWNLOADS, INBOX, DB, BIND, PORT and UI_PASSWORD. UI_PASSWORD_FILE can point to a mounted secret. For an existing environment, Settings also accepts initial values via RH_URL, RH_TOKEN, PROWLARR_URL, PROWLARR_KEY, INDEXER_IDS, RDT_URL, RDT_USER, RDT_PASSWORD, REMOTE_ROOT, MODE, POLL_SECONDS and SEARCH_SECONDS. The three service secrets support a corresponding _FILE path. Mounted secrets override saved credentials and stay out of new settings writes. Saved settings take precedence over ordinary environment values and include web-entered credentials in plaintext in SQLite. Protect the state volume and backups. Changing an endpoint requires reentering its secret. Use a separate state volume per RetroHarbor instance.

Optionally mount a trusted JSON file read-only and set RULES to its container path. Keep file-managed IDs separate from web approvals. For example, replace these dummy values before use.

```json
{"7":{"system":"Game Boy","btih":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}
```

Follow [the deployment guide](docs/PORTAINER.md) before enabling live operation. Cartarr requires one supported cartridge or a ZIP with a single root-level cartridge. Input and output are each limited to 128 MiB. Symlinks are rejected. Supported formats are in [worker.py](worker.py). Folder mode uses a no-overwrite hard link. Upload mode sends raw bytes to a writable inbox with a manage token. Review [the RetroHarbor API contract](docs/API.md).

## Development

Use Linux or macOS, Python 3.12+, OpenSSL and Node for the JavaScript syntax check.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v
node --check ui.js
# Optional with Google Chrome installed, refreshes the synthetic screenshot
.venv/bin/pip install playwright==1.66.1
.venv/bin/python browser_smoke.py
# With UI_PASSWORD exported, start a local preview
.venv/bin/python app.py
```

The tests use synthetic bytes and a loopback TLS fixture. Pull requests run tests, a preview smoke test and a multi-platform build. Pushes to main and v-prefixed tags publish linux/amd64 and linux/arm64 images to ghcr.io/dvanwinkle/cartarr with the branch or tag and sha-<full commit>. No deployment runs.

[GNU GPL version 3](LICENSE)

### Local DAT verification

Optionally add `- /path/to/.retroharbor/dats:/dats:ro` under the Cartarr service’s volumes in Compose or Portainer. Mount only trusted XML .dat files. Cartarr scans that directory on sync and checks it again when you approve. Settings shows the number of usable files.

For supported systems Cartarr matches the wanted title against game and machine names in Logiqx catalogs, ignoring case, punctuation and trailing parenthetical edition tags in catalog names. A single match is preselected. For several matches choose the exact edition, including region, revision and header format. If the catalog lacks a matching SHA-256 or the title differs, supply the developer’s checksum manually. Approval pins that checksum even if the catalog later changes. Catalog entries never authorize or start downloads on their own.
