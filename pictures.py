"""Bounded inline images for a single manual reply. Never resolve URLs or paths."""
import base64
import binascii
import struct
import zlib

MAX_COUNT = 6
MAX_BYTES = 20 * 1024 * 1024
MAX_REQUEST = 4 * ((MAX_BYTES + 2) // 3) + 524288
PNG = b"\x89PNG\r\n\x1a\n"
LIMIT = "一次最多 6 张图片，合计不超过 20 MB。"
FORMAT = "请使用有效的 PNG、JPEG 或 WebP 图片。"


def mime(data):
    if (data.startswith(PNG + b"\x00\x00\x00\rIHDR") and len(data) >= 57
            and data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")):
        width, height = struct.unpack_from(">II", data, 16)
        if width and height:
            return "image/png"
    if len(data) >= 12 and data.startswith(b"\xff\xd8\xff") and b"\xff\xd9" in data[3:]:
        return "image/jpeg"
    if (len(data) >= 20 and data.startswith(b"RIFF")
            and data[8:16] in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X")
            and int.from_bytes(data[4:8], "little") + 8 == len(data)):
        return "image/webp"
    raise ValueError(FORMAT)


def inline(data):
    if len(data) > MAX_BYTES:
        raise ValueError(LIMIT)
    return "data:" + mime(data) + ";base64," + base64.b64encode(data).decode("ascii")


def validate(images):
    """Verify the envelope and signatures before handing data off to Codex."""
    if not isinstance(images, list) or len(images) > MAX_COUNT:
        raise ValueError(LIMIT)
    left = MAX_BYTES
    for url in images:
        if not isinstance(url, str) or not url.startswith("data:image/"):
            raise ValueError(FORMAT)
        if len(url) > 4 * ((left + 2) // 3) + 32:
            raise ValueError(LIMIT)
        header, _, encoded = url.partition(",")
        if header not in ("data:image/png;base64", "data:image/jpeg;base64",
                          "data:image/webp;base64"):
            raise ValueError(FORMAT)
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError(FORMAT) from None
        left -= len(data)
        if left < 0:
            raise ValueError(LIMIT)
        if header != "data:" + mime(data) + ";base64":
            raise ValueError(FORMAT)
    return tuple(images)


def dib_png(dib):
    """Convert the common Windows clipboard RGB/BGRX bitmap formats to PNG."""
    if len(dib) < 40:
        raise ValueError(FORMAT)
    size, width, height, planes, bits, compression = struct.unpack_from("<IiiHHI", dib)
    colors = struct.unpack_from("<I", dib, 32)[0]
    if (size not in (40, 52, 56, 108, 124) or len(dib) < size or not height
            or width <= 0 or planes != 1 or bits not in (24, 32)
            or compression not in (0, 3) or colors):
        raise ValueError(FORMAT)
    if compression == 3:
        if (len(dib) < 52 or struct.unpack_from("<3I", dib, 40)
                != (0xff0000, 0xff00, 0xff)):
            raise ValueError(FORMAT)
        size = max(size, 52)
    step = bits // 8
    stride = (width * step + 3) & ~3
    rows = abs(height)
    if max(rows, width) > 32768 or width * rows > 32_000_000:
        raise ValueError("截图太大，请缩小后粘贴。")
    if size + stride * rows > len(dib):
        raise ValueError(FORMAT)

    def chunk(label, body):
        return (struct.pack(">I", len(body)) + label + body
                + struct.pack(">I", zlib.crc32(body, zlib.crc32(label))))

    packer = zlib.compressobj(2)
    row = bytearray(1 + 3 * width)
    stream = bytearray()
    for index in (range(rows - 1, -1, -1) if height > 0 else range(rows)):
        start = size + index * stride
        pixels = dib[start:start + step * width]
        row[1::3], row[2::3], row[3::3] = pixels[2::step], pixels[1::step], pixels[0::step]
        stream.extend(packer.compress(row))
        if len(stream) > MAX_BYTES:
            raise ValueError(LIMIT)
    stream.extend(packer.flush())
    header = struct.pack(">2I5B", width, rows, 8, 2, 0, 0, 0)
    return PNG + chunk(b"IHDR", header) + chunk(b"IDAT", stream) + chunk(b"IEND", b"")
