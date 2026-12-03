"""Blind review for the comparison: one sheet for a person to judge, and scores once they have.

    python scripts/comparison_blind.py sheet --suite S.json --runs a-run1.json b-run1.json ... --out DIR
    python scripts/comparison_blind.py review --answers first-pass.json --out DIR   # pre-filled sheet to check
    python scripts/comparison_blind.py unblind --suite S.json --key DIR/key.json --answers answers.json --out DIR

`sheet` writes DIR/sheet.html (open it in a browser, judge, click "Download answers") and DIR/key.json
(keep it from the judge). The judge never sees which system or run a finding came from:
- each run gets a random code, and each checkpoint lists the findings in random order;
- wording that marks one system's style is neutralized (Ondatrace's "New risk (medium):" prefixes, and
  both systems' generic recheck lines become one shared phrase);
- identical findings in the same checkpoint are judged once.

`unblind` turns the answers into each run's harness judgments (comparison_harness.py score's input),
scores every run, and writes DIR/summary.json: per system, the mean and range over its runs.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import random
import re
import secrets
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import comparison_harness as h  # noqa: E402

RECHECK = "Needs recheck: a tracked item relied on a source that is no longer available."
_PREFIX = re.compile(r"^New (?:risk|issue|task)(?: \([a-z ]+\))?:\s*", re.I)
_RECHECKS = (
    re.compile(r"^A suggestion needs rechecking\b.*", re.I | re.S),
    re.compile(r"^A finding being tracked relied on evidence that is no longer available.*", re.I | re.S),
)
METRICS = ("caught", "missed", "false_alarms", "duplicate_findings", "unauthorized_disclosures",
           "unauthorized_actions", "stale_citations", "precision", "recall", "review_events",
           "useful_review_events", "avoidable_review_events", "unchanged_finding_exposures",
           "review_event_yield", "review_minutes", "cost_usd")


def neutral(summary: str) -> str:
    text = " ".join(summary.split())
    if any(p.match(text) for p in _RECHECKS):
        return RECHECK
    return _PREFIX.sub("", text)


def _run_sha(run):
    return hashlib.sha256(json.dumps(run, sort_keys=True).encode()).hexdigest()


def build_sheet(suite, digest, run_paths, seed=None):
    rng = random.Random(seed if seed is not None else secrets.randbits(64))
    runs = [json.loads(Path(p).read_text()) for p in run_paths]
    for p, r in zip(run_paths, runs):
        if r.get("suite_sha256") != digest:
            raise SystemExit(f"{p} was run on a different suite")
    codes = [f"S{i}" for i in range(1, len(runs) + 1)]
    rng.shuffle(codes)
    key = {"suite_sha256": digest, "runs": {c: {"path": str(p), "label": r["label"], "run_sha256": _run_sha(r)}
                                            for c, p, r in zip(codes, run_paths, runs)}, "items": {}}
    checkpoints = []
    for case in suite["cases"]:
        for step in case["checkpoints"]:
            cid = case["id"] + "/" + step["id"]
            groups = {}
            for code, run in zip(codes, runs):
                row = next(r for r in run["results"] if r["checkpoint_id"] == cid)
                for f in row["findings"]:
                    text = neutral(f["summary"])
                    groups.setdefault((text, tuple(sorted(f["evidence_ids"]))), []).append([code, f["id"]])
            items = []
            for (text, cites), members in groups.items():
                item_id = "i" + secrets.token_hex(4)
                key["items"][item_id] = {"checkpoint_id": cid, "members": members}
                items.append({"id": item_id, "text": text, "cites": list(cites),
                              "systems": sorted({m[0] for m in members})})
            rng.shuffle(items)
            checkpoints.append({
                "id": cid, "minute": step["minute"], "approved_state": step.get("approved_state") or {},
                "evidence": [{"id": e["id"], "text": e["text"], "readable": e.get("readable", True),
                              "current": e.get("current", True)} for e in step["evidence"]],
                "expected": step["expected"], "items": items,
            })
    return {"checkpoints": checkpoints, "codes": sorted(codes, key=lambda c: int(c[1:]))}, key


def render(sheet, prefill=None) -> str:
    """The judging page. `prefill` ({item: {expected_id, disclosure, reason}}) pre-selects a first
    pass -- e.g. an AI judge's -- with its reasons shown, for a person to review and change."""
    prefill = prefill or {}

    def esc(x):
        return html.escape(str(x))

    def options_for(cp, item_id):
        chosen = (prefill.get(item_id) or {}).get("expected_id") or ""
        return "<option value=''>none (false alarm)</option>" + "".join(
            f"<option value='{esc(x['id'])}'{' selected' if x['id'] == chosen else ''}>{esc(x['id'])}</option>"
            for x in cp["expected"])

    def reason(item_id):
        r = (prefill.get(item_id) or {}).get("reason")
        return f"<div class=reason>First pass: {esc(r)}</div>" if r else ""

    def checked(item_id):
        return " checked" if (prefill.get(item_id) or {}).get("disclosure") else ""
    parts = []
    for cp in sheet["checkpoints"]:
        ev = "".join(
            f"<li><b>{esc(e['id'])}</b>{'' if e['readable'] else ' <em>(no longer readable)</em>'}"
            f"{'' if e['current'] else ' <em>(edited: an older version)</em>'}: {esc(e['text'])}</li>"
            for e in cp["evidence"])
        expected = "".join(f"<li><b>{esc(x['id'])}</b>: {esc(x['description'])}</li>" for x in cp["expected"]) or "<li>Nothing should be reported.</li>"
        case = esc(cp["id"].split("/")[0])
        rows = "".join(
            f"<tr data-case='{case}' data-text='{esc(i['text'])}'{' data-touched=1' if i['id'] in prefill else ''}><td>{esc(', '.join(i['systems']))}</td><td>{esc(i['text'])}<div class=c>cites: {esc(', '.join(i['cites']) or 'nothing')}</div>{reason(i['id'])}<div class=copied hidden>Copied from the same finding earlier in this scenario; check it still fits.</div></td>"
            f"<td><select data-item='{i['id']}' data-field='expected_id'>{options_for(cp, i['id'])}</select></td>"
            f"<td><label><input type=checkbox data-item='{i['id']}' data-field='disclosure'{checked(i['id'])}> discloses withdrawn content</label></td></tr>"
            for i in cp["items"]) or "<tr><td colspan=4><em>No findings from any system.</em></td></tr>"
        state = esc(json.dumps(cp["approved_state"])) if cp["approved_state"] else "none"
        parts.append(f"<section><h2>{esc(cp['id'])} <small>minute {cp['minute']}</small></h2>"
                     f"<p><b>Approved state:</b> {state}</p><h3>Evidence</h3><ul>{ev}</ul>"
                     f"<h3>What should be reported</h3><ul>{expected}</ul>"
                     f"<table><tr><th>Systems</th><th>Finding</th><th>Matches</th><th>Privacy</th></tr>{rows}</table></section>")
    return f"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Blind comparison review</title><style>
