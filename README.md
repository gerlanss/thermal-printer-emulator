<p align="center">
  <img src="docs/icon.png" alt="Thermal Printer Emulator icon: a white thermal receipt printer printing a receipt" width="180">
</p>

# Thermal Printer Emulator

> **ESC/POS emulator · receipt printer simulator · virtual thermal printer for POS testing** — test POS printing without a physical printer. Capture RAW TCP jobs, preview ESC/POS, PDF and XPS receipts at their real 58mm / 80mm size, and keep the original bytes.

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Local only](https://img.shields.io/badge/local-no%20hardware%20needed-brightgreen.svg)](#start-in-under-a-minute)

**Support the project on Ko-fi: https://ko-fi.com/otimitare**

A local virtual thermal printer for POS developers. Inspect what your app actually sent before wasting a roll. A project by Gerlan Silva / OtimiTare.

A 58 mm receipt appearing as A4 (or with an extra blank page) is often a page-size or pagination issue upstream. This tool shows the page dimensions and preserves the job bytes so you can verify that instead of guessing.

## Who is this for?

- **POS developers** testing receipt printing without a physical thermal printer.
- **QA and support** diagnosing what a POS app actually sent — before wasting a roll of paper.
- Anyone debugging a receipt that came out as A4, blank, cut in the wrong place, or in the wrong width (58mm / 80mm).

## What it does

- Captures RAW TCP print jobs on `127.0.0.1:9100` and shows them in a local dashboard at <http://127.0.0.1:8787> — no hardware needed.
- Previews ESC/POS (subset) with selectable code pages, raster images and cut markers; unhandled commands are reported, not silently interpreted.
- Previews PDF receipts at their real page size, with blank pages and the approximate white tail below the last mark.
- Detects XPS / OpenXPS FixedPage part sizes.
- Keeps the untouched original and a JSON report with SHA-256. A preview never alters the original.

## What it doesn't do

- It is an emulator for diagnosis, not a complete implementation of any vendor model and not a fiscal receipt validator.
- No IPP, USB, LPR, SNMP, bidirectional status queries, or vendor-specific protocols.
- XPS in this version: dimensions only — no rendering, blank-page detection, or claim about document page order.
- PDF and XPS inspection is limited to the first 12 page(s)/parts.

| Format | What the preview shows |
| --- | --- |
| ESC/POS (subset) | Text with selectable starting code page, raster images (`GS v 0`), and cut markers. Unhandled commands are reported, not silently interpreted. |
| PDF | Raster preview, actual page width and height, blank pages and approximate white tail below the last mark. A4 and 58/80 mm widths are labeled. |
| XPS / OpenXPS | Detected FixedPage part sizes. No rendering, blank-page detection, or claim about document page order in this version. |

The dashboard offers the untouched original and a JSON report with SHA-256. A preview never alters the original.

## Start in under a minute

Requires Python 3.10 or later. Install from a checkout. PowerShell may require running `.venv\Scripts\python.exe -m pip install ".[pdf]"` and `.venv\Scripts\thermal-emu.exe` rather than activating the environment.

```sh
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install ".[pdf]"
thermal-emu
```

Open <http://127.0.0.1:8787>. Send a job to RAW TCP `127.0.0.1:9100`, or start with a saved file:

```sh
thermal-emu --import-file receipt.pdf
thermal-emu --inspect receipt.pdf
```

Try a synthetic ESC/POS coupon from another terminal:

```sh
python -c "import socket; s=socket.create_connection(('127.0.0.1',9100)); s.sendall(bytes.fromhex('1b40')+b'DEMO RECEIPT\nTOTAL 12.00\n'+bytes.fromhex('1d5600')); s.shutdown(socket.SHUT_WR); s.close()"
```

Refresh the page. A TCP connection is **one job**; close or half-close the sending socket to commit it. Use `--tcp-port 19100` if occupied and point your client at that port. The tool does not implement IPP, USB, LPR, SNMP, bidirectional status queries, or vendor-specific protocols.

On Windows, try a **separate test queue**, not a production printer. For a client/driver that actually sends supported data through RAW TCP, use a Standard TCP/IP port pointed at `127.0.0.1:9100` with RAW protocol; do not expect SNMP or bidirectional status responses. A driver can serialize the print job into some other language, and a browser does not guarantee PDF or XPS bytes on the wire. If the application can save a job to file, import that directly. Native Windows spooler and printer-driver compatibility are not established by the socket tests.

## Local data and limits

- Both listeners bind to IPv4 loopback; don't publish or proxy them on a network. Local users and apps can use the listeners. Only use trusted print inputs.
- Captures live in a temporary folder by default. Use `--store .captures` for a dedicated persistent folder; keep at most 40 jobs, each at most 8 MiB. No telemetry; don't commit real receipts to the repository or send them in issues.
- PDF and XPS inspection is limited to the first 12 page(s)/parts. Blank PDF and trailing-space measurements use the preview resolution and should not be treated as a guarantee of head movement. Fonts and style fidelity for ESC/POS vary between printers.
- This is an emulator for diagnosis, not a complete implementation of any vendor model and not a fiscal receipt validator.

## Test from source

```sh
python -m pip install ".[pdf]"
python -m unittest discover -s tests -v
```

Tests generate their own synthetic data, exercise real loopback TCP/HTTP, and check byte preservation, 58/80/A4 page sizes, blank PDF pages, cuts, raster output, timeout recovery, and persistent-capture retention. No physical printer is needed.

References: [Epson ESC/POS command guide](https://download4.epson.biz/sec_pubs/pos/reference_en/escpos/commands.html), [Microsoft XPS page dimensions](https://learn.microsoft.com/en-us/windows/win32/api/xpsobjectmodel/nf-xpsobjectmodel-ixpsompage-getpagedimensions), [PDFium Python bindings](https://pypdfium2.readthedocs.io/en/stable/python_api.html).

MIT license. Independently implemented; no code or artwork from other printer emulators is included.

## Support this project

If the emulator saved you a roll of paper or an afternoon figuring out why a receipt came out as A4, [support its development on Ko-fi](https://ko-fi.com/otimitare). Contributions help test more formats and drivers. The emulator stays free to use.

## Português

Emulador local para diagnosticar o que o PDV enviou. Veja se o cupom veio em 58 mm, 80 mm ou A4; no PDF, também veja páginas em branco e a sobra aproximada de papel. ESC/POS tem uma prévia parcial; em XPS, a versão atual mostra as dimensões, sem prévia visual. O arquivo original não muda e pode ser baixado. Não precisa de impressora de verdade.

Se o emulador te poupou uma bobina ou uma tarde tentando descobrir por que o cupom saiu em A4, [apoie o projeto no Ko-fi](https://ko-fi.com/otimitare). O apoio ajuda a testar mais formatos e drivers. A ferramenta continua gratuita.
