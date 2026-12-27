"""Turns photos and scanned PDFs into pictures for the model.

This runs in the brain on purpose: opening files from outside takes large native libraries, and
the brain holds no secrets and has no way out. Every picture is drawn again as a plain JPEG, so
nothing else in the file (such as where a photo was taken) goes to the model.
"""

import io
import threading

import pypdfium2
from PIL import Image, ImageOps

# The largest side in pixels. Common image models shrink anything above 1540.
MAX_SIDE = 1540
MAX_PAGES = 8
MAX_PIXELS = 60_000_000  # a 48 megapixel phone photo is fine; twice this is refused
FORMATS = ("JPEG", "PNG", "WEBP")

Image.MAX_IMAGE_PIXELS = MAX_PIXELS
_PDFIUM = threading.Lock()  # PDFium is not thread-safe


class BadPicture(Exception):
    """The message is for the family."""


def _jpeg(image: Image.Image) -> bytes:
    if image.mode in {"RGBA", "LA", "P", "PA"}:  # transparent means white paper, not black
        image = image.convert("RGBA")
        paper = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(paper, image)
    image = image.convert("RGB")
    image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    # A new image, so no metadata comes along.
    clean = Image.new("RGB", image.size)
    clean.paste(image)
    out = io.BytesIO()
    clean.save(out, "JPEG", quality=85)
    return out.getvalue()


def photo(data: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(data), formats=FORMATS) as image:
            return _jpeg(ImageOps.exif_transpose(image))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise BadPicture("the picture is damaged or too large") from exc


def pdf_pages(data: bytes) -> tuple[list[bytes], int]:
    """(the first pages as pictures, how many pages there are)"""
    with _PDFIUM:
        try:
            pdf = pypdfium2.PdfDocument(data)
            try:
                pages = []
                for n in range(min(len(pdf), MAX_PAGES)):
                    page = pdf[n]
                    scale = MAX_SIDE / max(*page.get_size(), 1)
                    pages.append(_jpeg(page.render(scale=scale).to_pil()))
                return pages, len(pdf)
            finally:
                pdf.close()
        except (pypdfium2.PdfiumError, OSError, ValueError) as exc:
            raise BadPicture("the PDF is damaged") from exc
