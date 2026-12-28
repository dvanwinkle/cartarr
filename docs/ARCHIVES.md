# Local archives

Cartarr can fulfill waiting RetroHarbor requests from authorized ZIP and 7z archives without an indexer or a download client. RetroHarbor still owns the library, metadata, destination collections and handheld sync.

## Start in preview

1. Back up the stopped Cartarr state directory and record the previous image digest. Keep one replica and one local SQLite database. For an upgrade, retain the existing database path or bind the **same state directory** at `/data` with `DB=/data/cartarr.sqlite`. The example uses new placeholder paths. Preserve existing secrets, network restrictions, volume mappings and provider settings for outstanding transfers.
2. Copy [archives.example.json](../archives.example.json). Change the folder name to exactly match one existing console directory. Its layout should look like `/archive/Nintendo - Game Boy Advance/Example Quest (USA).zip`, with one cartridge at the archive root. The optional `.cartarr-source` marker is a small text file at the archive root containing the source ID, here `main`. Prepare it outside Cartarr or omit the marker key and rely on the expected directory names. Keep the collection mounted read-only.
3. Use [portainer.archive.yaml](../portainer.archive.yaml) for a single Swarm task pinned to one node. Set `CARTARR_NODE` to the exact hostname of the node that holds the bind mounts, as shown by `docker node ls`. Set `CARTARR_IMAGE` to a tested build with archive support, replace the host paths and HTTPS origin, and provide the two external Swarm secrets. The example publishes no ports. Use a private proxy on an attached network targeting port 7879. Keep the dashboard behind HTTPS and restrict who can reach it. The UI username is `admin`. Set a unique password of at least 12 characters.
4. Mount the JSON read-only at `ARCHIVE_CONFIG`. Restart after editing it. Use absolute paths without symlinks. UID 10001 needs read access to source files and write access to local state and the delivery directories. Keep SQLite and temporary scan space local. Provide a trusted CA bundle via `SSL_CERT_FILE` if necessary. Use the RetroHarbor origin without `/api/v1`. Preview needs a **read** token. By default both live modes call the inbox check endpoint and need **read and manage**. The automatic inbox option below uses a read token.
5. Leave `ENABLE_LIVE=false`, `dryRun=true`, `allowWants=[]` and `externalFallback=false`. Check **Settings → Test connections**, then **Archives**. Wait for a healthy scan and compare the counts with the source. **Wanted → Review archive** lists matching paths, ranks and reasons. Preview only reads RetroHarbor and updates local state. Scanning alone never authorizes a transfer.

### Supported folders

| Code | Cartridge suffixes |
| --- | --- |
| gb / gbc / gba | .gb / .gbc / .gba respectively |
| nes | .nes |
| snes | .sfc, .smc |
| n64 | .n64, .z64, .v64 |
| nds | .nds |
| gamegear | .gg |
| genesis | .gen, .md |
| psx | one .cue with its .bin or .img tracks |

Use one source per independent root, each with a unique stable ID. Add entries to `folders` for more consoles. Each mapped directory must exist. The optional `systems` dictionary maps RetroHarbor display names to folder codes and overrides discovery from `GET /find/systems`. An unmapped or ambiguous platform needs review. No arcade, multi-disc, nested archive or multi-cartridge imports. Only root-level TXT, NFO, MD and PDF extras are ignored, plus HTML beside a disc. Genesis treats .md as a cartridge except for standard documentation names such as README.md.

The initial scan and six-hour rescans read archive directories with a single scanner and stage batches of 256 rows. SQLite swaps in the complete inventory after checking the mount again. **Rescan** reuses unchanged size and timestamp entries. **Force refresh** rereads metadata. **Cancel scan** stops at the next file boundary. A missing source, empty inventory, interrupted scan or more than a 25% drop on any console keeps the old inventory and suspends new acquisition. Check the binding and marker before accepting a smaller inventory. The source panel shows the first 50 issues. A scan can delay other commands. Normal polls check directory identity and use the indexed title lookup. New installations poll about once a minute with jitter and bounded backoff. Existing saved intervals take precedence.

### PlayStation discs

RetroHarbor's inbox takes one file per game, so Cartarr checks that the cue sheet names exactly the tracks in the archive, then converts them to one CHD with `chdman`. This is lossless, and the original archive is unchanged. The container image includes `chdman` and 7-Zip. Other installations need both on `PATH`, followed by **Force refresh** if 7-Zip was missing during a scan.

- A disc can be up to 1 GiB unpacked. Change `limits.disc` to raise this. Staging needs about twice the unpacked size free, plus the reserve. Conversion can take a minute or more and delays other work.
- Games with more than one disc are refused, because the first disc alone would mark the request as fulfilled.
- A CHD does not say which system it is for, so RetroHarbor holds it. In live mode Cartarr answers with PlayStation if its token has **manage** access. With a read token, choose the system in the RetroHarbor inbox yourself.
- DAT checksums and external downloads are not supported for discs.

### Matching and review

Cartarr compares normalized titles on the mapped system and keeps sequel numbers and subtitles. The cartridge feature tags SGB Enhanced, GB Compatible and NDSi Enhanced are accepted. Other unknown tags, incompatible languages, special releases and equal top ranks need review. Default region order is USA, World, Europe. A multi-region label such as USA, Europe uses its highest ranked eligible region. It gives no language preference by itself. Within a region, explicit English outranks unknown language, followed by newer numbered revision, previously verified content and lower source priority number. An archive's declared CRC is only metadata. Extraction verifies length and CRC, calculates SHA-256, and records an optional matching local DAT entry. The first extraction does not require a DAT or a manually supplied checksum. Use trusted archives only.

