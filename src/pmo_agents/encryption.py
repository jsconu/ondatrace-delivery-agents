"""Symmetric encryption at rest for stored OAuth/connector credentials -- Slack bot tokens
(org_connectors.credentials), and Google/Microsoft OAuth access+refresh tokens (calendar/email/
docs connections). All were previously stored as plain text; this closes that gap.

Uses cryptography's Fernet (AES-128-CBC + HMAC, authenticated encryption -- a tampered or corrupt
ciphertext fails to decrypt rather than silently returning garbage) with a single app-wide key
from settings.encryption_key. While the key is being changed, settings.encryption_key_previous holds
the old key(s): they still decrypt, but everything new is encrypted with the current key (see
pmo_agents.key_rotation and scripts/rotate_encryption_key.py). A missing key raises rather than silently falling back to storing
plaintext -- unlike every other optional integration key in this codebase (a missing Slack/
Calendar/Deepgram key just means that one feature is unavailable), this key guards data already
about to be written to the database, so failing loudly here is the correct default. A real
deployment must set ENCRYPTION_KEY before connecting any Slack/Calendar/Email/Docs integration.
"""

from __future__ import annotations

import json

from cryptography.fernet import Fernet, MultiFernet

from pmo_agents.config import settings

_ENCRYPTED_MARKER = "__enc__"


class EncryptionKeyMissingError(Exception):
    """Raised when settings.encryption_key isn't configured, or isn't a valid key, but an
    encrypt/decrypt call was attempted."""


def previous_keys() -> list[str]:
    return [k.strip() for k in (settings.encryption_key_previous or "").split(",") if k.strip()]


def _valid(key: str) -> bool:
    try:
        Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False
    return True


def encryption_key_problem() -> str | None:
    """Why ENCRYPTION_KEY can't be used, or None when it can. For health checks and preflight."""
    if not settings.encryption_key:
        return "ENCRYPTION_KEY is not set, so no connection can be saved."
    if not _valid(settings.encryption_key):
        return ("ENCRYPTION_KEY isn't a valid key (it must be the 44-character value Fernet.generate_key() "
                "prints, ending in '='), so no connection can be saved.")
    if not all(_valid(k) for k in previous_keys()):
        return ("ENCRYPTION_KEY_PREVIOUS holds a value that isn't a valid key (each must be a 44-character "
                "Fernet key ending in '=', separated by commas).")
    return None


def _fernet() -> MultiFernet:
    """Encrypts with ENCRYPTION_KEY; decrypts with it or any ENCRYPTION_KEY_PREVIOUS key."""
    problem = encryption_key_problem()
    if problem:
        raise EncryptionKeyMissingError(
            problem + ' Generate one with `python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"`.'
        )
    keys = [settings.encryption_key, *previous_keys()]
    return MultiFernet([Fernet(k.encode("ascii")) for k in keys])


def encrypt_text(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_text(ciphertext: str) -> str:
    return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")


def encrypt_credentials_dict(data: dict) -> dict:
    """Serializes the whole dict to JSON and encrypts it as one opaque blob, wrapped in a small,
    self-describing marker shape so a reader can tell an encrypted row apart from a legacy
    plaintext one during the migration window (see scripts/encrypt_existing_credentials.py).
    Treats the dict's internal shape as opaque -- works the same whether it's Slack's flat
    {bot_token, team_id, ...} or any other connector type's own structure."""
    return {_ENCRYPTED_MARKER: encrypt_text(json.dumps(data))}


def decrypt_credentials_dict(data: dict) -> dict:
    if _ENCRYPTED_MARKER in data:
        return json.loads(decrypt_text(data[_ENCRYPTED_MARKER]))
    return data  # legacy plaintext row, not yet migrated -- read as-is
