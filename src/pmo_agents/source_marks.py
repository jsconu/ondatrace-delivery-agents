"""Which tool a piece of evidence came from, and the small mark Ondatrace draws for it.

Evidence keeps its tool in one of two places: an inbox message's `source` ("slack", "jira", "outlook_email" ...),
or, for an update the person's own Claude saved, the author line "<Tool> (saved by Claude)" (host_evidence_store).
tool_for() reads either. Marks for Jira, Slack, Outlook, Zoom and Webex come from Simple Icons 11.15.0 (CC0-1.0;
brand names and marks remain their owners'); Simple Icons has no monday.com mark, so monday.com gets a plain
board icon of our own with its name beside it. A tool without a mark keeps the letter Ondatrace showed before.
"""
from __future__ import annotations

import re

# key: (label, colour, SVG path in a 24x24 box or None)
TOOLS: dict[str, tuple[str, str, str | None]] = {
    "jira": ("Jira", "#0052CC", "M11.571 11.513H0a5.218 5.218 0 0 0 5.232 5.215h2.13v2.057A5.215 5.215 0 0 0 12.575 24V12.518a1.005 1.005 0 0 0-1.005-1.005zm5.723-5.756H5.736a5.215 5.215 0 0 0 5.215 5.214h2.129v2.058a5.218 5.218 0 0 0 5.215 5.214V6.758a1.001 1.001 0 0 0-1.001-1.001zM23.013 0H11.455a5.215 5.215 0 0 0 5.215 5.215h2.129v2.057A5.215 5.215 0 0 0 24 12.483V1.005A1.001 1.001 0 0 0 23.013 0Z"),
    "slack": ("Slack", "#4A154B", "M5.042 15.165a2.528 2.528 0 0 1-2.52 2.523A2.528 2.528 0 0 1 0 15.165a2.527 2.527 0 0 1 2.522-2.52h2.52v2.52zM6.313 15.165a2.527 2.527 0 0 1 2.521-2.52 2.527 2.527 0 0 1 2.521 2.52v6.313A2.528 2.528 0 0 1 8.834 24a2.528 2.528 0 0 1-2.521-2.522v-6.313zM8.834 5.042a2.528 2.528 0 0 1-2.521-2.52A2.528 2.528 0 0 1 8.834 0a2.528 2.528 0 0 1 2.521 2.522v2.52H8.834zM8.834 6.313a2.528 2.528 0 0 1 2.521 2.521 2.528 2.528 0 0 1-2.521 2.521H2.522A2.528 2.528 0 0 1 0 8.834a2.528 2.528 0 0 1 2.522-2.521h6.312zM18.956 8.834a2.528 2.528 0 0 1 2.522-2.521A2.528 2.528 0 0 1 24 8.834a2.528 2.528 0 0 1-2.522 2.521h-2.522V8.834zM17.688 8.834a2.528 2.528 0 0 1-2.523 2.521 2.527 2.527 0 0 1-2.52-2.521V2.522A2.527 2.527 0 0 1 15.165 0a2.528 2.528 0 0 1 2.523 2.522v6.312zM15.165 18.956a2.528 2.528 0 0 1 2.523 2.522A2.528 2.528 0 0 1 15.165 24a2.527 2.527 0 0 1-2.52-2.522v-2.522h2.52zM15.165 17.688a2.527 2.527 0 0 1-2.52-2.523 2.526 2.526 0 0 1 2.52-2.52h6.313A2.527 2.527 0 0 1 24 15.165a2.528 2.528 0 0 1-2.522 2.523h-6.313z"),
    "outlook": ("Outlook", "#0078D4", "M7.88 12.04q0 .45-.11.87-.1.41-.33.74-.22.33-.58.52-.37.2-.87.2t-.85-.2q-.35-.21-.57-.55-.22-.33-.33-.75-.1-.42-.1-.86t.1-.87q.1-.43.34-.76.22-.34.59-.54.36-.2.87-.2t.86.2q.35.21.57.55.22.34.31.77.1.43.1.88zM24 12v9.38q0 .46-.33.8-.33.32-.8.32H7.13q-.46 0-.8-.33-.32-.33-.32-.8V18H1q-.41 0-.7-.3-.3-.29-.3-.7V7q0-.41.3-.7Q.58 6 1 6h6.5V2.55q0-.44.3-.75.3-.3.75-.3h12.9q.44 0 .75.3.3.3.3.75V10.85l1.24.72h.01q.1.07.18.18.07.12.07.25zm-6-8.25v3h3v-3zm0 4.5v3h3v-3zm0 4.5v1.83l3.05-1.83zm-5.25-9v3h3.75v-3zm0 4.5v3h3.75v-3zm0 4.5v2.03l2.41 1.5 1.34-.8v-2.73zM9 3.75V6h2l.13.01.12.04v-2.3zM5.98 15.98q.9 0 1.6-.3.7-.32 1.19-.86.48-.55.73-1.28.25-.74.25-1.61 0-.83-.25-1.55-.24-.71-.71-1.24t-1.15-.83q-.68-.3-1.55-.3-.92 0-1.64.3-.71.3-1.2.85-.5.54-.75 1.3-.25.74-.25 1.63 0 .85.26 1.56.26.72.74 1.23.48.52 1.17.81.69.3 1.56.3zM7.5 21h12.39L12 16.08V17q0 .41-.3.7-.29.3-.7.3H7.5zm15-.13v-7.24l-5.9 3.54Z"),
    "zoom": ("Zoom", "#0B5CFF", "M5.033 14.649H.743a.74.74 0 0 1-.686-.458.74.74 0 0 1 .16-.808L3.19 10.41H1.06A1.06 1.06 0 0 1 0 9.35h3.957c.301 0 .57.18.686.458a.74.74 0 0 1-.161.808L1.51 13.59h2.464c.585 0 1.06.475 1.06 1.06zM24 11.338c0-1.14-.927-2.066-2.066-2.066-.61 0-1.158.265-1.537.686a2.061 2.061 0 0 0-1.536-.686c-1.14 0-2.066.926-2.066 2.066v3.311a1.06 1.06 0 0 0 1.06-1.06v-2.251a1.004 1.004 0 0 1 2.013 0v2.251c0 .586.474 1.06 1.06 1.06v-3.311a1.004 1.004 0 0 1 2.012 0v2.251c0 .586.475 1.06 1.06 1.06zM16.265 12a2.728 2.728 0 1 1-5.457 0 2.728 2.728 0 0 1 5.457 0zm-1.06 0a1.669 1.669 0 1 0-3.338 0 1.669 1.669 0 0 0 3.338 0zm-4.82 0a2.728 2.728 0 1 1-5.458 0 2.728 2.728 0 0 1 5.457 0zm-1.06 0a1.669 1.669 0 1 0-3.338 0 1.669 1.669 0 0 0 3.338 0z"),
    "webex": ("Webex", "#00BEF2", "M21.78 7.376c.512 1.181.032 2.644-1.11 3.106-2.157.888-3-1.295-3-1.295-.236-.55-.727-1.496-1.335-1.496-.204 0-.503 0-.94.844-.229.443-.434 1.185-.616 1.84l-.09.32c-.373-1.587-.821-3.454-1.536-4.816-.195-.38-.42-.74-.673-1.08a5.135 5.135 0 0 1 1.743-1.337 4.891 4.891 0 0 1 2.112-.463c1.045 0 2.765.338 4.227 2.227.167.206.317.424.448.654.278.441.52.904.726 1.383l.043.113zM.02 8.4C-.15 7.105.8 5.845 1.953 5.755c1.794-.157 2.36 1.385 2.455 1.89l.022.137c.07.44.29 1.838.48 2.744.078.4.244 1.013.353 1.416l.006.022.026.092c.11.4.232.799.362 1.193.185.548.399 1.085.641 1.61.47.955.93 1.45 1.367 1.45.203 0 .512 0 .96-.878.283-.59.512-1.208.684-1.845.373 1.598.811 3.128 1.495 4.456.205.406.444.794.715 1.16a5.124 5.124 0 0 1-1.742 1.338 4.88 4.88 0 0 1-2.112.461c-1.548 0-3.727-.698-5.339-4.005a22.407 22.407 0 0 1-1.078-2.824 26.848 26.848 0 0 1-.693-2.656 48.56 48.56 0 0 1-.215-1.114C.191 9.603.074 8.872.02 8.4zm22.047-2.645-.202-.022h-.052c.222.392.421.797.597 1.215l.053.113c.322.76.346 1.614.068 2.391a3.079 3.079 0 0 1-1.552 1.749 2.93 2.93 0 0 1-1.228.28 3.115 3.115 0 0 1-.854-.135c-.299 1.182-.768 2.634-1.195 3.511-.427.877-.93 1.451-1.378 1.451-.192 0-.501 0-.95-.877a10.746 10.746 0 0 1-.683-1.845 38.722 38.722 0 0 1-.396-1.575 12.67 12.67 0 0 1-.136-.598l-.002-.01c-.406-1.778-.865-3.645-1.655-5.142A8.263 8.263 0 0 0 11.52 4.8a5.136 5.136 0 0 0-1.748-1.34A4.892 4.892 0 0 0 7.654 3c-1.036 0-2.754.338-4.217 2.228.466.223.867.562 1.164.984.305.433.499.933.565 1.458.076.563.256 1.654.47 2.688l.001.007c.021.11.042.221.073.342.126-.34.25-.642.38-.955l.112-.271.128-.293c.235-.55.726-1.496 1.324-1.496.213 0 .513 0 .95.844.296.606.532 1.239.706 1.89.138.507.276 1.047.394 1.587.04.148.07.296.101.444l.006.028c.427 1.879.875 3.69 1.644 5.187.159.317.34.622.545.911.15.215.31.422.48.62 1.27 1.45 2.733 1.8 3.843 1.8 1.548 0 3.738-.698 5.35-4.006.822-1.7 1.515-4.208 1.772-5.48.256-1.27.449-2.419.534-3.115.04-.307.023-.618-.051-.918-.075-.299-.205-.579-.382-.825a2.247 2.247 0 0 0-.653-.607 2.143 2.143 0 0 0-.826-.296z"),
    # A neutral board (three columns of cards), not the monday.com logo.
    "monday": ("monday.com", "#4b5563", "M3 3h5.5v18H3zM9.25 3h5.5v12h-5.5zM15.5 3H21v8h-5.5z"),
    "gmail": ("Gmail", "#5f6368", None),
    "google": ("Google", "#5f6368", None),
    "teams": ("Teams", "#5f6368", None),
}

