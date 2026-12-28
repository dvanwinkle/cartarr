"""7z and disc fixtures are generated locally. No real game is used."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import packed
import test_archives
from services import Harbor, Problem

SEVEN = shutil.which("7zz") or shutil.which("7z")
CHDMAN = shutil.which("chdman")
SECTOR = 2352
HEADER = b"\0" + b"\xff" * 10 + b"\0" + b"\0\2\0\2"
CUE = 'FILE "{}" BINARY\r\n  TRACK 01 MODE2/2352\r\n    INDEX 01 00:00:00\r\n'
# Stands in for chdman: checks its arguments, then joins the tracks of the cue.
FAKE = f"""#!{sys.executable}
import pathlib, re, sys
assert sys.argv[1:3] == ["createcd", "-i"] and sys.argv[4] == "-o"
cue = pathlib.Path(sys.argv[3])
names = re.findall('FILE "(.+)" BINARY', cue.read_text())
pathlib.Path(sys.argv[5]).write_bytes(
    b"CHD" + b"".join((cue.parent / n).read_bytes() for n in names))
"""


class DiscTest(unittest.TestCase):
    build = test_archives.ArchiveTest.build
    tick = test_archives.ArchiveTest.tick

    def setUp(self):
        test_archives.ArchiveTest.setUp(self)
        (self.root / "Discs").mkdir()
        self.src["folders"]["Discs"] = "psx"
        self.local = self.build()
        self.inv = self.local.inventory
        self.want.update(systems=["PlayStation"])
        self.rh.systems.return_value.append(dict(name="PlayStation", folder="psx"))
        self.rh.inbox.return_value["folders"] = ["gb", "psx"]
        # Random contents, so the archive stays below the expansion limit.
        self.data = b"".join(
            HEADER + os.urandom(SECTOR - len(HEADER)) for _ in range(400)
        )

    def fake(self):
        folder = self.base / "bin"
        folder.mkdir()
        (folder / "chdman").write_text(FAKE)
        (folder / "chdman").chmod(0o755)
        path = str(folder) + os.pathsep + os.environ["PATH"]
        patcher = patch.dict(os.environ, PATH=path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def files(self, title="Moon (USA)", **extra):
        return {
            title + ".bin": self.data,
            "readme.html": b"notes",
            title + ".cue": CUE.format(title + ".bin").encode(),
            **extra,
        }

    def zip(self, files, title="Moon (USA)"):
        path = self.root / "Discs" / (title + ".zip")
        with zipfile.ZipFile(path, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        return path

    def seven(self, files, title="Moon (USA)", folder="Discs", *options):
        path = self.root / folder / (title + ".7z")
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in files.items():
                (Path(tmp) / name).write_bytes(data)
            subprocess.run(
                [SEVEN, "a", *options, "--", path, *files],
                cwd=tmp,
                check=True,
                stdout=subprocess.DEVNULL,
            )
        return path

    def test_convert_and_choose_system(self):
        self.fake()
        path = self.zip(self.files())
        before = path.read_bytes()
        self.assertIn("Would import", self.tick()["note"])
        job = self.tick("folder")
        self.assertIn("pending", job["note"])
        file = self.inbox / job["filename"]
        self.assertEqual(file.suffix, ".chd")
        self.assertEqual(file.read_bytes(), b"CHD" + self.data)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(list(self.stage.iterdir()))
        item = dict(id=2, name=file.name, size=file.stat().st_size)
        item.update(state="held", system="", detail="Choose which system")
        self.rh.inbox.return_value["items"] = [item]
        self.tick()
        self.rh.assign.assert_not_called()  # preview never writes
        self.rh.assign.side_effect = Problem("Harbor HTTP 403")
        note = self.tick("folder")["note"]
        self.assertIn("Choose PlayStation", note)
        self.assertIn("403", note)
        self.rh.assign.side_effect = None
        self.rh.inbox.return_value["folders"] = ["gb", "ps"]
        self.assertIn("Processing", self.tick("folder")["note"])
        self.rh.assign.assert_called_with(2, "ps")
        item.update(system="ps", detail="Different file")
        self.rh.assign.reset_mock()
        self.assertIn("Different file", self.tick("folder")["note"])
        self.rh.assign.assert_not_called()

    def test_tracks(self):
        self.fake()
        files = {f"Moon (Track {n:02}).bin": bytes([n]) * SECTOR for n in range(1, 31)}
        cue = "".join(CUE.format(name) for name in reversed(files))
        self.zip({**files, "Moon.cue": cue.encode()})
        job = self.tick("folder")
        self.assertEqual(
            (self.inbox / job["filename"]).read_bytes(),
            b"CHD" + b"".join(reversed(files.values())),
        )

    def test_refused_discs(self):
        self.fake()
        cue = self.files()["Moon (USA).cue"]
        for files, reason in [
            ({"Moon (USA).cue": cue}, "Expected one cue"),
            ({"Moon (USA).bin": b"x"}, "Expected one cue"),
            (self.files(**{"other.cue": cue}), "Expected one cue"),
            (self.files(**{"setup.exe": b"x"}), "Unexpected payload"),
            (self.files("Moon (USA) (Disc 1)"), "Multi-disc"),
        ]:
            with self.subTest(reason):
                self.zip(files)
                self.inv.refresh(force=True)
                self.assertIn(reason, str(self.inv.report()[0]["issues"]))
        self.zip(self.files())
        self.inv.limits["disc"] = 1000
        self.inv.refresh(force=True)
        self.assertIn("Size", str(self.inv.report()[0]["issues"]))
        self.inv.limits["disc"] = 1 << 30
        self.zip(self.files(**{"extra.bin": b"x"}))
        self.inv.refresh(force=True)
        self.assertIn("does not match", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()) + list(self.stage.iterdir()))

    def test_missing_tools(self):
        self.zip(self.files())
        (self.root / "GB" / "Moon (USA).7z").write_bytes(packed.MAGIC)
        with patch("packed.shutil.which", return_value=None):
            self.assertIn("CHD support", self.tick("folder")["note"])
        self.assertIn("7z support", str(self.inv.report()[0]["issues"]))
        self.assertFalse(list(self.inbox.iterdir()) + list(self.stage.iterdir()))

    def test_cue(self):
        cue = CUE.format("Pokémon.BIN")
        for raw in (cue.encode(), cue.encode("utf-8-sig"), cue.encode("cp1252")):
            text = packed.retarget(raw, {"pokémon.bin": "track01.bin"})
            self.assertIn('FILE "track01.bin" BINARY', text)
            self.assertIn("INDEX 01 00:00:00", text)
        for bad in ("../x.bin", "/etc/passwd", "other.bin"):
            with self.assertRaises(Problem):
                packed.retarget(CUE.format(bad).encode(), {"x.bin": "track01.bin"})
        with self.assertRaises(Problem):
            packed.retarget(
                cue.replace("BINARY", "WAVE").encode(), {"Pokémon.BIN": "t"}
            )

    def test_assign_request(self):
        rh = Harbor("https://games.example.org", "synthetic")
        with patch.object(rh, "call") as call:
            rh.assign(4, "psx")
        call.assert_called_once_with(
            "/api/v1/inbox/4",
            b'{"action": "add", "system": "psx"}',
            "application/json",
        )

    @unittest.skipUnless(SEVEN, "7-Zip is not installed")
    def test_7z(self):
        self.fake()
        files = self.files("Pokémon & [Moon] (USA)")
        path = self.seven(files, "Pokémon & [Moon] (USA)")
        with path.open("rb") as stream:
            listed = packed.members(stream)
            self.assertEqual(
                {m.name: m.size for m in listed}, {k: len(v) for k, v in files.items()}
            )
        path.unlink()
        path = self.seven(self.files())
        job = self.tick("folder")
        self.assertEqual(
            (self.inbox / job["filename"]).read_bytes(), b"CHD" + self.data
        )
        path.write_bytes(path.read_bytes()[:-20])
        self.inv.refresh(force=True)
        self.assertIn("Corrupt", str(self.inv.report()[0]["issues"]))
        for options in (["-psecret"], ["-psecret", "-mhe=on"]):
            path.unlink()
            self.seven(self.files(), "Moon (USA)", "Discs", *options)
            self.inv.refresh(force=True)
            self.assertIn("ncrypted", str(self.inv.report()[0]["issues"]))

    @unittest.skipUnless(SEVEN, "7-Zip is not installed")
    def test_7z_cartridge(self):
        self.want.update(systems=["Game Boy"])
        files = {"a.txt": b"notes", "Moon (USA).gb": b"synthetic bytes", "z.txt": b"z"}
        path = self.seven(files, "Moon (USA)", "GB", "-mx=0")
        good = path.read_bytes()
        path.write_bytes(good.replace(b"synthetic", b"tampered!"))
        self.assertIn("CRC mismatch", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()) + list(self.stage.iterdir()))
        path.write_bytes(good)
        self.inv.refresh(force=True)
        self.local.retry(job := self.store.all()[7])
        job["paused"] = False
        self.store.save(job, "retry")
        job = self.tick("folder")
        self.assertEqual(
            (self.inbox / job["filename"]).read_bytes(), b"synthetic bytes"
        )

    @unittest.skipUnless(SEVEN and CHDMAN, "7-Zip or chdman is not installed")
    def test_real_chd(self):
        self.seven(self.files())
        job = self.tick("folder")
        file = self.inbox / job["filename"]
        self.assertEqual(file.read_bytes()[:8], b"MComprHD")
        out = self.base / "out.bin"
        subprocess.run(
            [CHDMAN, "extractcd", "-i", file, "-o", self.base / "out.cue", "-ob", out],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.assertEqual(out.read_bytes(), self.data)


if __name__ == "__main__":
    unittest.main()
