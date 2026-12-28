"""One scheduler, one durable record per IGDB id."""

from contextlib import ExitStack
import hashlib
import random
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import time
import zipfile

from services import Problem

# Keys are RetroHarbor display labels. Keep the original label on every approval
# and recheck it against the live want before submission and delivery.
FORMATS = {
    "Game Boy": (".gb",),
    "Game Boy Color": (".gbc",),
    "Game Boy Advance": (".gba",),
    "Nintendo Entertainment System": (".nes",),
    "Super Nintendo Entertainment System": (".sfc", ".smc"),
    "Nintendo 64": (".n64", ".z64", ".v64"),
    "Nintendo DS": (".nds",),
    "Sega Mega Drive/Genesis": (".gen", ".md"),
    "Sega Game Gear": (".gg",),
    "Sega Master System/Mark III": (".sms",),
    "PC Engine": (".pce",),
}
for alias, label in {
    "NES": "Nintendo Entertainment System",
    "SNES": "Super Nintendo Entertainment System",
    "N64": "Nintendo 64",
    "Sega Genesis": "Sega Mega Drive/Genesis",
    "Sega Mega Drive": "Sega Mega Drive/Genesis",
    "Game Gear": "Sega Game Gear",
    "Sega Master System": "Sega Master System/Mark III",
}.items():
    FORMATS[alias] = FORMATS[label]
LIMIT = 128 * 1024 * 1024
# External phases where Cartarr has not started writing to the inbox.
TRANSFER = ("submitting", "queued", "tracking")


def release_rules(path):
    return validate_rules(json.loads(Path(path).read_text()))


def validate_rules(rules):
    for key, rule in rules.items():
        if (
            set(rule) != {"system", "btih", "sha256"}
            or not key.isdecimal()
            or rule["system"] not in FORMATS
            or not re.fullmatch("[0-9a-f]{40}", rule["btih"])
            or not re.fullmatch("[0-9a-f]{64}", rule["sha256"])
        ):
            raise ValueError("Invalid release rule for " + key)
    if len({r["btih"] for r in rules.values()}) != len(rules):
        raise ValueError("Only single-game releases supported")
    return rules


