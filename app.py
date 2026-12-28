"""Single-writer Cartarr service and authenticated WSGI console."""

import base64
import fcntl
import hmac
import json
import os
from pathlib import Path
import queue
import random
import re
import threading
import time
from urllib.parse import urlsplit

from dats import Catalog
from local import Archives
from services import Harbor, Prowlarr, RDT, Problem
from worker import (
    FORMATS,
    TRANSFER,
    Ledger,
    Worker,
    error,
    release_rules,
    validate_rules,
)

DEFAULTS = dict(
    RH_URL="",
    PROWLARR_URL="",
    INDEXER_IDS="",
    RDT_URL="",
    RDT_USER="",
    REMOTE_ROOT="/data/downloads",
    POLL_SECONDS="60",
    SEARCH_SECONDS="21600",
    MODE="preview",
)
SECRETS = dict(RH_TOKEN="RH_URL", PROWLARR_KEY="PROWLARR_URL", RDT_PASSWORD="RDT_URL")
ASSETS = {
    url: (mime, Path(__file__).with_name(name).read_bytes())
    for url, name, mime in [
        ("/", "dashboard.html", "text/html"),
        ("/style.css", "style.css", "text/css"),
        ("/ui.js", "ui.js", "text/javascript"),
    ]
}


def secret(name):
    path = os.getenv(name + "_FILE")
    return Path(path).read_text().strip() if path else os.getenv(name, "")


def require(condition, message):
    if not condition:
        raise Problem(message)


def clients(cfg):
    require(
        cfg["RH_TOKEN"] and urlsplit(cfg["RH_URL"]).path in ("", "/"),
        "Enter the HTTPS RetroHarbor origin and token",
    )
    rh = Harbor(cfg["RH_URL"], cfg["RH_TOKEN"])
    index = None
    if cfg["PROWLARR_URL"]:
        require(
            cfg["PROWLARR_KEY"]
            and re.fullmatch(r"[1-9]\d*(,[1-9]\d*)*", cfg["INDEXER_IDS"]),
            "Enter the Prowlarr key and comma-separated indexer IDs",
        )
        index = Prowlarr(
            cfg["PROWLARR_URL"],
            cfg["PROWLARR_KEY"],
            list(map(int, cfg["INDEXER_IDS"].split(","))),
        )
    require(
        15 <= int(cfg["POLL_SECONDS"]) <= 86400
        and 60 <= int(cfg["SEARCH_SECONDS"]) <= 604800,
        "Check poll and search intervals",
    )
    require(cfg["MODE"] in ("preview", "upload", "folder"), "Invalid mode")
    if cfg["RDT_URL"]:
        RDT(cfg["RDT_URL"], cfg["RDT_USER"], cfg["RDT_PASSWORD"])
    rdt = None
    if cfg["MODE"] != "preview" and index:
        require(
            cfg["RDT_USER"]
            and cfg["RDT_PASSWORD"]
            and Path(cfg["REMOTE_ROOT"]).is_absolute(),
            "Complete download client settings",
        )
        rdt = RDT(cfg["RDT_URL"], cfg["RDT_USER"], cfg["RDT_PASSWORD"])
        downloads = Path(cfg["DOWNLOADS"]).resolve()
        require(downloads.is_dir(), "Mount the completed downloads directory")
        if cfg["MODE"] == "folder":
            inbox = Path(cfg["INBOX"]).resolve()
            require(
                inbox.is_dir()
                and os.access(inbox, os.W_OK)
                and not (
                    inbox == downloads
                    or inbox in downloads.parents
                    or downloads in inbox.parents
                    or inbox.samefile(downloads)
                ),
                "Mount a writable, separate inbox",
            )
    return rh, index, rdt


