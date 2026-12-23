import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import zipfile

from services import Harbor, Prowlarr, RDT, Problem, NoRedirect, btih
from worker import Worker, Ledger, cartridge

HASH = "a" * 40
ROM = b"synthetic test fixture"
RULE = dict(system="Game Boy", btih=HASH, sha256=hashlib.sha256(ROM).hexdigest())
WANT = dict(id=7, name="Moon", systems=["Game Boy"], state="waiting", extra=1)


class Flow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rules = self.root / "rules.json"
        self.rules.write_text(json.dumps({"7": RULE}))
        self.file = self.root / "Moon.gb"
        self.file.write_bytes(ROM)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.cfg = dict(
            MODE="folder",
            RULES=self.rules,
            INBOX=self.inbox,
            DOWNLOADS=self.root,
            REMOTE_ROOT="/data",
        )
        self.rh, self.index, self.rdt = Mock(), Mock(), Mock()
        self.rh.wants.return_value = [WANT.copy()]
        self.rh.inbox.return_value = dict(writable=True, items=[])
        self.index.search.return_value = [dict(hash=HASH, title="<script>", indexer=1)]
        self.rdt.lookup.return_value = None
        self.done = dict(progress=1, state="stalledUP", content_path="/data/Moon.gb")
        self.restart()

    def restart(self):
        self.ledger = Ledger(self.root / "test.sqlite")
        self.addCleanup(self.ledger.db.close)
        self.worker = Worker(self.ledger, self.rh, self.index, self.rdt, self.cfg)

    def tick(self):
        self.worker.tick()
        return self.ledger.all()[7]["note"]

    def test_restart_and_arrival(self):
        self.assertEqual(self.tick(), "Queued")
        self.restart()
        self.rdt.lookup.return_value = dict(
            self.done, progress=0.4, state="downloading"
        )
        self.assertIn("40%", self.tick())
        self.rdt.lookup.return_value = self.done
        self.assertEqual(self.tick(), "Awaiting RetroHarbor")
        dest = self.inbox / "Moon (7).gb"
        self.assertEqual(dest.read_bytes(), ROM)
        dest.unlink()
        self.tick()
        self.assertFalse(dest.exists())
        self.rh.wants.return_value[0]["state"] = "arrived"
        self.assertIn("Confirmed", self.tick())
        self.rdt.add.assert_called_once_with(HASH)

    def test_timeout(self):
        self.rdt.add.side_effect = TimeoutError
        self.tick()
        self.restart()
        self.assertIn("missing", self.tick())
        self.rdt.add.assert_called_once()
        self.rdt.lookup.return_value = self.done
        self.assertIn("Awaiting", self.tick())

    def test_upload_held_and_sent(self):
        self.cfg["MODE"] = "upload"
        self.rdt.lookup.return_value = self.done
        self.tick()
        self.rh.inbox.return_value["items"] = [
            dict(name="Moon (7).gb", state="held", detail="Review")
        ]
        self.assertIn("held", self.tick())
        self.rh.wants.return_value[0]["state"] = "sent"
        self.assertIn("Confirmed", self.tick())
        self.rh.upload.assert_called_once_with("Moon (7).gb", ROM)

    def test_upload_conflict(self):
        self.cfg["MODE"] = "upload"
        self.rdt.lookup.return_value = self.done
        self.rh.upload.side_effect = Problem("HTTP 409")
        self.assertIn("409", self.tick())
        self.tick()
        self.rh.upload.assert_called_once()

    def test_folder_conflict(self):
        path = self.inbox / "Moon (7).gb"
        path.write_bytes(b"original")
        self.rdt.lookup.return_value = self.done
        self.assertIn("FileExists", self.tick())
        self.assertEqual(path.read_bytes(), b"original")

    def test_hash(self):
        self.file.write_bytes(b"wrong")
        self.rdt.lookup.return_value = self.done
        self.assertIn("verification", self.tick())
        self.assertFalse(list(self.inbox.iterdir()))

    def test_zip(self):
        path = self.root / "payload.zip"
        for name in ("../Moon.gb", "Moon.gb"):
            with zipfile.ZipFile(path, "w") as z:
                z.writestr(name, ROM)
            if name.startswith("."):
                with self.assertRaises(Problem):
                    cartridge(self.root, "/data", "/data/payload.zip", RULE)
            else:
                self.assertEqual(
                    cartridge(self.root, "/data", "/data/payload.zip", RULE),
                    (ROM, ".gb"),
                )

    def test_console_extensions(self):
        for label, extensions in [
            ("Super Nintendo Entertainment System", ["smc", "sfc"]),
            ("Nintendo Entertainment System", ["nes"]),
            ("Nintendo 64", ["z64", "n64", "v64"]),
            ("Sega Mega Drive/Genesis", ["gen", "md"]),
        ]:
            for ext in extensions:
                with self.subTest(label=label, ext=ext):
                    rule = dict(RULE, system=label)
                    name = "Game." + ext.upper()
                    (self.root / name).write_bytes(ROM)
                    with zipfile.ZipFile(self.root / "game.zip", "w") as z:
                        z.writestr(name, ROM)
                    for path in [name, "game.zip"]:
                        self.assertEqual(
                            cartridge(self.root, "/data", "/data/" + path, rule),
                            (ROM, "." + ext),
                        )
                    with self.assertRaises(Problem):
                        cartridge(self.root, "/data", "/data/game.zip", RULE)

    def test_n64_handoff_keeps_byte_order_extension(self):
        system = "Nintendo 64"
        self.rules.write_text(json.dumps({"7": dict(RULE, system=system)}))
        self.rh.wants.return_value = [dict(WANT, systems=[system])]
        self.rdt.lookup.return_value = dict(self.done, content_path="/data/game.zip")
        with zipfile.ZipFile(self.root / "game.zip", "w") as archive:
            archive.writestr("Moon.Z64", ROM)
        self.assertIn("Awaiting", self.tick())
        self.assertEqual((self.inbox / "Moon (7).z64").read_bytes(), ROM)

    def test_escape(self):
        (self.root / "link.gb").symlink_to(self.file)
        for p in ("/data/link.gb", "/data/../Moon.gb", "/other/game.gb"):
            with self.assertRaises((Problem, ValueError)):
                cartridge(self.root, "/data", p, RULE)

    def test_preview(self):
        self.cfg["MODE"] = "preview"
        self.assertIn("Preview", self.tick())
        self.tick()
        self.index.search.assert_called_once()
        self.assertFalse(self.rdt.mock_calls)

    def test_no_rule(self):
        self.rules.write_text("{}")
        self.assertIn("no approved", self.tick())
        self.assertFalse(self.rdt.mock_calls)

    def test_removed_or_unknown(self):
        self.rh.wants.return_value[0]["state"] = "future"
        self.assertIn("paused", self.tick())
        self.rh.wants.return_value = []
        self.assertIn("Removed", self.tick())
        self.index.search.assert_not_called()

    def test_cancel_before_delivery(self):
        self.rdt.lookup.return_value = self.done
        self.rh.wants.side_effect = [[WANT], []]
        self.assertIn("changed", self.tick())
        self.assertFalse(list(self.inbox.iterdir()))

    def test_system_mismatch(self):
        self.rh.wants.return_value[0]["systems"] = ["NES"]
        self.assertIn("mismatch", self.tick())
        self.rdt.add.assert_not_called()

    def test_read_only_inbox(self):
        self.cfg["MODE"] = "upload"
        self.rdt.lookup.return_value = self.done
        self.rh.inbox.return_value["writable"] = False
        self.assertIn("read-only", self.tick())
        self.rh.upload.assert_not_called()

    def test_changed_rule(self):
        self.tick()
        self.rules.write_text(json.dumps({"7": dict(RULE, btih="b" * 40)}))
        self.assertIn("Rule changed", self.tick())
        self.rdt.add.assert_called_once()


