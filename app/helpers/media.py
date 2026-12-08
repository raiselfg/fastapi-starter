import io
import zipfile
from pathlib import Path
from typing import BinaryIO, NamedTuple

import magic
from PIL import Image, ImageOps

# Protect worker memory against decompression bombs while allowing standard high-res photos.
Image.MAX_IMAGE_PIXELS = 25_000_000

ZIP_CONTAINER_MIMES = frozenset(
    {
        "application/zip",
        "application/x-zip-compressed",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.oasis.opendocument.spreadsheet",
        "application/vnd.oasis.opendocument.presentation",
        "application/epub+zip",
    }
)

MIME_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/avif": "avif",
    "application/pdf": "pdf",
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "text/plain": "txt",
    "text/csv": "csv",
    "application/csv": "csv",
    "text/tab-separated-values": "tsv",
    "text/markdown": "md",
    "application/epub+zip": "epub",
}

TEXT_EXTENSION_TYPES = {
    ".csv": ("text/csv", "csv"),
    ".tsv": ("text/tab-separated-values", "tsv"),
    ".md": ("text/markdown", "md"),
    ".markdown": ("text/markdown", "md"),
}

PACKAGE_MIMETYPES = {
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/epub+zip": "epub",
}

OOXML_ENTRYPOINTS = {
    "word/document.xml": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "docx",
    ),
    "xl/workbook.xml": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "xlsx",
    ),
    "ppt/presentation.xml": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "pptx",
    ),
}


class FileType(NamedTuple):
    mime_type: str
    ext: str


MAX_ZIP_ENTRIES = 10_000


def _detect_zip_document(source: BinaryIO) -> FileType | None:
    pos = source.tell()
    try:
        source.seek(0)
        with zipfile.ZipFile(source) as archive:
            infolist = archive.infolist()
            if len(infolist) > MAX_ZIP_ENTRIES:
                return None
            names = {info.filename for info in infolist}
            if "mimetype" in names:
                with archive.open("mimetype") as mime_entry:
                    declared = mime_entry.read(256).decode("ascii", errors="ignore").strip()
                ext = PACKAGE_MIMETYPES.get(declared)
                if ext is not None:
                    return FileType(mime_type=declared, ext=ext)

            if "[Content_Types].xml" in names:
                for entrypoint, file_type in OOXML_ENTRYPOINTS.items():
                    if entrypoint in names:
                        return FileType(*file_type)
    except (zipfile.BadZipFile, OSError):
        return None
    finally:
        source.seek(pos)
    return None


def detect_file_type(
    source: BinaryIO,
    original_filename: str | None = None,
) -> FileType:
    pos = source.tell()
    try:
        header = source.read(8192)
    finally:
        source.seek(pos)

    if not header:
        raise ValueError("Empty stream")

    mime_type = magic.from_buffer(header, mime=True)

    if mime_type in ZIP_CONTAINER_MIMES:
        zip_type = _detect_zip_document(source)
        if zip_type is not None:
            return zip_type
        # Reject plain ZIP archives that do not match an allowed OOXML/ODF/EPUB package.
        return FileType(mime_type="application/zip", ext="zip")

    if mime_type == "text/plain" and original_filename:
        suffix = Path(original_filename).suffix.lower()
        if suffix in TEXT_EXTENSION_TYPES:
            mapped_mime, mapped_ext = TEXT_EXTENSION_TYPES[suffix]
            return FileType(mime_type=mapped_mime, ext=mapped_ext)

    ext = MIME_EXTENSIONS.get(mime_type, "")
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
