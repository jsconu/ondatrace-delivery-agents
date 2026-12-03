"""Read source-native permissions using only the caller's own matching Smartsheet identity."""
from datetime import datetime, timezone
import re
from urllib.parse import urlsplit

import httpx

from pmo_agents.connectors.native_signals import SmartsheetSignalConnector

EDIT_ROLES = {"OWNER", "ADMIN", "EDITOR", "EDITOR_SHARE"}
EMAIL = re.compile(r"[^\s@<>;,]+@[^\s@<>;,]+\.[^\s@<>;,]+")


def inspect_access(config, credentials, expected_email, row_ids, *, transport=None):
    connector = SmartsheetSignalConnector(config, credentials)
    result = {
        "sheet_id": connector.sheet_id,
        "name": "Smartsheet plan",
        "state": "unknown",
        "can_edit_in_smartsheet": False,
        "can_update_from_ondatrace": False,
        "editors": [],
        "editors_complete": False,
        "web_url": None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "note": "We could not confirm your Smartsheet access. Refresh the connection before acting.",
    }
    with httpx.Client(timeout=3, transport=transport, follow_redirects=False) as client:
        def read(path, params=None):
            response = client.get(connector.origin + "/2.0" + path, headers=connector._headers(), params=params)
            if response.is_error or response.is_redirect:
                raise ValueError("Smartsheet access check was unavailable.")
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("Smartsheet access check was unreadable.")
            return body

        try:
            identity = read("/users/me")
            if str(identity.get("email") or "").strip().casefold() != expected_email.strip().casefold():
                return {**result, "state": "identity_unknown",
                        "note": "This Smartsheet connection does not match your Ondatrace email. Connect your own account to check your permissions."}
            params = {"accessApiLevel": 1, "pageSize": 1}
            if row_ids:
                params["rowIds"] = ",".join(row_ids[:20])
                params["pageSize"] = len(row_ids[:20])
            sheet = read("/sheets/" + connector.sheet_id, params)
            if str(sheet.get("id")) != connector.sheet_id:
                raise ValueError("Smartsheet returned a different sheet.")
            result["name"] = str(sheet.get("name") or result["name"])
            url = urlsplit(str(sheet.get("permalink") or ""))
            permitted_host = connector.origin.replace("https://api.", "app.")
            if url.scheme == "https" and url.hostname == permitted_host and not url.username:
                result["web_url"] = url.geturl()
            level = sheet.get("accessLevel")
            result["access_level"] = level
            if level in ("VIEWER", "COMMENTER"):
                result.update(state="read_only", note="You have read-only access to this plan's dates in Smartsheet.")
            elif level in EDIT_ROLES:
                rows = {str(row.get("id")): row for row in sheet.get("rows", []) if isinstance(row, dict)}
                missing_rows = len(row_ids) > 20 or any(row_id not in rows for row_id in row_ids)
                locked = any(rows.get(row_id, {}).get("lockedForUser") is True for row_id in row_ids)
                if missing_rows:
                    result.update(state="restricted", note="Your sheet access is editable, but some rows behind this finding could not be checked.")
                else:
                    result.update(can_edit_in_smartsheet=not locked, state="restricted" if locked else "editable",
                              note="A row behind this finding is locked for you." if locked else
                              "Your account can edit this sheet. Open the plan in Smartsheet to make changes; individual cells may be locked or calculated.")
            # Sharing metadata is requested only after the personal identity and source are verified.
            shares = read("/shares", {"assetType": "sheet", "assetId": connector.sheet_id,
                                       "sharingInclude": "WORKSPACE", "maxItems": 100})
            items = shares.get("items")
            if not isinstance(items, list):
                return result
            people = {}
            for share in items[:100]:
                if not isinstance(share, dict) or share.get("accessLevel") not in EDIT_ROLES:
                    continue
                email = str(share.get("email") or "").strip()
                if not EMAIL.fullmatch(email):
                    continue
                people[email.casefold()] = {"email": email, "name": str(share.get("name") or email),
                                           "access_level": share["accessLevel"]}
            result["editors"] = sorted(people.values(), key=lambda person: (person["access_level"] != "OWNER", person["email"]))[:10]
            result["editors_complete"] = not shares.get("lastKey") and len(people) <= 10
        except (httpx.HTTPError, ValueError, TypeError):
            # A sharing-list refusal keeps the access level already established by Get Sheet.
            pass
    return result
