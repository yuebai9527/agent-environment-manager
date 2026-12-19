"""Local image references and Windows thumbnail rendering for terminal messages."""

import ctypes as c
from functools import lru_cache
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid


# Restrict automatic previews to local drive paths. A pasted UNC name must not
# cause a network request just because it appears in a draft.
IMAGE_PATH = re.compile(
    r"""(?P<quote>["']?)(?P<path>[A-Z]:[\\/](?:(?![A-Z]:)[^<>"|?*:\r\n]){1,2048}?\.(?:png|jpe?g|bmp|gif|tiff?))(?P=quote)(?![A-Za-z0-9_./\\])""",
    re.IGNORECASE,
)


def image_refs(text):
    return [(m.start(), m.end(), m["path"]) for m in IMAGE_PATH.finditer(text)]


def local_image(path):
    path = Path(path)
    if not path.is_absolute() or not re.fullmatch(r"[a-zA-Z]:", path.drive):
        return False
    drive_type = c.windll.kernel32.GetDriveTypeW
    drive_type.argtypes = [c.c_wchar_p]
    if drive_type(path.anchor) not in (2, 3, 5, 6):
        return False
    if not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        return False
    with path.open("rb") as stream:
        return stream.read(8).startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a",
                                          b"BM", b"II*\x00", b"MM\x00*"))


@lru_cache(maxsize=1)
def graphics_api():
    # Start GDI+ once per process. Use the system codecs, no pip dependency.
    dll = c.WinDLL("gdiplus")
    pointer, integer = c.c_void_p, c.c_int
    for name, args in {
        "GdiplusStartup": [pointer, pointer, pointer],
        "GdipLoadImageFromFile": [c.c_wchar_p, pointer],
        "GdipGetImageWidth": [pointer, pointer],
        "GdipGetImageHeight": [pointer, pointer],
        "GdipCreateBitmapFromScan0": [integer, integer, integer, integer, pointer, pointer],
        "GdipGetImageGraphicsContext": [pointer, pointer],
        "GdipSetInterpolationMode": [pointer, integer],
        "GdipDrawImageRectI": [pointer, pointer, integer, integer, integer, integer],
        "GdipSaveImageToFile": [pointer, c.c_wchar_p, pointer, pointer],
        "GdipDeleteGraphics": [pointer],
        "GdipDisposeImage": [pointer],
    }.items():
        getattr(dll, name).argtypes = args
    token = c.c_size_t()
    startup = (c.c_size_t * 4)(1, 0, 0, 0)
    if dll.GdiplusStartup(c.byref(token), startup, None):
        raise OSError("GDI+ unavailable")
    return dll


def render_image(path, width=240, height=160):
    """Return a bounded PNG, also usable as a Tk PhotoImage."""
    if not local_image(path):
        raise OSError("Image unavailable")
    api = graphics_api()
    image, bitmap, drawing = c.c_void_p(), c.c_void_p(), c.c_void_p()
    w, h = c.c_uint(), c.c_uint()
    try:
        if (api.GdipLoadImageFromFile(str(path), c.byref(image)) or
                api.GdipGetImageWidth(image, c.byref(w)) or api.GdipGetImageHeight(image, c.byref(h)) or
                not 0 < w.value * h.value <= 80_000_000):
            raise OSError("Unsupported image")
        scale = min(width / w.value, height / h.value, 1)
        x, y = max(1, round(scale * w.value)), max(1, round(scale * h.value))
        if (api.GdipCreateBitmapFromScan0(x, y, 0, 0x26200A, None, c.byref(bitmap)) or
                api.GdipGetImageGraphicsContext(bitmap, c.byref(drawing)) or
                api.GdipSetInterpolationMode(drawing, 7) or
                api.GdipDrawImageRectI(drawing, image, 0, 0, x, y)):
            raise OSError("Image conversion failed")
        encoder = c.create_string_buffer(uuid.UUID("557cf406-1a04-11d3-9a73-0000f81ef32e").bytes_le)
        with tempfile.TemporaryDirectory(prefix="wt-image-") as folder:
            out = Path(folder) / "preview.png"
            if api.GdipSaveImageToFile(bitmap, str(out), encoder, None):
                raise OSError("PNG encoding failed")
            return out.read_bytes()
    finally:
        if drawing:
            api.GdipDeleteGraphics(drawing)
        if bitmap:
            api.GdipDisposeImage(bitmap)
        if image:
            api.GdipDisposeImage(image)


def reveal_image(path):
    if not local_image(path):
        raise OSError("Image unavailable")
    subprocess.Popen([os.path.join(os.environ["SystemRoot"], "explorer.exe"), "/select,", str(path)])