**Choose once** selects an edition for the current request. **Remember** keeps that IGDB, system and source fingerprint for future requests. **Skip request** suppresses acquisition for this generation. **Clear decision** restores ranking. An explicit selection can override edition preferences. Unsafe entries remain blocked. Changing a decision in live mode can immediately publish the file.

## Automatic inbox and Swarm configuration

For a RetroHarbor instance that automatically processes its inbox and ignores dot-prefixed directories, set `"automaticInbox": true` and `"inbox": "/inbox"` in the archive JSON. This selects folder delivery for live modes, preserves preview, and skips the manage-only check request. Cartarr stages files inside a private `.cartarr-staging` subdirectory ignored by the importer, then creates the final name with an atomic hard link. This option only needs the existing writable inbox and a read token, except to choose the system for PlayStation discs. Confirm the mount supports hard links and the importer can read published files. Do not enable this option for a recursive watcher.

For Portainer stacks without a config file, set `ARCHIVE_JSON` to the same JSON as an inline YAML block scalar and omit `ARCHIVE_CONFIG`. Keep credentials in secrets.

## One controlled import

- For folder delivery create private `staging` and watched `inbox` siblings in one dedicated delivery mount. Share only its inbox with RetroHarbor. Do not mount the managed library. Check that RetroHarbor can read group-readable 0640 files created in staging, for example with a shared group and setgid directory. Test no-replace hard links on the actual filesystem. A failed link is held for review. There is no copy fallback.
- For upload, give Cartarr private writable staging outside the watched directory. Remove the delivery bind and bind just private storage at `/delivery/staging`. The adapter streams raw bytes to the encoded inbox upload URL. The default cartridge limit is 512 MiB, below the API's 4 GB limit. Other defaults are 16 members, expansion ratio 200 and 256 MiB free after staging.
- Set the one source to `dryRun=false`, put one authorized waiting IGDB integer in `allowWants`, and keep fallback disabled. Start from saved preview mode, enable the host live gate and select **folder** or **upload** under Settings. **Save & sync** starts processing. Check that the original archive checksum is unchanged and the want reaches **arrived** or **sent**. Expand the list only after verification. The explicit value `"all"` permits every eligible waiting ID.
- Keep Prowlarr and RDTClient blank for a fresh local installation. External fallback requires explicit configuration, a permitted live want, all sources healthy and live, a confirmed miss, and valid external settings. Scan issues can suppress fallback. Existing external hash approvals are still required for downloads. A transfer already submitted stays on its original workflow until you cancel it. Preview stops new submissions, though a provider may continue an existing transfer.

## Recovery

The additive SQLite migration runs when archive configuration is loaded. It creates `archive_files`, `archive_scans`, `archive_choices`, `archive_receipts` and the title index. The original jobs, events, settings and rules remain. Losing the configured source file must be corrected before continuing. Removing the environment variable after setup suspends new acquisitions.

Each request generation has one durable claim. A failure before publication can be reset and paused from Details. Correct the cause and resume. After a crash, inspect private staging with Cartarr stopped and clean up only confirmed orphaned Cartarr temporary files. Never remove inbox or library files. A timeout, 409 or interruption after publication intent requires reconciliation. Cartarr checks the baseline, new inbox ID, filename, size and available system. It will not blindly resubmit. Review uncertain results in RetroHarbor. An inbox entry may disappear between polls.

To move a submitted download back to the local archive, open it in **Queue → Details** and select **Cancel transfer and retry**. This also resumes a paused want, blocks the old release and checks the archive right away. In live mode an allowed match can be imported immediately. Cartarr does not remove the transfer from RDTClient, so delete it there if you no longer want it. The option is unavailable once Cartarr has started delivery, because a retry could deliver the game twice.

| Status | Operator action |
| --- | --- |
| Processing / filed | Wait for the want. Metadata can lag. |
| Held | Resolve the displayed issue in RetroHarbor. |
| Duplicate | Reconcile the library with the requested game. |
| Ignored | Investigate the failed file and importer before another request. |
| Arrived / sent | Fulfilled. Collection sync can finish later. |

### Move the archive or roll back

Switch to preview and reconcile outstanding deliveries. Stop Cartarr, back up state, copy the archive tree with timestamps and compare a relative-path SHA-256 manifest on both copies. Change only the host binding. Retain the source ID, marker, relative names and container path. Verify permissions, scan incrementally and compare per-console counts and sample choices before resuming. Keep the old tree until verified. Restore the previous binding if needed. For an application rollback, stop acquisition and reconcile pending deliveries before restoring the saved image and matching state backup. Never roll back the library or inbox.

## Local verification

Run in a development checkout with Python, OpenSSL, Chrome and Playwright available. Tests use synthetic archives. The 7z and CHD tests also need 7-Zip and chdman. They use loopback HTTPS and temporary databases.

```sh
python -m unittest -q
CARTARR_BENCH_COUNT=10000 python -m unittest test_archives.ArchiveTest.test_catalog_speed
python browser_smoke.py
CARTARR_SMOKE_LOCAL=1 python browser_smoke.py
node --check ui.js
CARTARR_IMAGE=cartarr:test CARTARR_NODE=node.example.org docker stack config -c portainer.archive.yaml >/dev/null
```

Live checks still needed include actual source layout and marker, API display labels, token scopes, group permissions, hard-link behavior, storage latency and a single approved end-to-end import. The example stack requires a separately built image.
