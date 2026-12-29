"""Run the standalone site against an isolated read-only HTTP fixture."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import gzip
import json
from pathlib import Path
import re
import sys
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from serve import Site


class Source(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization"), self.headers.get("Cookie")))
        if self.path == "/public/api/v1/page-data?route=profiles%2F":
            body = {"section": "directory", "package": None, "cards": [
                {"name": "<b>示例</b>", "id": "fiction", "latest": "1.0.0", "status": "active"}]}
        elif self.path == "/public/registry.json":
            body = {"schemaVersion": 1}
        else:
            return self.send_error(410)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


class SiteTest(unittest.TestCase):
    def start(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_port}/"

    def test_isolated_read_only_pages(self):
        source, upstream = self.start(Source)
        source.seen = []
        site, base = self.start(Site)
        site.prefix = "/mirror/"
        site.upstream = upstream + "public/"
        base += "mirror/"
        headers = {"Authorization": "Bearer fictional", "Cookie": "example=value"}
        with urlopen(Request(base + "profiles/", headers=headers)) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            page = response.read().decode()
            self.assertIn("&lt;b&gt;示例&lt;/b&gt;", page)
            self.assertIn('<base href="/mirror/">', page)
        with urlopen(Request(base + "registry.json", headers=headers)) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(json.load(response)["schemaVersion"], 1)
        for path, status in (("api/v1/profiles/fiction/status", 404), ("../private", 404),
                             ("profiles/fiction/1.0.0/fiction-1.0.0.zip", 410)):
            with self.assertRaises(HTTPError) as error:
                urlopen(base + path)
            self.assertEqual(error.exception.code, status)
            self.assertEqual(error.exception.headers["Cache-Control"], "no-store")
            error.exception.close()
        self.assertEqual(len(source.seen), 3)
        self.assertTrue(all(auth is None and cookie is None for _, auth, cookie in source.seen))

    def test_hashed_assets_and_gzip(self):
        site, base = self.start(Site)
        site.prefix = "/"
        site.upstream = base
        from renderer import DIST
        assets = re.findall(r'(?:src|href)="\./(assets/[^"]+)"', (DIST / "index.html").read_text())
        self.assertEqual({Path(path).suffix for path in assets}, {".js", ".css"})
        for path in assets:
            with urlopen(Request(base + path, headers={"Accept-Encoding": "gzip, br"})) as response:
                self.assertEqual(response.headers["Cache-Control"], "public, max-age=31536000, immutable")
                self.assertEqual(response.headers["Vary"], "Accept-Encoding")
                self.assertEqual(response.headers["Content-Encoding"], "gzip")
                self.assertEqual(gzip.decompress(response.read()), (DIST / path).read_bytes())
            with urlopen(Request(base + path, headers={"Accept-Encoding": "gzip;q=0"})) as response:
                self.assertIsNone(response.headers.get("Content-Encoding"))
                self.assertEqual(response.read(), (DIST / path).read_bytes())
        with urlopen(base + "geist-license.txt") as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
