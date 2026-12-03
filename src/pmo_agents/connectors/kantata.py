"""Read-only Kantata OX (formerly Mavenlink) evidence, scoped to the connecting member.

Kantata is where professional-services teams run client projects ("workspaces"), their tasks and
milestones ("stories") and project activity ("posts"). This adapter reads all three as source
evidence -- never as verified project state, and never writing back -- the same way the Smartsheet
and Salesforce adapters do (native_signals.py).

- Authentication is a Kantata OAuth token. Kantata tokens don't expire; a revoked one fails the
  read. A Kantata admin registers an application in Kantata and generates the token from that
  application's page, so no Ondatrace-side app registration is needed.
- A scan reads workspaces, then stories, then posts, each ordered oldest change first in pages of
  200, and can stop after a bounded number of pages and resume from its checkpoint. Ascending
  order means a record changed during the scan moves later, never behind the page being read.
- Optionally limited to chosen workspace ids; otherwise every workspace the token can see. The
  first read takes open projects and tasks in full but only the last 90 days of posts.
- Any malformed page fails the read, so a partial page is never saved as evidence.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import httpx

from pmo_agents.connectors.base import ExternalComm, SignalBatch
from pmo_agents.connectors.errors import ConnectorError

API = "https://api.mavenlink.com/api/v1"
APP = "https://app.mavenlink.com"
PER_PAGE = 200
MAX_REQUESTS_PER_SCAN = 10000
MAX_WORKSPACES = 200
FIRST_READ_POSTS = timedelta(days=90)
_DESCRIPTION_LIMIT = 4000
_BODY_LIMIT = 30000

# phase -> (path, collection key, include)
_PHASES = (
    ("workspaces", "workspaces", None),
    ("stories", "stories", "assignees,workspace"),
    ("posts", "posts", "user,workspace"),
)


def parse_workspace_ids(text: str) -> list[int]:
    """'123, 456' -> [123, 456]; ValueError with a message for the form."""
    ids = []
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit() or len(part) > 15:
            raise ValueError("Kantata project IDs are numbers, separated by commas.")
        ids.append(int(part))
    if len(ids) > MAX_WORKSPACES:
        raise ValueError(f"Choose at most {MAX_WORKSPACES} Kantata projects.")
    return list(dict.fromkeys(ids))


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _text(value, limit: int) -> str:
    value = str(value or "").strip()
    return value if len(value) <= limit else value[: limit - 20] + " [truncated]"


class KantataSignalConnector:
    def __init__(self, config: dict, credentials: dict, *, transport: httpx.BaseTransport | None = None):
        token = str((credentials or {}).get("access_token") or "").strip()
        if not token:
            raise ConnectorError("A Kantata API token is required")
        self.token = token
        ids = (config or {}).get("workspace_ids") or []
        if (not isinstance(ids, list) or len(ids) > MAX_WORKSPACES
                or any(type(i) is not int or i <= 0 for i in ids)):
            raise ConnectorError("Kantata project IDs must be a list of numbers")
        self.workspace_ids = set(ids)
        self.transport = transport

    def _get(self, client: httpx.Client, path: str, params: dict) -> dict:
        response = client.get(
            f"{API}/{path}.json", params=params, follow_redirects=False,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
        )
        if response.status_code in (401, 403):
            raise ConnectorError("Kantata turned down the token. Ask your Kantata admin for a new one.")
        if response.status_code == 429:
            raise ConnectorError("Kantata asked us to slow down. The next sync will continue.")
        if response.is_error or response.is_redirect:
            raise ConnectorError(f"Kantata read failed (HTTP {response.status_code})")
        try:
            data = response.json()
        except ValueError as exc:
            raise ConnectorError("Kantata sent a response Ondatrace couldn't read") from exc
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ConnectorError("Kantata sent a response Ondatrace didn't expect; nothing was saved")
        return data

    def _params(self, phase: str, include: str | None, since: datetime | None, page: int) -> dict:
        params = {"order": "updated_at:asc", "per_page": PER_PAGE, "page": page}
        if include:
            params["include"] = include
        if since is None and phase == "posts":
            # The first read takes current projects and tasks in full, but only recent activity:
            # years of old posts would bury what matters now.
            since = datetime.now(timezone.utc) - FIRST_READ_POSTS
        if since is not None:
            params["updated_after"] = (since - timedelta(minutes=5)).astimezone(timezone.utc).isoformat()
        if phase == "workspaces":
            if since is not None:
                params["include_archived"] = "true"  # so a project being archived is noticed
            if self.workspace_ids:
                params["only"] = ",".join(str(i) for i in sorted(self.workspace_ids))
        return params

    def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
        if not 1 <= max_pages <= 100:
            raise ValueError("Page budget must be between 1 and 100")
        state = deepcopy(checkpoint) if checkpoint else {"phase": 0, "page": 1, "requests": 0}
        if (not isinstance(state, dict) or type(state.get("phase")) is not int
                or not 0 <= state["phase"] < len(_PHASES) or type(state.get("page")) is not int
                or state["page"] < 1 or type(state.get("requests")) is not int or state["requests"] < 0):
            raise ConnectorError("Invalid Kantata scan checkpoint")
        messages: list[ExternalComm] = []
        with httpx.Client(timeout=60, transport=self.transport) as client:
            for _ in range(max_pages):
                if state["requests"] >= MAX_REQUESTS_PER_SCAN:
                    raise ConnectorError("Kantata scan exceeded 10,000 requests; the sync was not advanced")
                phase, key, include = _PHASES[state["phase"]]
                data = self._get(client, phase, self._params(phase, include, since, state["page"]))
                state["requests"] += 1
                rows = self._rows(data, key)
                messages.extend(m for m in (self._message(phase, row, data) for row in rows) if m)
                if len(data["results"]) < PER_PAGE:
                    if state["phase"] == len(_PHASES) - 1:
                        return SignalBatch(messages)
                    state["phase"] += 1
                    state["page"] = 1
                else:
                    state["page"] += 1
        return SignalBatch(messages, state)

    def pull_comms(self, since=None):
        messages, checkpoint = [], None
        for _ in range(1000):
            batch = self.pull_comms_batch(since, checkpoint, max_pages=5)
            messages.extend(batch.messages)
            checkpoint = batch.checkpoint
            if checkpoint is None:
                return messages
        raise ConnectorError("Kantata scan exceeded its page safety limit")

    @staticmethod
    def _rows(data: dict, key: str) -> list[dict]:
        collection = data.get(key) or {}
        if not isinstance(collection, dict):
            raise ConnectorError("Kantata sent records Ondatrace didn't expect; nothing was saved")
        rows = []
        for ref in data["results"]:
            if not isinstance(ref, dict) or ref.get("key") != key:
                continue
            row = collection.get(str(ref.get("id")))
            if (not isinstance(row, dict) or row.get("id") is None
                    or not (row.get("updated_at") or row.get("created_at"))):
                raise ConnectorError("Kantata sent a record without an id or date; nothing was saved")
            rows.append(row)
        return rows

    def _in_scope(self, workspace_id) -> bool:
        if not self.workspace_ids:
            return True
        try:
            return int(workspace_id) in self.workspace_ids
        except (TypeError, ValueError):
            return False

    def _message(self, phase: str, row: dict, data: dict) -> ExternalComm | None:
        changed = row.get("updated_at") or row.get("created_at")
        workspace_id = row.get("id") if phase == "workspaces" else row.get("workspace_id")
        if not self._in_scope(workspace_id):
            return None
        workspace = (data.get("workspaces") or {}).get(str(workspace_id)) or {}
        project = workspace.get("title") or (f"Project {workspace_id}" if workspace_id else "Unknown project")
        link = f"{APP}/workspaces/{workspace_id}" if str(workspace_id or "").isdigit() else None
        users = data.get("users") or {}
        author = None
        if phase == "workspaces":
            status = row.get("status") if isinstance(row.get("status"), dict) else {}
            lines = [
                f"Kantata project: {row.get('title') or project}",
                f"Status: {status.get('message') or 'not set'}",
                f"Start date: {row.get('start_date') or 'not set'}",
                f"Due date: {row.get('effective_due_date') or row.get('due_date') or 'not set'}",
            ]
            if row.get("percentage_complete") is not None:
                lines.append(f"Complete: {row['percentage_complete']}%")
            if row.get("archived"):
                lines.append("Archived in Kantata")
            if row.get("description"):
                lines.append(f"Description: {_text(row['description'], _DESCRIPTION_LIMIT)}")
        elif phase == "stories":
            kind = str(row.get("story_type") or "task").capitalize()
            assignees = [
                (users.get(str(uid)) or {}).get("full_name") for uid in (row.get("assignee_ids") or [])
            ]
            lines = [
                f"Kantata {kind.lower()}: {row.get('title') or 'Untitled'}",
                f"Project: {project}",
                f"State: {row.get('state') or 'unknown'}",
                f"Start date: {row.get('start_date') or 'not set'}",
                f"Due date: {row.get('due_date') or 'not set'}",
                f"Assigned to: {', '.join(a for a in assignees if a) or 'nobody'}",
            ]
            if row.get("priority"):
                lines.append(f"Priority: {row['priority']}")
            if row.get("percentage_complete") is not None:
                lines.append(f"Complete: {row['percentage_complete']}%")
            if row.get("description"):
                lines.append(f"Description: {_text(row['description'], _DESCRIPTION_LIMIT)}")
        else:
            text = _text(row.get("message"), _BODY_LIMIT - 200)
            if not text:
                return None
            author = (users.get(str(row.get("user_id"))) or {}).get("full_name")
            lines = [f"Kantata post in {project}", text]
        body = "\n".join(lines)
        return ExternalComm(
            external_id=f"{phase}:{row['id']}@{changed}",
            author=author,
            body=_text(body, _BODY_LIMIT),
            occurred_at=_time(changed),
            source_url=link,
        )