# What a stored source or a Claude-named tool can be called, normalised to lower-case words.
_ALIASES = {
    "jira": "jira", "jira_cloud": "jira", "atlassian": "jira", "jira_cloud_ppm": "jira",
    "slack": "slack", "chat": None,
    "outlook": "outlook", "outlook_email": "outlook", "microsoft": "outlook", "office365": "outlook", "m365": "outlook",
    "zoom": "zoom", "webex": "webex",
    "monday": "monday", "monday_com": "monday", "mondaycom": "monday", "monday_dev": "monday",
    "gmail": "gmail", "google": "google", "teams": "teams", "microsoft_teams": "teams",
}
_SAVED_BY = re.compile(r"^(?P<tool>.{1,30}?) \(saved by (?P<host>[^)]{1,20})\)$")


def _key(name: str | None) -> str | None:
    if not name:
        return None
    return _ALIASES.get(re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"))


def tool_for(source: str | None, author: str | None) -> str | None:
    """The TOOLS key for a piece of evidence, or None when its tool isn't one we name."""
    saved = _SAVED_BY.match(author or "")
    if saved:
        return _key(saved.group("tool"))
    return _key(source)


def saved_by(author: str | None) -> str | None:
    """"saved by Claude" for an update the person's Claude saved, so the label doesn't repeat the tool."""
    saved = _SAVED_BY.match(author or "")
    return f"saved by {saved.group('host')}" if saved else None


def label(key: str) -> str:
    return TOOLS[key][0]


def attach_source_tools(conn, org_id: str, items: list[dict]) -> None:
    """Set item["source_tools"] to the named tools a Today item's evidence came from, in citation order.
    One query per batch. Items a viewer sees as a takeaway only get none: where a takeaway came from
    stays with the person whose sources they are."""
    cited = {id(i): [str(r["inbox_message_id"]) for r in i.get("evidence_refs") or []
                     if isinstance(r, dict) and r.get("inbox_message_id")]
             for i in items if not i.get("takeaway_only")}
    ids = sorted({m for ms in cited.values() for m in ms})
    found = {str(r["id"]): tool_for(r["source"], r["author"]) for r in conn.execute(
        "SELECT id, source, author FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[])",
        (org_id, ids)).fetchall()} if ids else {}
    for item in items:
        keys = []
        for m in cited.get(id(item), []):
            k = found.get(m)
            if k and k not in keys:
                keys.append(k)
        item["source_tools"] = [{"key": k, "label": label(k)} for k in keys]
