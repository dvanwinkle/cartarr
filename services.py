"""Narrow clients. Never pass a RetroHarbor credential to an indexer."""

import http.cookiejar
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import (
    Request,
    build_opener,
    HTTPRedirectHandler,
    HTTPCookieProcessor,
    ProxyHandler,
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Problem(Exception):
    pass


class Client:
    def __init__(self, url, headers=None):
        self.base = url.rstrip("/")
        parts = urlsplit(self.base)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("Invalid service URL")
        self.headers = {
            "User-Agent": "Cartarr/0.1 (+https://github.com/dvanwinkle/cartarr)",
            **(headers or {}),
        }
        self.http = build_opener(
            ProxyHandler({}),
            NoRedirect(),
            HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )

    def call(self, path, data=None, mime=None, plain=False):
        headers = self.headers.copy()
        if isinstance(data, dict):
            data = urlencode(data).encode()
            mime = "application/x-www-form-urlencoded"
        if hasattr(data, "fileno"):
            headers["Content-Length"] = str(
                os.fstat(data.fileno()).st_size - data.tell()
            )
        if mime:
            headers["Content-Type"] = mime
        try:
            with self.http.open(
                Request(self.base + path, data, headers), timeout=60
            ) as response:
                body = response.read(8 * 1024 * 1024 + 1)
                if len(body) > 8 * 1024 * 1024:
                    raise Problem("Response too large")
                if isinstance(self, Harbor) and (
                    response.headers.get_content_type() == "text/html"
                    if hasattr(response, "headers")
                    else False
                ):
                    raise Problem("RetroHarbor returned HTML • check proxy sign-in")
                if plain:
                    return body.strip()
                result = json.loads(body)
                if (
                    isinstance(self, Harbor)
                    and self.headers["Authorization"][7:] in str(result)
                    and len(self.headers["Authorization"]) > 16
                ):
                    raise Problem("Unexpected credential in response")
                return result
        except HTTPError as err:
            message = "HTTP " + str(err.code)
            if err.code == 413:
                message += " • too large to upload here"
            elif 300 <= err.code < 400:
                message += " • redirect blocked, check proxy"
            elif isinstance(self, Harbor):
                try:
                    message += (
                        " • "
                        + str(json.loads(err.read(4096))["detail"]).replace(
                            self.headers["Authorization"][7:], "[hidden]"
                        )[:300]
                    )
                except (ValueError, KeyError, TypeError):
                    pass
            raise Problem(type(self).__name__ + " " + message) from None
        except (OSError, ValueError) as err:
            raise Problem(
                type(self).__name__
                + " "
                + type(err).__name__
                + " • check address, TLS and proxy"
            ) from None


class Harbor(Client):
    def __init__(self, url, token):
        if urlsplit(url).scheme != "https":
            raise ValueError("RetroHarbor requires HTTPS")
        super().__init__(url, {"Authorization": "Bearer " + token})

    def preflight(self):
        if not isinstance(self.call("/api/v1/collections"), list):
            raise Problem("Invalid collections response")

    def wants(self):
        rows = self.call("/api/v1/wants")["items"]
        if not isinstance(rows, list) or any(
            type(w["id"]) is not int
            or w["id"] <= 0
            or not isinstance(w["systems"], list)
            or not all(isinstance(s, str) for s in w["systems"])
            or not isinstance(w["name"], str)
            or not isinstance(w["state"], str)
            for w in rows
        ):
            raise Problem("Invalid want list")
        return rows

    def systems(self):
        return self.call("/api/v1/find/systems")["systems"]

    def check(self):
        return self.call("/api/v1/inbox/check", b"", plain=True)

    def inbox(self):
        return self.call("/api/v1/inbox")

    def assign(self, key, system):
        return self.call(
            f"/api/v1/inbox/{int(key)}",
            json.dumps({"action": "add", "system": system}).encode(),
            "application/json",
        )

    def upload(self, name, payload):
        self.call(
            "/api/v1/inbox/upload?" + urlencode({"name": name}),
            payload,
            "application/octet-stream",
            plain=True,
        )


def btih(row):
    hashes = [row.get("infoHash") or ""]
    for key in ("magnetUrl", "downloadUrl", "guid"):
        link = row.get(key) or ""
        if link.lower().startswith("magnet:?"):
            hashes.extend(
                v[9:]
                for v in parse_qs(urlsplit(link).query).get("xt", [])
                if v.lower().startswith("urn:btih:")
            )
    values = {h.lower() for h in hashes if h}
    if len(values) == 1 and re.fullmatch("[a-f0-9]{40}", next(iter(values))):
        return values.pop()


class Prowlarr(Client):
    def __init__(self, url, key, ids):
        super().__init__(url, {"X-Api-Key": key})
        self.ids = ids

    def search(self, title):
        query = urlencode(
            dict(query=title, type="search", indexerIds=self.ids), doseq=True
        )
        rows = self.call("/api/v1/search?" + query)
        return [
            dict(title=r["title"][:300], indexer=r["indexerId"], hash=h)
            for r in rows
            if type(r.get("indexerId")) is int
            and r.get("indexerId") in self.ids
            and isinstance(r.get("title"), str)
            and not re.search(r"https?://|magnet:|apikey=", r["title"], re.I)
            and not (
                len(self.headers["X-Api-Key"]) >= 8
                and self.headers["X-Api-Key"] in r["title"]
            )
            and str(r.get("protocol")).lower() == "torrent"
            and not r.get("rejections")
            and (h := btih(r))
        ]


class RDT(Client):
    def __init__(self, url, user, password):
        super().__init__(url)
        self.credentials = dict(username=user, password=password)
        self.headers["Referer"] = self.base + "/"

    def login(self):
        if self.call("/api/v2/auth/login", self.credentials, plain=True) != b"Ok.":
            raise Problem("RDT login failed")

    def lookup(self, digest):
        rows = self.call("/api/v2/torrents/info?hashes=" + digest)
        if not isinstance(rows, list):
            raise Problem("Unexpected RDT response")
        for row in rows:
            if row["hash"].lower() == digest:
                if row.get("category") != "cartarr":
                    raise Problem("Hash already belongs to another category")
                return row

    def add(self, digest):
        result = self.call(
            "/api/v2/torrents/add",
            dict(urls="magnet:?xt=urn:btih:" + digest, category="cartarr"),
            plain=True,
        )
        if result not in (b"Ok.", b""):
            raise Problem("RDT did not acknowledge submission")
