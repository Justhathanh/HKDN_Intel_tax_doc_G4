"""Kiểm tra file khi tải lên (ING 03, giới hạn ở mục 2 của RFP).

Chưa có quét mã độc và sandbox: thuộc story riêng. Quét nội dung PDF chỉ là lớp cơ bản,
không thay thế ClamAV.
"""
import io
import logging
import re
import warnings
from dataclasses import dataclass
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException
from PIL import Image
from pypdf import PdfReader
from pypdf.generic import DictionaryObject, ArrayObject, IndirectObject

# Parser warnings can contain untrusted PDF token text. Keep only our fixed verdict codes.
_pdf_logger = logging.getLogger("pypdf")
_pdf_logger.addHandler(logging.NullHandler())
_pdf_logger.propagate = False

MAX_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 30
EXTENSIONS = {"pdf": "pdf", "jpg": "jpg", "jpeg": "jpg", "png": "png", "xml": "xml"}
MIME = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png", "xml": "application/xml"}
_ACTIVE_PDF = re.compile(rb"/(JavaScript|JS|Launch|EmbeddedFiles)\b")


@dataclass
class Verdict:
    ok: bool
    kind: str | None = None
    reason: str | None = None
    quarantine: bool = False
    page_count: int | None = None


def sniff(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith((b"PK\x03\x04", b"Rar!", b"7z\xbc\xaf", b"\x1f\x8b")):
        return "archive"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):  # XML UTF-16 có BOM
        return "xml" if data[:256].decode("utf-16", "ignore").lstrip().startswith("<") else None
    if data[:256].lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
        return "xml"
    return None


_ACTIVE_KEYS = {"/JS", "/JavaScript", "/Launch", "/EmbeddedFiles", "/EF", "/RichMedia", "/AA", "/XFA"}
_ACTIVE_ACTIONS = {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/GoToR", "/Rendition", "/RichMediaExecute"}


def _pdf_has_active_objects(reader, root):
    stack, seen_refs, seen_objects = [root], set(), set()
    count = 0
    while stack:
        obj = stack.pop()
        count += 1
        if count > 100_000:
            raise ValueError("pdf_object_limit")
        if isinstance(obj, IndirectObject):
            ref = (obj.idnum, obj.generation)
            if ref in seen_refs:
                continue
            seen_refs.add(ref)
            stack.append(obj.get_object())
        elif isinstance(obj, (DictionaryObject, ArrayObject)):
            if id(obj) in seen_objects:
                continue
            seen_objects.add(id(obj))
            if isinstance(obj, DictionaryObject):
                if _ACTIVE_KEYS.intersection(obj.keys()) or obj.get("/S") in _ACTIVE_ACTIONS:
                    return True
                stack.extend(obj.values())
            else:
                stack.extend(obj)
    return False


def _inspect_pdf(data: bytes) -> Verdict:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return Verdict(False, reason="password_protected")
        pages = len(reader.pages)
        root = reader.trailer["/Root"].get_object()
        names = root.get("/Names")
        names = names.get_object() if names is not None else {}
        active = _pdf_has_active_objects(reader, root)
    except Exception:
        return Verdict(False, reason="corrupt_file")
    if pages == 0:
        return Verdict(False, reason="corrupt_file")
    if pages > MAX_PDF_PAGES:
        return Verdict(False, reason="too_many_pages")
    if active or _ACTIVE_PDF.search(data) or "/JavaScript" in names or "/EmbeddedFiles" in names:
        return Verdict(False, reason="active_content", quarantine=True)
    return Verdict(True, kind="pdf", page_count=pages)


def _inspect_image(data: bytes, kind: str) -> Verdict:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.width > 5000 or image.height > 5000 or image.width * image.height > 20_000_000:
                    return Verdict(False, reason="image_too_large")
                if image.format != {"jpg": "JPEG", "png": "PNG"}[kind] or getattr(image, "n_frames", 1) != 1:
                    return Verdict(False, reason="corrupt_file")
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                image.load()
    except Exception:
        return Verdict(False, reason="corrupt_file")
    return Verdict(True, kind=kind, page_count=1)


def _inspect_xml(data: bytes) -> Verdict:
    try:
        SafeET.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException:
        return Verdict(False, reason="unsafe_xml", quarantine=True)
    except ParseError:
        return Verdict(False, reason="corrupt_file")
    return Verdict(True, kind="xml")


def inspect(name: str, data: bytes) -> Verdict:
    if not data:
        return Verdict(False, reason="empty_file")
    if len(data) > MAX_BYTES:
        return Verdict(False, reason="file_too_large")
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    kind = sniff(data)
    if kind == "archive":
        return Verdict(False, reason="archive_not_supported")
    if ext not in EXTENSIONS or kind is None:
        return Verdict(False, reason="unsupported_format")
    if EXTENSIONS[ext] != kind:
        return Verdict(False, reason="extension_content_mismatch", quarantine=True)
    if kind == "pdf":
        return _inspect_pdf(data)
    if kind == "xml":
        return _inspect_xml(data)
    return _inspect_image(data, kind)
