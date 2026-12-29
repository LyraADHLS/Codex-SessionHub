"""Shared Win32 bindings. GDI+ starts only on first use by a native image."""
import atexit
import ctypes as C
from ctypes import wintypes as W
from functools import lru_cache
from pathlib import Path


def bind(fn, result, *args):
    fn.argtypes, fn.restype = args, result


class _Startup(C.Structure):
    _fields_ = [("version", W.UINT), ("debug", C.c_void_p),
                ("background", W.BOOL), ("codecs", W.BOOL)]


@lru_cache(maxsize=1)
def imager():
    gdip, shell = C.WinDLL("gdiplus"), C.WinDLL("shlwapi")
    ptr, out, num = C.c_void_p, C.POINTER(C.c_void_p), C.c_int
    bind(shell.SHCreateMemStream, ptr, C.c_char_p, W.UINT)
    bind(gdip.GdiplusStartup, num, out, C.POINTER(_Startup), ptr)
    bind(gdip.GdiplusShutdown, None, ptr)
    bind(gdip.GdipLoadImageFromFile, num, W.LPCWSTR, out)
    bind(gdip.GdipSetInterpolationMode, num, ptr, num)
    bind(gdip.GdipSetPixelOffsetMode, num, ptr, num)
    bind(gdip.GdipLoadImageFromStream, num, ptr, out)
    bind(gdip.GdipGetImageWidth, num, ptr, C.POINTER(W.UINT))
    bind(gdip.GdipGetImageHeight, num, ptr, C.POINTER(W.UINT))
    bind(gdip.GdipGetImageThumbnail, num, ptr, num, num, out, ptr, ptr)
    bind(gdip.GdipDisposeImage, num, ptr)
    bind(gdip.GdipCreateFromHDC, num, W.HDC, out)
    bind(gdip.GdipDrawImageRectI, num, ptr, ptr, num, num, num, num)
    bind(gdip.GdipSetSmoothingMode, num, ptr, num)
    bind(gdip.GdipCreateSolidFill, num, W.DWORD, out)
    bind(gdip.GdipFillEllipse, num, ptr, ptr, *([C.c_float] * 4))
    bind(gdip.GdipDeleteBrush, num, ptr)
    bind(gdip.GdipDeleteGraphics, num, ptr)
    token = ptr()
    if gdip.GdiplusStartup(C.byref(token), C.byref(_Startup(1, None, False, True)), None):
        raise OSError("无法启动图片预览")
    atexit.register(gdip.GdiplusShutdown, token)
    return gdip, shell


class Artwork:
    """Use bundled artwork only. Dispose decoded bitmaps when the panel hides."""
    names = ("mark", "horizon", "spark")

    def __init__(self):
        self.bitmaps = {}

    def get(self, name):
        if name not in self.names:
            raise KeyError(name)
        if name not in self.bitmaps:
            path = Path(__file__).resolve().parent / "art" / (name + ".png")
            image = C.c_void_p()
            if imager()[0].GdipLoadImageFromFile(str(path), C.byref(image)):
                raise OSError("悬浮窗图片读取失败")
            self.bitmaps[name] = image
        return self.bitmaps[name]

    def paint(self, dc, name, x, y, w, h):
        ctx = C.c_void_p()
        try:
            image = self.get(name)
            g = imager()[0]
            if g.GdipCreateFromHDC(dc, C.byref(ctx)):
                return False
            try:
                g.GdipSetInterpolationMode(ctx, 7)  # High-quality bicubic
                g.GdipSetPixelOffsetMode(ctx, 4)    # Sample around pixel centers
                return not g.GdipDrawImageRectI(ctx, image, x, y, w, h)
            finally:
                g.GdipDeleteGraphics(ctx)
        except (OSError, AttributeError):
            return False

    @staticmethod
    def ellipse(dc, x, y, w, h, rgb):
        """Anti-alias small indicators at fractional Windows display scales."""
        ctx, brush = C.c_void_p(), C.c_void_p()
        try:
            g = imager()[0]
            if g.GdipCreateFromHDC(dc, C.byref(ctx)):
                return False
            try:
                g.GdipSetSmoothingMode(ctx, 4)
                g.GdipSetPixelOffsetMode(ctx, 4)
                if g.GdipCreateSolidFill(0xFF000000 | rgb, C.byref(brush)):
                    return False
                try:
                    return not g.GdipFillEllipse(ctx, brush, x, y, w, h)
                finally:
                    g.GdipDeleteBrush(brush)
            finally:
                g.GdipDeleteGraphics(ctx)
        except (OSError, AttributeError):
            return False

    def close(self):
        for image in self.bitmaps.values():
            imager()[0].GdipDisposeImage(image)
        self.bitmaps.clear()
