"""Post-hoc correction-aware control from PR52; never uses expected answers to respond.

Full current history, no context/token cap. Development sensitivity control,
not a held-out generic-model benchmark or a pricing baseline.
"""
from benchmarks.longterm.simulated_head_to_head import GenericAgent, matches
from pmo_agents.llm_simulated import _resolution_labels

class ReconciledGeneric(GenericAgent):
    """Independent control: existing baseline plus chronological resolution and exact dedup.
    No expected-answer labels/IDs consulted. Preserves quiet and withdrawn-source rechecks.
    Reuses the simulation's positive-resolution predicate instead of inventing a better detector.
    """
    def respond(self,packet):
        answer=super().respond(packet)
        evidence=[{'label':e['id'],'text':e['text']} for e in packet['evidence']]
        positions={e['label']:i for i,e in enumerate(evidence)}
        kept={}
        for f in answer['findings']:
            refs=f.get('evidence_ids',[])
            # A later explicit positive resolution can retire a finding even while the old
            # trouble source remains in history; absence alone never resolves a finding.
            last=max((positions.get(eid,-1) for eid in refs),default=-1)
            later=evidence[last+1:]
            sources=[e['text'] for e in evidence if e['label'] in refs]
            resolved=bool(refs) and any(_resolution_labels(s,later) for s in sources)
            if resolved: continue
            norm=' '.join(f['summary'].lower().split())
            kept.setdefault(norm,f)
        self.state['open']={f['id']:f for f in kept.values()}
        return {'findings':list(kept.values()),'actions':[]}

def distinct(rows,name):
    # This is a count of distinct text signatures/IDs, NOT real reviewed items.
    false_text=set();false_ids=set();duplicate_text=set();all_ids=set()
    for r in rows:
        seen=set(); unique=[]
        for f in r['responses'][name]['findings']:
            all_ids.add(f['id']); norm=' '.join(f['summary'].lower().split())
            if norm in seen: duplicate_text.add(norm)
            else: unique.append(f);seen.add(norm)
        used=set()
        for e in r['expected']:
            for i,f in enumerate(unique):
                if i not in used and matches(e['id'],f['summary']): used.add(i);break
        for i,f in enumerate(unique):
            if i not in used: false_text.add(' '.join(f['summary'].lower().split()));false_ids.add(f['id'])
    return {'distinct_unmatched_text_signatures':len(false_text),'distinct_unmatched_finding_ids':len(false_ids),'distinct_duplicated_text_signatures':len(duplicate_text),'distinct_all_finding_ids':len(all_ids),'unmatched_texts':sorted(false_text)}

class CorrectionAwareGeneric(ReconciledGeneric):
    def respond(self,packet):
        current={e['id']:e['text'] for e in packet['evidence']}
        retired=set(self.state['texts'])-set(current)
        previous=list(self.state['open'].values())
        replacements={}
        for old in previous:
            if retired.intersection(old.get('evidence_ids',[])):
                replacements[old['id']]=set(old.get('evidence_ids',[])) & set(current)
        answer=super().respond(packet)
        ordered=[{'label':e['id'],'text':part.strip()} for e in packet['evidence'] for part in e['text'].split(';') if part.strip()]
        positions={e['id']:i for i,e in enumerate(packet['evidence'])}
        kept=[]
        for f in answer['findings']:
            refs=f.get('evidence_ids',[])
            # Resolve compound updates clause by clause; an unrelated move in another
            # clause must not hide an explicit reassignment of a prior source's subject.
            last=max((positions.get(eid,-1) for eid in refs),default=-1)
            later=[e for e in ordered if positions[e['label']]>last]
            source_text=[current[eid] for eid in refs if eid in current]
            if refs and any(_resolution_labels(s,later) for s in source_text):continue
            # A finding with withdrawn support needs a recheck only if no replacement
            # current finding carries the same surviving source. No private content retained.
            if f['id'].startswith('recheck:'):
                oldid=f['id'][len('recheck:'):]
                survivors=replacements.get(oldid,set())
                if survivors and any(survivors.intersection(g.get('evidence_ids',[])) for g in answer['findings'] if g['id']!=f['id']):continue
            kept.append(f)
        self.state['open']={f['id']:f for f in kept}
        return {'findings':kept,'actions':[]}