class Contracts(unittest.TestCase):
    def test_rh(self):
        with self.assertRaises(ValueError):
            Harbor("http://example.org", "x")
        rh = Harbor("https://example.org", "secret")
        stream = io.BytesIO(b"{}")
        rh.http.open = Mock(return_value=stream)
        rh.upload("A & B.gb", ROM)
        request = rh.http.open.call_args.args[0]
        self.assertEqual(
            request.full_url, "https://example.org/api/v1/inbox/upload?name=A+%26+B.gb"
        )
        self.assertEqual(request.data, ROM)
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")
        self.assertEqual(
            request.get_header("User-agent"),
            "Cartarr/0.1 (+https://github.com/dvanwinkle/cartarr)",
        )
        self.assertFalse(request.has_header("Origin"))
        self.assertIsNone(NoRedirect().redirect_request(None))

    def test_indexer(self):
        client = Prowlarr("http://index", "key", [2])
        magnet = "magnet:?xt=urn:btih:" + HASH
        client.call = Mock(
            return_value=[
                dict(protocol="torrent", title="Moon", magnetUrl=magnet, indexerId=i)
                for i in (2, 3)
            ]
        )
        self.assertEqual(
            client.search("Moon"), [dict(hash=HASH, indexer=2, title="Moon")]
        )
        self.assertIsNone(btih(dict(infoHash="b" * 40, magnetUrl=magnet)))

    def test_category(self):
        client = RDT("http://rdt", "u", "p")
        client.call = Mock(return_value=[dict(hash=HASH, category="sonarr")])
        with self.assertRaises(Problem):
            client.lookup(HASH)
