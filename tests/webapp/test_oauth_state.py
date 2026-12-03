"""webapp/oauth_state: every provider sign-in's state token is single-use, short-lived, tied to the
person who started it, and to an organization they still belong to."""

import pytest
from fastapi import HTTPException

from webapp import oauth_state


def _status(fn):
    with pytest.raises(HTTPException) as caught:
        fn()
    return caught.value.status_code


def test_a_token_works_once_for_its_own_provider(pg_conn, org_id, test_user):
    me = str(test_user["id"])
    token = oauth_state.issue(pg_conn, "meetings_zoom", me, org_id=org_id)
    assert _status(lambda: oauth_state.consume(pg_conn, token, "meetings_webex", me)) == 400
    grant = oauth_state.consume(pg_conn, token, ("meetings_webex", "meetings_zoom"), me)
    assert (grant.provider, grant.org_id, grant.project_id) == ("meetings_zoom", org_id, None)
    assert _status(lambda: oauth_state.consume(pg_conn, token, "meetings_zoom", me)) == 400  # replay


def test_an_expired_or_missing_token_is_refused(pg_conn, test_user):
    me = str(test_user["id"])
    token = oauth_state.issue(pg_conn, "account_google", me)
    pg_conn.execute("UPDATE oauth_states SET expires_at = now() - interval '1 minute' WHERE token = %s", (token,))
    assert _status(lambda: oauth_state.consume(pg_conn, token, "account_google", me)) == 400
    assert _status(lambda: oauth_state.consume(pg_conn, None, "account_google", me)) == 400


def test_only_the_person_who_started_it_can_finish_it(pg_conn, org_id, test_user, member_user):
    token = oauth_state.issue(pg_conn, "slack", str(test_user["id"]), org_id=org_id)
    assert _status(lambda: oauth_state.consume(pg_conn, token, "slack", str(member_user["id"]))) == 403


def test_someone_who_left_the_organization_cant_finish_connecting_it(pg_conn, org_id, member_user):
    me = str(member_user["id"])
    token = oauth_state.issue(pg_conn, "teams_signal", me, org_id=org_id)
    pg_conn.execute("DELETE FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, me))
    assert _status(lambda: oauth_state.consume(pg_conn, token, "teams_signal", me)) == 403
