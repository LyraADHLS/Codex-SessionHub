"""Synthetic clipboard bitmaps, file byte bounds and image transport envelopes."""
import base64
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import nativeinput
import pictures


def dib(raw, w=1, h=1, bits=24, compression=0):
    return struct.pack("<IiiHHIIiiII", 40, w, h, 1, bits, compression, len(raw),
                       0, 0, 0, 0) + raw


class Pictures(unittest.TestCase):
    def pixels(self, raw):
        png = pictures.dib_png(raw)
        self.assertTrue(png.startswith(pictures.PNG))
        url = pictures.inline(png)
        self.assertEqual(pictures.validate([url]), (url,))
        self.assertEqual(base64.b64decode(url.split(",")[1]), png)
        return zlib.decompress(png[41:-16])

    def test_rgb24_row_padding_and_bottom_up(self):
        self.assertEqual(self.pixels(dib(bytes([3, 2, 1, 0, 7, 6, 5, 0]), h=2)),
                         bytes([0, 5, 6, 7, 0, 1, 2, 3]))

    def test_top_down_and_alpha_padding(self):
        self.assertEqual(self.pixels(dib(bytes([3, 2, 1, 0, 7, 6, 5, 255]), h=-2, bits=32)),
                         bytes([0, 1, 2, 3, 0, 5, 6, 7]))

    def test_standard_bitfields_and_compact_width(self):
        masks = struct.pack("<III", 0xff0000, 0xff00, 0xff)
        self.assertEqual(self.pixels(dib(masks + bytes([3, 2, 1, 0, 6, 5, 4, 0]),
                                         w=2, bits=32, compression=3)),
                         bytes([0, 1, 2, 3, 4, 5, 6]))

    def test_malformed_header_palette_compression_and_oversize(self):
        for blob in (b"", dib(b"12"), dib(b"", h=0), dib(b"", w=0), dib(b"", bits=8),
                     dib(b"abcd", compression=5), dib(b"", w=10000000),
                     dib(b"0"*24, compression=3), dib(b"", h=8000, w=5000)):
            with self.assertRaises(ValueError):
                pictures.dib_png(blob)

    def test_file_picker_respects_remaining_bytes_before_allocation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pictures, "MAX_BYTES", 8):
            path = Path(tmp) / "tiny"
            path.write_bytes(b"abcd")
            self.assertEqual(nativeinput.read_files([path, path], 4, 0), [b"abcd", b"abcd"])
            with self.assertRaises(ValueError):
                nativeinput.read_files([path, path], 4, 1)
            with self.assertRaises(ValueError):
                nativeinput.read_files([path], 6, 0)

    def test_reject_truncated_or_spoofed_payload(self):
        png = pictures.dib_png(dib(b"abcd"))
        for raw in (png[:-2], b"<svg></svg>", b"RIFF1234WEBPVP8LX", b"\xff\xd8\xff"):
            with self.assertRaises(ValueError):
                pictures.inline(raw)
        with self.assertRaises(ValueError):
            pictures.validate([pictures.inline(png).replace("image/png", "image/webp")])
