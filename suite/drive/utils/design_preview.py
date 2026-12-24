"""Read embedded artwork without invoking a CAD application."""

import os
import struct
import zipfile
from io import BytesIO
from pathlib import Path

from PIL import Image

EMBEDDED = {".dwg", ".cdr", ".psd"}
MAX_BYTES = 8 * 1024**2
DWG_SENTINEL = bytes.fromhex("1f256d07d43628289d57ca3f9d44102b")


def extension(doc):
    return Path(getattr(doc, "file_name", None) or getattr(doc, "file_url", None) or "").suffix.lower()


def read_preview(path, suffix):
    try:
        with open(path, "rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if suffix == ".dwg":
                return _dwg(stream, size)
            if suffix == ".cdr":
                return _cdr(stream, size)
            if suffix == ".psd" and size <= 64 * 1024**2:
                return _decode(stream, ["PSD"])
    except (OSError, ValueError, EOFError, SyntaxError, struct.error, zipfile.BadZipFile, Image.DecompressionBombError):
        return None


def _decode(stream, formats):
    with Image.open(stream, formats=formats) as image:
        if image.width * image.height > 16_000_000 or max(image.size) > 16384:
            return None
        image.thumbnail((512, 512))
        return image.convert("RGBA")


def _dwg(stream, size):
    header = stream.read(17)
    if not header.startswith(b"AC10") or len(header) != 17:
        return None
    stream.seek(int.from_bytes(header[13:17], "little"))
    section = stream.read(21)
    if len(section) != 21 or section[:16] != DWG_SENTINEL or section[20] > 16:
        return None
    entries = stream.read(9 * section[20])
    for kind, offset, length in struct.iter_unpack("<BII", entries):
        if kind not in (2, 6) or not 24 <= length <= MAX_BYTES or offset + length > size:
            continue
        stream.seek(offset)
        return _decode(BytesIO(stream.read(length)), ["DIB", "PNG"])


def _cdr(stream, size):
    if stream.read(4) != b"PK\x03\x04" or size < 22:
        return None
    # Bound the central directory before ZipFile builds its member list.
    stream.seek(-min(size, 65557), os.SEEK_END)
    tail = stream.read()
    index = tail.rfind(b"PK\x05\x06")
    if index < 0 or b"PK\x06\x07" in tail[max(0, index - 20):index]:
        return None
    count, length = struct.unpack_from("<HI", tail, index + 10)
    if count > 4096 or length > 1024**2:
        return None
    with zipfile.ZipFile(stream) as archive:
        for item in archive.infolist():
            name = item.filename.lower()
            if "preview" not in name or not name.endswith((".png", ".bmp", ".jpg", ".jpeg")):
                continue
            if item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                continue
            if max(item.file_size, item.compress_size) <= MAX_BYTES:
                return _decode(BytesIO(archive.read(item)), ["PNG", "BMP", "JPEG"])
