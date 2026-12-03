"""Re-encrypting stored values with a new ENCRYPTION_KEY.

Rather than keep a list of which columns hold encrypted values (and miss the next one someone adds),
this looks at every text and jsonb column in the public schema for what pmo_agents.encryption
writes: a Fernet token in a text column, or a {"__enc__": token} object in a jsonb column. Each one
that only an old key can read is decrypted with the old key and encrypted again with the new key.

A value that neither key can read is counted and left as it is. A row that changed while this was
running (the app re-saved it) is left too: the app wrote it with the new key already, or a second
run picks it up. Running it again is safe; values already on the new key are skipped.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from psycopg import sql
from psycopg.types.json import Jsonb

from pmo_agents.encryption import _ENCRYPTED_MARKER

FERNET_PREFIX = "gAAAAA"  # version byte 0x80 and the high bytes of the timestamp, base64-encoded


@dataclass
class ColumnResult:
    table: str
    column: str
    rotated: int = 0
    already_current: int = 0
    unreadable: int = 0
    changed_meanwhile: int = 0


@dataclass
class RotationReport:
    columns: list[ColumnResult] = field(default_factory=list)

    def total(self, name: str) -> int:
        return sum(getattr(c, name) for c in self.columns)


def _candidate_columns(conn) -> list[tuple[str, str, str]]:
    rows = conn.execute(
        "SELECT c.table_name, c.column_name, c.data_type FROM information_schema.columns c "
        "JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
        "WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE' "
        "AND c.data_type IN ('text', 'character varying', 'jsonb') "
        "ORDER BY c.table_name, c.column_name"
    ).fetchall()
    return [(r["table_name"], r["column_name"], r["data_type"]) for r in rows]


def rotate(conn, new_key: str, old_keys: list[str], *, apply: bool) -> RotationReport:
    """Re-encrypt every value only an old key can read. With apply=False nothing is written and
    `rotated` counts what would change. The caller commits."""
    current = Fernet(new_key.encode("ascii"))
    old = MultiFernet([Fernet(k.encode("ascii")) for k in old_keys]) if old_keys else None
    report = RotationReport()

    def reseal(token: str, result: ColumnResult) -> str | None:
        try:
            current.decrypt(token.encode("ascii"))
            result.already_current += 1
            return None
        except InvalidToken:
            pass
        if old is None:
            result.unreadable += 1
            return None
        try:
            plaintext = old.decrypt(token.encode("ascii"))
        except InvalidToken:
            result.unreadable += 1
            return None
        return current.encrypt(plaintext).decode("ascii")

    for table, column, data_type in _candidate_columns(conn):
        t, c = sql.Identifier(table), sql.Identifier(column)
        result = ColumnResult(table, column)
        if data_type == "jsonb":
            rows = conn.execute(
                sql.SQL("SELECT ctid::text AS row_id, {c} AS value FROM {t} "
                        "WHERE jsonb_typeof({c}) = 'object' AND jsonb_exists({c}, %s)").format(c=c, t=t),
                (_ENCRYPTED_MARKER,),
            ).fetchall()
        else:
            rows = conn.execute(
                sql.SQL("SELECT ctid::text AS row_id, {c} AS value FROM {t} WHERE {c} LIKE %s").format(c=c, t=t),
                (FERNET_PREFIX + "%",),
            ).fetchall()
        for row in rows:
            value = row["value"]
            token = value.get(_ENCRYPTED_MARKER) if data_type == "jsonb" else value
            if not isinstance(token, str):
                continue
            fresh = reseal(token, result)
            if fresh is None:
                continue
            if not apply:
                result.rotated += 1
                continue
            if data_type == "jsonb":
                new_value, old_value = Jsonb({**value, _ENCRYPTED_MARKER: fresh}), Jsonb(value)
                where = sql.SQL("{c} = %s::jsonb").format(c=c)
            else:
                new_value, old_value = fresh, value
                where = sql.SQL("{c} = %s").format(c=c)
            updated = conn.execute(
                sql.SQL("UPDATE {t} SET {c} = %s WHERE ctid = %s::tid AND ").format(t=t, c=c) + where,
                (new_value, row["row_id"], old_value),
            ).rowcount
            if updated:
                result.rotated += 1
            else:
                result.changed_meanwhile += 1
        if result.rotated or result.already_current or result.unreadable or result.changed_meanwhile:
            report.columns.append(result)
    return report
