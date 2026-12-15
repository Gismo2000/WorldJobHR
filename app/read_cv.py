"""Parse a bounded upload in a separate process. No Office automation or macros."""

import io
import os
import re
import struct
import sys
import zipfile
from pathlib import Path

from defusedxml import ElementTree


def docx(data):
    parts = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = archive.infolist()
        if len(files) > 2000 or sum(f.file_size for f in files) > 60_000_000:
            raise ValueError
        if "word/document.xml" not in archive.namelist():
            raise ValueError
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        for f in files:
            if not re.fullmatch(r"word/(document|header\d+|footer\d+)\.xml", f.filename):
                continue

            for event, elem in ElementTree.iterparse(io.BytesIO(archive.read(f)), events=("end",)):
                if elem.tag == ns + "t":
                    parts.append(elem.text or "")
                elif elem.tag in (ns + "p", ns + "br", ns + "tab"):
                    parts.append("\n")
    return "".join(parts)


def legacy_doc(data):
    """Word 97–2003 CLX piece table, main text only."""
    import olefile

    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        word = ole.openstream("WordDocument").read()
        flags = struct.unpack_from("<H", word, 10)[0]
        if flags & 0x100:
            raise ValueError
        table = ole.openstream("1Table" if flags & 0x200 else "0Table").read()
        n = struct.unpack_from("<I", word, 76)[0]
        start, size = struct.unpack_from("<II", word, 418)
        clx = table[start : start + size]
        pos = 0
        while clx[pos] == 1:
            pos += 3 + struct.unpack_from("<H", clx, pos + 1)[0]
        if clx[pos] != 2 or not 0 < n <= 250000:
            raise ValueError
        length = struct.unpack_from("<I", clx, pos + 1)[0]
        pieces = clx[pos + 5 : pos + 5 + length]
        count = (length - 4) // 12
        if not 0 < count < 20000:
            raise ValueError
        out = []
        for i in range(count):
            a, b = struct.unpack_from("<II", pieces, 4 * i)
            if a >= n:
                break
            if b <= a:
                raise ValueError
            fc = struct.unpack_from("<I", pieces, 4 * (count + 1) + 8 * i + 2)[0]
            compressed = bool(fc & 0x40000000)
            offset = (fc & 0x3FFFFFFF) // (2 if compressed else 1)
            raw = word[offset : offset + (min(b, n) - a) * (1 if compressed else 2)]
            out.append(raw.decode("cp1251" if compressed else "utf-16le", errors="replace"))
        return re.sub(r"\x13[^\x14\x15]*[\x14\x15]", "", "".join(out))


def pdf(data):
    import pypdfium2 as pdfium

    result = []
    with pdfium.PdfDocument(data) as document:
        if len(document) > 20:
            raise ValueError
        for page in document:
            txt = page.get_textpage().get_text_bounded()
            if len(re.sub(r"\W", "", txt)) < 25:
                tessdata = Path(".runtime/tessdata").resolve()
                if not (tessdata / "rus.traineddata").exists():
                    raise ValueError
                os.environ["TESSDATA_PREFIX"] = str(tessdata)
                import tesserocr

                scale = min(3, 2400 / max(page.get_size()))
                image = page.render(scale=scale).to_pil().convert("RGB")
                with tesserocr.PyTessBaseAPI(path=str(tessdata), lang="rus+eng") as api:
                    api.SetImage(image)
                    txt = api.GetUTF8Text()
            result.append(txt)
            page.close()
    return "\n".join(result)


if __name__ == "__main__":
    try:
        text = {".docx": docx, ".doc": legacy_doc, ".pdf": pdf}[sys.argv[1]](
            sys.stdin.buffer.read()
        )
        text = re.sub(r"[\x00-\x09\x0b-\x1f]+", "\n", text)
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        if len(re.findall(r"[^\W\d_]", text)) < 20:
            sys.exit(2)
        if len(text) > 30000:
            sys.exit(3)
        sys.stdout.buffer.write(text.encode("utf-8"))
    except Exception:  # noqa: BLE001 - malformed documents must not leak content to logs
        sys.exit(1)
