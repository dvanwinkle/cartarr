"""All fixtures are generated locally. No real archive or service is accessed."""

import concurrent.futures
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from app import Controller
from dats import Catalog
from local import Archives
from services import Problem
from worker import Ledger, Worker


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "roms"
        self.stage = self.base / "delivery" / "staging"
        self.inbox = self.stage.parent / "inbox"
        self.db = self.base / "state" / "test.sqlite"
        for d in (
            self.root / "GB",
            self.root / "Advance",
            self.stage,
            self.inbox,
            self.db.parent,
        ):
            d.mkdir(parents=True)
        self.src = dict(
            id="games",
            root=str(self.root),
            folders={"GB": "gb", "Advance": "gba"},
            dryRun=False,
        )
        self.config = dict(
            sources=[self.src],
            staging=str(self.stage),
            inbox=str(self.inbox),
            allowWants=[7],
        )
        self.store = Ledger(self.db)
        self.addCleanup(self.store.db.close)
        self.local = self.build()
        self.inv = self.local.inventory
        self.want = dict(id=7, name="Moon", systems=["Game Boy"], state="waiting")
        self.rh = Mock()
        self.rh.systems.return_value = [
            dict(name="Game Boy", folder="gb"),
            dict(name="Game Boy Advance", folder="gba"),
        ]
        self.rh.wants.return_value = [self.want]
        self.rh.inbox.return_value = dict(items=[], writable=True)
        self.index = Mock()
        self.index.search.return_value = []

    def build(self):
        return Archives(self.store.db, self.config, self.db, Catalog())

    def add(
        self,
        title="Moon (USA)",
        folder="GB",
        member=None,
        data=b"synthetic bytes",
        extra=None,
    ):
        path = self.root / folder / (title + ".zip")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(member or title + (".gb" if folder == "GB" else ".gba"), data)
            z.writestr("readme.txt", "synthetic")
            if extra:
                z.writestr(extra, b"extra")
        return path

    def tick(self, mode="preview"):
        self.local.inventory.refresh()
        Worker(
            self.store,
            self.rh,
            self.index,
            None,
            dict(MODE=mode, archives=self.local, approved={}),
        ).tick()
        return self.store.all()[7]

    def test_feature_tags(self):
        plain = "Moon (USA, Europe) (SGB Enhanced) (GB Compatible)"
        self.add(plain)
        self.add("Moon (USA) (Beta) (SGB Enhanced, GB Compatible)")
        self.add("Moon (USA) (GB Compatible) (Aftermarket)")
        job = self.tick()
        self.assertEqual(job["local"]["pick"]["path"], f"GB/{plain}.zip")
        reasons = [c["reason"] for c in job["local"]["choices"] if not c["eligible"]]
        self.assertEqual(len(reasons), 2)
        self.assertTrue(any("Beta" in r for r in reasons))
        # Stored scan data and fingerprints stay as they were.
        self.assertIn("GB Compatible", job["local"]["pick"]["variant"])
        self.tick("folder")
        self.assertEqual(len(list(self.inbox.glob("*.gb"))), 1)

    def test_rank_and_platform(self):
        for title in (
            "Moon (USA) (Beta)",
            "Moon (USA)",
            "Moon (Europe) (En)",
            "Moon (USA) (En) (Rev 1)",
            "Moon (USA) (En) (Rev 2)",
            "Moon (USA) (Fr)",
            "Moon II (USA)",
        ):
            self.add(title)
        self.add(folder="Advance")
        job = self.tick()
        self.assertEqual(job["local"]["pick"]["path"], "GB/Moon (USA) (En) (Rev 2).zip")
        self.assertEqual(len(job["local"]["choices"]), 6)
        self.want.update(systems=["Game Boy", "Game Boy Advance"])
        job = self.tick("folder")
        self.assertIn("Ambiguous", job["note"])
        self.assertFalse(list(self.inbox.iterdir()))
        self.local.choice(job, "choose", job["local"]["choices"][0]["fingerprint"])
        self.assertIn("Would import", self.tick()["note"])
        self.local.choice(job, "skip", None)
        self.assertIn("Skipped", self.tick()["note"])
        self.local.choice(job, "forget", None)
        self.want.update(systems=["Arcade"])
        self.assertIn("Unsupported", self.tick()["note"])
        self.index.search.assert_not_called()

    def test_tie_migration_and_changed_selection(self):
        self.add()
        self.add("Moon! (USA)")
        job = self.tick("folder")
        self.assertIn("tied", job["note"])
        choice = job["local"]["choices"][0]
        self.local.choice(job, "remember", choice["fingerprint"])
        moved = self.base / "nas"
        shutil.copytree(self.root, moved)
        self.src["root"] = str(moved)
        self.local = self.build()
        with patch("inventory.inspect_archive", side_effect=AssertionError):
            self.assertEqual(self.tick()["local"]["pick"], choice)
        self.root = moved
        self.add(Path(choice["path"]).stem, data=b"different")
        self.local.inventory.refresh(True)
        self.assertIn("changed", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))

    def test_scan_failure_and_remount(self):
        one = self.add()
        self.add("Moon II (USA)")
        self.tick()
        self.root.rename(self.base / "away")
        self.assertIn("Unavailable", self.tick("folder")["note"])
        self.root.mkdir()
        for name in ("GB", "Advance"):
            (self.root / name).mkdir()
        self.assertIn("Unavailable", self.tick()["note"])
        shutil.rmtree(self.root)
        (self.base / "away").rename(self.root)
        self.inv.refresh(force=True, cancel=lambda: True)
        self.assertIn("canceled", self.inv.status["games"])
        with patch("inventory.inspect_archive", side_effect=PermissionError):
            self.inv.refresh(force=True)
        self.assertFalse(self.inv.health)
        self.assertIn("Would import", self.tick()["note"])
        one.unlink()
        self.inv.refresh(force=True)
        self.assertIn("Large drop", self.inv.status["games"])
        self.assertEqual(self.inv.report()[0]["counts"]["gb"], 2)
        self.inv.refresh(accept="games")
        self.assertEqual(self.inv.report()[0]["counts"]["gb"], 1)

    def test_guard_roots(self):
        self.config["sources"].append(dict(self.src, id="duplicate"))
        with self.assertRaises(Problem):
            self.build()
        self.config["sources"].pop()
        self.src.update(root=str(self.base))
        with self.assertRaises(Problem):
            self.build()

    def test_unsafe_files(self):
        self.add("Moon (USA)", extra="../escape")
        self.add("Moon (EU)", extra="nested.zip")
        self.add("Moon (World)", extra="other.gb")
        self.add("Moon (Europe)", extra="extra.exe")
        (self.root / "GB" / "Link.zip").symlink_to(self.root / "GB" / "Moon (USA).zip")
        (self.root / "GB" / "Corrupt.zip").write_bytes(b"not a zip")
        self.add("Moon (Japan)", data=b"x" * 5000)
        self.inv.limits["bytes"] = 4000
        self.assertIn("Needs review", self.tick("folder")["note"])
        self.assertEqual(self.inv.report()[0]["totalIssues"], 7)
        self.assertFalse(list(self.inbox.iterdir()))

    def test_crc(self):
        path = self.add()
        path.write_bytes(path.read_bytes().replace(b"synthetic", b"tampered!", 1))
        before = path.read_bytes()
        self.assertIn("Needs review", self.tick("folder")["note"])
        self.assertEqual(before, path.read_bytes())
        self.assertFalse(list(self.inbox.iterdir()))
        self.assertFalse(list(self.stage.iterdir()))

    def test_space(self):
        self.add()
        self.inv.limits["reserve"] = 2**63
        self.assertIn("Insufficient", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))

    def test_publish_and_restart(self):
        path = self.add()
        old = path.read_bytes()
        self.rh.inbox.return_value["items"] = [dict(id=1, name="unrelated")]
        job = self.tick("folder")
        self.assertIn("pending", job["note"])
        file = self.inbox / job["filename"]
        self.assertEqual(file.read_bytes(), b"synthetic bytes")
        self.assertEqual(path.read_bytes(), old)
        file.unlink()
        self.local = self.build()
        self.assertIn("pending", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))
        item = dict(id=1, name=file.name, state="filed", size=15, system="gb")
        self.rh.inbox.return_value["items"] = [item]
        self.assertIn("pending", self.tick("folder")["note"])
        item.update(id=2)
        for status, expected in [
            ("ready", "Processing"),
            ("held", "Needs review"),
            ("ignored", "Failed"),
            ("duplicate", "Duplicate"),
            ("filed", "Filed"),
        ]:
            item["state"] = status
            self.assertIn(expected, self.tick("folder")["note"])
        self.rh.check.assert_called_once()
        self.want["state"] = "arrived"
        self.assertIn("Confirmed", self.tick("folder")["note"])
        self.rh.wants.return_value = []
        self.tick()
        self.rh.wants.return_value = [self.want]
        self.want["state"] = "waiting"
        self.assertEqual(self.tick()["generation"], 2)

    def test_upload_conflict(self):
        self.add()
        self.rh.upload.side_effect = Problem("HTTP 409")
        self.assertIn("uncertain", self.tick("upload")["note"])
        self.tick("folder")
        self.rh.upload.assert_called_once()
        self.rh.check.assert_not_called()
        self.assertFalse(list(self.inbox.iterdir()))

    def test_timeout(self):
        self.add()
        self.rh.upload.side_effect = TimeoutError
        self.assertIn("uncertain", self.tick("upload")["note"])
        self.local = self.build()
        self.tick("upload")
        self.rh.upload.assert_called_once()
        self.index.search.assert_not_called()

    def test_canceled(self):
        self.add()
        self.rh.wants.side_effect = [[self.want], []]
        self.assertIn("canceled", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))
        self.rh.check.assert_not_called()

    def test_dry_run_and_fallback(self):
        self.add("Moon II (USA)")
        self.local.fallback = True
        self.src.pop("dryRun")
        self.assertIn("Missing", self.tick("folder")["note"])
        self.src["dryRun"] = False
        self.tick()
        self.index.search.assert_not_called()
        self.tick("folder")
        self.index.search.assert_called_once_with("Moon")
        self.rh.check.assert_not_called()
        self.rh.upload.assert_not_called()

    def test_claim_race(self):
        self.add()
        self.tick()
        barrier = threading.Barrier(2)

        def run(_):
            store = Ledger(self.db)
            try:
                local = Archives(store.db, self.config, self.db, Catalog())
                local.inventory.health = self.inv.health.copy()
                local.prepare(self.rh)
                job = store.all()[7]
                barrier.wait(timeout=5)
                return local.step(self.rh, job, "upload")
            finally:
                store.db.close()

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(run, range(2)))
        self.rh.upload.assert_called_once()

    def test_local_controller_upgrade(self):
        self.add()
        config = self.base / "sources.json"
        config.write_text(json.dumps(self.config))
        with (
            patch.dict(
                os.environ,
                {
                    "ARCHIVE_CONFIG": str(config),
                    "RH_URL": "https://example.org",
                    "RH_TOKEN": "synthetic",
                },
                clear=True,
            ),
            patch("app.Harbor", return_value=self.rh),
        ):
            controller = Controller(self.store)
            controller.poll()
            controller.view()
            self.assertEqual(controller.status, "Synced")
            self.assertEqual(controller.snapshot["archives"][0]["counts"]["gb"], 1)
            self.assertIn("Would import", self.store.all()[7]["note"])
            controller.save("config", {"POLL_SECONDS": "177"})
            job = self.store.all()[7]
            job.update(phase="tracking", rule={"btih": "saved"})
            self.store.save(job, "old")
            controller = Controller(self.store)
            controller.poll()
            self.assertEqual(controller.cfg["POLL_SECONDS"], "177")
            self.assertEqual(self.store.all()[7]["phase"], "tracking")
            self.rh.upload.assert_not_called()

    def test_cancel_transfer_retries_locally(self):
        self.add()
        config = self.base / "sources.json"
        config.write_text(json.dumps(self.config))
        env = {
            "ARCHIVE_CONFIG": str(config),
            "ENABLE_LIVE": "true",
            "MODE": "folder",
            "RH_URL": "https://example.org",
            "RH_TOKEN": "synthetic",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("app.Harbor", return_value=self.rh),
        ):
            controller = Controller(self.store)
            cancel = dict(action="cancelTransfer", id=7)
            for phase in ("publishing", "delivered", "local", "search"):
                self.store.save(dict(self.want, phase=phase, filename="x"), "old")
                with self.assertRaises(Problem):
                    controller.action(cancel)
                self.assertEqual(self.store.all()[7]["phase"], phase)
            self.assertFalse(list(self.inbox.iterdir()))
            self.store.save(
                dict(
                    self.want,
                    phase="tracking",
                    paused=True,
                    progress=1,
                    provider="stalledDL",
                    rule={"btih": "a" * 40},
                ),
                "old",
            )
            self.assertIn("pending", controller.action(cancel))
            job = self.store.all()[7]
            self.assertEqual(job["phase"], "local")
            self.assertEqual(job["blocked"], ["a" * 40])
            self.assertFalse(job["paused"])
            self.assertNotIn("progress", job)
            self.assertEqual(
                (self.inbox / job["filename"]).read_bytes(), b"synthetic bytes"
            )

    def test_catalog_speed(self):
        count = int(os.getenv("CARTARR_BENCH_COUNT", "300"))
        for n in range(count):
            self.add(f"Moon {n} (USA)")
        self.add()
        self.tick()
        start = time.perf_counter()
        with patch("inventory.inspect_archive", side_effect=AssertionError):
            for _ in range(100):
                self.local.evaluate(self.want)
            elapsed = (time.perf_counter() - start) * 10
            self.tick()
        print(
            f"{count + 1} ZIPs, scan {self.inv.report()[0]['seconds']}s, mean lookup {elapsed:.3f}ms"
        )
        self.rh.check.assert_not_called()
        self.rh.upload.assert_not_called()
        self.index.search.assert_not_called()

    def test_expansion_and_special_files(self):
        for kind in ("link", "deflate", "nested", "encrypted"):
            path = self.root / "GB" / f"Moon (USA) ({kind}).zip"
            with zipfile.ZipFile(path, "w") as z:
                if kind == "link":
                    member = zipfile.ZipInfo("Moon.gb")
                    member.external_attr = 0o120777 << 16
                    z.writestr(member, "/outside")
                elif kind == "deflate":
                    z.writestr(
                        "Moon.gb", b"x" * 200000, compress_type=zipfile.ZIP_DEFLATED
                    )
                elif kind == "nested":
                    z.writestr("/Moon.gb", b"test")
                else:
                    z.writestr("Moon.gb", b"test")
            if kind == "encrypted":
                data = bytearray(path.read_bytes())
                data[data.index(b"PK\x01\x02") + 8] |= 1
                path.write_bytes(data)
        self.tick("folder")
        reasons = {reason for _, reason in self.inv.report()[0]["issues"]}
        self.assertEqual(
            reasons,
            {
                "Special member",
                "Size or expansion limit",
                "Unsafe member path",
                "Encrypted member",
            },
        )
        self.assertFalse(list(self.inbox.iterdir()))

    def test_no_overwrite(self):
        self.add()
        existing = self.inbox / "Moon (USA) (7-1111111111111111).gb"
        existing.write_bytes(b"existing")
        with patch("local.uuid.uuid4", return_value=Mock(hex="1" * 32)):
            self.assertIn("uncertain", self.tick("folder")["note"])
        self.assertEqual(existing.read_bytes(), b"existing")
        self.tick("upload")
        self.rh.upload.assert_not_called()

    def test_already_arrived(self):
        self.add()
        self.want.update(state="arrived")
        self.assertIn("Confirmed", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))

    def test_missing_system_and_explicit_alias(self):
        self.add()
        self.rh.systems.side_effect = Problem("No mapping endpoint")
        self.assertIn("Unsupported", self.tick()["note"])
        self.local.aliases = {"Game Boy": "gb"}
        self.assertIn("Would import", self.tick()["note"])

    def test_changed_before_publication(self):
        path = self.add()

        def baseline():
            path.write_bytes(b"replaced")
            return dict(items=[], writable=True)

        self.rh.inbox.side_effect = baseline
        job = self.tick("folder")
        self.assertIn("changed", job["note"])
        self.assertFalse(list(self.inbox.iterdir()))
        self.local.retry(job)
        self.assertTrue(job["paused"])

    def test_dry_run_matches_no_writes(self):
        self.add()
        self.src.pop("dryRun")
        self.assertIn("Would import", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))
        self.rh.check.assert_not_called()
        self.rh.upload.assert_not_called()
        self.index.search.assert_not_called()

    def test_duplicate_sources_and_priority(self):
        self.add()
        other = self.base / "copy"
        shutil.copytree(self.root, other)
        self.config["sources"].append(
            dict(self.src, id="other", root=str(other), priority=-1)
        )
        self.local = self.build()
        self.assertEqual(self.tick()["local"]["pick"]["source"], "other")
        other.rename(self.base / "offline")
        self.assertIn("Unavailable", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))

    def test_crash_after_publication_before_success_record(self):
        self.add()
        self.tick()
        original = self.local.record

        def crash(job, receipt, phase):
            if phase == "published":
                raise SystemExit("simulated power loss")
            original(job, receipt, phase)

        with patch.object(self.local, "record", side_effect=crash):
            with self.assertRaises(SystemExit):
                self.tick("folder")
        files = list(self.inbox.iterdir())
        self.assertEqual(len(files), 1)
        files[0].unlink()
        self.store.db.close()
        self.store = Ledger(self.db)
        self.addCleanup(self.store.db.close)
        self.local = self.build()
        for mode in ("folder", "upload"):
            self.assertIn("uncertain", self.tick(mode)["note"])
        self.assertFalse(list(self.inbox.iterdir()))
        self.rh.upload.assert_not_called()
        self.index.search.assert_not_called()

    def test_changed_marker_and_wrong_console(self):
        self.add()
        marker = self.root / ".cartarr-source"
        marker.write_text("games")
        self.src["marker"] = marker.name
        self.assertIn("Would import", self.tick()["note"])
        marker.write_text("different")
        self.assertIn("Unavailable", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))
        marker.write_text("games")
        self.want["systems"] = ["Game Boy Advance"]
        self.assertIn("Missing", self.tick("folder")["note"])
        self.assertFalse(list(self.inbox.iterdir()))

    def test_configuration_removed_cannot_fall_through(self):
        config = self.base / "archives.json"
        config.write_text(json.dumps(self.config))
        with patch.dict(os.environ, {"ARCHIVE_CONFIG": str(config)}, clear=True):
            Controller(self.store)
            del os.environ["ARCHIVE_CONFIG"]
            controller = Controller(self.store)
            self.assertEqual(controller.cfg["MODE"], "preview")
            self.assertFalse(controller.archives.fallback)
            self.assertEqual(
                controller.archives.evaluate(self.want)["status"], "Unavailable"
            )

    def test_game_gear_preview(self):
        folder = "Sega - Game Gear"
        (self.root / folder).mkdir()
        self.src["folders"][folder] = "gamegear"
        self.src["dryRun"] = True
        self.rh.systems.return_value = [{"name": "Game Gear", "folder": "gamegear"}]
        self.want["systems"] = ["Game Gear"]
        self.add(folder=folder, member="Moon (USA).gg")
        self.add("Moon (World)", folder=folder, member="Moon (World).gb")
        job = self.tick("folder")
        self.assertEqual(job["local"]["pick"]["member"], "Moon (USA).gg")
        self.assertEqual(self.inv.report()[0]["totalIssues"], 1)
        self.rh.upload.assert_not_called()
        self.assertFalse(list(self.inbox.iterdir()))

    def test_multi_region(self):
        self.add("Moon (USA, Europe, Brazil)")
        self.add("Moon (World)")
        self.add("Moon (USA, Europe) (Beta)")
        self.add("Moon (USA, Mars)")
        self.add("Moon (Japan) (En)")
        job = self.tick()
        self.assertEqual(job["local"]["pick"]["region"], "USA, Europe, Brazil")
        self.assertEqual(job["local"]["pick"]["languages"], [])
        self.assertEqual(sum(c["eligible"] for c in job["local"]["choices"]), 2)
        self.add("Moon (USA)")
        self.inv.refresh(force=True)
        self.assertIn("tied", self.tick()["note"])

    def test_genesis_rom_and_readme(self):
        self.src["folders"]["GB"] = "genesis"
        self.rh.systems.return_value = [dict(name="Sega Genesis", folder="megadrive")]
        self.want["systems"] = ["Sega Genesis"]
        self.add(member="Moon (USA).md", extra="README.md")
        self.add("Moon (World)", member="README.md")
        job = self.tick()
        self.assertEqual(job["local"]["pick"]["member"], "Moon (USA).md")
        self.assertEqual(self.inv.report()[0]["totalIssues"], 1)

    def test_automatic_inbox(self):
        self.add()
        self.config.update(automaticInbox=True)
        self.local = self.build()
        self.tick()
        self.assertFalse(list(self.inbox.iterdir()))
        job = self.tick("folder")
        self.assertTrue((self.inbox / job["filename"]).is_file(), job["note"])
        self.assertFalse(list((self.inbox / ".cartarr-staging").iterdir()))
        self.rh.check.assert_not_called()
        self.rh.upload.assert_not_called()

    def test_automatic_inbox_rejects_symlink(self):
        self.add()
        self.config.update(automaticInbox=True)
        (self.inbox / ".cartarr-staging").symlink_to(self.stage)
        self.local = self.build()
        self.assertIn("Needs review", self.tick("folder")["note"])
        self.assertFalse(list(self.stage.iterdir()))