def cartridge(root, remote, location, rule):
    # Require a dedicated, stable download tree. Never extract a path from a ZIP.
    relative = Path(location).relative_to(remote)
    if ".." in relative.parts or not relative.parts:
        raise Problem("Invalid content path")
    extensions = FORMATS[rule["system"]]
    accepted = (*extensions, ".zip")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with ExitStack() as stack:

        def opened(path, parent=None, extra=0):
            fd = os.open(path, flags | extra, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        try:
            fd = opened(root, extra=os.O_DIRECTORY)
            for part in relative.parts:
                fd = opened(part, fd)
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                options = [
                    n for n in os.listdir(fd) if Path(n).suffix.lower() in accepted
                ]
                if len(options) != 1:
                    raise Problem("Expected one matching file in download")
                part = options[0]
                fd = opened(part, fd)
        except OSError as exc:
            raise Problem(
                "Cannot open download safely • check mount and symlinks"
            ) from exc
        suffix = Path(part).suffix.lower()
        before = os.fstat(fd)
        if suffix not in accepted or not stat.S_ISREG(before.st_mode):
            raise Problem("Unexpected file type")
        with open(fd, "rb", closefd=False) as file:
            data = file.read(LIMIT + 1)
        after = os.fstat(fd)
        if before.st_mtime_ns != after.st_mtime_ns or before.st_size != len(data):
            raise Problem("File changed or exceeds 128 MiB")
    if len(data) > LIMIT:
        raise Problem("Download exceeds 128 MiB")
    if suffix == ".zip":
        # Limit central directory allocation before ZipFile creates member objects.
        import struct

        end = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
        if (
            end < 0
            or end + 22 > len(data)
            or data[max(0, end - 20) : end - 16] == b"PK\x06\x07"
        ):
            raise Problem("Invalid or ZIP64 archive")
        entries, size = struct.unpack_from("<HI", data, end + 10)
        if entries > 128 or size > 65536:
            raise Problem("Excessive ZIP metadata")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = [m for m in archive.infolist() if not m.is_dir()]
            if len(files) != 1:
                raise Problem("Expected a single cartridge in ZIP")
            item = files[0]
            suffix = Path(item.filename).suffix.lower()
            if (
                suffix not in extensions
                or "/" in item.filename
                or "\\" in item.filename
                or item.file_size > LIMIT
                or item.flag_bits & 1
                or stat.S_ISLNK(item.external_attr >> 16)
                or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            ):
                raise Problem("Unsafe or unsupported ZIP member")
            with archive.open(item) as member:
                data = member.read(LIMIT + 1)
    if (
        not data
        or len(data) > LIMIT
        or hashlib.sha256(data).hexdigest() != rule["sha256"]
    ):
        raise Problem("Cartridge verification failed")
    return data, suffix


def publish(folder, name, data):
    # Link a complete inode into the watched directory without overwriting.
    with tempfile.NamedTemporaryFile(
        dir=folder, prefix=".cartarr-", suffix=".part"
    ) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o644)
        os.fsync(tmp.fileno())
        os.link(tmp.name, Path(folder) / name)


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, body TEXT);
          CREATE TABLE IF NOT EXISTS events(ts INTEGER, id INTEGER, note TEXT);
        """)

    def all(self):
        return {k: json.loads(v) for k, v in self.db.execute("SELECT * FROM jobs")}

    def save(self, job, note):
        job["updated"] = int(time.time())
        changed = job.get("note") != note
        job["note"] = note
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO jobs VALUES (?,?)", (job["id"], json.dumps(job))
            )
            if changed:
                self.db.execute(
                    "DELETE FROM events WHERE rowid <= (SELECT max(rowid)-4999 FROM events)"
                )
                self.db.execute(
                    "INSERT INTO events VALUES (?,?,?)",
                    (job["updated"], job["id"], note),
                )


def error(exc):
    return (
        str(exc)
        if isinstance(exc, Problem)
        else type(exc).__name__ + " • inspect configuration and response shape"
    )


class Worker:
    def __init__(self, ledger, harbor, index, rdt, config):
        self.store, self.rh, self.index, self.rdt, self.cfg = (
            ledger,
            harbor,
            index,
            rdt,
            config,
        )

    def tick(self):
        rules = (
            self.cfg["approved"]
            if "approved" in self.cfg
            else release_rules(self.cfg["RULES"])
        )
        self.local = self.cfg.get("archives")
        self.remaining = 20
        self.rh.preflight()
        wants = self.rh.wants()
        if self.local:
            self.local.prepare(self.rh)
        existing = self.store.all()
        current = {w["id"]: w for w in wants}
        if len(current) != len(wants):
            raise Problem("Duplicate want ids")
        for key in existing.keys() - current.keys():
            existing[key]["removed"] = True
            self.store.save(existing[key], "Removed • paused")
        for key, want in current.items():
            job = existing.get(key, dict(id=key, phase="search"))
            if job.get("source") != self.cfg.get("PROWLARR_URL"):
                job.update(source=self.cfg.get("PROWLARR_URL"), matches=[], next=0)
            if job.get("name") != want["name"] or job.get("indexers") != self.cfg.get(
                "INDEXER_IDS"
            ):
                job.update(matches=[], next=0, indexers=self.cfg.get("INDEXER_IDS"))
            if (
                job.get("removed")
                or job.get("state") in ("arrived", "sent")
                and want["state"] == "waiting"
            ):
                if (
                    self.local
                    and job["phase"] in ("search", "local")
                    and want["state"] == "waiting"
                ):
                    job.update(
                        generation=job.get("generation", 1) + 1,
                        phase="search",
                        matches=[],
                        next=0,
                        retryAt=0,
                    )
                    for field in ("local", "filename", "incident"):
                        job.pop(field, None)
                else:
                    job.update(matches=[], next=0, paused=True)
            job.update(
                removed=False,
                year=want.get("year"),
                collection=want.get("collection"),
                detail=want.get("detail"),
                name=want["name"],
                systems=want["systems"],
                state=want["state"],
            )
            try:
                rule = rules.get(str(key))
                job["approved"] = rule
                if job.get("paused") and job["state"] == "waiting":
                    note = "Paused by operator • review before resuming"
                elif job["state"] == "waiting" and time.time() < job.get("retryAt", 0):
                    note = job["note"]
                else:
                    note = self.step(job, rule)
                    job.update(failures=0, retryAt=0)

            except Exception as exc:
                note = error(exc)
                failures = min(7, job.get("failures", 0) + 1)
                if job["phase"] not in ("publishing", "submitting"):
                    job.update(
                        failures=failures,
                        retryAt=time.time()
                        + min(3600, 30 * 2**failures) * random.uniform(0.8, 1),
                    )
                else:
                    job["incident"] = note
            self.store.save(job, note)

    def step(self, job, rule):
        if job["state"] != "waiting":
            return (
                "Confirmed • " + job["state"]
                if job["state"] in ("arrived", "sent")
                else "Unknown state • paused"
            )
        if job["phase"] in ("publishing", "delivered"):
            rows = [r for r in self.rh.inbox()["items"] if r["name"] == job["filename"]]
            if rows:
                item = max(rows, key=lambda r: r.get("changed", 0))
                return "Inbox • " + item["state"] + " " + (item.get("detail") or "")
            return (
                "Verify delivery manually"
                if job["phase"] == "publishing"
                else "Awaiting RetroHarbor"
            )
        if job["phase"] == "local" and not self.local:
            return "Local delivery • restore archive configuration"
        if job["phase"] in ("search", "local"):
            if self.local:
                result = self.local.step(self.rh, job, self.cfg["MODE"])
                if result is not None:
                    return result
            if self.index is None:
                return "No archive configured • add a local source"
        if rule and rule["system"] not in job["systems"]:
            return "System mismatch • review rule"
        if job["phase"] == "search":
            if time.time() >= job.get("next", 0):
                if self.remaining <= 0:
                    return "Search scheduled"
                self.remaining -= 1
                job["next"] = 0
                job["matches"] = []
                job["matches"] = self.index.search(job["name"])[:100]
                job["next"] = time.time() + max(
                    60, int(self.cfg.get("SEARCH_SECONDS", "21600"))
                )
            if rule and rule["btih"] in job.get("blocked", []):
                return "Approved release blocked"
            if not rule:
                return "Review • no approved release"
            if not any(m["hash"] == rule["btih"] for m in job.get("matches", [])):
                return "Waiting for approved release"
        elif rule != job.get("rule"):
            return "Rule changed • paused"
        if self.cfg["MODE"] == "preview":
            return "Preview • no writes"
        if not self.rdt:
            return "Existing transfer • reconnect RDTClient"
        self.rdt.login()
        row = self.rdt.lookup(rule["btih"])
        if not row:
            if job["phase"] != "search":
                return "Check RDT • submission missing or pending"
            if not any(
                w["id"] == job["id"]
                and w["state"] == "waiting"
                and rule["system"] in w["systems"]
                for w in self.rh.wants()
            ):
                return "Want changed • paused"
            job.update(phase="submitting", rule=rule)
            self.store.save(job, "Submitting • reconcile before retry")
            self.rdt.add(rule["btih"])
            job["phase"] = "queued"
            return "Queued"
        if (
            type(row["progress"]) not in (int, float)
            or not 0 <= row["progress"] <= 1
            or not isinstance(row["state"], str)
        ):
            raise Problem("Unexpected RDT progress")
        job.update(
            phase="tracking", rule=rule, progress=row["progress"], provider=row["state"]
        )
        if row["progress"] != 1 or row["state"] not in (
            "uploading",
            "stalledUP",
            "pausedUP",
            "queuedUP",
            "forcedUP",
            "stoppedUP",
        ):
            return "RDT • " + row["state"] + " " + format(row["progress"], ".0%")
        data, suffix = cartridge(
            self.cfg["DOWNLOADS"], self.cfg["REMOTE_ROOT"], row["content_path"], rule
        )
        name = re.sub(r"[^\w .()-]", "_", job["name"]).strip(" .")[:55] or "Game"
        filename = name + " (" + str(job["id"]) + ")" + suffix
        if self.cfg["MODE"] == "upload" and self.rh.inbox()["writable"] is not True:
            return "Inbox is read-only"
        # Last check before committing the delivery intent.
        if not any(
            w["id"] == job["id"]
            and w["state"] == "waiting"
            and rule["system"] in w["systems"]
            for w in self.rh.wants()
        ):
            return "Want changed • paused"
        job.update(phase="publishing", filename=filename)
        self.store.save(job, "Delivery started • verify if interrupted")
        if self.cfg["MODE"] == "folder":
            publish(self.cfg["INBOX"], filename, data)
        elif self.cfg["MODE"] == "upload":
            self.rh.upload(filename, data)
        else:
            raise Problem("Unknown delivery mode")
        job["phase"] = "delivered"
        return "Awaiting RetroHarbor"
