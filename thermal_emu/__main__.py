from __future__ import annotations
import argparse
import base64
import codecs
import html
import json
import logging
import re
import socketserver
import sys
import tempfile
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .inspect import MAX_JOB, digest, inspect, inspect_pdf, width_note
LOG = logging.getLogger("thermal-emu")
ID = re.compile(r"^[0-9a-f]{32}$")
STYLE = """
body{font:16px system-ui;margin:0;background:#f1f5f3;color:#132725}
main{max-width:58rem;margin:auto;padding:1.3rem}h1,h2{line-height:1.1}h1{font-size:clamp(1.8rem,5vw,3rem)}
a{color:#176751}header{border-bottom:1px solid #bacbc4;margin-bottom:1.5rem}
.card{background:white;border:1px solid #d5dfda;padding:1rem 1.2rem;border-radius:.8rem;margin:1rem 0}
pre{white-space:pre-wrap;overflow-wrap:anywhere}img{max-width:100%;height:auto;border:1px solid #d5dfda}
.receipt{width:min(100%,32rem);background:#fffdf4}.warn{border-left:3px solid #bd6500;padding-left:.55rem}
dl{overflow-wrap:anywhere}dd{margin:0 0 .65rem}small{color:#415d57}
"""
def esc(value):
    return html.escape(str(value), quote=True)


class Store:
    def __init__(self, location: Path, keep=40):
        self.path = location
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.keep = keep
        self.lock = threading.Lock()

    def entries(self):
        with self.lock:
            return self._entries()

    def _entries(self):
        rows = []
        for p in self.path.glob("*.raw"):
            if ID.fullmatch(p.stem) and not p.is_symlink() and p.is_file():
                stat = p.stat()
                rows.append((stat.st_mtime, p.stem, stat.st_size))
        return sorted(rows, reverse=True)

    def add(self, data):
        if not 0 < len(data) <= MAX_JOB:
            raise ValueError("Empty job or job larger than 8 MiB")
        key = uuid.uuid4().hex
        with self.lock:
            tmp = self.path / (key + ".tmp")
            try:
                with tmp.open("xb") as f:
                    f.write(data)
                tmp.replace(self.path / (key + ".raw"))
            finally:
                tmp.unlink(missing_ok=True)
            for _, old, _ in self._entries()[self.keep:]:
                (self.path / (old + ".raw")).unlink(missing_ok=True)
        return key

    def get(self, key):
        if not ID.fullmatch(key):
            raise FileNotFoundError
        with self.lock:
            p = self.path / (key + ".raw")
            if p.is_symlink() or not p.is_file():
                raise FileNotFoundError
            with p.open("rb") as f:
                content = f.read(MAX_JOB + 1)
            if len(content) > MAX_JOB:
                raise ValueError("Oversized job")
            return content


class CaptureHandler(socketserver.BaseRequestHandler):
    def handle(self):
        data = bytearray()
        deadline = time.monotonic() + self.server.job_timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                LOG.info("Discarded unterminated job")
                return
            self.request.settimeout(left)
            try:
                piece = self.request.recv(65536)
            except OSError:
                LOG.info("Discarded incomplete job")
                return
            if not piece:
                break
            data.extend(piece)
            if len(data) > MAX_JOB:
                LOG.info("Discarded oversized job")
                return
        if data:
            LOG.info("Captured %s (%s bytes)", self.server.store.add(data), len(data))


class CaptureServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    slots = None

    def __init__(self, address, store, job_timeout=8):
        if address[0] != "127.0.0.1":
            raise ValueError("Only IPv4 loopback is supported")
        self.store = store
        self.job_timeout = job_timeout
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(address, CaptureHandler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def document(title, content):
    return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title><style>{STYLE}</style></head><body><main><header><p><a href="/">Thermal Printer Emulator</a></p></header>{content}</main></body></html>'.encode()


class DashboardHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *_):
        pass

    def respond(self, body, kind, status=200, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        port = self.server.server_address[1]
        if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self.respond(b"Local dashboard only.", "text/plain; charset=utf-8", 403)
            return
        path = urlsplit(self.path).path
        if path == "/":
            rows = []
            for ts, key, size in self.server.store.entries():
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
                rows.append(f'<li><a href="/job/{key}">{stamp}</a> · {size:,} bytes · <code>{key[:8]}</code></li>')
            content = ('<h1>Print without wasting paper.</h1><p>Inspect the captured bytes, the page size, and the receipt before it reaches a real printer.</p>'
                       '<section class="card"><h2>Captured jobs</h2><p><a href="/">Refresh</a></p>'
                       + ("<ul>" + "".join(rows) + "</ul>" if rows else "<p>Nothing captured yet. Send a test job or import a file from the CLI.</p>") + "</section>")
            self.respond(document("Thermal Printer Emulator", content), "text/html; charset=utf-8")
            return
        m = re.fullmatch(r"/(job|raw|report|page)/([0-9a-f]{32})(?:/([1-9][0-9]?))?", path)
        if not m or (m[1] == "page") != bool(m[3]):
            self.respond(b"Not found", "text/plain", 404)
            return
        kind, key, page = m.groups()
        try:
            data = self.server.store.get(key)
        except (FileNotFoundError, ValueError):
            self.respond(b"Job not found", "text/plain", 404)
            return
        if kind == "raw":
            self.respond(data, "application/octet-stream", filename=key + ".raw")
            return
        if kind == "page":
            if b"%PDF-" in data[:1024]:
                result = inspect_pdf(data, int(page) - 1)
                for block, image in result.blocks:
                    if block == "image":
                        self.respond(image, "image/png")
                        return
            self.respond(b"Preview not available", "text/plain", 404)
            return
        report = inspect(data, self.server.encoding)
        sha = digest(data)
        if kind == "report":
            detail = {"id": key, "format": report.kind, "bytes": len(data), "sha256": sha,
                      "pages": report.pages, "warnings": report.warnings}
            self.respond(json.dumps(detail, ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8",
                         filename=key + ".json")
            return
        body = [f'<h1>{esc(report.kind)} <small>{key[:8]}</small></h1><section class="card"><dl><dt>Original</dt><dd>{len(data):,} bytes</dd><dt>SHA-256</dt><dd><code>{sha}</code></dd></dl>'
                f'<a href="/raw/{key}">Download original</a> · <a href="/report/{key}">Download report</a></section>']
        body.extend(f'<p class="warn">{esc(w)}</p>' for w in report.warnings)
        for p in report.pages:
            idx, w, h = p["index"], p["width"], p["height"]
            body.append(f'<section class="card"><h2>Page {idx} · {w:.1f} × {h:.1f} mm ({esc(width_note(w))})</h2>')
            if report.kind == "PDF":
                state = "Blank at preview resolution." if p["blank"] else f'Approximate empty space below last mark: {p["tail"]:.1f} mm.'
                body.append(f'<p>{state}</p><img loading="lazy" alt="PDF page {idx} preview" src="/page/{key}/{idx}">')
            else:
                body.append(f'<p>{esc(p.get("part", ""))}</p>')
            body.append('</section>')
        for typ, value in report.blocks:
            if typ == "image":
                body.append(f'<div class="card receipt"><img alt="Raster receipt image" src="data:image/png;base64,{base64.b64encode(value).decode()}"></div>')
            elif typ == "cut":
                body.append('<p>✂ Cut</p>')
            else:
                body.append(f'<pre class="card receipt">{esc(value)}</pre>')
        self.respond(document("Receipt preview", "".join(body)), "text/html; charset=utf-8")


def new_dashboard(port, store, encoding):
    server = HTTPServer(("127.0.0.1", port), DashboardHandler)
    server.store = store
    server.encoding = encoding
    return server


def cli_report(path, encoding):
    with path.open("rb") as f:
        raw = f.read(MAX_JOB + 1)
    if len(raw) > MAX_JOB:
        raise ValueError("File larger than 8 MiB")
    report = inspect(raw, encoding)
    print(json.dumps({"format": report.kind, "bytes": len(raw), "sha256": digest(raw),
                      "pages": report.pages, "warnings": report.warnings}, ensure_ascii=False, allow_nan=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Capture and inspect thermal print jobs on localhost.")
    parser.add_argument("--tcp-port", type=int, default=9100)
    parser.add_argument("--web-port", type=int, default=8787)
    parser.add_argument("--encoding", choices=("cp860", "cp850", "cp858", "cp437", "cp1252", "utf-8"), default="cp860")
    parser.add_argument("--store", type=Path, help="Dedicated capture directory. Defaults to a temporary directory.")
    parser.add_argument("--import-file", type=Path, help="Import one file into the capture directory before starting.")
    parser.add_argument("--inspect", type=Path, help="Print a JSON report and exit without opening sockets.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    codecs.lookup(args.encoding)
    try:
        if args.inspect:
            cli_report(args.inspect, args.encoding)
            return 0
        with tempfile.TemporaryDirectory(prefix="thermal-emu-") as temp:
            store = Store(args.store or Path(temp))
            if args.import_file:
                with args.import_file.open("rb") as f:
                    key = store.add(f.read(MAX_JOB + 1))
                LOG.info("Imported %s", key)
            with CaptureServer(("127.0.0.1", args.tcp_port), store) as capture, new_dashboard(args.web_port, store, args.encoding) as dashboard:
                thread = threading.Thread(target=capture.serve_forever, daemon=True)
                thread.start()
                LOG.info("RAW TCP 127.0.0.1:%s · Dashboard http://127.0.0.1:%s", capture.server_address[1], dashboard.server_address[1])
                try:
                    dashboard.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    capture.shutdown()
                    thread.join()
        return 0
    except (OSError, ValueError) as error:
        print(f"thermal-emu: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
