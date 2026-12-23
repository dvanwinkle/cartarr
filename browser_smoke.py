from playwright.sync_api import sync_playwright
from wsgiref.simple_server import make_server
import threading, os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from app import Controller, application
from worker import Ledger
from test_cartarr import HASH, WANT, RULE


def run():
    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"DATS": folder}, clear=True),
        patch("app.Harbor") as rh,
        patch("app.Prowlarr") as index,
    ):
        rh.return_value.wants.return_value = [
            dict(WANT, systems=["Nintendo 64"]),
            dict(
                WANT,
                id=9,
                systems=[
                    "Nintendo Entertainment System",
                    "Super Nintendo Entertainment System",
                ],
            ),
            dict(WANT, id=10, systems=[]),
            dict(WANT, id=11, systems=["Unknown platform"]),
            dict(WANT, id=8, name="Starlight", state="sent"),
        ]
        index.return_value.ids = [1]
        index.return_value.call.return_value = [dict(id=1)]
        index.return_value.search.return_value = [
            dict(hash=HASH, indexer=1, title="<script>Moon</script>")
        ]
        for system, ext, regions in [
            ("N64", "z64", ["USA"]),
            ("NES", "nes", ["USA", "Europe"]),
        ]:
            records = "".join(
                f'<game name="Moon ({region})"><rom name="Moon ({region}).{ext}" sha256="{str(i) * 64}"/></game>'
                for i, region in enumerate(regions, 1)
            )
            Path(folder, system + ".dat").write_text(f"<datafile>{records}</datafile>")
        c = Controller(Ledger(":memory:"))
        c.view()
        srv = make_server("127.0.0.1", 0, application(c, "local-example"))
        ports.append(srv.server_port)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ready.set()
        c.run()


ready = threading.Event()
ports = []
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", args=["--disable-background-networking"])
    page = b.new_page(
        http_credentials=dict(username="admin", password="local-example"),
        viewport={"width": 1100, "height": 800},
    )
    threading.Thread(target=run, daemon=True).start()
    ready.wait(5)
    page.set_default_timeout(5000)
    page.on("pageerror", lambda e: print("error", e))
    page.goto("http://127.0.0.1:" + str(ports[0]))
    for key, value in dict(
        RH_URL="https://games.example.org",
        RH_TOKEN="dummy",
        PROWLARR_URL="http://index",
        PROWLARR_KEY="dummy",
        INDEXER_IDS="1",
    ).items():
        page.fill("[name=" + key + "]", value)
    page.click("[value=save]")
    for key, reason in [(10, "did not specify"), (11, "Unknown platform")]:
        page.click(f'[data-id="{key}"]')
        assert reason in page.inner_text("#review .hint")
        assert page.locator("#review select").count() == 0
        page.click("[data-op=close]")
    page.click('[data-id="9"]')
    page.click("summary")
    assert page.input_value("[name=system]") == ""
    assert page.locator("[name=system] option").all_text_contents() == [
        "Select system",
        "Nintendo Entertainment System",
        "Super Nintendo Entertainment System",
    ]
    page.select_option("[name=system]", index=1)
    assert page.input_value("[name=dat]") == ""
    assert page.locator("[name=dat] option").count() == 3
    page.select_option("[name=system]", index=2)
    page.fill("[name=sha256]", RULE["sha256"])
    assert not page.locator("[name=dat]").count()
    page.click("[data-op=close]")
    page.click('[data-id="7"]')
    page.click("#search button")
    page.get_by_text("Updated • Moon", exact=True).wait_for()
    page.click("summary")
    assert page.input_value("[name=system]") == "Nintendo 64"
    assert page.input_value("[name=dat]") == "1" * 64
    assert not page.locator("[name=sha256]").count()
    page.check("[name=authorized]")
    page.click(".approval button")
    page.wait_for_selector("#review .hint")
    assert not page.locator("#review script").count()
    page.click("[data-op=close]")
    page.screenshot(path="docs/preview.png")
    page.set_viewport_size({"width": 375, "height": 800})
    for name in ["History", "Queue", "Settings", "Wanted"]:
        page.click("[data-page=" + name + "]")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
    print("UI smoke passed")
    b.close()
