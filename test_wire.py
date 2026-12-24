"""Local TLS round trip through the actual adapters and scheduler."""

import json
import os
import shutil
import ssl
import subprocess
import tempfile
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from dats import Catalog
from local import Archives
from services import RDT, Harbor, Prowlarr
from test_cartarr import HASH, ROM, RULE, WANT
from worker import Ledger, Worker


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        self.server.calls.append(path)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        cookie = False
        if path.startswith("/api/v1/") and path != "/api/v1/search":
            if (
                self.headers.get("Authorization") != "Bearer test"
                or "Origin" in self.headers
            ):
                return self.send_error(401)
        elif "Authorization" in self.headers:
            return self.send_error(403)
        if path == "/api/v1/collections":
            out = []
        elif path == "/api/v1/wants":
            out = dict(
                items=[dict(WANT, state="arrived" if self.server.upload else "waiting")]
            )
        elif path == "/api/v1/search":
            if self.headers.get("X-Api-Key") != "key":
                return self.send_error(401)
            out = [dict(protocol="torrent", title="Moon", indexerId=2, infoHash=HASH)]
        elif path == "/api/v2/auth/login":
            cookie = True
            out = b"Ok."
        elif path.startswith("/api/v2/torrents/"):
            if self.headers.get("Cookie") != "SID=local":
                return self.send_error(403)
            if path.endswith("/add"):
                form = parse_qs(body.decode())
                if form != dict(
                    urls=["magnet:?xt=urn:btih:" + HASH], category=["cartarr"]
                ):
                    return self.send_error(400)
                self.server.added = True
                out = b"Ok."
            else:
                out = (
                    [
                        dict(
                            hash=HASH,
                            category="cartarr",
                            content_path="/data/file.gb",
                            progress=1,
                            state="stalledUP",
                        )
                    ]
                    if self.server.added
                    else []
                )
        elif path == "/api/v1/find/systems":
            out = {"systems": [{"folder": "gb", "name": "Game Boy"}]}
        elif path == "/api/v1/inbox/check":
            if self.command != "POST":
                return self.send_error(405)
            out = {"items": []}
        elif path == "/api/v1/inbox":
            out = dict(items=[], writable=True)
        elif path == "/api/v1/inbox/upload":
            self.server.upload = body
            out = {}
        else:
            return self.send_error(404)
        self.send_response(200)
        if cookie:
            self.send_header("Set-Cookie", "SID=local; Path=/; Secure")
        self.end_headers()
        self.wfile.write(out if isinstance(out, bytes) else json.dumps(out).encode())

    do_POST = do_GET


@unittest.skipUnless(shutil.which("openssl"), "requires openssl CLI")
class Wire(unittest.TestCase):
    def test_tls(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cert, key = root / "cert.pem", root / "key.pem"
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=localhost",
                    "-addext",
                    "subjectAltName=IP:127.0.0.1",
                    "-keyout",
                    key,
                    "-out",
                    cert,
                ],
                check=True,
                stderr=subprocess.DEVNULL,
            )
            with (
                HTTPServer(("127.0.0.1", 0), Fake) as server,
                patch.dict(os.environ, SSL_CERT_FILE=str(cert)),
            ):
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(cert, key)
                server.socket = ctx.wrap_socket(server.socket, server_side=True)
                server.calls = []
                server.upload = None
                server.added = False
                Thread(target=server.serve_forever, daemon=True).start()
                url = "https://127.0.0.1:" + str(server.server_port)
                (root / "file.gb").write_bytes(ROM)
                (root / "rules").write_text(json.dumps({"7": RULE}))
                store = Ledger(":memory:")
                try:
                    worker = Worker(
                        store,
                        Harbor(url, "test"),
                        Prowlarr(url, "key", [2]),
                        RDT(url, "u", "p"),
                        dict(
                            MODE="upload",
                            RULES=root / "rules",
                            DOWNLOADS=root,
                            REMOTE_ROOT="/data",
                        ),
                    )
                    for _ in range(3):
                        worker.tick()
                    self.assertIn("Confirmed", store.all()[7]["note"])
                    self.assertEqual(server.upload, ROM)
                    for endpoint in ("/api/v2/torrents/add", "/api/v1/inbox/upload"):
                        self.assertEqual(server.calls.count(endpoint), 1)
                    server.upload = None
                    server.calls.clear()
                    root = root.resolve()
                    (root / "source" / "GB").mkdir(parents=True)
                    (root / "stage").mkdir()
                    with zipfile.ZipFile(
                        root / "source" / "GB" / "Moon (USA).zip", "w"
                    ) as archive:
                        archive.writestr("Moon (USA).gb", ROM)
                    with tempfile.TemporaryDirectory() as dbdir:
                        local_store = Ledger(Path(dbdir) / "test.sqlite")
                        self.addCleanup(local_store.db.close)
                        local = Archives(
                            local_store.db,
                            dict(
                                sources=[
                                    dict(
                                        id="home",
                                        root=str(root / "source"),
                                        folders={"GB": "gb"},
                                        dryRun=False,
                                    )
                                ],
                                staging=str(root / "stage"),
                                allowWants=[7],
                            ),
                            None,
                            Catalog(),
                        )
                        local.inventory.refresh()
                        local_worker = Worker(
                            local_store,
                            Harbor(url, "test"),
                            None,
                            None,
                            dict(MODE="upload", archives=local, approved={}),
                        )
                        local_worker.tick()
                        local_worker.tick()
                        self.assertEqual(server.upload, ROM)
                        self.assertEqual(server.calls.count("/api/v1/inbox/check"), 1)
                        self.assertEqual(server.calls.count("/api/v1/inbox/upload"), 1)
                        self.assertIn("Confirmed", local_store.all()[7]["note"])
                finally:
                    store.db.close()
                    server.shutdown()
