"""PDF export (Phase 48) -- a swappable PDFRenderer Protocol, mirroring LLMClient/StripeClient's
own Protocol-then-real-then-fake shape. xhtml2pdf (pure Python, no system/native libraries) was
chosen over weasyprint (needs Cairo/Pango/GTK) specifically because this dev/deploy environment is
Windows and this codebase has a demonstrated, repeated preference for dependencies with no
system-library requirements. Its CSS support is weaker than a real browser engine, but the pages
this renders are already simple tables/lists, not flex/grid layouts, so that limitation doesn't
bite here. This is the first non-HTML response type anywhere in this webapp.
"""

from __future__ import annotations

from io import BytesIO
from typing import Protocol


class PDFRenderer(Protocol):
    def render(self, html: str) -> bytes: ...


class Xhtml2PdfRenderer:
    def render(self, html: str) -> bytes:
        from xhtml2pdf import pisa

        buffer = BytesIO()
        result = pisa.CreatePDF(html, dest=buffer)
        if result.err:
            raise RuntimeError(f"PDF rendering failed with {result.err} error(s)")
        return buffer.getvalue()
