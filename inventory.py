"""Read-only archive discovery and incremental SQLite inventory."""

import hashlib
import json
import os
import re
import stat
import time
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path

from packed import SUFFIXES, TRACKS, members, require
from services import Problem

SYSTEMS = {
    "gb": ("Game Boy", ".gb"),
    "gbc": ("Game Boy Color", ".gbc"),
    "gba": ("Game Boy Advance", ".gba"),
    "nes": ("Nintendo Entertainment System", ".nes"),
    "snes": ("Super Nintendo Entertainment System", ".sfc", ".smc"),
    "n64": ("Nintendo 64", ".n64", ".z64", ".v64"),
    "nds": ("Nintendo DS", ".nds"),
    "genesis": ("Sega Mega Drive/Genesis", ".gen", ".md"),
    "gamegear": ("Sega Game Gear", ".gg"),
    "psx": ("PlayStation", ".cue"),
}
# Systems whose games are a cue sheet with tracks, delivered as one CHD.
DISCS = {"psx"}
# Other library folder names for a system.
ALIASES = {"megadrive": "genesis", "ps": "psx"}
DEFAULT_LIMITS = {
    "members": 16,
    "bytes": 512 << 20,
    "disc": 1 << 30,
    "ratio": 200,
    "reserve": 256 << 20,
}
REGIONS = ("USA", "World", "Europe")
KNOWN_REGIONS = {
    *REGIONS,
    "Japan",
    "Brazil",
    "Korea",
    "Australia",
    "Canada",
    "Asia",
    "Taiwan",
    "Hong Kong",
    "China",
}
LANGS = {
    "En",
    "Fr",
    "De",
    "Es",
    "It",
    "Ja",
    "Ko",
    "Nl",
    "Pt",
    "Sv",
    "Zh",
    "Ru",
    "Pl",
    "Da",
    "Fi",
    "No",
}
# Cartridge features that No-Intro lists for the standard release.
FEATURES = {"SGB Enhanced", "GB Compatible", "NDSi Enhanced"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_files(
 source TEXT, path TEXT, system TEXT, title TEXT, stamp TEXT, fingerprint TEXT,
 generation INTEGER, metadata TEXT, digest TEXT, dat TEXT, PRIMARY KEY(source,path));
CREATE INDEX IF NOT EXISTS archive_lookup ON archive_files(system,title);
CREATE TABLE IF NOT EXISTS archive_scans(source TEXT PRIMARY KEY, generation INTEGER,
 success INTEGER, counts TEXT, issues TEXT, elapsed REAL);
CREATE TABLE IF NOT EXISTS archive_choices(want INTEGER PRIMARY KEY, system TEXT,
 fingerprint TEXT, remembered INTEGER, generation INTEGER);
CREATE TABLE IF NOT EXISTS archive_receipts(want INTEGER, generation INTEGER, phase TEXT,
 body TEXT, PRIMARY KEY(want,generation));
"""


def normalize(name):
    name = unicodedata.normalize("NFKD", name.casefold())
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = re.sub(r"^(.+?), (the|an|a)(?= - |$)", r"\2 \1", name)
    return " ".join(re.findall(r"[^\W_]+", name.replace("'", "").replace("’", "")))


def parse_title(name):
    base = re.split(r"[\[(]", name, maxsplit=1)[0].strip()
    tags = re.findall(r"\(([^()]*)\)|\[([^\[\]]*)\]", name)
    rest = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", "", name).strip()
    result = dict(
        title=normalize(base), region="", languages=[], revision=0, variant=""
    )
    if (
        not result["title"]
        or base != rest
        or re.search(
            r"\b(beta|demo|proto(?:type)?|hack|sample|bad dump|unlicensed|disc [0-9]+)\b",
            base,
            re.I,
        )
    ):
        result["variant"] = "Unrecognized or special edition"
    for normal, bracket in tags:
        tag = normal or bracket
        codes = [c.strip() for c in tag.split(",")]
        rev = re.fullmatch(r"Rev (\d{1,4})", tag, re.I)
        if normal and set(codes) <= KNOWN_REGIONS and not result["region"]:
            result["region"] = ", ".join(codes)
        elif set(codes) <= LANGS and not result["languages"]:
            result["languages"] = sorted(codes)
        elif rev and not result["revision"]:
            result["revision"] = int(rev[1])
        else:
            result["variant"] = "Special or unknown tag: " + tag
    return result


def variant(info, path):
    """Name what makes an edition special, apart from plain cartridge features.

    The stored variant is part of the fingerprint and holds only the last tag, so
    leave it alone and read the names again.
    """

    def plain(match):
        tags = {t.strip() for t in match[1].split(",")}
        return "" if tags <= FEATURES else match[0]

    if not info["variant"]:
        return ""
    for name in (path, info.get("member")):
        if name:
            name = re.sub(r"\(([^()]*)\)", plain, Path(name).stem)
            if found := parse_title(name)["variant"]:
                return found
    return ""


def safe_name(name):
    return bool(
        name
        and name not in (".", "..")
        and not re.search(r"[/\\:\x00-\x1f\x7f]", name)
        and name == name.strip(" .")
    )


def inspect_archive(stream, system, limits, info):
    """Record the one game in an archive. Returns every member in stored order."""
    disc = system in DISCS
    listed = members(stream)
    # A CD has at most 99 tracks, each often stored as its own file.
    require(
        len(listed) <= (max(128, limits["members"]) if disc else limits["members"]),
        "Too many members",
    )
    games = []
    tracks = []
    for entry in listed:
        name = entry.name
        require(safe_name(name), "Unsafe member path")
        suffix = Path(name).suffix.lower()
        require(suffix not in SUFFIXES, "Nested archive")
        if (
            system == "genesis"
            and suffix == ".md"
            and Path(name).stem.casefold()
            in {"readme", "license", "changelog", "credits", "instructions"}
        ):
            continue
        if (
            suffix in (".txt", ".nfo", ".pdf")
            or (suffix == ".md" and system != "genesis")
            or (disc and suffix in (".htm", ".html"))
        ):
            continue
        if disc and suffix in TRACKS:
            tracks.append(entry)
            continue
        require(suffix in SYSTEMS[system][1:], "Unexpected payload or wrong system")
        games.append(entry)
    require(
        len(games) == 1 and (tracks or not disc),
        "Expected one cue sheet and its tracks"
        if disc
        else "Expected one playable cartridge",
    )
    member = games[0]
    payload = [member, *tracks]
    require(len({m.name for m in payload}) == len(payload), "Duplicate member")
    size = sum(m.size for m in payload)
    info.update(member=member.name, size=size, crc=member.crc)
    if disc:
        info["tracks"] = [[m.name, m.size, m.crc] for m in tracks]
        require(
            not re.search(
                r"\bdis[ck] ?\d", info["variant"] + " " + Path(member.name).stem, re.I
            ),
            "Multi-disc games are not supported",
        )
    require(
        all(m.size > 0 for m in payload)
        and size <= limits["disc" if disc else "bytes"]
        and (not disc or member.size <= 1 << 17)
        and size <= limits["ratio"] * (info["archiveSize"] if disc else member.packed),
        "Size or expansion limit",
    )
    require(all(m.supported for m in payload), "Unsupported compression")
    inner = parse_title(Path(member.name).stem)
    for key in ("title", "region", "languages", "revision"):
        if inner[key] and info[key] and inner[key] != info[key]:
            raise Problem("Conflicting archive and member " + key)
        if inner[key]:
            info[key] = inner[key]
    if inner["variant"]:
        info["variant"] = inner["variant"]
    return listed


@contextmanager
def opened(root, relative):
    folder, name = Path(relative).parts
    require(safe_name(folder) and safe_name(name), "Unsafe path")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(root, flags | os.O_DIRECTORY)
    try:
        parent = os.open(folder, flags | os.O_DIRECTORY, dir_fd=directory)
        try:
            fd = os.open(name, flags, dir_fd=parent)
            with os.fdopen(fd, "rb") as file:
                require(stat.S_ISREG(os.fstat(fd).st_mode), "Not a regular archive")
                yield file
        finally:
            os.close(parent)
    finally:
        os.close(directory)


def stamp(st):
    return f"{st.st_size}:{st.st_mtime_ns}"


def fingerprint(source, relative, info):
    return hashlib.sha256(
        json.dumps(
            [source, relative, {k: v for k, v in info.items() if k != "mtime"}],
            sort_keys=True,
        ).encode()
    ).hexdigest()


class Inventory:
    def __init__(self, db, config, protected):
        self.db = db
        db.executescript(SCHEMA)
        self.limits = {**DEFAULT_LIMITS, **config.get("limits", {})}
        require(
            all(type(n) is int and n > 0 for n in self.limits.values()),
            "Invalid archive limits",
        )
        self.interval = config.get("scanSeconds", 21600)
        require(
            type(self.interval) is int and self.interval > 0, "Invalid scan interval"
        )
        self.sources = {}
        self.status = {}
        self.blocked = set()
        self.health = {}
        self.next = {}
        self.protected = [Path(p).resolve() for p in protected]
        for src in config["sources"]:
            key = src["id"]
            require(
                re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key) and key not in self.sources,
                "Duplicate or invalid source ID",
            )
            root = Path(src["root"])
            require(
                root.is_absolute() and root.resolve() == root,
                "Use an absolute, non-symlink archive root",
            )
            require(
                src["folders"]
                and all(
                    safe_name(k) and v in SYSTEMS for k, v in src["folders"].items()
                ),
                "Invalid console mapping",
            )
            require(
                type(src.get("enabled", True)) is bool
                and type(src.get("dryRun", True)) is bool
                and type(src.get("priority", 0)) is int
                and all(r in REGIONS for r in src.get("regions", REGIONS))
                and src.get("language", "En") in LANGS,
                "Invalid preferences",
            )
            if src.get("marker"):
                require(
                    safe_name(src["marker"].lstrip(".")) and "/" not in src["marker"],
                    "Invalid marker",
                )
            self.sources[key] = src
        self.enabled = {
            k: v for k, v in self.sources.items() if v.get("enabled", True) is True
        }
        self.validate_paths()

    def validate_paths(self):
        paths = self.protected.copy()
        for src in self.enabled.values():
            root = Path(src["root"])
            require(root.resolve() == root, "Archive root changed")
            for p in paths:
                require(
                    root != p
                    and root not in p.parents
                    and p not in root.parents
                    and not (root.exists() and p.exists() and root.samefile(p)),
                    "Overlapping archive, state or delivery paths",
                )
            paths.append(root)

    def probe(self, key):
        src = self.enabled[key]
        root = Path(src["root"])
        require(root.resolve() == root and root.is_dir(), "Archive mount missing")
        marker = src.get("marker")
        if marker:
            path = root / marker
            require(
                stat.S_ISREG(path.lstat().st_mode)
                and path.stat().st_size <= 256
                and path.read_text().strip() == key,
                "Wrong source marker",
            )
        stamps = []
        for folder in ["", *src["folders"]]:
            st = (root / folder).lstat()
            require(stat.S_ISDIR(st.st_mode), "Missing or unsafe console folder")
            stamps.append((st.st_dev, st.st_ino, st.st_mtime_ns))
        return stamps

    def refresh(self, force=False, accept=None, cancel=lambda: False):
        for key in self.enabled:
            try:
                self.validate_paths()
                identity = self.probe(key)
                if (
                    force
                    or key == accept
                    or time.monotonic() >= self.next.get(key, 0)
                    or self.health.get(key) != identity
                ):
                    self.scan(key, identity, force, key == accept, cancel)
                    self.health[key] = identity
                    self.next[key] = time.monotonic() + self.interval
                self.status[key] = "Healthy"
            except (Problem, OSError, UnicodeError) as exc:
                self.health.pop(key, None)
                self.status[key] = (
                    str(exc)
                    if isinstance(exc, Problem)
                    else "Unavailable • " + type(exc).__name__
                )

    def scan(self, key, identity, force, accept, cancel):
        started = time.monotonic()
        src = self.enabled[key]
        root = Path(src["root"])
        db = self.db
        old = db.execute(
            "SELECT generation,counts FROM archive_scans WHERE source=?", (key,)
        ).fetchone()
        generation = 1 if not old else old[0] + 1
        counts = {}
        issues = []
        db.execute("DROP TABLE IF EXISTS temp.scanning")
        db.execute("CREATE TEMP TABLE scanning AS SELECT * FROM archive_files WHERE 0")
        batch = []

        def flush():
            with db:
                db.executemany(
                    "INSERT INTO scanning VALUES(?,?,?,?,?,?,?,?,?,?)", batch
                )
            batch.clear()

        for item in root.iterdir():
            if item.name not in src["folders"] and item.name != src.get("marker"):
                issues.append(
                    [item.name, "Symlink" if item.is_symlink() else "Unmapped"]
                )
        for folder, system in src["folders"].items():
            counts.setdefault(system, 0)
            for path in (root / folder).iterdir():
                require(not cancel(), "Scan canceled")
                relative = str(path.relative_to(root))
                st = path.lstat()
                if (
                    not stat.S_ISREG(st.st_mode)
                    or path.suffix.lower() not in SUFFIXES
                    or not safe_name(path.name)
                ):
                    issues.append([relative, "Symlink, unsafe name or not a ZIP or 7z"])
                    continue
                counts[system] += 1
                limits = {
                    k: v
                    for k, v in self.limits.items()
                    if k != "disc" or system in DISCS
                }
                tag = stamp(st) + ":v2:" + json.dumps(limits, sort_keys=True)
                previous = db.execute(
                    "SELECT stamp,fingerprint,metadata,digest,dat,system FROM archive_files WHERE source=? AND path=?",
                    (key, relative),
                ).fetchone()
                if (
                    not force
                    and previous
                    and previous[0] == tag
                    and previous[5] == system
                ):
                    _, fp, metadata, digest, dat, _ = previous
                    info = json.loads(metadata)
                else:
                    info = dict(
                        parse_title(path.stem),
                        system=system,
                        archiveSize=st.st_size,
                        mtime=st.st_mtime_ns,
                        issue="",
                    )
                    try:
                        with opened(root, relative) as stream:
                            inspect_archive(stream, system, self.limits, info)
                            require(
                                stamp(os.fstat(stream.fileno())) == stamp(st),
                                "Changed during scan",
                            )
                    except Problem as exc:
                        if str(exc) == "Changed during scan":
                            raise
                        info["issue"] = str(exc)
                    except (
                        zipfile.BadZipFile,
                        NotImplementedError,
                        ValueError,
                        EOFError,
                    ):
                        info["issue"] = "Corrupt archive"
                    fp = fingerprint(key, relative, info)
                    metadata = json.dumps(info)
                    digest, dat = (
                        previous[3:5]
                        if previous and previous[1] == fp
                        else (None, None)
                    )
                if info["issue"]:
                    issues.append([relative, info["issue"]])
                batch.append(
                    (
                        key,
                        relative,
                        system,
                        info["title"],
                        tag,
                        fp,
                        generation,
                        metadata,
                        digest,
                        dat,
                    )
                )
                if len(batch) >= 256:
                    flush()
        flush()
        require(
            not cancel() and self.probe(key) == identity,
            "Scan interrupted or mount changed",
        )
        require(sum(counts.values()), "Empty mount • inventory retained")
        if old and not accept:
            for system, total in json.loads(old[1]).items():
                require(
                    counts.get(system, 0) >= total * 0.75,
                    "Large drop • check mount before accepting",
                )
        with db:
            db.execute("DELETE FROM archive_files WHERE source=?", (key,))
            db.execute("INSERT INTO archive_files SELECT * FROM scanning")
            db.execute(
                "INSERT OR REPLACE INTO archive_scans VALUES(?,?,?,?,?,?)",
                (
                    key,
                    generation,
                    int(time.time()),
                    json.dumps(counts),
                    json.dumps(issues),
                    time.monotonic() - started,
                ),
            )
            db.execute("DROP TABLE scanning")
        if any(reason != "Unmapped" for _, reason in issues):
            self.blocked.add(key)
        else:
            self.blocked.discard(key)

    def report(self):
        result = []
        for key, source in self.sources.items():
            row = self.db.execute(
                "SELECT success,counts,issues,elapsed FROM archive_scans WHERE source=?",
                (key,),
            ).fetchone()
            issues = json.loads(row[2]) if row else []
            result.append(
                dict(
                    id=key,
                    status=self.status.get(
                        key, "Disabled" if key not in self.enabled else "Unscanned"
                    ),
                    last=row[0] if row else None,
                    counts=json.loads(row[1]) if row else {},
                    issues=issues[:50],
                    totalIssues=len(issues),
                    seconds=round(row[3], 3) if row else None,
                    dryRun=source.get("dryRun") is not False,
                )
            )
        return result
