"""The assistant tool contract as clients see it, and what changed since the last recorded release (MCP-10).

A connected Claude keeps a cached tool list (found in the real-Claude drill, 2026-11-08): after a release changes a
tool's arguments, people must use "Refresh tools list" or reconnect before Claude can use the new shape. So every
change to what `tools/list` returns has to be noticed, classified and written down for partners. This module:

- takes a stable snapshot of the live server's tools (arguments, return schema, hints, UI resource, description);
- compares it with the committed snapshot (docs/implementation/mcp-contract/tools.json) and sorts each difference into
  **breaking** (a client's existing calls can fail or mean something else), **additive** (old calls keep working;
  refresh to use the new part) or **wording** (descriptions only; still changes what the assistant reads);
- derives a short contract version from the snapshot, which the changelog must mention.

Deterministic, no database, no model. `scripts/mcp_contract.py` is the command-line front end;
`tests/test_mcp_contract.py` fails CI when the tools change without the snapshot and changelog being updated.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_PATH = REPO_ROOT / "docs" / "implementation" / "mcp-contract" / "tools.json"
CHANGELOG_PATH = REPO_ROOT / "docs" / "implementation" / "mcp-changelog.md"

_PLACEHOLDER_ORG = "00000000-0000-0000-0000-000000000000"
_PLACEHOLDER_USER = "00000000-0000-0000-0000-000000000001"


def _strip_titles(node):
    """Drop the generator's own `title` labels ("_open_ondatraceArguments", "Result"): they carry no contract and
    change with internal function names. A *property* called title is a dict under "properties" and is kept."""
    if isinstance(node, dict):
        return {k: _strip_titles(v) for k, v in node.items() if not (k == "title" and isinstance(v, str))}
    if isinstance(node, list):
        return [_strip_titles(v) for v in node]
    return node


def _tool_entry(tool) -> dict:
    from pmo_agents.mcp_payloads import decoded_schema

    raw = tool.model_dump(by_alias=True, exclude_none=True)
    meta = raw.get("_meta") or {}
    return {
        "description": raw.get("description", ""),
        "annotations": raw.get("annotations", {}),
        "input_schema": _strip_titles(raw.get("inputSchema", {})),
        "output_schema": _strip_titles(raw.get("outputSchema", {})),
        "decoded_output_schema": decoded_schema(tool.name),
        "ui_resource": (meta.get("ui") or {}).get("resourceUri"),
    }


def live_snapshot() -> dict:
    """What `tools/list` returns today, keyed by tool name. Building the server opens no connection."""
    from pmo_agents.mcp_server import build_server

    server = build_server(_PLACEHOLDER_ORG, _PLACEHOLDER_USER, connect=lambda: None)
    tools = asyncio.run(server.list_tools())
    return {"tools": {t.name: _tool_entry(t) for t in sorted(tools, key=lambda t: t.name)}}


def canonical(snapshot: dict) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def contract_version(snapshot: dict) -> str:
    """Twelve hex characters of the snapshot's hash: changes whenever anything a client sees changes."""
    return hashlib.sha256(canonical(snapshot).encode("utf-8")).hexdigest()[:12]


def load_committed(path: Path = SNAPSHOT_PATH) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


@dataclass
class ContractDiff:
    breaking: list[str] = field(default_factory=list)
    additive: list[str] = field(default_factory=list)
    wording: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.breaking or self.additive or self.wording)

    @property
    def level(self) -> str:
        return "breaking" if self.breaking else "additive" if self.additive else "wording" if self.wording else "none"

    def lines(self) -> list[str]:
        return ([f"BREAKING  {x}" for x in self.breaking] + [f"additive  {x}" for x in self.additive]
                + [f"wording   {x}" for x in self.wording])


def _types(schema: dict) -> set[str]:
    """The JSON types a property accepts, looking through anyOf/oneOf (optional fields are `anyOf [T, null]`)."""
    if "type" in schema:
        t = schema["type"]
        return set(t) if isinstance(t, list) else {t}
    out: set[str] = set()
    for key in ("anyOf", "oneOf"):
        for option in schema.get(key, []):
            out |= _types(option)
    return out


def _enum(schema: dict) -> set | None:
    if "enum" in schema:
        return set(map(json.dumps, schema["enum"]))
    for key in ("anyOf", "oneOf"):
        for option in schema.get(key, []):
            found = _enum(option)
            if found is not None:
                return found
    return None


def _constraints_by_type(schema: dict) -> dict[str, list[str]]:
    """Compare constraints of shared JSON types even when a union also adds/removes a type."""
    common = {k: v for k, v in schema.items() if k not in {"type", "enum", "description", "anyOf", "oneOf"}}
    out: dict[str, list[str]] = {}
    declared = schema.get("type", [])
    declared = [declared] if isinstance(declared, str) else declared
    for kind in declared:
        out.setdefault(kind, []).append(json.dumps(common, sort_keys=True))
    for operator in ("anyOf", "oneOf"):
        for branch in schema.get(operator, []):
            for kind, constraints in _constraints_by_type(branch).items():
                for constraint in constraints:
                    merged = {**common, **json.loads(constraint)}
                    out.setdefault(kind, []).append(json.dumps(merged, sort_keys=True))
    if not out:
        out["*"] = [json.dumps(common, sort_keys=True)]
    return {kind: sorted(values) for kind, values in out.items()}