class Controller:
    def __init__(self, store):
        self.store = store
        self.catalog = Catalog()
        self.db = store.db
        self.archives = None
        self.sync_errors = 0
        self.scan_cancel = threading.Event()
        config_path = os.getenv("ARCHIVE_CONFIG")
        inline = os.getenv("ARCHIVE_JSON")
        require(not (inline and config_path), "Set only one archive configuration")
        if config_path or inline:
            self.db.execute("PRAGMA temp_store=MEMORY")
            config = json.loads(inline or Path(config_path).read_text())
            state_path = self.db.execute("PRAGMA database_list").fetchone()[2]
            self.archives = Archives(self.db, config, state_path, self.catalog)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT)"
        )
        saved = {k: json.loads(v) for k, v in self.db.execute("SELECT * FROM settings")}
        if self.archives:
            self.save("archiveConfigured", True)
        elif saved.get("archiveConfigured"):
            # A lost configuration must not silently enable legacy external acquisition.
            state_path = self.db.execute("PRAGMA database_list").fetchone()[2]
            self.archives = Archives(self.db, {"sources": []}, state_path, self.catalog)
        self.live = os.getenv("ENABLE_LIVE") == "true"
        self.cfg = {k: os.getenv(k, v) for k, v in DEFAULTS.items()}
        self.cfg.update({k: secret(k) for k in SECRETS})
        self.cfg.update(saved.get("config", {}))
        if self.archives and not self.archives.inventory.enabled:
            self.cfg["MODE"] = "preview"
        self.managed = {k for k in SECRETS if os.getenv(k + "_FILE")}
        for key in self.managed:
            self.cfg[key] = secret(key)
        self.cfg.update(
            DOWNLOADS=os.getenv("DOWNLOADS", "/downloads"),
            INBOX=os.getenv("INBOX", "/inbox"),
        )
        if (
            self.archives
            and self.archives.automatic_inbox
            and self.cfg["MODE"] == "upload"
        ):
            self.cfg["MODE"] = "folder"
        if not self.live:
            self.cfg["MODE"] = "preview"
        self.rules = saved.get("rules", {})
        self.status = "Ready for setup"
        self.last = None
        self.result = ""
        self.busy = False
        self.commands = queue.Queue(1)
        self.due = 0
        self.completed = 0
        self.snapshot = {}

    def approvals(self):
        path = os.getenv("RULES")
        base = release_rules(path) if path else {}
        require(not self.rules.keys() & base.keys(), "Duplicate managed and web rules")
        return validate_rules({**base, **self.rules})

    def save(self, key, value):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value))
            )

    def view(self):
        history = self.db.execute(
            "SELECT * FROM events ORDER BY rowid DESC LIMIT 200"
        ).fetchall()
        jobs = list(self.store.all().values())
        for job in jobs:
            if (
                job["state"] == "waiting"
                and not job["removed"]
                and job["phase"] == "search"
            ):
                job["datMatches"] = {
                    system: self.catalog.matches(job, system)
                    for system in job["systems"]
                    if system in FORMATS
                }
        self.snapshot = dict(
            config={k: self.cfg[k] for k in DEFAULTS},
            archives=self.archives.inventory.report() if self.archives else [],
            folderOnly=bool(self.archives and self.archives.automatic_inbox),
            localOnly=bool(self.archives or not self.cfg["PROWLARR_URL"]),
            managed=list(self.managed),
            stored=[k for k in SECRETS if self.cfg[k]],
            live=self.live,
            jobs=jobs,
            datFiles=sum(bool(records) for _, records in self.catalog.cache.values()),
            events=history,
            status=self.status,
            last=self.last,
            result=self.result,
            formats=list(FORMATS),
            completed=self.completed,
            busy=self.busy,
        )

    def connections(self, cfg):
        if (
            self.archives
            and not self.archives.fallback
            and not any(
                j["phase"] in TRANSFER
                and j["state"] == "waiting"
                for j in self.store.all().values()
            )
        ):
            cfg = dict(cfg, PROWLARR_URL="", RDT_URL="")
        return clients(cfg)

    def poll(self, force=False, accept=None):
        self.catalog.refresh()
        if self.archives:
            self.scan_cancel.clear()
            self.archives.inventory.refresh(force, accept, self.scan_cancel.is_set)
        self.due = time.time() + 300
        if not self.cfg["RH_URL"]:
            self.status = "Ready for setup"
            return
        try:
            Worker(
                self.store,
                *self.connections(self.cfg),
                dict(self.cfg, approved=self.approvals(), archives=self.archives),
            ).tick()
            self.last = int(time.time())
            self.sync_errors = 0
            self.status = "Synced"
        except Exception as exc:
            self.sync_errors = min(5, self.sync_errors + 1)
            self.status = "Sync failed • " + error(exc)
        self.due = time.time() + max(
            15,
            int(self.cfg["POLL_SECONDS"])
            if self.cfg["POLL_SECONDS"].isdecimal()
            else 300,
        )

        if self.archives or not self.cfg["PROWLARR_URL"]:
            self.due = time.time() + min(
                3600, (self.due - time.time()) * 2**self.sync_errors
            ) * random.uniform(0.9, 1.1)

    def configure(self, data, test):
        values = data["config"]
        cfg = self.cfg.copy()
        for k in DEFAULTS:
            cfg[k] = values[k].strip()
        for key, url in SECRETS.items():
            if key in self.managed:
                require(
                    not values.get(key)
                    and (not self.cfg[url] or cfg[url] == self.cfg[url]),
                    "Mounted credentials require a fixed endpoint",
                )
                continue
            if cfg[url] != self.cfg[url]:
                cfg[key] = ""
            if values.get(key):
                cfg[key] = values[key]
        require(self.live or cfg["MODE"] == "preview", "Live actions disabled")
        if self.archives and self.archives.automatic_inbox:
            require(cfg["MODE"] != "upload", "Automatic inbox requires folder mode")
        if self.store.all():
            require(
                cfg["RH_URL"] == self.cfg["RH_URL"],
                "Use a new state volume for a different RetroHarbor instance",
            )
            if any(
                j["phase"] not in ("search", "local") for j in self.store.all().values()
            ):
                require(
                    all(cfg[k] == self.cfg[k] for k in ["RDT_URL", "REMOTE_ROOT"]),
                    "Download paths and provider locked by existing receipts",
                )
        rh, index, rdt = self.connections(cfg)
        rh.preflight()
        rh.wants()
        if index and (not self.archives or self.archives.fallback):
            ids = {r["id"] for r in index.call("/api/v1/indexer")}
            require(set(index.ids) <= ids, "Unknown Prowlarr indexer ID")
        if self.archives and cfg["MODE"] == "upload":
            require(rh.inbox()["writable"] is True, "RetroHarbor inbox is read-only")
        if rdt:
            rdt.login()
            if cfg["MODE"] == "upload":
                require(
                    rh.inbox()["writable"] is True, "RetroHarbor inbox is read-only"
                )
        if test:
            return "Connections verified" + (" • including RDTClient" if rdt else "")
        self.save(
            "config",
            {k: cfg[k] for k in (*DEFAULTS, *SECRETS) if k not in self.managed},
        )
        self.cfg = cfg
        self.poll()
        return "Settings saved"

    def action(self, data):
        op = data["action"]
        if op in ("test", "save"):
            return self.configure(data, op == "test")
        if op == "preview":
            self.cfg["MODE"] = "preview"
            self.save(
                "config",
                {
                    k: self.cfg[k]
                    for k in (*DEFAULTS, *SECRETS)
                    if k not in self.managed
                },
            )
            return "Preview enabled • existing provider transfers continue"
        if op in ("rescan", "forceScan", "acceptDrop"):
            require(self.archives, "Configure a source first")
            self.archives.inventory.next.clear()
            self.poll(
                op == "forceScan", data.get("hash") if op == "acceptDrop" else None
            )
            return "Scan finished • check source status"
        if op == "sync":
            self.poll()
            return self.status
        key = int(data["id"])
        j = self.store.all()[key]
        require(
            not j.get("removed") and j["state"] == "waiting",
            "Want is no longer waiting",
        )
        if op == "retryLocal":
            require(self.archives and j.get("retryLocal"), "No retryable local job")
            self.archives.retry(j)
            self.store.save(j, "Paused • fix source and resume")
            return "Paused • fix source and resume"
        if op == "cancelTransfer":
            require(
                j["phase"] in TRANSFER,
                "Only a transfer that has not reached delivery can be canceled",
            )
            # Block the release so a retry cannot pick the same transfer up again.
            digest = (j.pop("rule", None) or {}).get("btih")
            if digest:
                j["blocked"] = sorted({*j.get("blocked", []), digest})
            for field in ("progress", "provider", "incident"):
                j.pop(field, None)
            j.update(
                phase="search", matches=[], next=0, retryAt=0, failures=0, paused=False
            )
            self.store.save(j, "Operator • canceled external transfer")
            self.poll()
            outcome = (
                self.store.all()[key]["note"]
                if self.status == "Synced"
                else self.status
            )
            return "Transfer canceled • " + outcome
        if op in ("choose", "remember", "skip", "forget"):
            require(
                self.archives and j["phase"] == "search", "Local review unavailable"
            )
            self.archives.choice(j, op, data.get("hash"))
            self.store.save(j, "Local decision • " + op)
            self.poll()
            return "Local selection updated"
        if op in ("pause", "resume"):
            j.update(paused=op == "pause", retryAt=0)
        elif op == "recheck":
            j["retryAt"] = 0
            self.store.save(j, "Rechecking current state")
            self.poll()
            return self.status
        else:
            require(j["phase"] == "search", "Release locked after submission")
            if self.archives and op in ("search", "approve"):
                require(
                    self.archives.fallback_ok(j, self.cfg["MODE"]),
                    "External search requires a healthy, confirmed local miss",
                )
            if op == "search":
                rh, index, _ = clients(self.cfg)
                require(
                    any(w["id"] == key and w["state"] == "waiting" for w in rh.wants()),
                    "Refresh wants first",
                )
                require(index, "No external indexer configured")
                query = data["query"].strip() or j["name"]
                j.update(
                    matches=index.search(query)[:100],
                    query=query,
                    next=time.time() + int(self.cfg["SEARCH_SECONDS"]),
                    retryAt=0,
                )
            else:
                rules = self.approvals()
                digest = data.get("hash")
                blocked = set(j.get("blocked", []))
                require(
                    any(m["hash"] == digest for m in j.get("matches", []))
                    or op == "revoke"
                    or (op == "unblock" and digest in blocked),
                    "Search results changed",
                )
                if op in ("block", "unblock"):
                    (blocked.add if op == "block" else blocked.discard)(digest)
                    j["blocked"] = sorted(blocked)
                elif op in ("approve", "revoke"):
                    k = str(key)
                    require(
                        k not in rules or k in self.rules,
                        "Rule managed by mounted file",
                    )
                    updated = self.rules.copy()
                    if op == "approve":
                        require(
                            data["system"] in j["systems"]
                            and data["system"] in FORMATS
                            and digest not in blocked
                            and data.get("authorized") is True,
                            "Confirm authorization and system",
                        )
                        sha = data.get("sha256", "").lower().strip()
                        if data.get("dat"):
                            self.catalog.refresh()
                            matches = self.catalog.matches(j, data["system"])
                            require(
                                not sha
                                and any(
                                    row["sha256"] == data["dat"] for row in matches
                                ),
                                "DAT selection changed. Refresh and choose the cartridge again.",
                            )
                            sha = data["dat"]
                        rule = dict(
                            btih=digest,
                            system=data["system"],
                            sha256=sha,
                        )
                        require(
                            re.fullmatch("[0-9a-f]{64}", rule["sha256"]),
                            "Enter a valid cartridge SHA-256",
                        )
                        validate_rules({**rules, k: rule})
                        updated[k] = rule
                    else:
                        updated.pop(k, None)
                    self.save("rules", updated)
                    self.rules = updated
                    j["approved"] = updated.get(k)
                else:
                    raise Problem("Unsupported action")
        self.store.save(j, "Operator • " + op)
        return "Updated • " + j["name"]

    def run(self):
        while True:
            try:
                command = self.commands.get(timeout=max(0, self.due - time.time()))
            except queue.Empty:
                command = None
            self.busy = True
            self.view()
            try:
                if command is None:
                    self.poll()
                else:
                    self.result = self.action(command)
            except Exception as exc:
                self.result = error(exc)
                self.due = max(self.due, time.time() + 15)
            if command is not None:
                self.completed += 1
            self.busy = False
            self.view()


