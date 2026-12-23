"""Read trusted local Logiqx DAT files. Never fetch external DTDs."""

import os
import re
import unicodedata
from pathlib import Path
from xml.etree import ElementTree as ET

from worker import FORMATS

SYSTEMS = {
    "Nintendo - Nintendo Entertainment System": "NES",
    "Nintendo - Super Nintendo Entertainment System": "SNES",
    "Nintendo - Nintendo 64": "N64",
    "Nintendo - Game Boy": "Game Boy",
    "Nintendo - Game Boy Color": "Game Boy Color",
    "Nintendo - Game Boy Advance": "Game Boy Advance",
    "Nintendo - Nintendo DS": "Nintendo DS",
    "Sega - Mega Drive - Genesis": "Sega Genesis",
    "Sega - Game Gear": "Game Gear",
    "Sega - Master System - Mark III": "Sega Master System",
    "NEC - PC Engine - TurboGrafx-16": "PC Engine",
}
SHORT = {k.lower(): v for k, v in FORMATS.items()}
SHORT.update({ext[1:]: v for v in FORMATS.values() for ext in v})


def title(value):
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r"^(.+?), (the|an|a)(?= - |$)", r"\2 \1", value)
    return " ".join(re.findall(r"\w+", value.replace("’", "").replace("'", "")))


def parse(path):
    records = {}
    formats = SHORT.get(path.stem.lower())
    variant = ""
    with path.open("rb") as stream:
        for _, node in ET.iterparse(stream):
            if node.tag == "header":
                header = (node.findtext("name") or "").strip()
                if header:
                    name, _, variant = header.partition(" (")
                    variant = variant.rstrip(")")
                    formats = FORMATS.get(SYSTEMS.get(name), SHORT.get(name.lower()))
                if not formats:
                    return {}
            elif node.tag in ("game", "machine"):
                if not formats:
                    return {}
                name = node.get("name", "").strip()
                key = title(re.sub(r"(?: \([^()]*\))+$", "", name))
                for rom in node.findall("rom"):
                    filename = rom.get("name", "")
                    sha = rom.get("sha256", "").lower()
                    if (
                        not key
                        or not filename.lower().endswith(formats)
                        or rom.get("status", "good").lower()
                        not in ("good", "verified", "")
                        or not re.fullmatch("[a-f0-9]{64}", sha)
                    ):
                        continue
                    label = filename + (" · " + variant if variant else "")
                    records.setdefault((formats, key), {})[sha] = label
                node.clear()
    return records


class Catalog:
    def __init__(self):
        self.root = Path(os.getenv("DATS", "/dats"))
        self.cache = {}

    def refresh(self):
        fresh = {}
        try:
            files = sorted(self.root.iterdir())
        except OSError:
            files = []
        for path in files:
            if path.suffix.lower() != ".dat":
                continue
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                stat = path.stat()
                if stat.st_size > 128 * 1024 * 1024:
                    continue
                stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
                previous, records = self.cache.get(path, (None, None))
                if stamp != previous:
                    records = parse(path)
                fresh[path] = stamp, records
            except (OSError, ET.ParseError, LookupError, ValueError):
                continue
        self.cache = fresh

    def matches(self, job, system):
        key = (FORMATS.get(system), title(job["name"]))
        found = {}
        for _, records in self.cache.values():
            found.update(records.get(key, {}))
        return [
            {"name": name, "sha256": sha}
            for sha, name in sorted(found.items(), key=lambda item: item[1])
        ]
