"""Bounded inspection of supported receipt formats without executing print jobs."""
from __future__ import annotations
import hashlib
import io
import math
import re
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from defusedxml.ElementTree import fromstring

MAX_JOB = 8 * 1024 * 1024
PREVIEW_PAGES = 12
XPS_NAMESPACES = {
    "{http://schemas.microsoft.com/xps/2005/06}FixedPage",
    "{http://schemas.openxps.org/oxps/v1.0}FixedPage",
}


@dataclass
class Inspection:
    kind: str
    pages: list[dict] = field(default_factory=list)
    blocks: list[tuple[str, str | bytes]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def width_note(mm: float) -> str:
    if abs(mm - 58) <= 2:
        return "58 mm"
    if abs(mm - 80) <= 2:
        return "80 mm"
    if abs(mm - 210) <= 2:
        return "largura A4"
    return "outro formato"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def png_mono(raw: bytes, width_bytes: int, height: int) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))
    header = struct.pack(">IIBBBBB", width_bytes * 8, height, 1, 0, 0, 0, 0)
    stride = width_bytes
    rows = b"".join(b"\0" + bytes(b ^ 255 for b in raw[i:i + stride]) for i in range(0, len(raw), stride))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def receipt(data: bytes, default_encoding: str = "cp860") -> Inspection:
    out = Inspection("ESC/POS ou texto")
    code_pages = {0: "cp437", 2: "cp850", 3: "cp860", 16: "cp1252", 19: "cp858"}
    grammar = {b"\x1b@": 2, b"\x1ba": 3, b"\x1bE": 3, b"\x1b-": 3,
               b"\x1b!": 3, b"\x1b2": 2, b"\x1b3": 3, b"\x1bd": 3,
               b"\x1bt": 3, b"\x1bp": 5, b"\x1d!": 3, b"\x1dB": 3}
    enc, buf, chars, graphs, i = default_encoding, bytearray(), 0, 0, 0

    def flush():
        nonlocal chars
        if buf:
            value = bytes(buf).decode(enc, errors="replace")
            if chars < 32000:
                out.blocks.append(("text", value[:32000 - chars]))
            chars += len(value)
            buf.clear()

    def warn(message):
        if len(out.warnings) < 20 and message not in out.warnings:
            out.warnings.append(message)

    while i < len(data):
        x = data[i]
        if data.startswith(b"\x1dv0", i):
            flush()
            if i + 8 > len(data):
                warn("Cabeçalho de imagem truncado.")
                break
            mode, w, h = struct.unpack_from("<BHH", data, i + 3)
            n = w * h
            if i + 8 + n > len(data):
                warn("Imagem truncada.")
                break
            if 0 < w <= 128 and 0 < h <= 4096 and graphs < 12 and mode in (0, 1, 2, 3, 48, 49, 50, 51):
                out.blocks.append(("image", png_mono(data[i + 8:i + 8 + n], w, h)))
                graphs += 1
                if mode not in (0, 48):
                    warn("Prévia de raster em escala básica; modo ampliado não simulado.")
            else:
                warn("Imagem ignorada: modo ou dimensão fora do limite da prévia.")
            i += 8 + n
        elif data.startswith((b"\x1d(k", b"\x1d(L"), i):
            if i + 5 > len(data):
                warn("Bloco QR ou gráfico truncado.")
                break
            n = int.from_bytes(data[i + 3:i + 5], "little")
            if i + 5 + n > len(data):
                warn("Bloco QR ou gráfico truncado.")
                break
            warn("QR ou gráfico estendido foi preservado no original, mas não aparece na prévia.")
            i += 5 + n
        elif data.startswith(b"\x1dV", i):
            if i + 3 > len(data):
                warn("Comando de corte truncado.")
                break
            flush()
            mode = data[i + 2]
            n = 4 if mode in (65, 66, 97, 98, 103, 104) else 3
            if i + n > len(data):
                warn("Comando de corte truncado.")
                break
            if len(out.blocks) < 400:
                out.blocks.append(("cut", "Corte"))
            i += n
        elif x in (27, 28, 29, 16):
            command = data[i:i + 2]
            n = grammar.get(command)
            if n is None:
                warn(f"Comando não suportado perto do byte {i}; prévia parcial. Consulte o original.")
                break
            if i + n > len(data):
                warn("Comando truncado.")
                break
            if command == b"\x1bt":
                flush()
                cp = data[i + 2]
                enc = code_pages.get(cp, default_encoding)
                if cp not in code_pages:
                    warn(f"Tabela de caracteres {cp} não suportada; usada a codificação inicial.")
            elif command == b"\x1b@":
                flush()
                enc = default_encoding
            elif command == b"\x1bd" and len(buf) < 32000:
                buf.extend(b"\n" * min(data[i + 2], 30))
            i += n
        else:
            if len(buf) < 32001 and (x >= 32 and x != 127 or x in (9, 10)):
                buf.append(x)
            i += 1
        if len(out.blocks) >= 400:
            warn("Prévia limitada a 400 blocos.")
            break
    flush()
    if chars > 32000:
        warn("Prévia limitada a 32.000 caracteres.")
    if not out.blocks:
        warn("Nenhum conteúdo apareceu na prévia.")
    return out


