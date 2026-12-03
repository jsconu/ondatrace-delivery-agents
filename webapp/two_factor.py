"""Two-factor login with an authenticator app (migration 074).

Time-based one-time codes (RFC 6238: HMAC-SHA1, 30-second steps, 6 digits), the scheme Google
Authenticator, Microsoft Authenticator, 1Password and Authy all use. Built on the standard library
so there is no new dependency.

- Setup: start_setup() stores a new secret as *pending*; confirm_setup() turns it on only once the
  person has typed a code from their app, and returns ten one-time recovery codes to show once.
- Login: after a correct password, a person with two-factor on gets a short-lived login challenge
  instead of a session (create_challenge); complete_challenge() checks their code or a recovery code
  and returns their user id.
- Secrets are encrypted at rest (pmo_agents.encryption); recovery codes are kept only as hashes; a
  code can't be used twice (totp_last_step); a challenge allows five tries in ten minutes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from pmo_agents.config import settings
from pmo_agents.encryption import decrypt_text, encrypt_text

ISSUER = "Ondatrace"
_STEP = 30
_DIGITS = 6
_WINDOW = 1  # accept the previous and next 30-second step too, for clock drift
CHALLENGE_TTL = timedelta(minutes=10)
MAX_CHALLENGE_ATTEMPTS = 5
RECOVERY_CODE_COUNT = 10


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _code_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** _DIGITS).zfill(_DIGITS)


def code_now(secret: str, at: float | None = None) -> str:
    """The current code for a secret (used by tests, and to explain the scheme)."""
    return _code_at(secret, int((time.time() if at is None else at) // _STEP))


def matching_step(secret: str, code: str, at: float | None = None) -> int | None:
    """The time step a code belongs to, within the drift window, or None if it doesn't match."""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != _DIGITS:
        return None
    now_step = int((time.time() if at is None else at) // _STEP)
    for step in range(now_step - _WINDOW, now_step + _WINDOW + 1):
        if hmac.compare_digest(_code_at(secret, step), code):
            return step
    return None


def provisioning_uri(email: str, secret: str) -> str:
    """The otpauth:// link an authenticator app reads (tapping it on a phone opens the app)."""
    label = quote(f"{ISSUER}:{email}")
    uri = f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}&digits={_DIGITS}&period={_STEP}"
    # Apps that support it (2FAS, FreeOTP, Ente Auth and others) show the Ondatrace logo; Google and
    # Microsoft Authenticator ignore the parameter and show their own icon.
    if settings.app_base_url:
        uri += "&image=" + quote(settings.app_base_url.rstrip("/") + "/static/icons/icon-192.png", safe="")
    return uri


def qr_svg(text: str, module_px: int = 5, border: int = 4) -> str:
    """A QR code for `text` as a small inline SVG, scanned by the authenticator app on a phone
    while setting up on a computer. Drawn here (one path of black runs) from reportlab's encoder,
    which the PDF export already brings in, so the secret never goes to an outside QR service."""
    from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel
    qr = QRCode(None, QRErrorCorrectLevel.M)  # None: smallest version that fits
    qr.addData(text)
    qr.make()
    n = qr.getModuleCount()
    runs = []
    for r, row in enumerate(qr.modules):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                runs.append(f"M{start + border} {r + border}h{c - start}v1h-{c - start}z")
            else:
                c += 1
    size = n + 2 * border
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
            f'width="{size * module_px}" height="{size * module_px}" role="img" '
            f'aria-label="QR code for setting up two-factor login" shape-rendering="crispEdges">'
            f'<rect width="{size}" height="{size}" fill="#fff"/>'
            f'<path fill="#000" d="{"".join(runs)}"/></svg>')


def grouped(secret: str) -> str:
    """The secret in groups of four, easier to type into an app by hand."""
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


def _hash_recovery(code: str) -> str:
    return hashlib.sha256(code.replace("-", "").strip().lower().encode()).hexdigest()


def _new_recovery_codes() -> list[str]:
    return [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(RECOVERY_CODE_COUNT)]


# ---- stored state --------------------------------------------------------------------------------

def status(conn, user_id: str) -> dict:
    row = conn.execute(
        "SELECT totp_enabled_at, totp_pending_secret IS NOT NULL AS pending, "
        "jsonb_array_length(totp_recovery_hashes) AS recovery_left FROM users WHERE id = %s",
        (user_id,),
    ).fetchone()
    return {
        "enabled": bool(row and row["totp_enabled_at"]),
        "enabled_at": row["totp_enabled_at"] if row else None,
        "pending": bool(row and row["pending"]),
        "recovery_left": row["recovery_left"] if row else 0,
    }


def is_enabled(conn, user_id: str) -> bool:
    return status(conn, user_id)["enabled"]


def start_setup(conn, user_id: str) -> str:
    """A fresh pending secret (replacing any earlier unfinished setup). Two-factor stays off until
    confirm_setup() sees a correct code."""
    secret = new_secret()
    conn.execute("UPDATE users SET totp_pending_secret = %s WHERE id = %s", (encrypt_text(secret), user_id))
    return secret


def pending_secret(conn, user_id: str) -> str | None:
    row = conn.execute("SELECT totp_pending_secret FROM users WHERE id = %s", (user_id,)).fetchone()
    return decrypt_text(row["totp_pending_secret"]) if row and row["totp_pending_secret"] else None


