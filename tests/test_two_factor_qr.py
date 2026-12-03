import re

from webapp import two_factor


def test_qr_svg_is_a_square_code_with_finder_patterns():
    svg = two_factor.qr_svg(two_factor.provisioning_uri("a@example.com", two_factor.new_secret()))
    size = int(re.search(r'viewBox="0 0 (\d+) (\d+)"', svg).group(1))
    modules = size - 8  # a 4-module quiet zone on each side
    assert modules >= 21 and (modules - 21) % 4 == 0  # a valid QR version size
    # The top-left finder pattern starts with a 7-module dark run at the corner of the code.
    assert "M4 4h7v1h-7z" in svg
    assert 'role="img"' in svg and "<script" not in svg


def test_setup_link_carries_the_logo_when_the_site_address_is_known(monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "app_base_url", "https://app.example.com")
    uri = two_factor.provisioning_uri("a@example.com", "ABC")
    assert "&image=https%3A%2F%2Fapp.example.com%2Fstatic%2Ficons%2Ficon-192.png" in uri
    monkeypatch.setattr(settings, "app_base_url", None)
    assert "image=" not in two_factor.provisioning_uri("a@example.com", "ABC")
