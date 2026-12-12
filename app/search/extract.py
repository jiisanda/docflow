"""Pull searchable text out of uploaded files."""

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from xml.etree import ElementTree

from app.logs.logger import docflow_logger

# Highlighting in OpenSearch/Elasticsearch fails past ~1M characters by default
# (index.highlight.max_analyzed_offset), and the start of a document is what matters most.
MAX_CHARS = 500_000
# Don't parse huge files in the API process; they're still searchable by name and tags.
MAX_BYTES = 50 * 1024 * 1024

TEXT_TYPES = {"text/plain", "text/csv", "text/markdown", "application/xml"}
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
DOC = "application/msword"
ODF_TYPES = {
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.spreadsheet",
    "application/vnd.oasis.opendocument.presentation",
}
# Office files are zips of XML unpacked in memory: refuse ones that expand absurdly
# (zip bombs). Counted across all the parts read from one file.
MAX_ZIP_XML_BYTES = 100 * 1024 * 1024
_ODF_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_XLSX = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
# Old binary .doc goes through catdoc (installed in the API image). Without it, .doc
# files stay searchable by name and tags only. (antiword was tried first, but it
# refuses short documents.)
CATDOC_TIMEOUT_S = 30
# Word 97-2003 files are OLE compound files. catdoc echoes anything else back as-is,
# so check the signature rather than trusting the upload's declared type.
_OLE_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")


class _ZipXml:
    """Reads XML parts of an Office zip, within one decompressed-size budget."""

    def __init__(self, data: bytes) -> None:
        self.archive = zipfile.ZipFile(io.BytesIO(data))
        self.budget = MAX_ZIP_XML_BYTES

    def names(self, pattern: str) -> list[str]:
        """Part names matching `pattern`, ordered by the number in them (slide2 < slide10)."""
        found = [n for n in self.archive.namelist() if re.fullmatch(pattern, n)]
        return sorted(found, key=lambda n: int(re.sub(r"\D", "", n) or 0))

    def parse(self, name: str) -> ElementTree.Element | None:
        try:
            size = self.archive.getinfo(name).file_size
        except KeyError:
            return None
        self.budget -= size
        if self.budget < 0:
            raise ValueError("decompressed size over the limit")
        return ElementTree.fromstring(self.archive.read(name))


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    parts, total = [], 0
    for page in reader.pages:
        text = page.extract_text() or ""
        parts.append(text)
        total += len(text)
        if total >= MAX_CHARS:
            break
    return "\n".join(parts)


def _docx(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" ".join(cell.text for cell in row.cells))
    return "\n".join(parts)


def _odf(data: bytes) -> str:
    """OpenDocument text, spreadsheets and slides keep their text in content.xml."""
    root = _ZipXml(data).parse("content.xml")
    if root is None:
        return ""
    # Paragraphs and headings hold the text in all three kinds (cells and slides too).
    blocks = (el for el in root.iter() if el.tag in (f"{_ODF_TEXT}p", f"{_ODF_TEXT}h"))
    return "\n".join("".join(el.itertext()) for el in blocks)


def _xlsx(data: bytes) -> str:
    """Sheet names and every text cell. (Numbers and formulas aren't useful to search.)"""
    xml, parts = _ZipXml(data), []
    if (workbook := xml.parse("xl/workbook.xml")) is not None:
        parts += [el.get("name", "") for el in workbook.iter(f"{_XLSX}sheet")]
    # Text cells are stored once in sharedStrings.xml and referenced from the sheets...
    if (shared := xml.parse("xl/sharedStrings.xml")) is not None:
        parts += ["".join(si.itertext()) for si in shared.iter(f"{_XLSX}si")]
    # ...except inline strings, which live in the sheet itself.
    for name in xml.names(r"xl/worksheets/sheet\d+\.xml"):
        if (sheet := xml.parse(name)) is not None:
            parts += ["".join(el.itertext()) for el in sheet.iter(f"{_XLSX}is")]
    return "\n".join(p for p in parts if p)


def _pptx(data: bytes) -> str:
    """Slide text in slide order, then speaker notes."""
    xml, parts = _ZipXml(data), []
    for pattern in (r"ppt/slides/slide\d+\.xml", r"ppt/notesSlides/notesSlide\d+\.xml"):
        for name in xml.names(pattern):
            if (root := xml.parse(name)) is None:
                continue
            for para in root.iter(f"{_DRAWING}p"):
                text = "".join(t.text or "" for t in para.iter(f"{_DRAWING}t"))
                if text.strip():
                    parts.append(text)
    return "\n".join(parts)


def _doc(data: bytes) -> str:
    """Word 97-2003 binary files, via catdoc."""
    if not data.startswith(_OLE_SIGNATURE) or not shutil.which("catdoc"):
        return ""
    with tempfile.NamedTemporaryFile(suffix=".doc", delete=False) as tmp:
        tmp.write(data)
    try:
        result = subprocess.run(
            ["catdoc", "-d", "utf-8", "-w", tmp.name],
            capture_output=True,
            timeout=CATDOC_TIMEOUT_S,
            check=True,
        )
    finally:
        os.unlink(tmp.name)
    return result.stdout.decode("utf-8", errors="replace")


def _json(data: bytes) -> str:
    # Index the values, not the punctuation.
    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                yield str(k)
                yield from walk(v)
        elif isinstance(node, list):
            for v in node:
                yield from walk(v)
        elif node is not None:
            yield str(node)

    try:
        return " ".join(walk(json.loads(data)))
    except ValueError:
        return data.decode("utf-8", errors="replace")


def extract_text(data: bytes, file_type: str | None, name: str = "") -> str:
    """Best effort: returns "" for files without extractable text or on any error."""
    if not data or len(data) > MAX_BYTES:
        return ""
    try:
        if file_type == "application/pdf":
            text = _pdf(data)
        elif file_type == DOCX:
            text = _docx(data)
        elif file_type in ODF_TYPES:
            text = _odf(data)
        elif file_type == XLSX:
            text = _xlsx(data)
        elif file_type == PPTX:
            text = _pptx(data)
        elif file_type == DOC:
            text = _doc(data)
        elif file_type == "application/json":
            text = _json(data)
        elif file_type in TEXT_TYPES or (file_type or "").startswith("text/"):
            text = data.decode("utf-8", errors="replace")
        else:
            return ""
    except Exception as e:  # malformed or encrypted files shouldn't break uploads
        docflow_logger.warning(f"Could not extract text from {name or 'file'}: {e}")
        return ""
    return text.replace("\x00", " ")[:MAX_CHARS]
