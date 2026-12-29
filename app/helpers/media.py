import io
from typing import BinaryIO, NamedTuple

import magic
from PIL import Image, ImageOps

# Protect worker memory against decompression bombs while allowing standard high-res photos.
Image.MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_DIMENSION = 1600
WEBP_QUALITY = 80
WEBP_METHOD = 4

MIME_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/avif": "avif",
    "application/pdf": "pdf",
}


class FileType(NamedTuple):
    mime_type: str
    ext: str


class OptimizedImage(NamedTuple):
    data: io.BytesIO
    width: int
    height: int


def detect_file_type(source: BinaryIO) -> FileType:
    pos = source.tell()
    try:
        header = source.read(8192)
    finally:
        source.seek(pos)

    if not header:
        raise ValueError("Empty stream")

    mime_type = magic.from_buffer(header, mime=True)
    ext = MIME_EXTENSIONS.get(mime_type, "")
    return FileType(mime_type=mime_type, ext=ext)


def optimize_image(
    source: BinaryIO,
    max_size: tuple[int, int] = (MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION),
    quality: int = WEBP_QUALITY,
) -> OptimizedImage:
    source.seek(0)
    with Image.open(source) as img:
        img = ImageOps.exif_transpose(img)
        img.thumbnail(max_size, Image.Resampling.LANCZOS)

        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")

        width, height = img.size
        output = io.BytesIO()
        img.save(output, format="WEBP", quality=quality, method=WEBP_METHOD)
        output.seek(0)
        return OptimizedImage(data=output, width=width, height=height)