def confirm_setup(conn, user_id: str, code: str) -> list[str] | None:
    """Turn two-factor on if `code` matches the pending secret. Returns the recovery codes, to be
    shown exactly once, or None when the code is wrong or there is no setup in progress."""
    secret = pending_secret(conn, user_id)
    step = matching_step(secret, code) if secret else None
    if step is None:
        return None
    codes = _new_recovery_codes()
    conn.execute(
        "UPDATE users SET totp_secret = %s, totp_pending_secret = NULL, totp_enabled_at = now(), "
        "totp_last_step = %s, totp_recovery_hashes = %s::jsonb WHERE id = %s",
        (encrypt_text(secret), step, _json([_hash_recovery(c) for c in codes]), user_id),
    )
    return codes


def disable(conn, user_id: str) -> None:
    conn.execute(
        "UPDATE users SET totp_secret = NULL, totp_pending_secret = NULL, totp_enabled_at = NULL, "
        "totp_last_step = NULL, totp_recovery_hashes = '[]'::jsonb WHERE id = %s",
        (user_id,),
    )


def regenerate_recovery_codes(conn, user_id: str) -> list[str]:
    codes = _new_recovery_codes()
    conn.execute(
        "UPDATE users SET totp_recovery_hashes = %s::jsonb WHERE id = %s",
        (_json([_hash_recovery(c) for c in codes]), user_id),
    )
    return codes


def verify(conn, user_id: str, code: str) -> bool:
    """A correct, not-yet-used code from the app, or an unused recovery code (which is then spent)."""
    row = conn.execute(
        "SELECT totp_secret, totp_last_step, totp_recovery_hashes FROM users WHERE id = %s FOR UPDATE",
        (user_id,),
    ).fetchone()
    if row is None or not row["totp_secret"]:
        return False
    step = matching_step(decrypt_text(row["totp_secret"]), code)
    if step is not None:
        if row["totp_last_step"] is not None and step <= row["totp_last_step"]:
            return False  # this code (or an older one) was already used
        conn.execute("UPDATE users SET totp_last_step = %s WHERE id = %s", (step, user_id))
        return True
    hashed = _hash_recovery(code or "")
    remaining = list(row["totp_recovery_hashes"] or [])
    if code and hashed in remaining:
        remaining.remove(hashed)
        conn.execute("UPDATE users SET totp_recovery_hashes = %s::jsonb WHERE id = %s", (_json(remaining), user_id))
        return True
    return False


# ---- the second login step -----------------------------------------------------------------------

def create_challenge(conn, user_id: str, next_path: str | None) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO login_challenges (token, user_id, next_path, expires_at) VALUES (%s, %s, %s, %s)",
        (token, user_id, next_path, datetime.now(timezone.utc) + CHALLENGE_TTL),
    )
    return token


def complete_challenge(conn, token: str | None, code: str) -> tuple[str | None, str | None, bool]:
    """(user id, next path, challenge still usable). The user id is set only when the code is right;
    the challenge is then used up. A wrong code counts an attempt; after five, or once expired, the
    challenge is gone and the person must sign in again."""
    if not token:
        return None, None, False
    row = conn.execute(
        "SELECT user_id, next_path, attempts FROM login_challenges "
        "WHERE token = %s AND expires_at > now() FOR UPDATE",
        (token,),
    ).fetchone()
    if row is None:
        return None, None, False
    user_id = str(row["user_id"])
    if verify(conn, user_id, code) or _email_code_matches(token, code):
        conn.execute("DELETE FROM login_challenges WHERE token = %s", (token,))
        return user_id, row["next_path"], False
    attempts = row["attempts"] + 1
    if attempts >= MAX_CHALLENGE_ATTEMPTS:
        conn.execute("DELETE FROM login_challenges WHERE token = %s", (token,))
        return None, None, False
    conn.execute("UPDATE login_challenges SET attempts = %s WHERE token = %s", (attempts, token))
    return None, None, True


# ---- email codes, the backup to the app ----------------------------------------------------------
# Someone without their phone can ask for a code by email on the code page. The code is derived from
# the login challenge itself (keyed with the app's secret), so nothing new is stored: it lasts as long
# as the challenge, shares its five tries, and dies with it. Only someone holding both the challenge
# cookie (so the password was right) and the mailbox can produce it.

def email_code(token: str) -> str:
    if not settings.encryption_key:
        raise RuntimeError("Email codes need ENCRYPTION_KEY.")
    digest = hmac.new(settings.encryption_key.encode(), b"login-email-code:" + token.encode(), hashlib.sha256).digest()
    return str(int.from_bytes(digest[:8], "big") % 10 ** _DIGITS).zfill(_DIGITS)


def _email_code_matches(token: str, code: str) -> bool:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    return len(code) == _DIGITS and hmac.compare_digest(email_code(token), code)


def challenge_email(conn, token: str | None) -> str | None:
    """The address to send an email code to, while the challenge is still open."""
    if not token:
        return None
    row = conn.execute(
        "SELECT u.email FROM login_challenges c JOIN users u ON u.id = c.user_id "
        "WHERE c.token = %s AND c.expires_at > now()",
        (token,),
    ).fetchone()
    return row["email"] if row else None


def _json(value) -> str:
    return json.dumps(value)
