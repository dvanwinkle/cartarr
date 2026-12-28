import base64
import io
import json
import os
import unittest
from unittest.mock import patch

from app import Controller, application
from services import Problem
from test_cartarr import HASH, RULE, WANT
from worker import Ledger


class Console(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.store = Ledger(":memory:")
        self.addCleanup(self.store.db.close)
        self.c = Controller(self.store)
        self.c.cfg.update(
            RH_URL="https://games.example.org",
            RH_TOKEN="hidden-token",
            PROWLARR_URL="http://index",
            PROWLARR_KEY="hidden-key",
            INDEXER_IDS="1",
        )
        self.c.view()
        self.web = application(self.c, "test-password")

    def request(self, path="/state", method="GET", auth=True, csrf=True):
        body = b'{"action":"sync"}'
        env = dict(
            PATH_INFO=path,
            REQUEST_METHOD=method,
            CONTENT_LENGTH=str(len(body)),
            CONTENT_TYPE="application/json",
        )
        env["wsgi.input"] = io.BytesIO(body)
        if auth:
            env["HTTP_AUTHORIZATION"] = (
                "Basic " + base64.b64encode(b"admin:test-password").decode()
            )
        if csrf:
            env["HTTP_X_CARTARR"] = "1"
        status = []
        result = self.web(env, lambda s, h: status.append(int(s.split()[0])))
        return status[0], result[0]

    def test_auth(self):
        self.assertEqual(self.request(auth=False)[0], 401)
        status, body = self.request()
        self.assertEqual(status, 200)
        self.assertNotIn(b"hidden", body)
        self.assertEqual(json.loads(body)["config"]["MODE"], "preview")

    def test_post(self):
        self.assertEqual(self.request("/action", "POST", csrf=False)[0], 403)
        self.assertEqual(self.request("/action", "POST")[0], 202)
        self.assertEqual(self.request("/action", "POST")[0], 409)

    def test_origin_change(self):
        with self.assertRaises(Problem):
            self.c.configure(
                dict(
                    config=dict(
                        self.c.snapshot["config"], RH_URL="https://other.example.org"
                    )
                ),
                True,
            )

    def test_live_gate(self):
        with self.assertRaises(Problem):
            self.c.configure(
                dict(config=dict(self.c.snapshot["config"], MODE="upload")), False
            )

    @patch("app.Prowlarr")
    @patch("app.Harbor")
    def test_review(self, rh, index):
        rh.return_value.wants.return_value = [WANT]
        index.return_value.search.return_value = [
            dict(title="Moon", indexer=1, hash=HASH)
        ]
        self.c.poll()
        self.c.action(dict(action="search", id=7, query="Moon"))
        data = dict(
            id=7,
            hash=HASH,
            system=RULE["system"],
            sha256=RULE["sha256"],
            authorized=True,
            action="approve",
        )
        for change in [
            dict(hash="b" * 40),
            dict(system="NES"),
            dict(authorized=False),
            dict(sha256="bad"),
        ]:
            with self.assertRaises(Problem):
                self.c.action({**data, **change})
        self.c.action(data)
        self.assertEqual(Controller(self.store).approvals(), {"7": RULE})
        self.c.action(dict(action="block", id=7, hash=HASH))
        self.c.poll()
        self.assertIn("blocked", self.store.all()[7]["note"])
        self.c.action(dict(action="unblock", id=7, hash=HASH))
        self.c.poll()
        self.assertIn("Preview", self.store.all()[7]["note"])
        rh.return_value.wants.return_value = []
        self.c.poll()
        rh.return_value.wants.return_value = [WANT]
        self.c.poll()
        self.assertTrue(self.store.all()[7]["paused"])

    @patch("app.RDT")
    @patch("app.Prowlarr")
    @patch("app.Harbor")
    def test_cancel_does_not_resubmit(self, rh, index, rdt):
        rh.return_value.wants.return_value = [WANT]
        index.return_value.search.return_value = [
            dict(title="Moon", indexer=1, hash=HASH)
        ]
        rdt.return_value.lookup.return_value = None
        self.c.rules = {"7": RULE}
        self.c.cfg.update(
            MODE="upload", RDT_URL="http://rdt", RDT_USER="u", RDT_PASSWORD="p"
        )
        self.c.cfg["DOWNLOADS"] = "."
        self.c.poll()
        self.assertEqual(self.store.all()[7]["phase"], "queued", self.c.status)
        result = self.c.action(dict(action="cancelTransfer", id=7))
        self.assertIn("release blocked", result)
        self.assertEqual(self.store.all()[7]["phase"], "search")
        rdt.return_value.add.assert_called_once()
        self.c.action(dict(action="unblock", id=7, hash=HASH))
        self.c.poll()
        self.assertEqual(self.store.all()[7]["phase"], "queued")

    def test_preview_offline(self):
        self.c.cfg["MODE"] = "upload"
        self.c.action({"action": "preview"})
        self.assertEqual(self.c.cfg["MODE"], "preview")
        with patch.dict(os.environ, ENABLE_LIVE="true"):
            self.assertEqual(Controller(self.store).cfg["MODE"], "preview")

    def test_secret_mount(self):
        import tempfile

        with tempfile.NamedTemporaryFile() as file:
            file.write(b"mounted-token")
            file.flush()
            with patch.dict(
                os.environ, RH_TOKEN_FILE=file.name, RH_URL="https://games.example.org"
            ):
                c = Controller(self.store)
                c.action({"action": "preview"})
                self.assertNotIn(
                    "mounted-token",
                    c.db.execute(
                        "SELECT value FROM settings WHERE key='config'"
                    ).fetchone()[0],
                )
                self.assertEqual(
                    Controller(self.store).cfg["RH_TOKEN"], "mounted-token"
                )
                with self.assertRaises(Problem):
                    c.configure(
                        dict(
                            config=dict(
                                self.c.snapshot["config"],
                                RH_URL="https://other.example.org",
                            )
                        ),
                        True,
                    )
