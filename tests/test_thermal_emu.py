import contextlib
import io
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from thermal_emu.__main__ import CaptureServer, Store, new_dashboard
from thermal_emu.inspect import MAX_JOB, digest, inspect, inspect_pdf, receipt, width_note


def make_pdf():
    def stream(value):
        return b"<< /Length %d >>\nstream\n" % len(value) + value + b"\nendstream"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 164.41 270] /Contents 6 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 226.77 260] /Contents 7 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595.28 841.89] /Contents 8 0 R >>",
        stream(b"0 g 18 180 100 25 re f"),
        stream(b""),
        stream(b"0 g 12 750 130 30 re f"),
    ]
    chunks = [b"%PDF-1.4\n"]
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(sum(map(len, chunks)))
        chunks.append(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = sum(map(len, chunks))
    entries = b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return b"".join(chunks) + b"xref\n0 9\n0000000000 65535 f \n" + entries + f"trailer\n<< /Root 1 0 R /Size 9 >>\nstartxref\n{xref}\n%%EOF\n".encode()


def make_xps():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="fpage" ContentType="application/vnd.ms-package.xps-fixedpage+xml"/></Types>')
        for i, width in enumerate((219.2126, 302.3622, 793.7008), 1):
            z.writestr(f"Documents/1/Pages/{i}.fpage", f'<FixedPage xmlns="http://schemas.microsoft.com/xps/2005/06" Width="{width}" Height="900"/>')
    return buffer.getvalue()


class InspectionTest(unittest.TestCase):
    def test_portuguese_and_code_page(self):
        data = b"\x1b@\x1bt\x03" + "Pão de queijo\n".encode("cp860") + b"\x1dV\x00"
        result = receipt(data)
        self.assertEqual(result.blocks, [("text", "Pão de queijo\n"), ("cut", "Corte")])

    def test_raster_keeps_following_text(self):
        report = receipt(b"Before\n\x1dv0\x00\x01\x00\x02\x00\xff\x00After")
        self.assertEqual([kind for kind, _ in report.blocks], ["text", "image", "text"])
        self.assertTrue(report.blocks[1][1].startswith(b"\x89PNG"))
        self.assertEqual(report.blocks[2][1], "After")

    def test_incomplete_commands_report_warning(self):
        for job in (b"A\x1b", b"A\x1dv0\0", b"A\x1d(k\xff\xff"):
            with self.subTest(job=job):
                self.assertTrue(receipt(job).warnings)

    def test_qr_payload_not_mistaken_for_text(self):
        result = receipt(b"\x1d(k\x04\x00dataREST")
        self.assertEqual(result.blocks, [("text", "REST")])
        self.assertTrue(result.warnings)

    def test_pdf_sizes_blank_page_and_tail(self):
        result = inspect(make_pdf())
        self.assertEqual(len(result.pages), 3)
        self.assertEqual([width_note(p["width"]) for p in result.pages], ["58 mm", "80 mm", "largura A4"])
        self.assertEqual([p["blank"] for p in result.pages], [False, True, False])
        self.assertAlmostEqual(result.pages[0]["tail"], 63.5, delta=0.5)
        img = inspect_pdf(make_pdf(), 0).blocks[0][1]
        self.assertTrue(img.startswith(b"\x89PNG"))
        self.assertFalse(inspect_pdf(make_pdf(), 10).blocks)

    def test_xps_dimensions(self):
        result = inspect(make_xps())
        self.assertEqual(result.kind, "XPS")
        self.assertEqual([round(p["width"]) for p in result.pages], [58, 80, 210])
        self.assertTrue(all("blank" not in p for p in result.pages))

    def test_unknown_zip_is_not_a_receipt(self):
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("not-xps.txt", "test")
        self.assertEqual(inspect(f.getvalue()).kind, "ZIP")

    def test_http_is_not_a_receipt(self):
        self.assertEqual(inspect(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n").kind, "HTTP")


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.context = contextlib.ExitStack()
        self.addCleanup(self.context.close)
        path = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.store = Store(path, keep=3)
        self.capture = self.context.enter_context(CaptureServer(("127.0.0.1", 0), self.store, job_timeout=.3))
        self.web = self.context.enter_context(new_dashboard(0, self.store, "cp860"))
        for server in (self.capture, self.web):
            th = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
            th.start()
            self.context.callback(th.join)
            self.context.callback(server.shutdown)
        self.home = "http://127.0.0.1:" + str(self.web.server_address[1])

    def send(self, parts):
        with socket.create_connection(self.capture.server_address, timeout=2) as conn:
            for chunk in parts:
                conn.sendall(chunk)
            conn.shutdown(socket.SHUT_WR)

    def wait_count(self, count):
        until = time.monotonic() + 2
        while time.monotonic() < until:
            entries = self.store.entries()
            if len(entries) == count:
                return entries
            time.sleep(.01)
        self.fail(f"Expected {count} captured jobs; got {entries!r}")

    def read(self, path):
        with urllib.request.urlopen(self.home + path, timeout=3) as reply:
            return reply.read(), reply.headers

    def test_split_tcp_to_html_and_byte_exact_original(self):
        data = b"Test <b>literal</b>\n\x1dV\x00"
        self.send([data[:4], data[4:-1], data[-1:]])
        key = self.wait_count(1)[0][1]
        self.assertIn(key.encode(), self.read("/")[0])
        page, headers = self.read("/job/" + key)
        self.assertIn(b"&lt;b&gt;literal&lt;/b&gt;", page)
        self.assertIn(b"Cut", page)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        original, hdr = self.read("/raw/" + key)
        self.assertEqual(original, data)
        self.assertIn("attachment", hdr["Content-Disposition"])
        summary = json.loads(self.read("/report/" + key)[0])
        self.assertEqual(summary["sha256"], digest(data))

    def test_pdf_through_tcp_and_dashboard(self):
        data = make_pdf()
        self.send([data[:200], data[200:]])
        key = self.wait_count(1)[0][1]
        self.assertEqual(self.read("/raw/" + key)[0], data)
        self.assertIn(b"Blank at preview resolution", self.read("/job/" + key)[0])
        self.assertTrue(self.read("/page/" + key + "/1")[0].startswith(b"\x89PNG"))
        self.assertTrue(json.loads(self.read("/report/" + key)[0])["pages"][1]["blank"])

    def test_xps_through_tcp_and_dashboard(self):
        data = make_xps()
        self.send([data])
        key = self.wait_count(1)[0][1]
        self.assertEqual(self.read("/raw/" + key)[0], data)
        self.assertEqual(len(json.loads(self.read("/report/" + key)[0])["pages"]), 3)

    def test_stalled_job_not_committed_and_next_survives(self):
        with socket.create_connection(self.capture.server_address, timeout=2) as conn:
            conn.sendall(b"unsent")
            self.assertEqual(conn.recv(1), b"")
        self.assertEqual(self.store.entries(), [])
        self.send([b"good"])
        key = self.wait_count(1)[0][1]
        self.assertEqual(self.store.get(key), b"good")

    def test_storage_retention(self):
        keys = [self.store.add(f"test{i}".encode()) for i in range(5)]
        self.assertEqual(len(self.store.entries()), 3)
        self.assertEqual({row[1] for row in self.store.entries()}, set(keys[-3:]))
        with self.assertRaises(ValueError):
            self.store.add(b"Z" * (MAX_JOB + 1))

    def test_dashboard_rejects_non_loopback_host_header(self):
        req = urllib.request.Request(self.home + "/", headers={"Host": "not-local.invalid"})
        with self.assertRaises(urllib.error.HTTPError) as reject:
            urllib.request.urlopen(req, timeout=3)
        self.assertEqual(reject.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
