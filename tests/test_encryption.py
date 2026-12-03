import pytest
from cryptography.fernet import Fernet, InvalidToken

from pmo_agents.config import settings
from pmo_agents.encryption import (
    EncryptionKeyMissingError,
    decrypt_credentials_dict,
    decrypt_text,
    encrypt_credentials_dict,
    encrypt_text,
)


def test_encrypt_decrypt_text_round_trips():
    ciphertext = encrypt_text("a real secret token")
    assert ciphertext != "a real secret token"
    assert decrypt_text(ciphertext) == "a real secret token"


def test_decrypt_text_rejects_tampered_ciphertext():
    ciphertext = encrypt_text("a real secret token")
    tampered = ciphertext[:-4] + "abcd"
    with pytest.raises(InvalidToken):
        decrypt_text(tampered)


def test_encrypt_text_raises_loudly_when_key_missing(monkeypatch):
    monkeypatch.setattr(settings, "encryption_key", None)
    with pytest.raises(EncryptionKeyMissingError):
        encrypt_text("anything")


def test_decrypt_text_raises_loudly_when_key_missing(monkeypatch):
    ciphertext = encrypt_text("a real secret token")
    monkeypatch.setattr(settings, "encryption_key", None)
    with pytest.raises(EncryptionKeyMissingError):
        decrypt_text(ciphertext)


def test_encrypt_text_with_wrong_key_fails_to_decrypt(monkeypatch):
    ciphertext = encrypt_text("a real secret token")
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())
    with pytest.raises(InvalidToken):
        decrypt_text(ciphertext)


def test_encrypt_credentials_dict_round_trips():
    data = {"bot_token": "xoxb-fake", "team_id": "T123"}
    encrypted = encrypt_credentials_dict(data)
    assert "__enc__" in encrypted
    assert "bot_token" not in encrypted
    assert decrypt_credentials_dict(encrypted) == data


def test_decrypt_credentials_dict_passes_through_legacy_plaintext():
    legacy_row = {"bot_token": "xoxb-fake", "team_id": "T123"}
    assert decrypt_credentials_dict(legacy_row) == legacy_row
