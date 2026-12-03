"""Conservative opt-in cascade. Default quality stays on the configured main model."""
import re

_AMBIGUOUS = re.compile(r'\b(if|unless|maybe|probably|not|never|no longer|cancel\w*|delay\w*|block\w*|'
                        r'correct\w*|conflict\w*|budget|capacity|commit\w*|customer|deadline|overdue|risk|slip\w*)\b', re.I)


def route(*, configured, evidence, facts, tracked, claims, context, rechecks, reviewed, seen, approved=None):
    if not configured:
        return 'main', 'fast_model_not_configured'
    new = [e for e in evidence if str(e['id']) not in seen]
    if not 1 <= len(new) <= 3 or len(new) != len(evidence) or tracked or claims or rechecks or reviewed:
        return 'main', 'history_or_review_requires_reasoning'
    names = {p for e in new for p in e.get('projects') or []}
    if len(names) != 1 or any(not e['everyone'] or _AMBIGUOUS.search(e['body']) for e in new):
        return 'main', 'scope_or_ambiguity_requires_reasoning'
    approved = approved or {}
    if approved.get('open_risks') or approved.get('open_issues') or approved.get('decisions'):
        return 'main', 'approved_obligations_require_reasoning'
    if context.get('connections') or context.get('open_tasks') or any(context.get('history', {}).values()):
        return 'main', 'connected_work_requires_reasoning'
    from pmo_agents.evidence_extraction.tools import normalize_text
    # Whole-source coverage, not a claim that extracting one sentence covered the rest.
    if len(facts) != len(new):
        return 'main', 'incomplete_extraction'
    for e in new:
        if not any(f['kind'] in ('assignment', 'change') and normalize_text(f['statement']) == normalize_text(e['body'])
                   and any(isinstance(r, dict) and str(r.get('inbox_message_id')) == str(e['id'])
                           and r.get('extracted_fact') for r in f.get('evidence_refs') or []) for f in facts):
            return 'main', 'unsupported_or_high_impact_source'
    return 'fast', 'bounded_complete_extraction'


def needs_main(reported, rest):
    # Fast inference can only finish an uneventful pass. Any proposed finding,
    # correction or write affecting memory receives the main model's judgment.
    return reported is None or bool(reported) or any(rest.get(k) for k in ('remember', 'forget', 'resolved', 'settled_rechecks'))
