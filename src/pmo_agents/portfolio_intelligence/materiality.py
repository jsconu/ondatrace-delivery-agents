"""Explainable, bounded ranking of already-visible attention. Ranking never grants access or authority."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from heapq import nsmallest
from collections.abc import Iterable

SEVERITY = {'critical': 80, 'high': 40, 'medium': 20, 'low': 5}


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


def score_item(item: dict, *, now: datetime, my_projects: set[str], adjustment: int = 0,
               detector_adjustment: int = 0) -> dict:
    """Severity is a recorded exposure proxy; no invented monetary impact or model probability.

    Missing confidence is neutral. Refresh timestamps do not manufacture novelty. Critical items
    retain a separate first tier, and learned preferences are capped at four points.
    """
    severity = item.get('severity', 'medium')
    components = [('severity', SEVERITY.get(severity, 20), f'Recorded severity: {severity}')]
    proposal = item.get('proposal') or {}
    deadline = _date(item.get('decision_deadline') or proposal.get('task_due_date'))
    if proposal.get('field_name') in ('due_date', 'planned_start_date'):
        deadline = _date(proposal.get('proposed_value')) or deadline
    if deadline:
        days = (deadline - now.date()).days
        if days <= 7:
            points = 24 if days <= 0 else 16 if days <= 3 else 8
            components.append(('urgency', points, f"Deadline {'due or overdue' if days <= 0 else 'within ' + str(days) + ' days'}"))
    if item.get('customer_facing'):
        components.append(('customer_exposure', 24, 'Customer-facing work or risk is affected'))
    projects = {str(p) for p in item.get('project_ids') or [p['id'] for p in item.get('projects', [])]}
    if len(projects) > 1:
        components.append(('reach', min(18, (len(projects) - 1) * 6), f'Touches {len(projects)} projects'))
    confidence = item.get('confidence')
    if confidence is None:
        confidence = proposal.get('confidence')
    if confidence is not None:
        points = round(max(0, min(1, float(confidence))) * 6)
        components.append(('confidence', points, 'Recorded confidence informs priority, not authorization'))
    first = _date(item.get('first_observed_at') or proposal.get('created_at'))
    if first and now.date() - timedelta(days=2) <= first <= now.date():
        components.append(('novelty', 4, 'First observed in the past two days'))
    elif first and first < now.date() - timedelta(days=2):
        age_days = (now.date() - first).days
        points = 12 if age_days >= 15 else 8 if age_days >= 8 else 4
        components.append(('unresolved_age', points, f'Still unresolved after {age_days} days'))
    if item.get('decision_needed') or item.get('detail_type', item.get('type')) == 'proposal':
        components.append(('actionability', 8, 'A human decision can move this forward'))
    elif item.get('action'):
        components.append(('actionability', 4, 'A next step is available'))
    if projects & my_projects:
        components.append(('relevance', 8, 'Touches a project you work on'))
    detector_adjustment = max(-2, min(2, detector_adjustment))
    if detector_adjustment:
        components.append((
            'review_history', detector_adjustment,
            'Small adjustment from this organization’s recent confirmations and rejections of this connection type',
        ))
    adjustment = max(-4, min(4, adjustment)) if severity != 'critical' else max(0, min(4, adjustment))
    if adjustment:
        components.append(('feedback', adjustment, 'Small adjustment from at least five of your recent usefulness reviews'))
    return {'score': sum(c[1] for c in components), 'reasons': [c[2] for c in components],
            'components': {c[0]: c[1] for c in components}, 'version': 2}


def score_candidates(items: Iterable[dict], *, now: datetime | None = None, my_projects: set[str] | None = None,
                     adjustments: dict[str, int] | None = None,
                     detector_adjustments: dict[str, int] | None = None):
    now = now or datetime.now(timezone.utc)
    for item in items:
        learned = adjustments or {}
        key = item.get('calibration_key') or item['kind']
        adjustment = learned.get(key, learned.get(item['kind'], 0))
        detector_adjustment = (detector_adjustments or {}).get(key, 0)
        item['ranking'] = score_item(
            item, now=now, my_projects=my_projects or set(),
            adjustment=adjustment, detector_adjustment=detector_adjustment,
        )
        yield item


def rank_items(items: list[dict], *, now: datetime | None = None, my_projects: set[str] | None = None,
               adjustments: dict[str, int] | None = None,
               detector_adjustments: dict[str, int] | None = None) -> list[dict]:
    return sorted(score_candidates(items, now=now, my_projects=my_projects, adjustments=adjustments,
                                   detector_adjustments=detector_adjustments),
                  key=lambda i: (i.get('severity') != 'critical', -i['ranking']['score']))


def select_top(items: Iterable[dict], limit: int, *, now: datetime | None = None,
               my_projects: set[str] | None = None, adjustments: dict[str, int] | None = None,
               detector_adjustments: dict[str, int] | None = None) -> list[dict]:
    """Exact ranking over a stream; retain at most K candidates, including stable equal-score order."""
    if limit <= 0:
        return []
    def candidates():
        for index, item in enumerate(score_candidates(
            items, now=now, my_projects=my_projects, adjustments=adjustments,
            detector_adjustments=detector_adjustments,
        )):
            yield (item.get('severity') != 'critical', -item['ranking']['score'], index), item
    return [item for _, item in nsmallest(limit, candidates(), key=lambda entry: entry[0])]
