import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app import Controller
from services import Problem
from test_cartarr import HASH, RULE, WANT
from worker import Ledger


class Dats(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Ledger(":memory:")
        self.addCleanup(store.db.close)
        self.c = Controller(store)
        self.catalog = self.c.catalog
        self.catalog.root = Path(tmp.name)
        self.path = self.catalog.root / "local.dat"
        self.xml = f"""<datafile><header><name>Nintendo - Game Boy</name></header>
        <machine name="Moon (USA)"><rom name="Moon (USA).gb" sha256="{RULE["sha256"].upper()}"/></machine>
        <game name="Moon (Japan)"><rom name="Moon.gb" sha1="{"a" * 40}"/>
        <rom name="Moon.gb" status="baddump" sha256="{"a" * 64}"/>
        <rom name="Moon.nes" sha256="{"b" * 64}"/></game>
        <game name="Moon II"><rom name="Other.gb" sha256="{"c" * 64}"/></game></datafile>"""
        self.path.write_text(self.xml)
        self.catalog.refresh()

    def test_system_title_and_format(self):
        self.assertEqual(
            self.catalog.matches(WANT, "Game Boy"),
            [{"name": "Moon (USA).gb", "sha256": RULE["sha256"]}],
        )
        self.assertFalse(self.catalog.matches(WANT, "NES"))
        self.path.write_text(self.xml + "invalid")
        self.catalog.refresh()
        self.assertFalse(self.catalog.matches(WANT, "Game Boy"))

    def test_approval(self):
        job = dict(WANT, removed=False, phase="search", matches=[{"hash": HASH}])
        self.c.store.save(job, "test")
        self.c.view()
        self.assertTrue(self.c.snapshot["jobs"][0]["datMatches"]["Game Boy"])
        data = {
            "action": "approve",
            "id": 7,
            "system": "Game Boy",
            "hash": HASH,
            "authorized": True,
            "dat": RULE["sha256"],
        }
        for change in [
            {"authorized": False},
            {"dat": "c" * 64},
            {"sha256": "f" * 64},
        ]:
            with self.assertRaises(Problem):
                self.c.action({**data, **change})
        self.path.unlink()
        with self.assertRaises(Problem):
            self.c.action(data)
        self.path.write_text(self.xml)
        self.c.action(data)
        self.assertEqual(self.c.approvals(), {"7": RULE})
