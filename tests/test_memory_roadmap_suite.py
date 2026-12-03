import hashlib
from pathlib import Path
import json
from scripts import comparison_harness as harness


def test_prospective_suite_is_frozen_and_does_not_export_answers_or_private_text():
    path=Path(__file__).parents[1]/'benchmarks/comparison/memory-roadmap-v1.json'
    suite,digest=harness.load_suite(path)
    assert digest==path.with_suffix('.sha256').read_text().strip()
    assert len(suite['cases'])==30
    packets=list(harness.packets(suite))
    assert len(packets)==60 and max(p['minute'] for p in packets)==730*1440
    for packet in packets:
        assert 'expected' not in packet and 'category' not in packet
        if packet['case_id'] in ('source_revoked','source_deleted','private_handoff') and packet['checkpoint_id'].endswith('/later'):
            assert 'PRIVATE-' not in json.dumps(packet)
