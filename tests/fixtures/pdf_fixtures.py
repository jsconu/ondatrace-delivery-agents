"""FakePDFRenderer -- mirrors FakeStripeClient/FakeEmailSender's role: a scripted, in-memory
stand-in for Xhtml2PdfRenderer so a PDF-export route is testable without generating a real PDF.
Records the HTML it was given so tests can assert on what data actually reached the render call.
"""

from __future__ import annotations


class FakePDFRenderer:
    def __init__(self, fixed_bytes: bytes = b"%PDF-fake%"):
        self.fixed_bytes = fixed_bytes
        self.rendered_html: list[str] = []

    def render(self, html: str) -> bytes:
        self.rendered_html.append(html)
        return self.fixed_bytes
