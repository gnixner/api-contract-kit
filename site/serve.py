"""Standalone site serving public registry data only."""
import argparse
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

from renderer import DIST, serve


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Site(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.send_response(code)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def read(self, path, query):
        allowed = (r"(?:registry\.json|catalog\.json|SHA256SUMS|api/v1/(?:registry|catalog|page-data)"
                   r"|api/v1/files/[a-z0-9-]+/[0-9.]+|(?:core|profiles)/[a-z0-9./-]+\.zip"
                   r"|docs/[a-z0-9A-Z./-]+\.md)")
        if not re.fullmatch(allowed, path) or any(part in ("", ".", "..") for part in path.split("/")):
            raise FileNotFoundError()
        url = self.server.upstream + path + ("?" + query if query else "")
        with build_opener(ProxyHandler({}), NoRedirect()).open(url, timeout=10) as response:
            data = response.read(32 * 1024 * 1024 + 1)
            if len(data) > 32 * 1024 * 1024:
                raise ValueError("响应超限")
            return data, response.headers["Content-Type"]

    def do_GET(self):
        target = urlsplit(self.path)
        prefix = self.server.prefix
        if target.netloc or not target.path.startswith(prefix):
            return self.send_error(404)
        path = target.path[len(prefix):]
        try:
            result = serve(path, target.query, prefix, self.read)
            data, kind = result or self.read(path, target.query)
        except FileNotFoundError:
            return self.send_error(404)
        except HTTPError as exc:
            exc.close()
            return self.send_error(exc.code if exc.code in (400, 404, 410) else 503)
        except (ValueError, OSError, KeyError, TypeError):
            return self.send_error(503)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        hashed = re.fullmatch(r"assets/[a-zA-Z0-9_-]+-[a-zA-Z0-9_-]{8}\.(?:js|css|woff2)", path)
        self.send_header("Cache-Control", "public, max-age=31536000, immutable" if hashed else "no-store")
        if hashed and kind.startswith(("text/javascript", "text/css")):
            self.send_header("Vary", "Accept-Encoding")
            if "gzip" in (part.strip().lower() for part in self.headers.get("Accept-Encoding", "").split(",")):
                data = gzip.compress(data, compresslevel=6, mtime=0)
                self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_HEAD = do_GET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--prefix", default="/")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    url = urlsplit(args.upstream)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or not re.fullmatch(r"/(?:[a-zA-Z0-9_-]+/)*", args.prefix)):
        parser.error("请提供可信服务根地址与规范路径前缀")
    if not (DIST / "index.html").is_file():
        parser.error("先构建站点")
    with ThreadingHTTPServer((args.host, args.port), Site) as server:
        server.upstream = args.upstream.rstrip("/") + "/"
        server.prefix = args.prefix
        server.serve_forever()


if __name__ == "__main__":
    main()