def inspect_pdf(data: bytes, render_index: int | None = None) -> Inspection:
    out = Inspection("PDF")
    try:
        import pypdfium2 as pdfium
        from PIL import ImageChops
    except ImportError:
        out.warnings.append("Instale o extra [pdf] para inspecionar PDFs.")
        return out
    try:
        with pdfium.PdfDocument(data) as doc:
            count = len(doc)
            if count > PREVIEW_PAGES:
                out.warnings.append(f"{count} páginas no original; prévia das primeiras {PREVIEW_PAGES}.")
            indexes = range(min(count, PREVIEW_PAGES)) if render_index is None else [render_index]
            for idx in indexes:
                if not 0 <= idx < min(count, PREVIEW_PAGES):
                    raise ValueError("Página fora do limite.")
                page = doc[idx]
                try:
                    w, h = page.get_size()
                    if not all(math.isfinite(v) and 0 < v <= 14400 for v in (w, h)):
                        out.warnings.append(f"Página {idx + 1}: dimensão não suportada.")
                        continue
                    scale = min(2.0 if render_index is not None else 1.0, 1600 / max(w, h))
                    bitmap = page.render(scale=scale)
                    try:
                        image = bitmap.to_pil().convert("RGB")
                        bg = image.copy()
                        bg.paste((255, 255, 255), (0, 0, image.width, image.height))
                        bounds = ImageChops.difference(image, bg).getbbox()
                        tail = (image.height - bounds[3]) / image.height * h * 25.4 / 72 if bounds else None
                        out.pages.append({"index": idx + 1, "width": w * 25.4 / 72,
                                          "height": h * 25.4 / 72, "blank": bounds is None, "tail": tail})
                        if render_index is not None:
                            stream = io.BytesIO()
                            image.save(stream, "PNG")
                            out.blocks.append(("image", stream.getvalue()))
                    finally:
                        bitmap.close()
                finally:
                    page.close()
    except Exception:
        out.warnings.append("Não foi possível inspecionar todas as páginas do PDF.")
    return out


def inspect_xps(data: bytes) -> Inspection:
    out = Inspection("XPS")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            entries = z.infolist()
            if len(entries) > 2000:
                raise ValueError("Limite de arquivos do pacote excedido.")
            names = {e.filename for e in entries}
            if "[Content_Types].xml" not in names:
                return Inspection("ZIP", warnings=["Arquivo ZIP preservado; não identificado como XPS."])
            parts = [e for e in entries if e.filename.lower().endswith(".fpage")]
            if not parts:
                return Inspection("ZIP", warnings=["Nenhuma página XPS reconhecida."])
            for idx, entry in enumerate(parts[:PREVIEW_PAGES], 1):
                if entry.file_size > 1024 * 1024:
                    out.warnings.append(f"Parte {idx} acima do tamanho da prévia.")
                    continue
                root = fromstring(z.read(entry))
                if root.tag not in XPS_NAMESPACES:
                    out.warnings.append(f"Parte {idx} não é FixedPage.")
                    continue
                width, height = (float(root.attrib[k]) * 25.4 / 96 for k in ("Width", "Height"))
                if not all(math.isfinite(v) and 0 < v <= 5080 for v in (width, height)):
                    raise ValueError("Dimensão fora do intervalo.")
                out.pages.append({"index": idx, "part": entry.filename, "width": width, "height": height})
            if len(parts) > PREVIEW_PAGES:
                out.warnings.append(f"{len(parts)} partes detectadas; listadas as primeiras {PREVIEW_PAGES}.")
            out.warnings.append("XPS: inspeção de dimensões por parte, na ordem do ZIP; sem renderização, diagnóstico de branco ou ordem de impressão.")
    except Exception:
        out.warnings.append("Não foi possível inspecionar todas as partes do XPS.")
    return out


def inspect(data: bytes, encoding: str = "cp860") -> Inspection:
    if b"%PDF-" in data[:1024]:
        return inspect_pdf(data)
    if data.startswith(b"PK\x03\x04"):
        return inspect_xps(data)
    if not data or len(data) > MAX_JOB:
        return Inspection("Desconhecido", warnings=["Carga vazia ou acima do limite."])
    if re.match(rb"^(GET|POST|PUT|OPTIONS|HEAD)\s[^\r\n]{1,200}\sHTTP/1\.[01]", data):
        return Inspection("HTTP", warnings=["Esta é uma requisição HTTP, não um cupom RAW."])
    return receipt(data, encoding)
