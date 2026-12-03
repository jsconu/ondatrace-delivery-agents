"""Discovers CANDIDATE public-domain/permissively-licensed datasets relevant to PM methodology
(waterfall/agile/hybrid) via a few official, structured APIs -- never freeform web scraping, and
never auto-ingested. This module only produces leads for a human to look at later
(calibration_pipeline/candidates.py persists them); it never writes to manifest.py's
SOURCE_REGISTRY and never fetches a candidate's actual data content. That boundary is deliberate,
not an oversight: license_gate.py's check_promotable already hard-blocks anything except
public_domain/reviewed_approved with NO override parameter, specifically so only a human editing
SOURCE_REGISTRY (a reviewable git diff) can approve a source -- a weekly job silently adding rows
there or fetching real external content unattended would bypass that rule entirely.

Every parser is defensive (.get() chains, skip a malformed item rather than raising) since these
are real external APIs whose exact response shape can drift over time.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

DEFAULT_KEYWORDS = [
    "agile project management",
    "waterfall project management",
    "hybrid project management",
    "scrum",
    "kanban",
    "PMBOK",
]

# A pre-filter on SELF-REPORTED metadata only -- never a legal determination. A human still
# reviews any candidate before it's ever promoted into SOURCE_REGISTRY.
PERMISSIVE_LICENSE_TAGS = {
    "mit", "apache-2.0", "apache2.0", "bsd-3-clause", "bsd-2-clause", "cc0-1.0",
    "cc-by-4.0", "cc-by-sa-4.0", "unlicense", "public-domain", "0bsd",
}

_USER_AGENT = "pmo-agents-calibration-discovery/1.0"
_TIMEOUT_SECONDS = 15


@dataclass
class CandidateSource:
    discovery_source: str  # "github" | "huggingface" | "zenodo"
    name: str
    url: str
    declared_license: str | None
    likely_permissive: bool
    description: str
    keyword_matched: str
    discovered_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class DiscoveryRunResult:
    candidates: list[CandidateSource]
    queried_keywords: list[str]
    errors: dict[str, str]


def _http_get_json(url: str, headers: dict | None = None) -> dict:
    request_headers = {"User-Agent": _USER_AGENT}
    if headers:
        request_headers.update(headers)
    req = urllib.request.Request(url, headers=request_headers)
    with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def _is_permissive(license_tag: str | None) -> bool:
    return bool(license_tag) and license_tag.strip().lower() in PERMISSIVE_LICENSE_TAGS


def search_github_repos(
    keywords: list[str], fetch_json: Callable[..., dict] = _http_get_json, max_results: int = 10,
) -> list[CandidateSource]:
    candidates: list[CandidateSource] = []
    for keyword in keywords:
        query = urllib.parse.quote(keyword)
        url = f"https://api.github.com/search/repositories?q={query}&sort=stars&order=desc&per_page={max_results}"
        data = fetch_json(url, headers={"Accept": "application/vnd.github+json"})
        for item in data.get("items", []):
            full_name = item.get("full_name")
            html_url = item.get("html_url")
            if not full_name or not html_url:
                continue
            license_info = item.get("license") or {}
            declared_license = license_info.get("spdx_id")
            candidates.append(CandidateSource(
                discovery_source="github",
                name=full_name,
                url=html_url,
                declared_license=declared_license,
                likely_permissive=_is_permissive(declared_license),
                description=item.get("description") or "",
                keyword_matched=keyword,
            ))
    return candidates


def search_huggingface_datasets(
    keywords: list[str], fetch_json: Callable[..., dict] = _http_get_json, max_results: int = 10,
) -> list[CandidateSource]:
    candidates: list[CandidateSource] = []
    for keyword in keywords:
        query = urllib.parse.quote(keyword)
        url = f"https://huggingface.co/api/datasets?search={query}&limit={max_results}"
        data = fetch_json(url)
        items = data if isinstance(data, list) else data.get("items", [])
        for item in items:
            dataset_id = item.get("id")
            if not dataset_id:
                continue
            declared_license = (item.get("cardData") or {}).get("license")
            if not declared_license:
                for tag in item.get("tags", []) or []:
                    if isinstance(tag, str) and tag.startswith("license:"):
                        declared_license = tag.split(":", 1)[1]
                        break
            candidates.append(CandidateSource(
                discovery_source="huggingface",
                name=dataset_id,
                url=f"https://huggingface.co/datasets/{dataset_id}",
                declared_license=declared_license,
                likely_permissive=_is_permissive(declared_license),
                description=item.get("description") or "",
                keyword_matched=keyword,
            ))
    return candidates


def search_zenodo_records(
    keywords: list[str], fetch_json: Callable[..., dict] = _http_get_json, max_results: int = 10,
) -> list[CandidateSource]:
    candidates: list[CandidateSource] = []
    for keyword in keywords:
        query = urllib.parse.quote(keyword)
        url = f"https://zenodo.org/api/records?q={query}&size={max_results}"
        data = fetch_json(url)
        hits = (data.get("hits") or {}).get("hits", [])
        for item in hits:
            metadata = item.get("metadata") or {}
            title = metadata.get("title")
            html_url = (item.get("links") or {}).get("html")
            if not title or not html_url:
                continue
            declared_license = (metadata.get("license") or {}).get("id")
            candidates.append(CandidateSource(
                discovery_source="zenodo",
                name=title,
                url=html_url,
                declared_license=declared_license,
                likely_permissive=_is_permissive(declared_license),
                description=(metadata.get("description") or "")[:500],
                keyword_matched=keyword,
            ))
    return candidates


def discover_all(
    keywords: list[str] | None = None, fetch_json: Callable[..., dict] = _http_get_json, max_results: int = 10,
) -> DiscoveryRunResult:
    """Runs all 3 searches; catches each source's exceptions independently so one API being down
    doesn't lose the other two's results."""
    keywords = keywords if keywords is not None else DEFAULT_KEYWORDS
    candidates: list[CandidateSource] = []
    errors: dict[str, str] = {}

    for source_name, search_fn in (
        ("github", search_github_repos),
        ("huggingface", search_huggingface_datasets),
        ("zenodo", search_zenodo_records),
    ):
        try:
            candidates.extend(search_fn(keywords, fetch_json=fetch_json, max_results=max_results))
        except Exception as exc:  # noqa: BLE001 -- one source's failure must never block the others
            errors[source_name] = str(exc)

    return DiscoveryRunResult(candidates=candidates, queried_keywords=keywords, errors=errors)
