from webapp import queries as webapp_queries
from webapp import two_factor
from webapp.auth import hash_password

# RFC 6238 appendix B: the ASCII secret "12345678901234567890" at T=59s gives 94287082 (8 digits);
# its last six digits are what a 6-digit authenticator app shows.
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


def _user(conn, email="tf@example.com"):
    return str(webapp_queries.create_user(conn, email, hash_password("correcthorse"), [])["user_id"])


def test_codes_match_the_rfc_test_vector():
    assert two_factor.code_now(RFC_SECRET, at=59) == "287082"
    assert two_factor.matching_step(RFC_SECRET, "287 082", at=59) == 1
    assert two_factor.matching_step(RFC_SECRET, "287082", at=59 + 30) == 1      # one step of drift is fine
    assert two_factor.matching_step(RFC_SECRET, "287082", at=59 + 90) is None   # three is not


def test_setup_turns_on_only_after_a_correct_code(pg_conn, org_id):
    uid = _user(pg_conn)
    secret = two_factor.start_setup(pg_conn, uid)
    assert not two_factor.is_enabled(pg_conn, uid)
    right = two_factor.code_now(secret)
    wrong = str((int(right[0]) + 5) % 10) + right[1:]
    assert two_factor.confirm_setup(pg_conn, uid, wrong) is None
    assert not two_factor.is_enabled(pg_conn, uid)

    codes = two_factor.confirm_setup(pg_conn, uid, two_factor.code_now(secret))

    assert two_factor.is_enabled(pg_conn, uid) and len(codes) == 10
    stored = pg_conn.execute("SELECT totp_secret, totp_recovery_hashes FROM users WHERE id = %s", (uid,)).fetchone()
    assert secret not in stored["totp_secret"]                 # encrypted at rest
    assert not any(c in str(stored["totp_recovery_hashes"]) for c in codes)   # only hashes kept


def test_a_code_cannot_be_used_twice_and_recovery_codes_work_once(pg_conn, org_id):
    uid = _user(pg_conn)
    secret = two_factor.start_setup(pg_conn, uid)
    codes = two_factor.confirm_setup(pg_conn, uid, two_factor.code_now(secret))
    # The code that turned it on is spent, so replaying it (or anything older) fails.
    assert not two_factor.verify(pg_conn, uid, two_factor.code_now(secret))
    assert two_factor.verify(pg_conn, uid, codes[0])
    assert not two_factor.verify(pg_conn, uid, codes[0])
    assert two_factor.status(pg_conn, uid)["recovery_left"] == 9


def test_a_challenge_allows_five_wrong_codes_then_ends(pg_conn, org_id):
    uid = _user(pg_conn)
    secret = two_factor.start_setup(pg_conn, uid)
    two_factor.confirm_setup(pg_conn, uid, two_factor.code_now(secret))
    token = two_factor.create_challenge(pg_conn, uid, "/orgs")
    for _ in range(4):
        assert two_factor.complete_challenge(pg_conn, token, "not-a-code") == (None, None, True)
    assert two_factor.complete_challenge(pg_conn, token, "not-a-code") == (None, None, False)
    assert two_factor.complete_challenge(pg_conn, token, two_factor.code_now(secret)) == (None, None, False)
