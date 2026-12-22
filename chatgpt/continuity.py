"""Local, versioned Ondatrace snapshots. No network or inferred permissions."""
import argparse
import json
import re
from pathlib import Path


def require(condition):
    if not condition:
        raise ValueError("Invalid data, scope, approval or revision")


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def load(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 8_000_000)
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def write(path, data):
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    require(len(text.encode()) <= 8_000_000)
    with path.open("x", encoding="utf-8") as f:
        f.write(text)


def check_text(value, limit=2000):
    require(isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and all(c.isprintable() for c in value))


def check_identity(data, project):
    require(data["project"] == project and re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", project))
    require(type(data["revision"]) is int and data["revision"] > 0)


def check_org(org):
    if org is None:
        return
    require(set(org) == {"profile", "records", "state"})
    require(isinstance(org["state"], dict) and set(org["state"]) == {"last_refresh"})
    require(isinstance(org["records"], list) and isinstance(org["profile"], dict))
    require(org["profile"]["confirmed"] is True and org["profile"]["identity"] == "me")


def private(data, project):
    check_identity(data, project)
    require(set(data) == {"format", "project", "revision", "items", "org"})
    require(data["format"] == "ondatrace-private-v1" and isinstance(data["items"], list))
    check_org(data["org"])
    seen = set()
    for row in data["items"]:
        require(set(row) == {"id", "basis", "summary", "source"})
        for field in row.values():
            check_text(field)
        require(row["basis"] in {"observed", "promise", "forecast", "decision", "proposal", "inference"})
        require(row["id"] not in seen)
        seen.add(row["id"])
    return data


def handoff(data, project, audience, revision):
    check_identity(data, project)
    require(set(data) == {"format", "project", "revision", "audience", "summary"})
    require(data["format"] == "ondatrace-handoff-v1" and data["revision"] == revision)
    check_text(audience, 160)
    check_text(data["summary"], 1000)
    require(audience == data["audience"])
    return data


def run(args):
    data = load(args.input)
    if args.action in ("export", "receive"):
        require(args.audience and args.revision)
        packet = handoff(data, args.project, args.audience, args.revision)
        if args.action == "export":
            require(args.approved and args.output)
            write(args.output, packet)
        else:
            print(json.dumps(packet))
        return
    data = private(data, args.project)
    if args.action == "read":
        print(json.dumps(data))
    elif args.action == "restore":
        require(args.output and data["org"])
        args.output.mkdir(mode=0o700)
        for key, obj in data["org"].items():
            write(args.output / (key + ".json"), obj)
    elif args.action == "save":
        require(args.approved and args.output)
        if args.previous:
            old = private(load(args.previous), args.project)
            require(data["revision"] == old["revision"] + 1)
            # Evidence is append-only. Corrections receive a new ID.
            current = {row["id"]: row for row in data["items"]}
            require(all(current.get(row["id"]) == row for row in old["items"]))
            if old["org"] and not args.org:
                require(data["org"] == old["org"])
        else:
            require(data["revision"] == 1)
        if args.org:
            data["org"] = {k: load(args.org / (k + ".json")) for k in ("profile", "records", "state")}
            check_org(data["org"])
        write(args.output, data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("read", "restore", "save", "export", "receive"))
    parser.add_argument("input", type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--audience")
    parser.add_argument("--revision", type=int)
    parser.add_argument("--approved", action="store_true")
    for flag in ("output", "org", "previous"):
        parser.add_argument("--" + flag, type=Path)
    try:
        run(parser.parse_args())
    except (ValueError, OSError, TypeError, KeyError, RecursionError):
        parser.error("Check file format, project, revision, audience, approval and unused output path.")
