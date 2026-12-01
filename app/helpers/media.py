import io
from typing import BinaryIO, NamedTuple

import magic
from PIL import Image, ImageOps

# Protect worker memory against decompression bombs while allowing standard high-res photos.
Image.MAX_IMAGE_PIXELS = 25_000_000


class FileType(NamedTuple):
    mime_type: str
    ext: str


def detect_file_type(source: BinaryIO) -> FileType:
    pos = source.tell()
    try:
        header = source.read(8192)
    finally:
        source.seek(pos)

    if not header:
        raise ValueError("Empty stream")

    mime_type = magic.from_buffer(header, mime=True)
    raw_ext = magic.Magic(extension=True).from_buffer(header)  # type: ignore[call-arg]
    ext = "" if raw_ext == "???" else raw_ext.split("/")[0]
    return FileType(mime_type=mime_type, ext=ext)


def optimize_image(source: BinaryIO) -> io.BytesIO:
    source.seek(0)
    with Image.open(source) as img:
        img = ImageOps.exif_transpose(img)
        img.thumbnail((1600, 900), Image.Resampling.LANCZOS)

        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")

        output = io.BytesIO()
        img.save(output, format="WEBP", quality=80, method=4)
        output.seek(0)
        return output
