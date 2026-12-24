"""Local matching, durable claims and single-attempt inbox publication."""

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
import zlib
from pathlib import Path

from inventory import (
    REGIONS,
    SYSTEMS,
    Inventory,
    fingerprint,
    inspect_zip,
    opened,
    parse_title,
    require,
    stamp,
)
from services import Problem
from worker import error

OUTCOMES = {
    "ready": "Processing",
    "held": "Needs review",
    "ignored": "Failed • ignored",
    "duplicate": "Duplicate • reconcile library",
    "filed": "Filed • awaiting want confirmation",
}


class Archives:
    def __init__(self, db, config, state, catalog):
        self.db = db
        self.config = config
        self.catalog = catalog
        self.inbox = Path(config.get("inbox", "/delivery/inbox"))
        self.automatic_inbox = config.get("automaticInbox") is True
        self.stage = (
            self.inbox / ".cartarr-staging"
            if self.automatic_inbox
            else Path(config.get("staging", "/delivery/staging"))
        )
        require(
            self.stage.is_absolute()
            and self.inbox.is_absolute()
            and self.stage.resolve() != self.inbox.resolve()
            and self.stage.resolve() not in self.inbox.resolve().parents
            and (
                self.automatic_inbox
                or self.inbox.resolve() not in self.stage.resolve().parents
            ),
            "Use separate staging and inbox directories",
        )
        paths = [
            self.stage,
            self.inbox,
            os.getenv("INBOX", "/inbox"),
            os.getenv("DOWNLOADS", "/downloads"),
        ]
        if state:
            paths.append(Path(state).resolve().parent)
        self.inventory = Inventory(db, config, paths)
        self.mapping = {}
        self.fallback = config.get("externalFallback") is True
        self.aliases = config.get("systems", {})
        require(
            all(v in SYSTEMS for v in self.aliases.values()), "Unknown archive system"
        )
        self.allowed = config.get("allowWants", [])
        require(
            self.allowed == "all"
            or isinstance(self.allowed, list)
            and all(type(n) is int and n > 0 for n in self.allowed),
            "Invalid want allowlist",
        )

    def prepare(self, rh):
        names = {}
        try:
            for row in rh.systems():
                code = row["folder"]
                names.setdefault(row["name"], set()).add(
                    "genesis" if code == "megadrive" else code
                )
        except (Problem, OSError, KeyError, TypeError, ValueError):
            names = {}
        self.mapping = {
            **names,
            **{label: {code} for label, code in self.aliases.items()},
        }

    def choice(self, job, op, fp):
        key = job["id"]
        generation = job.get("generation", 1)
        with self.db:
            if op == "forget":
                self.db.execute("DELETE FROM archive_choices WHERE want=?", (key,))
                return
            system = ""
            if op != "skip":
                row = next(
                    (
                        c
                        for c in job.get("local", {}).get("choices", [])
                        if c["fingerprint"] == fp and not c["issue"]
                    ),
                    None,
                )
                require(row, "Candidate changed • sync first")
                system = row["system"]
            self.db.execute(
                "INSERT OR REPLACE INTO archive_choices VALUES(?,?,?,?,?)",
                (key, system, fp if system else "", int(op == "remember"), generation),
            )

    def evaluate(self, job):
        inv = self.inventory
        selected = self.db.execute(
            "SELECT system,fingerprint FROM archive_choices WHERE want=? AND (remembered=1 OR generation=?)",
            (job["id"], job.get("generation", 1)),
        ).fetchone()
        report = dict(choices=[], selection=selected[1] if selected else None)

        def finish(status, reason):
            return dict(report, status=status, reason=reason)

        if not inv.enabled or len(inv.health) != len(inv.enabled):
            return finish("Unavailable", "Check archive mounts and scan status")
        if selected and not selected[0]:
            return finish("Skipped", "Skipped by operator")
        systems = set()
        unknown = False
        for label in job["systems"]:
            codes = self.mapping.get(label, set())
            systems.update(codes.intersection(SYSTEMS))
            unknown |= len(codes) != 1 or not codes.issubset(SYSTEMS)
        if not systems:
            return finish("Unsupported", "No confirmed console mapping")
        wanted = parse_title(job["name"])
        candidates = report["choices"]
        for system in systems:
            for source, path, fp, metadata, digest, dat in self.db.execute(
                "SELECT source,path,fingerprint,metadata,digest,dat FROM archive_files WHERE system=? AND title=?",
                (system, wanted["title"]),
            ):
                if source not in inv.enabled:
                    continue
                src = inv.enabled[source]
                info = json.loads(metadata)
                region = info["region"]
                regions = src.get("regions", REGIONS)
                lang = src.get("language", "En")
                reason = info["issue"] or info["variant"]
                territories = region.split(", ")
                preference = next(
                    (i for i, r in enumerate(regions) if r in territories), None
                )
                if not reason and preference is None:
                    reason = "Unknown or excluded region"
                if not reason and info["languages"] and lang not in info["languages"]:
                    reason = "Language mismatch"
                if not reason and any(
                    wanted[k] and wanted[k] != info[k]
                    for k in ("region", "revision", "languages")
                ):
                    reason = "Requested edition differs"
                rank = [
                    preference if preference is not None else 99,
                    int(lang not in info["languages"]),
                    -info["revision"],
                    int(not digest),
                    src.get("priority", 0),
                ]
                explanation = f"{region} · {', '.join(info['languages']) or 'language unknown'} · revision {info['revision']} · priority {rank[-1]}"
                if digest:
                    explanation += " · DAT verified" if dat else " · CRC verified"
                candidates.append(
                    dict(
                        info,
                        source=source,
                        path=path,
                        fingerprint=fp,
                        digest=digest,
                        rank=rank,
                        reason=reason or explanation,
                        eligible=not reason,
                    )
                )
        candidates.sort(
            key=lambda c: (not c["eligible"], c["rank"], c["source"], c["path"])
        )
        if selected:
            match = next(
                (
                    c
                    for c in candidates
                    if (c["system"], c["fingerprint"]) == selected and not c["issue"]
                ),
                None,
            )
            if not match:
                return finish("Needs review", "Saved selection changed or missing")
        else:
            if unknown or len(systems) != 1 or wanted["variant"]:
                return finish("Needs review", "Ambiguous system or edition")
            if not systems.intersection(
                code for src in inv.enabled.values() for code in src["folders"].values()
            ):
                return finish(
                    "Unsupported", "No archive folder mapped for this console"
                )
            if not candidates:
                return finish("Missing", "No exact title on this system")
            valid = [c for c in candidates if c["eligible"]]
            if not valid or len(valid) > 1 and valid[0]["rank"] == valid[1]["rank"]:
                return finish("Needs review", "No eligible edition or tied choices")
            match = valid[0]
        report["pick"] = match
        return finish(
            "Would import", "Selected by operator" if selected else match["reason"]
        )

    def allowed_live(self, job, mode):
        return mode in ("upload", "folder") and (
            self.allowed == "all" or job["id"] in self.allowed
        )

    def fallback_ok(self, job, mode):
        return (
            self.fallback
            and self.allowed_live(job, mode)
            and self.inventory.enabled
            and not self.inventory.blocked
            and all(s.get("dryRun") is False for s in self.inventory.enabled.values())
            and self.evaluate(job)["status"] == "Missing"
        )

    def retry(self, job):
        with self.db:
            deleted = self.db.execute(
                "DELETE FROM archive_receipts WHERE want=? AND generation=? AND phase IN ('failed','extracting','canceled')",
                (job["id"], job["generation"]),
            )
            require(
                deleted.rowcount, "Publication may have started • reconcile manually"
            )
        job.update(
            phase="search",
            localAttempts=job.get("localAttempts", 0) + 1,
            retryAt=0,
            paused=True,
        )
        job.pop("retryLocal", None)
        job.pop("filename", None)

    def record(self, job, receipt, phase):
        receipt.update(updated=time.time(), phase=phase)
        with self.db:
            changed = self.db.execute(
                "UPDATE archive_receipts SET phase=?,body=? WHERE want=? AND generation=? AND json_extract(body,'$.filename')=?",
                (
                    phase,
                    json.dumps(receipt),
                    job["id"],
                    job["generation"],
                    receipt["filename"],
                ),
            )
            require(changed.rowcount, "Claim no longer current")

    def reconcile(self, rh, job, receipt):
        job.update(phase="local", filename=receipt["filename"])
        phase = receipt["phase"]
        if phase in ("extracting", "failed", "canceled"):
            job["retryLocal"] = True
            return "Needs review • " + receipt.get(
                "error", "Interrupted before publication"
            )
        items = rh.inbox()["items"]
        rows = [
            r
            for r in items
            if r["name"] == receipt["filename"]
            and r.get("size") == receipt["size"]
            and r.get("id") is not None
            and r["id"] not in receipt["baseline"]
            and (
                not r.get("system")
                or r["system"] == receipt["system"]
                or (r["system"] == "megadrive" and receipt["system"] == "genesis")
            )
            and r["id"] == receipt.get("inboxId", r["id"])
        ]
        if len(rows) == 1 and not receipt.get("conflict"):
            item = rows[0]
            receipt.update(
                inboxId=item["id"], outcome=item["state"], detail=item.get("detail", "")
            )
            self.record(job, receipt, phase)
        if receipt.get("outcome"):
            return (
                OUTCOMES.get(receipt["outcome"], "Needs review")
                + " • "
                + (receipt.get("detail") or "")
            )
        if phase == "intent" or len(rows) > 1:
            return "Needs review • uncertain publication • " + receipt.get(
                "error", "Check inbox"
            )
        return "Already pending • awaiting RetroHarbor" + (
            " • " + receipt["error"] if receipt.get("error") else ""
        )

    def step(self, rh, job, mode):
        job.setdefault("generation", 1)
        key = (job["id"], job["generation"])
        row = self.db.execute(
            "SELECT body FROM archive_receipts WHERE want=? AND generation=?", key
        ).fetchone()
        if row:
            job["local"] = {"status": "Already pending", "choices": []}
            return self.reconcile(rh, job, json.loads(row[0]))
        report = job["local"] = self.evaluate(job)
        if report["status"] == "Missing" and self.fallback_ok(job, mode):
            report["fallback"] = True
            return None
        pick = report.get("pick")
        if (
            not pick
            or not self.allowed_live(job, mode)
            or self.inventory.enabled[pick["source"]].get("dryRun") is not False
        ):
            return report["status"] + " • " + report["reason"]
        name = (
            re.sub(r"[^\w .()-]", "_", Path(pick["member"]).stem).strip(". ")[:48]
            or "Game"
        )
        if pick["region"] and pick["region"] not in name:
            name += " (" + pick["region"] + ")"
        filename = (
            f"{name} ({job['id']}-{uuid.uuid4().hex[:16]})"
            + Path(pick["member"]).suffix.lower()
        )
        job.pop("retryLocal", None)
        receipt = dict(
            filename=filename,
            system=pick["system"],
            fingerprint=pick["fingerprint"],
            source=pick["source"],
            path=pick["path"],
            size=pick["size"],
            started=time.time(),
            attempts=job.get("localAttempts", 0) + 1,
            method=mode,
            phase="extracting",
        )
        with self.db:
            claim = self.db.execute(
                "INSERT OR IGNORE INTO archive_receipts VALUES(?,?,?,?)",
                (*key, "extracting", json.dumps(receipt)),
            )
        if not claim.rowcount:
            return "Already pending • another worker claimed this request"
        job.update(phase="local", filename=filename)
        try:
            self.deliver(rh, job, pick, receipt)
        except Exception as exc:
            receipt["error"] = error(exc)
            if "409" in receipt["error"]:
                receipt["conflict"] = True
            phase = receipt["phase"]
            self.record(job, receipt, "failed" if phase == "extracting" else phase)
            if phase == "intent":
                return self.reconcile(rh, job, receipt)
            if phase == "extracting":
                job["retryLocal"] = True
            return "Needs review • " + receipt["error"]
        return "Already pending • awaiting RetroHarbor"

    def deliver(self, rh, job, pick, receipt):
        inv = self.inventory
        source = pick["source"]
        root = Path(inv.enabled[source]["root"])
        folder = receipt["method"] == "folder"
        if self.automatic_inbox:
            require(
                folder and self.inbox.is_dir() and self.inbox.resolve() == self.inbox,
                "Automatic inbox requires folder mode",
            )
            self.stage.mkdir(mode=0o700, exist_ok=True)
        require(
            self.stage.is_dir() and self.stage.resolve() == self.stage,
            "Missing private staging directory",
        )
        if folder:
            require(
                (self.automatic_inbox or self.stage.parent == self.inbox.parent)
                and self.inbox.resolve() == self.inbox
                and self.stage.stat().st_dev == self.inbox.stat().st_dev
                and not self.stage.samefile(self.inbox),
                "Need sibling staging and inbox on one filesystem",
            )
        require(
            shutil.disk_usage(self.stage).free >= inv.limits["reserve"] + pick["size"],
            "Insufficient staging space",
        )
        require(
            inv.probe(source) == inv.health[source], "Source changed before extraction"
        )
        tmp = tempfile.NamedTemporaryFile(
            dir=self.stage, prefix="cartarr-", delete=False
        )
        path = Path(tmp.name)
        try:
            with opened(root, pick["path"]) as stream:
                st = os.fstat(stream.fileno())
                require(
                    stamp(st) == f"{pick['archiveSize']}:{pick['mtime']}",
                    "Archive changed • rescan",
                )
                info = dict(
                    parse_title(Path(pick["path"]).stem),
                    system=pick["system"],
                    archiveSize=st.st_size,
                    mtime=st.st_mtime_ns,
                    issue="",
                )
                inspect_zip(stream, pick["system"], inv.limits, info)
                require(
                    fingerprint(source, pick["path"], info) == pick["fingerprint"],
                    "Archive fingerprint changed",
                )
                with zipfile.ZipFile(stream) as archive, tmp as output:
                    member = archive.getinfo(pick["member"])
                    require(
                        member.file_size == pick["size"]
                        and member.CRC == pick["crc"]
                        and member.file_size
                        <= inv.limits["ratio"] * member.compress_size
                        and len(archive.filelist) <= inv.limits["members"],
                        "ZIP changed",
                    )
                    digest = hashlib.sha256()
                    crc = length = 0
                    with archive.open(member) as payload:
                        while block := payload.read(1 << 18):
                            length += len(block)
                            require(
                                length <= min(pick["size"], inv.limits["bytes"]),
                                "Payload exceeds limit",
                            )
                            crc = zlib.crc32(block, crc)
                            digest.update(block)
                            output.write(block)
                    require(
                        length == pick["size"] and crc == pick["crc"],
                        "Length or CRC mismatch",
                    )
                    if folder:
                        os.fchmod(output.fileno(), 0o640)
                    output.flush()
                    os.fsync(output.fileno())
                sha = digest.hexdigest()
                require(
                    not pick["digest"] or pick["digest"] == sha,
                    "Content digest changed",
                )
                dat = next(
                    (
                        r["name"]
                        for r in self.catalog.matches(job, SYSTEMS[pick["system"]][0])
                        if r["sha256"] == sha
                    ),
                    None,
                )
                with self.db:
                    self.db.execute(
                        "UPDATE archive_files SET digest=?,dat=? WHERE fingerprint=?",
                        (sha, dat, pick["fingerprint"]),
                    )
                baseline = rh.inbox()
                require(
                    folder or baseline.get("writable") is True, "Inbox is read-only"
                )
                receipt.update(
                    sha256=sha, baseline=[r["id"] for r in baseline["items"]]
                )
                current = next((w for w in rh.wants() if w["id"] == job["id"]), None)
                require(
                    current
                    and current["state"] == "waiting"
                    and all(
                        current.get(k) == job.get(k)
                        for k in ("name", "systems", "year", "collection")
                    ),
                    "Want changed • canceled",
                )
                require(
                    inv.probe(source) == inv.health[source]
                    and os.path.samestat(st, (root / pick["path"]).lstat())
                    and stamp(os.fstat(stream.fileno())) == stamp(st),
                    "Archive changed before publication",
                )
                require(
                    all(inv.probe(k) == inv.health.get(k) for k in inv.enabled),
                    "Archive availability changed",
                )
                self.record(job, receipt, "intent")
                if folder:
                    os.link(path, self.inbox / receipt["filename"])
                else:
                    with path.open("rb") as payload:
                        rh.upload(receipt["filename"], payload)
                self.record(job, receipt, "published")
                if not self.automatic_inbox:
                    rh.check()
        finally:
            tmp.close()
            path.unlink(missing_ok=True)