def application(controller, password):
    auth = b"Basic " + base64.b64encode(("admin:" + password).encode())

    def handle(env, start):
        def reply(body, status="200 OK", mime="application/json", extra=()):
            start(
                status,
                [
                    ("Content-Type", mime + "; charset=utf-8"),
                    ("Cache-Control", "no-store"),
                    ("X-Content-Type-Options", "nosniff"),
                    (
                        "Content-Security-Policy",
                        "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                    ),
                    *extra,
                ],
            )
            return [body]

        path = env["PATH_INFO"]
        method = env["REQUEST_METHOD"]
        if path == "/health" and method == "GET":
            return reply(b"{}", "200 OK" if controller.snapshot else "503 Unavailable")
        if not hmac.compare_digest(env.get("HTTP_AUTHORIZATION", "").encode(), auth):
            return reply(
                b"{}",
                "401 Unauthorized",
                extra=[("WWW-Authenticate", 'Basic realm="Cartarr"')],
            )
        if method == "GET" and path in ASSETS:
            mime, body = ASSETS[path]
            return reply(body, mime=mime)
        if method == "GET" and path == "/state":
            return reply(json.dumps(controller.snapshot).encode())
        if method == "POST" and path == "/action":
            if (
                env.get("HTTP_X_CARTARR") != "1"
                or env.get("CONTENT_TYPE") != "application/json"
                or env.get("HTTP_SEC_FETCH_SITE", "same-origin") != "same-origin"
            ):
                return reply(b"{}", "403 Forbidden")
            try:
                size = int(env.get("CONTENT_LENGTH") or 0)
                if not 0 < size <= 16384:
                    raise ValueError
                data = json.loads(env["wsgi.input"].read(size))
                if not isinstance(data, dict) or not data.get("action"):
                    raise ValueError
                if data["action"] == "cancelScan" and controller.archives:
                    controller.scan_cancel.set()
                    return reply(b'{"canceled":true}', "202 Accepted")
                if controller.busy:
                    raise queue.Full
                previous = controller.completed
                controller.commands.put_nowait(data)
                return reply(
                    json.dumps({"previous": previous}).encode(), "202 Accepted"
                )
            except queue.Full:
                return reply(b"{}", "409 Busy")
            except (ValueError, RecursionError):
                return reply(b"{}", "400 Invalid")
        return reply(b"{}", "404 Not Found")

    return handle


if __name__ == "__main__":
    from waitress import serve

    os.umask(0o077)
    password = secret("UI_PASSWORD")
    require(len(password) >= 12, "Set UI_PASSWORD to at least 12 characters")
    path = os.getenv("DB", "cartarr.sqlite")
    lock = open(path + ".lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    controller = Controller(Ledger(path))
    controller.view()
    threading.Thread(
        target=serve,
        args=(application(controller, password),),
        kwargs=dict(
            host=os.getenv("BIND", "127.0.0.1"),
            port=int(os.getenv("PORT", "7879")),
            max_request_body_size=16384,
        ),
        daemon=True,
    ).start()
    controller.run()
