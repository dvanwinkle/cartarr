"""Read ZIP and 7z archives and turn CUE/BIN discs into single CHD files."""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import unicodedata
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from services import Problem

MAGIC = b"7z\xbc\xaf\x27\x1c"
SUFFIXES = (".zip", ".7z")
TRACKS = (".bin", ".img")


class Member(NamedTuple):
    name: str
    size: int
    crc: int
    packed: int
    supported: bool = True


def require(ok, reason):
    if not ok:
        raise Problem(reason)


def tool(reason, *names):
    path = next(filter(None, map(shutil.which, names)), None)
    require(path, reason)
    return path


def is_7z(stream):
    stream.seek(0)
    magic = stream.read(len(MAGIC))
    stream.seek(0)
    return magic == MAGIC


def command(stream, *args):
    """A 7-Zip call that reads the open file, so its path cannot be swapped."""
    program = tool("7z support is not installed", "7zz", "7z")
    return dict(
        args=[program, *args, "-t7z", "-sccUTF-8", "--", f"/dev/fd/{stream.fileno()}"],
        pass_fds=[stream.fileno()],
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "LC_ALL": "C.UTF-8"},
    )


def members(stream):
    """List an archive in stored order. Refuse links, folders and encryption."""
    if not is_7z(stream):
        result = []
        with zipfile.ZipFile(stream) as archive:
            for entry in archive.infolist():
                require(entry.orig_filename == entry.filename, "Unsafe member path")
                require(
                    stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                    and not entry.external_attr & 16,
                    "Special member",
                )
                require(not entry.flag_bits & 1, "Encrypted member")
                result.append(
                    Member(
                        entry.filename,
                        entry.file_size,
                        entry.CRC,
                        entry.compress_size,
                        entry.compress_type
                        in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    )
                )
        return result
    try:
        listing = subprocess.run(
            **command(stream, "l", "-slt", "-ba"), stdout=subprocess.PIPE, timeout=120
        )
    except subprocess.TimeoutExpired:
        raise Problem("7z listing timed out") from None
    require(listing.returncode == 0, "Corrupt or encrypted 7z")
    # Members of a solid archive share one packed size, so use the whole file.
    packed = os.fstat(stream.fileno()).st_size
    result = []
    for block in listing.stdout.decode("utf-8", "replace").strip().split("\n\n"):
        if not block.strip():
            continue
        row = dict(
            line.strip("\r").partition(" = ")[::2]
            for line in block.splitlines()
            if " = " in line
        )
        # Attributes are Windows flags, then a Unix mode if one was stored.
        flags, _, mode = row.get("Attributes", "").partition(" ")
        require(
            "D" not in flags
            and row.get("Folder", "-") != "+"
            and (not mode or mode.startswith("-"))
            and not row.get("Symbolic Link"),
            "Special member",
        )
        require(row.get("Encrypted", "-") != "+", "Encrypted member")
        size, crc = row.get("Size", ""), row.get("CRC", "")
        require("Path" in row and size.isdecimal(), "Corrupt or encrypted 7z")
        require(crc or size == "0", "7z member has no checksum")
        result.append(Member(row["Path"], int(size), int(crc or "0", 16), packed))
    return result


@contextmanager
def reader(stream):
    if not is_7z(stream):
        with zipfile.ZipFile(stream) as archive:
            yield lambda member: archive.open(member.name)
        return
    # 7-Zip writes every member to one pipe in listed order. This reads a solid
    # archive once and never lets it choose a path.
    process = subprocess.Popen(**command(stream, "x", "-so"), stdout=subprocess.PIPE)
    try:
        yield lambda member: process.stdout
    finally:
        process.kill()
        process.stdout.close()
        process.wait()


def unpack(stream, listed, sinks):
    """Copy the named members, check length and CRC, and return their SHA-256."""
    sequential = is_7z(stream)
    left = set(sinks)
    digest = hashlib.sha256()
    with reader(stream) as locate:
        for member in listed:
            if not left:
                break
            sink = sinks.get(member.name)
            if sink is None and not sequential:
                continue
            payload = locate(member)
            crc, remaining = 0, member.size
            while remaining:
                block = payload.read(min(1 << 18, remaining))
                require(block, "Length or CRC mismatch")
                remaining -= len(block)
                crc = zlib.crc32(block, crc)
                if sink is not None:
                    digest.update(block)
                    sink.write(block)
            require(
                crc == member.crc and (sequential or not payload.read(1)),
                "Length or CRC mismatch",
            )
            left.discard(member.name)
    require(not left, "Archive changed")
    return digest.hexdigest()


def retarget(cue, names):
    """Point a cue sheet at the extracted tracks, which must match it exactly."""

    def key(name):
        return unicodedata.normalize("NFC", name).casefold()

    try:
        text = cue.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = cue.decode("cp1252", "replace")
    left = {key(old): new for old, new in names.items()}
    lines = []
    for line in text.splitlines():
        if re.match(r"\s*FILE\b", line, re.I):
            found = re.fullmatch(
                r'\s*FILE\s+(?:"([^"]+)"|(\S+))\s+BINARY\s*', line, re.I
            )
            new = left.pop(key(found[1] or found[2]), None) if found else None
            require(new, "Cue sheet does not match its tracks")
            line = f'FILE "{new}" BINARY'
        lines.append(line)
    require(not left, "Cue sheet does not match its tracks")
    return "\n".join(lines) + "\n"


def build_chd(stream, listed, cue, tracks, folder):
    """Extract one disc into a private folder. Returns its CHD and source digest."""
    program = tool("CHD support is not installed", "chdman")
    folder = Path(folder)
    names = {
        name: f"track{n:02}{Path(name).suffix.lower()}"
        for n, name in enumerate(tracks, 1)
    }
    sheet = folder / "sheet"
    files = {}
    try:
        for name, path in {
            cue: sheet,
            **{k: folder / v for k, v in names.items()},
        }.items():
            files[name] = path.open("xb")
        digest = unpack(stream, listed, files)
    finally:
        for file in files.values():
            file.close()
    (folder / "disc.cue").write_text(retarget(sheet.read_bytes(), names))
    output = folder / "disc.chd"
    try:
        done = subprocess.run(
            [program, "createcd", "-i", folder / "disc.cue", "-o", output],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1800,
        )
    except subprocess.TimeoutExpired:
        raise Problem("Disc conversion timed out") from None
    require(
        done.returncode == 0 and output.is_file() and output.stat().st_size,
        "Disc conversion failed",
    )
    return output, digest