def _enum_count(schema: dict) -> int:
    return int("enum" in schema) + sum(_enum_count(branch) for operator in ("anyOf", "oneOf")
                                      for branch in schema.get(operator, []))


def _compare_tool(name: str, old: dict, new: dict, diff: ContractDiff) -> None:
    old_in, new_in = old.get("input_schema", {}), new.get("input_schema", {})
    old_props, new_props = old_in.get("properties", {}), new_in.get("properties", {})
    old_req, new_req = set(old_in.get("required", [])), set(new_in.get("required", []))

    for arg in sorted(set(old_props) - set(new_props)):
        diff.breaking.append(f"{name}: argument `{arg}` removed")
    for arg in sorted(set(new_props) - set(old_props)):
        if arg in new_req:
            diff.breaking.append(f"{name}: new required argument `{arg}`")
        else:
            diff.additive.append(f"{name}: new optional argument `{arg}`")
    for arg in sorted(set(old_props) & set(new_props)):
        before, after = old_props[arg], new_props[arg]
        if arg in new_req and arg not in old_req:
            diff.breaking.append(f"{name}: argument `{arg}` is now required")
        elif arg in old_req and arg not in new_req:
            diff.additive.append(f"{name}: argument `{arg}` is now optional")
        lost = _types(before) - _types(after)
        gained = _types(after) - _types(before)
        if lost:
            diff.breaking.append(f"{name}: argument `{arg}` no longer accepts {', '.join(sorted(lost))}")
        if gained:
            diff.additive.append(f"{name}: argument `{arg}` now also accepts {', '.join(sorted(gained))}")
        old_enum, new_enum = _enum(before), _enum(after)
        if old_enum is not None and new_enum is not None:
            if old_enum - new_enum:
                diff.breaking.append(f"{name}: argument `{arg}` dropped allowed values {', '.join(sorted(old_enum - new_enum))}")
            if new_enum - old_enum:
                diff.additive.append(f"{name}: argument `{arg}` gained allowed values {', '.join(sorted(new_enum - old_enum))}")
        elif old_enum is None and new_enum is not None:
            diff.breaking.append(f"{name}: argument `{arg}` is now limited to fixed values")
        elif old_enum is not None and new_enum is None:
            diff.additive.append(f"{name}: argument `{arg}` is no longer limited to fixed values")
        before_constraints, after_constraints = _constraints_by_type(before), _constraints_by_type(after)
        if any(before_constraints[kind] != after_constraints[kind]
               for kind in before_constraints.keys() & after_constraints.keys()):
            diff.breaking.append(f"{name}: argument `{arg}` constraints or nested shape changed (review)")
        explained = bool(lost or gained or old_enum != new_enum or before_constraints != after_constraints)
        shape_before = {k: v for k, v in before.items() if k != "description"}
        shape_after = {k: v for k, v in after.items() if k != "description"}
        if shape_before != shape_after and (
            "oneOf" in before or "oneOf" in after or _enum_count(before) > 1 or _enum_count(after) > 1
        ):
            # Exclusivity and multiple branch enums can narrow accepted values even while a new type is added.
            diff.breaking.append(f"{name}: argument `{arg}` complex union changed (review)")
        if shape_before != shape_after and not explained:
            # Limits, formats, defaults, nested item shapes: can't tell safely whether old calls still pass,
            # so a person decides (and can say so in the changelog) rather than this guessing "additive".
            diff.breaking.append(f"{name}: argument `{arg}` constraints or nested shape changed (review)")
        if before.get("description") != after.get("description"):
            diff.wording.append(f"{name}: argument `{arg}` description changed")

    root_before = {k: v for k, v in old_in.items() if k not in {"properties", "required"}}
    root_after = {k: v for k, v in new_in.items() if k not in {"properties", "required"}}
    if root_before != root_after:
        diff.breaking.append(f"{name}: top-level input constraints changed (review)")
    if old.get("decoded_output_schema") != new.get("decoded_output_schema"):
        if not old.get("decoded_output_schema"):
            diff.additive.append(f"{name}: decoded JSON output contract recorded")
        else:
            diff.breaking.append(f"{name}: decoded JSON output contract changed (review)")
    if old.get("output_schema") != new.get("output_schema"):
        diff.breaking.append(f"{name}: return schema changed")
    if old.get("annotations") != new.get("annotations"):
        diff.breaking.append(f"{name}: hints changed {old.get('annotations')} -> {new.get('annotations')}")
    if old.get("ui_resource") != new.get("ui_resource"):
        target = new.get("ui_resource")
        (diff.breaking if old.get("ui_resource") else diff.additive).append(
            f"{name}: interactive card {'now ' + str(target) if target else 'removed'}")
    if old.get("description") != new.get("description"):
        diff.wording.append(f"{name}: description changed")


def compare(old: dict | None, new: dict) -> ContractDiff:
    diff = ContractDiff()
    old_tools = (old or {}).get("tools", {})
    new_tools = new.get("tools", {})
    for name in sorted(set(old_tools) - set(new_tools)):
        diff.breaking.append(f"tool `{name}` removed")
    for name in sorted(set(new_tools) - set(old_tools)):
        diff.additive.append(f"new tool `{name}`")
    for name in sorted(set(old_tools) & set(new_tools)):
        _compare_tool(name, old_tools[name], new_tools[name], diff)
    return diff


def changelog_mentions(version: str, path: Path = CHANGELOG_PATH) -> bool:
    return path.exists() and f"`{version}`" in path.read_text(encoding="utf-8")
