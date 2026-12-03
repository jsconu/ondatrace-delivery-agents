"""Usage and provenance shared by the independent adapters, not judgment logic."""
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from .harness import ComparisonError, digest, read, validate_response, write


class Meter:
    def __init__(self, client, max_calls=30):
        self.client = client
        self.max_calls = max_calls
        self.usage = dict(calls=0, input_tokens=0, output_tokens=0, web_searches=0)
        self.turns = []

    def send(self, system, messages, tools):
        if self.usage['calls'] >= self.max_calls:
            raise ComparisonError('checkpoint model-call ceiling reached')
        result = self.client.send(system, messages, tools)
        self.usage['calls'] += 1
        for k in ('input_tokens', 'output_tokens', 'web_searches'):
            self.usage[k] += getattr(result, k)
        self.turns.append({'prompt_sha256': digest({'system': system, 'messages': messages, 'tools': tools}),
                           'tool_calls': [c.name for c in result.tool_calls], 'stop_reason': result.stop_reason})
        return result


def response(findings, meter, source_file, *, actions=None, notes=None):
    from pmo_agents.config import settings
    from pmo_agents.llm_usage import estimated_cost_usd
    fingerprint = hashlib.sha256(Path(source_file).read_bytes() + Path(__file__).read_bytes()).hexdigest()
    result = {'status': 'ok', 'findings': findings, 'actions': actions or [], 'usage': meter.usage,
              'estimated_cost_usd': estimated_cost_usd(meter.usage['input_tokens'], meter.usage['output_tokens'], meter.usage['web_searches']),
              'model': ('dry-run:' if os.environ.get('CODEX_COMPARISON_DRY_RUN') == '1' else '') + settings.anthropic_model,
              'adapter_sha256': fingerprint, 'turns': meter.turns,
              'pricing': {'input_per_million': settings.llm_input_usd_per_million_tokens,
                          'output_per_million': settings.llm_output_usd_per_million_tokens,
                          'search_per_thousand': settings.web_search_usd_per_thousand}, 'notes': notes or []}
    validate_response(result)
    return result
