"""FakeEmailSender -- mirrors FakeStripeClient/FakeSTTClient's role: a scripted, in-memory stand-in
for SmtpEmailSender so agent/route code that emails a notification is testable without a real mail
server. Records every call so tests can assert on recipients/subject/body.
"""

from __future__ import annotations


class FakeEmailSender:
    configured = True

    def __init__(self):
        self.sent: list[tuple[list[str], str, str]] = []
        self.html: list[str | None] = []

    def send(self, to_addresses: list[str], subject: str, body: str, html: str | None = None) -> None:
        self.sent.append((to_addresses, subject, body))
        self.html.append(html)
