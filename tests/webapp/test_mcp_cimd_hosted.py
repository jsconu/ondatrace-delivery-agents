"""Opt-in public metadata download + fictional, rollback-only local OAuth/SDK drill. No AI calls."""
import json
import os
from pathlib import Path

import pytest

from tests.webapp.test_mcp_cimd import _exercise_sdk_client
from tests.webapp.test_mcp_sign_in import web  # noqa: F401 - transactional local app fixture


@pytest.mark.skipif(os.environ.get('RUN_CIMD_HOSTED_TESTS') != '1', reason='opt-in public HTTPS metadata drill')
@pytest.mark.parametrize('enabled', [True, False])
def test_hosted_metadata_with_official_sdk_and_legacy_mode(web, org_id, monkeypatch, enabled):
    # Only the public, credential-free JSON download goes to production. All grants, tokens,
    # fictional organizations, approvals and tool calls remain in the local test transaction.
    root = Path(__file__).resolve().parents[2]
    document = json.loads((root / 'webapp/static/cimd-interop-client.json').read_text(encoding='utf-8'))
    _exercise_sdk_client(web, org_id, monkeypatch, enabled, document['client_id'])