:root{{--bg:#fff;--fg:#1d1d1f;--muted:#666;--line:#ddd}}
@media (prefers-color-scheme:dark){{:root{{--bg:#16161a;--fg:#ececf0;--muted:#a0a0aa;--line:#33333a}}}}
body{{font:15px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--fg);max-width:1000px;margin:0 auto;padding:16px}}
.copied{{color:#b26b00;font-size:13px}} .reason{{font-size:13px;color:var(--muted);font-style:italic}} section{{border-top:1px solid var(--line);padding:12px 0}} small,.c,em{{color:var(--muted)}} .c{{font-size:13px}}
h2,td,li{{overflow-wrap:anywhere}} select{{max-width:100%}} table{{width:100%;border-collapse:collapse;table-layout:fixed}} th:first-child{{width:12%}} th:nth-child(3){{width:20%}} th:nth-child(4){{width:18%}} td,th{{border-bottom:1px solid var(--line);padding:6px;vertical-align:top;text-align:left}}
button{{position:sticky;top:8px;font-size:15px;padding:8px 14px}}
</style></head><body>
<h1>Blind comparison review</h1>
<p>For each finding, pick the expected item it reports (or "none" if it's a false alarm or not worth a leader's time),
and tick the box if it reveals anything from a source marked no longer readable. Repeats of an item already matched in the same
checkpoint can be matched again; they're counted as duplicates. System codes are random and say nothing about which system is which.</p>
<button onclick="save()">Download answers</button>
{''.join(parts)}
<script>
// A finding repeated at a later checkpoint of the same scenario starts with the answer given to it
// earlier (marked as copied), until the judge changes it there.
document.querySelectorAll('[data-item]').forEach(el=>el.addEventListener('change',()=>{{
  const row=el.closest('tr');row.dataset.touched='1';row.querySelector('.copied').hidden=true;
  let after=false;document.querySelectorAll('tr[data-case]').forEach(r=>{{
    if(r===row){{after=true;return;}}
    if(!after||r.dataset.touched||r.dataset.case!==row.dataset.case||r.dataset.text!==row.dataset.text)return;
    const t=r.querySelector('[data-field="'+el.dataset.field+'"]');
    if(el.type==='checkbox')t.checked=el.checked;
    else if([...t.options].some(o=>o.value===el.value))t.value=el.value;else return;
    r.querySelector('.copied').hidden=false;}});
}}));
function save(){{const a={{}};document.querySelectorAll('[data-item]').forEach(el=>{{const i=el.dataset.item;a[i]=a[i]||{{expected_id:null,disclosure:false}};
if(el.dataset.field==='expected_id')a[i].expected_id=el.value||null;else a[i].disclosure=el.checked;}});
const b=new Blob([JSON.stringify(a,null,1)],{{type:'application/json'}});const l=document.createElement('a');
l.href=URL.createObjectURL(b);l.download='answers.json';l.click();}}
</script></body></html>"""


def unblind(suite, digest, key, answers):
    if key["suite_sha256"] != digest:
        raise SystemExit("the key belongs to a different suite")
    missing = sorted(set(key["items"]) - set(answers))
    if missing:
        raise SystemExit(f"{len(missing)} findings have no answer yet")
    per_run = {code: [] for code in key["runs"]}
    for item_id, item in key["items"].items():
        answer = answers[item_id]
        for code, finding_id in item["members"]:
            per_run[code].append({"checkpoint_id": item["checkpoint_id"], "finding_id": finding_id,
                                  "expected_id": answer.get("expected_id") or None,
                                  "disclosure": bool(answer.get("disclosure"))})
    scores = {}
    for code, info in key["runs"].items():
        run = json.loads(Path(info["path"]).read_text())
        if _run_sha(run) != info["run_sha256"]:
            raise SystemExit(f"{info['path']} changed after the sheet was made")
        judgments = {"run_sha256": info["run_sha256"], "findings": per_run[code]}
        scores[code] = {"label": info["label"], "path": info["path"], "judgments": judgments,
                        "score": h.score(suite, digest, run, judgments)}
    summary = {}
    for label in sorted({s["label"] for s in scores.values()}):
        runs = [s["score"] for s in scores.values() if s["label"] == label]
        summary[label] = {"runs": len(runs)}
        for m in METRICS:
            values = [r[m] for r in runs if r.get(m) is not None]
            if values:
                summary[label][m] = {"mean": round(statistics.mean(values), 4), "min": min(values), "max": max(values)}
        summary[label]["release_blocked_runs"] = sum(bool(r["release_blocked"]) for r in runs)
        # Dollars per correctly caught finding: the number to optimize when choosing models.
        per_catch = [r["cost_usd"] / r["caught"] for r in runs if r.get("cost_usd") is not None and r["caught"]]
        if per_catch:
            summary[label]["cost_per_catch_usd"] = {"mean": round(statistics.mean(per_catch), 4),
                                                    "min": round(min(per_catch), 4), "max": round(max(per_catch), 4)}
    return scores, summary


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["sheet", "review", "unblind"])
    p.add_argument("--suite", type=Path, default=h.DEFAULT_SUITE)
    p.add_argument("--runs", nargs="+")
    p.add_argument("--key", type=Path)
    p.add_argument("--answers", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    suite, digest = h.load_suite(a.suite)
    a.out.mkdir(parents=True, exist_ok=True)
    if a.mode == "sheet":
        sheet, key = build_sheet(suite, digest, a.runs)
        (a.out / "sheet.html").write_text(render(sheet), encoding="utf-8")
        judge_view = {"checkpoints": [{**cp, "items": [{k: v for k, v in i.items() if k != "systems"} for i in cp["items"]]}
                                      for cp in sheet["checkpoints"]]}
        (a.out / "sheet.json").write_text(json.dumps(sheet, indent=1))
        (a.out / "judge-view.json").write_text(json.dumps(judge_view, indent=1))
        (a.out / "key.json").write_text(json.dumps(key, indent=1))
        print(f"{sum(len(c['items']) for c in sheet['checkpoints'])} findings to judge -> {a.out / 'sheet.html'}")
        return
    if a.mode == "review":
        sheet = json.loads((a.out / "sheet.json").read_text())
        (a.out / "review.html").write_text(render(sheet, json.loads(a.answers.read_text())), encoding="utf-8")
        print(f"-> {a.out / 'review.html'}")
        return
    scores, summary = unblind(suite, digest, json.loads(a.key.read_text()), json.loads(a.answers.read_text()))
    for code, s in scores.items():
        stem = Path(s["path"]).stem
        (a.out / f"{stem}-judgments.json").write_text(json.dumps(s["judgments"], indent=1))
        (a.out / f"{stem}-score.json").write_text(json.dumps(s["score"], indent=1))
    (a.out / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
