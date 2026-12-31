import time

import pytest
from test_shared_text import pdf

from gateway import pdftext


async def test_reads_text_up_to_a_limit():
    assert (await pdftext.read(pdf("Hello family"), 100)).strip() == "Hello family"
    assert len(await pdftext.read(pdf("Hello family"), 5)) == 6
    assert await pdftext.read(b"%PDF-1.4 broken", 100) is None


async def test_stops_when_the_time_is_up(monkeypatch):
    monkeypatch.setattr(pdftext, "SECONDS", 0.01)
    began = time.monotonic()
    with pytest.raises(pdftext.PdfTooSlow):
        await pdftext.read(pdf("Hello"), 100)
    assert time.monotonic() - began < 5
