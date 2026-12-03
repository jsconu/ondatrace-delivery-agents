"""Simulated AI: a rule-based stand-in for the model, for testing Ondatrace end to end at no cost.

Route both tiers to it with AI_MAIN_MODEL=simulated:rules and AI_LIGHT_MODEL=simulated:rules
(pmo_agents/llm_router.py). It answers the same requests through the same LLMClient interface, so
every real code path runs -- sorting, evidence reading, portfolio reasoning, privacy checks, Today --
but nothing is sent to any provider and every call costs nothing. Since 2026-11-15 no banner or label marks
its output: findings people read come from their own Claude.

The rules are deliberately simple and predictable, not a model of good judgment:
- sorting: a message is project work if it names an initiative (a capitalized name before words like
  launch, API, cutover, migration, rollout, project, or "Project X") and isn't chatter (lunch,
  birthday, newsletter, password, out-of-office...);
- evidence reading: each sentence with trouble words (late, slipped, delayed, blocked, at risk,
  moved to, overrun, double-booked...) becomes a suggested risk quoting that sentence exactly;
- portfolio reasoning: each piece of evidence with trouble words becomes an insight about the
  projects it mentions, citing every other current source that names one of those projects; a
  tracked insight keeps its key while its trouble is still in the evidence, and is dropped when not;
- anything else (digests, status, chat, intake) gets a short, plainly labelled placeholder answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

from pmo_agents.llm_client import LLMTurnResult, ToolCall

TROUBLE = re.compile(
    r"(?<!nothing )(?<!no )(?<!not )\b(late|slip(?:ped|s|ping)?|delay(?:ed|s)?|block(?:ed|ing|s|ers?)?|at risk|"
    r"resign(?:s|ed|ing)?|move[ds]? to|push(?:ed)? (?:to|back)|overrun|"
    r"over budget|double[- ]booked|behind|missed|can'?t hit|won'?t make|lapse[sd]?|fail(?:ed|ing)?)\b", re.I)
CHATTER = re.compile(
    r"\b(lunch|birthday|cake|newsletter|password|out of office|ooo|parking|fire drill|wifi|holiday party|"
    r"happy hour|unsubscribe|coffee)\b", re.I)
WORK_NOUN = r"(?i:launch|api|cutover|migration|rollout|release|project|programme|program|upgrade|integration|go-live)"
# Names stay case-sensitive (a capital letter starts one); only the words around them ignore case.
NAME = re.compile(rf"\b(?i:project)\s+([A-Z][\w-]+)|\b([A-Z][\w-]{{2,}}(?:\s[A-Z][\w-]+)?)\s+{WORK_NOUN}\b")
STOP = {"The", "This", "That", "Our", "Their", "Your", "New", "Status", "Re", "Fwd", "Task", "Told", "Confidential"}
POSSESSIVE = re.compile(rf"\b([A-Z][\w-]{{2,}})(?:'s\b|\s+[a-z]+\s+{WORK_NOUN}\b)")
# Capitalized words that aren't names: never treat them as what a finding is about.
NOT_NAMES = {"January", "February", "March", "April", "June", "July", "August", "September", "October",
             "November", "December", "Sept", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday", "Told", "Confidential", "Approved", "This", "That", "Their"}
RESOLVED = re.compile(r"\b(renewed|resolved|passed|closed|reassigned|approved moving|delivered|signed)\b", re.I)
DEPENDENCY_REMOVED = re.compile(
    r"\bno longer depends on\b|\b(?:dependency|dependence)\b.{0,40}\b(?:removed|ended|eliminated)\b",
    re.I,
)
PERSON = re.compile(r"\b([A-Z][a-z]+ [A-Z][a-z]+)\b(?= (?:will lead|owns|is booked|on Nov|on Dec|on Oct))|\bneeds ([A-Z][a-z]+ [A-Z][a-z]+)")
# Durable facts worth remembering even when nothing is wrong yet (the simulated "remember" rule).
FACT_PATTERNS = [
    ("dependency", re.compile(r"\bdepends on\b|\bneeds the\b", re.I)),
    ("assignment", re.compile(r"\b(?:will lead|owns|needs [A-Z][a-z]+ [A-Z][a-z]+)\b")),
    ("change", re.compile(r"\bmoved\b.*\b(?:to|from|now)\b", re.I)),
    ("commitment", re.compile(r"\b(?:told|promised|committed)\b", re.I)),
]


def _names(text: str) -> list[str]:
    out = []
    lead = re.match(r"\s*([A-Z][\w-]{2,}):\s", text or "")    # "Redwood: Priya owns the migration"
    if lead and lead.group(1) not in STOP | NOT_NAMES:
        out.append(lead.group(1))
    for m in POSSESSIVE.finditer(text or ""):                  # "Beacon's launch", "Meridian billing API"
        if m.group(1) not in STOP and m.group(1) not in out:
            out.append(m.group(1))
    for m in NAME.finditer(text):
        words = (m.group(1) or m.group(2) or "").split()
        while words and words[0] in STOP:        # "The Orion API" -> "Orion"
            words = words[1:]
        name = " ".join(words)
        if name and name[0].isupper() and name not in out:
            out.append(name)
    return out



def _resolution_labels(text: str, evidence: list[dict]) -> list[str]:
    """Narrow stand-in rule: explicit positive resolution naming the same subject.

    This is simulation behavior, not a production authority to interpret language.
    Negative or mixed trouble/resolution statements deliberately remain unresolved.
    """
    subjects = _names(text)
    lead = re.match(r"([A-Z][a-z]{2,})\b", text)
    if lead and lead.group(1) not in STOP:
        subjects.append(lead.group(1))
    return [e['label'] for e in evidence
            if RESOLVED.search(e['text']) and not TROUBLE.search(e['text'])
            and not re.search(r"\b(?:not|never)\b", e['text'], re.I)
            and any(re.search(r"\b" + re.escape(p) + r"\b", e['text'], re.I) for p in subjects)]

def is_trouble(sentence: str) -> bool:
    """A sentence reports trouble (late, slipped, blocked, lapses...) and doesn't also say it's
    resolved -- unless the resolution is conditional ("lapses unless renewed")."""
    return bool(TROUBLE.search(sentence)) and not (RESOLVED.search(sentence) and "unless" not in sentence.lower())


def repeated_moves(facts: list[dict], at_least: int = 3) -> dict[str, list[dict]]:
    """Projects with `at_least` remembered date changes: the pattern only memory can show.
    Shared by the stand-in and the generic baseline, so they differ in memory, not in rules."""
    by_project: dict[str, list[dict]] = {}
    for f in facts:
        if f["kind"] == "change":
            for proj in f["projects"] or _names(f["statement"]):
                by_project.setdefault(proj, []).append(f)
    return {proj: rows for proj, rows in by_project.items() if len(rows) >= at_least}


def overbooked_people(facts: list[dict], at_least: int = 3) -> dict[str, tuple[list[str], list[dict]]]:
    """People with remembered assignments on `at_least` projects: person -> (projects, facts)."""
    by_person: dict[str, list[dict]] = {}
    for f in facts:
        if f["kind"] == "assignment":
            person = PERSON.search(f["statement"])
            if person:
                by_person.setdefault(person.group(1) or person.group(2), []).append(f)
    out = {}
    for person, rows in by_person.items():
        projects = sorted({p for r in rows for p in (r["projects"] or _names(r["statement"]))})
        if len(projects) >= at_least:
            out[person] = (projects, rows)
    return out


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def _user_text(messages: list[dict]) -> str:
    content = messages[0].get("content") if messages else ""
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content or ""


def _answered(messages: list[dict]) -> bool:
    """Whether this is a follow-up turn after tool results (then the stand-in just stops)."""
    last = messages[-1] if messages else {}
    content = last.get("content")
    return last.get("role") == "user" and isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def _call(name: str, args: dict, n: int = 1) -> ToolCall:
    return ToolCall(id=f"sim-{name}-{n}", name=name, input=args)


def _result(calls: list[ToolCall], text: str = "") -> LLMTurnResult:
    raw = ([{"type": "text", "text": text}] if text else []) + [
        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
    return LLMTurnResult(text=text, tool_calls=calls, stop_reason="tool_use" if calls else "end_turn", raw_content=raw)


def _resolved_later(e: dict, trouble: str, projects: list[str], evidence: list[dict]) -> bool:
    """Explicit positive resolution after this source, using content subjects.

    Retains the upstream resolution path but rejects negative/mixed statements and
    uses source subjects rather than incidental project-link metadata.
    """
    position = next((i for i, row in enumerate(evidence) if row['label'] == e['label']), -1)
    later = [row for i, row in enumerate(evidence) if row['label'] != e['label']
             and (row.get('date') or '') >= (e.get('date') or '')
             and ((row.get('date') or '') > (e.get('date') or '') or i > position)]
    return bool(_resolution_labels(e['text'], later))


class SimulatedClient:
    """The LLMClient interface, answered by the rules above. Costs nothing."""

    def __init__(self, model: str = "rules", max_tokens: int = 2048):
        self.model = model

    def with_model(self, model: str):
        from pmo_agents.llm_router import client_for
        return client_for(model)

    def send(self, system, messages, tools) -> LLMTurnResult:
        names = {t.get("name") for t in tools or []}
        if _answered(messages):
            return _result([], "Done.")
        if "flag_project_signal" in names:
            return self._sort(_user_text(messages))
        if "report_insights" in names:
            return self._reason(messages)
        if "flag_risk" in names:
            return self._read(_user_text(messages))
        return _result([], "This is a placeholder answer: no model was called.")

    def _sort(self, prompt: str) -> LLMTurnResult:
        body = prompt.split("Message:\n", 1)[-1]
        found = _names(body)
        if not found or CHATTER.search(body):
            return _result([], "Not project work.")
        return _result([_call("flag_project_signal", {
            "suggested_name": found[0], "rationale": f"Mentions {found[0]} work."})])

    def _read(self, prompt: str) -> LLMTurnResult:
        evidence = prompt.split("Evidence:\n", 1)[-1]
        calls = []
        for sentence in _sentences(evidence):
            if sentence.startswith("[") or not TROUBLE.search(sentence) or len(calls) >= 3:
                continue
            # In its own words, as the real model is told to: leaders may see this without the quote.
            # A transcript line starts with its speaker ("Dana: ..."); name the work, not the speaker.
            names = _names(re.sub(r"^\s*[A-Z][\w-]{2,}:\s", "", sentence)) or _names(sentence)
            what = TROUBLE.search(sentence).group(0).lower()
            subject = names[0] if names else "This work"
            calls.append(_call("flag_risk", {
                "description": f"{subject} may be at risk: a source reports it as {what}",
                "severity": "medium", "excerpt": sentence[:280]}, len(calls) + 1))
        return _result(calls, "" if calls else "Nothing to propose.")

    def _reason(self, messages: list[dict]) -> LLMTurnResult:
        from pmo_agents.portfolio_reasoning import read_request
        request = read_request(messages)
        last = request["volatile"]
        new = last.get("evidence_new_since_last_pass", [])
        evidence = request["seen"] + new
        tracked = last.get("insights_you_are_tracking", [])
        facts = last.get("facts_you_remember", [])
        already = set(last.get("already_reported_to_everyone", []))
        decisions = " ".join((request["stable"].get("approved_state") or {}).get("decisions", []))
        insights, used = [], set()
        forget = self._forget(new, facts)
        forgotten = {item["key"] for item in forget}
        facts = [fact for fact in facts if fact.get("key") not in forgotten]
        remembered = self._remember(new)
        # The report can use newly remembered facts in the same pass; production
        # validates their current evidence before accepting a finding based on them.
        facts = list({f['key']: f for f in [*facts, *remembered]}.values())

        def add(key, headline, why, projects, labels, fact_keys=(), severity="medium", threat="date"):
            if key in used or headline in already:
                return
            used.add(key)
            insights.append({"key": key, "headline": headline[:200], "why": f"{why}.",
                             "action": "Check with the owners whether the dates still hold.", "severity": severity,
                             "projects": projects, "evidence": labels, "facts": list(fact_keys),
                             "threatens": {"kind": threat, "what": ", ".join(projects) or headline[:80]}})

        # trouble in current evidence, linked to sources and remembered facts naming the same projects
        for e in evidence:
            trouble = next((x for x in _sentences(e["text"]) if TROUBLE.search(x)), None)
            if not trouble or not is_trouble(trouble):
                continue
            projects = list(dict.fromkeys(list(e.get("projects") or []) + _names(e["text"])))
            if _resolved_later(e, trouble, projects, evidence):
                continue  # a later source says it's resolved: don't raise it again
            key = "sim-" + "-".join(sorted(p.lower() for p in projects)[:3]) if projects else f"sim-{e['label'].lower()}"
            related = [o["label"] for o in evidence if o is not e and any(p.lower() in o["text"].lower() for p in projects)]
            linked = [f for f in facts if f["kind"] in ("dependency", "commitment") and
                      any(p.lower() in f["statement"].lower() for p in projects)]
            others = sorted({n for f in linked for n in _names(f["statement"]) if n not in projects})
            add(key, (f"{' / '.join(projects + others)}: " if projects else "") + trouble,
                "A source reports trouble" + (f" that touches {', '.join(others)} through a remembered dependency" if others else ""),
                projects + others, [e["label"], *related[:4]], [f["key"] for f in linked],
                "high" if others or related else "medium")
        # patterns only memory can show: repeated date changes, one person on several projects
        moves = repeated_moves(facts)
        repeated = list(moves)
        for proj, changes in moves.items():
            # One concern, one item: the pattern replaces single slips of this project.
            single = [i for i in insights if proj.lower() in i["headline"].lower() and " moved" in i["headline"].lower()]
            insights[:] = [i for i in insights if i not in single]
            used.difference_update(i["key"] for i in single)
            add(f"sim-repeat-{proj.lower()}", f"{proj} has moved {len(changes)} times",
                "Remembered date changes show a pattern", [proj], [], [f["key"] for f in changes], "high")
        for person, (projects, jobs) in overbooked_people(facts).items():
            add(f"sim-overbooked-{person.lower().replace(' ', '-')}", f"{person} is booked on {', '.join(projects)}",
                "Remembered assignments overlap", projects, [], [f["key"] for f in jobs], "high", "capacity")
        for f in facts:
            if f["kind"] == "commitment" and "out of scope" in decisions.lower() and any(
                    w.lower() in decisions.lower() for w in (f["projects"] or re.findall(r"\b[A-Z][a-z]{3,}\b", f["statement"]))):
                add(f"sim-promise-{f['key']}", f"A promise conflicts with approved scope: {f['statement']}",
                    "A remembered commitment contradicts an approved decision", f["projects"], [], [f["key"]], "high", "scope")
        # keep tracked insights open through quiet periods; resolve one only by citing evidence that
        # closes it (the product's rule: omission never resolves an insight)
        resolutions = []
        for t in tracked:
            if t["key"] in used:
                continue
            # Any current evidence can prove it, not only this pass's new items: a pass that kept the
            # finding open when the proof arrived must still be able to close it later.
            resolution_refs = _resolution_labels(t['headline'], list(reversed(evidence)))[:1]
            resolved = bool(resolution_refs)
            correction_refs = [label for item in forget if item['key'] in (t.get('facts') or [])
                               for label in item.get('evidence') or []]
            # Retiring an assignment can settle this specific overlap concern only
            # after recomputation no longer finds an overbooking. Other concerns stay.
            if t['key'].startswith('sim-overbooked-') and correction_refs:
                resolved = True
            if resolved:
                cited = correction_refs or resolution_refs
                resolutions.append({'key': t['key'], 'reason': 'Current evidence resolves this concern.', 'evidence': cited})
            else:
                superseded = any(f" {p.lower()} " in f" {t['headline'].lower()} "
                                 or t['headline'].lower().startswith(p.lower()) for p in repeated) \
                             and ' moved' in t['headline'].lower()
                if superseded:
                    continue
                used.add(t["key"])
                insights.append({"key": t["key"], "headline": t["headline"], "why": t["why"],
                                 "action": "Keep watching until it's resolved.", "severity": "medium", "evidence": [],
                                 "threatens": t.get("threatens") or {"kind": "date", "what": t["headline"][:80]}})
        return _result([_call("report_insights", {
            "insights": insights,
            "remember": remembered,
            "forget": forget,
            "resolved": resolutions,
        })])

    def _forget(self, new: list[dict], facts: list[dict]) -> list[dict]:
        """Mirror the real reasoning contract for explicit dependency corrections.

        This is deliberately narrow: only an explicit removal statement can retire a dependency,
        and it must name at least two projects/entities carried by that remembered fact.
        """
        out = []
        for evidence in new:
            for sentence in _sentences(evidence.get("text", "")):
                if not DEPENDENCY_REMOVED.search(sentence):
                    continue
                lower = sentence.lower()
                for fact in facts:
                    if fact.get("kind") != "dependency" or not fact.get("key"):
                        continue
                    projects = [str(p) for p in (fact.get("projects") or []) if p]
                    named = sum(1 for p in projects if p.lower() in lower)
                    if named >= min(2, len(projects)) and projects:
                        out.append({"key": fact["key"], "reason": "Explicit later evidence removes this dependency.", "evidence": [evidence["label"]]})
        for evidence in new:
            for clause in re.split(r"[;\n]", evidence['text']):
                reassigned = re.search(r"\breassigned to\b", clause, re.I)
                moved = re.search(r"\bmoved to\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\s+\d", clause)
                if not reassigned and not moved:
                    continue
                for fact in facts:
                    if fact.get('kind') != 'assignment':
                        continue
                    projects = fact.get('projects') or _names(fact['statement'])
                    if any(re.search(r"\b" + re.escape(p) + r"\b", clause, re.I) for p in projects):
                        if moved and not re.search(r"\b(?:Nov|Dec|Oct|week of)\b", fact['statement']):
                            continue
                        out.append({'key': fact['key'], 'reason': 'Explicit assignment or schedule correction.',
                                    'evidence': [evidence['label']]})
        # One forget per fact even if the correction appears in more than one source.
        return list({item["key"]: item for item in out}.values())

    def _remember(self, new: list[dict]) -> list[dict]:
        if os.environ.get("SIMULATED_NO_FACTS"):   # for measuring what fact memory adds
            return []
        out = []
        for e in new:
            for sentence in _sentences(e["text"]):
                if DEPENDENCY_REMOVED.search(sentence):
                    continue
                kind = next((k for k, pattern in FACT_PATTERNS if pattern.search(sentence)), None)
                if not kind:
                    continue
                out.append({"key": f"{kind}-{hashlib.sha1(sentence.encode()).hexdigest()[:10]}", "kind": kind,
                            "statement": sentence[:300], "projects": list(dict.fromkeys(list(e.get("projects") or []) + _names(sentence))),
                            "evidence": [e["label"]]})
        return out
