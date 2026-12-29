"""Small in-memory Windows previews. Keep the original bytes for submission."""
import ctypes as C
from ctypes import wintypes as W

from winpaint import imager


def load(data):
    """Return an independent thumbnail, freeing the decoder and stream immediately."""
    if data[:4] == b"RIFF":  # The standard GDI+ decoders do not include WebP.
        return None
    try:
        g, shell = imager()
    except (OSError, AttributeError):
        return None
    stream = shell.SHCreateMemStream(data, len(data))
    if not stream:
        return None
    src, thumb = C.c_void_p(), C.c_void_p()
    width, height = W.UINT(), W.UINT()
    try:
        if (g.GdipLoadImageFromStream(stream, C.byref(src))
                or g.GdipGetImageWidth(src, C.byref(width))
                or g.GdipGetImageHeight(src, C.byref(height))
                or not width.value or not height.value):
            raise ValueError("图片无法打开，请换一张。")
        w, h = width.value, height.value
        if w * h > 40_000_000:
            return None
        scale = min(1., 120 / max(w, h))
        if g.GdipGetImageThumbnail(src, max(1, round(w * scale)), max(1, round(h * scale)),
                                   C.byref(thumb), None, None):
            return None
        return thumb, w, h
    finally:
        if src.value:
            g.GdipDisposeImage(src)
        table = C.cast(stream, C.POINTER(C.POINTER(C.c_void_p))).contents
        C.WINFUNCTYPE(W.ULONG, C.c_void_p)(table[2])(stream)  # IUnknown::Release


def dispose(image):
    if image:
        imager()[0].GdipDisposeImage(image[0])


def paint(canvas, image, x, y, width, height):
    if not image:
        return False
    g, _ = imager()
    graphics = C.c_void_p()
    if g.GdipCreateFromHDC(canvas.dc, C.byref(graphics)):
        return False
    try:
        thumb, w, h = image
        scale = min(width / w, height / h)
        w, h = max(1, w * scale), max(1, h * scale)
        box = (x + (width - w) / 2, y + (height - h) / 2, w, h)
        return not g.GdipDrawImageRectI(graphics, thumb, *(round(v * canvas.scale) for v in box))
    finally:
        g.GdipDeleteGraphics(graphics)
