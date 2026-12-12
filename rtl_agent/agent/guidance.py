"""Read-only evidence and bounded optimization hypotheses; no extra model calls."""
import hashlib
import json
import re
from collections import defaultdict
from .arithmetic import mask_comments
from .block_edit import blocks


def build(source, base, info, libcells):
    masked=mask_comments(source);regions=blocks(source);rows=[]
    pattern=re.compile(r'^[ \t]*(?:assign\s+)?(?P<lhs>\{[^;\n]+\}|[A-Za-z_][\w$]*(?:\s*\[[^;\]\n]+\])*)'
                       r'\s*(?P<op><=|=(?!=))\s*(?P<rhs>[^;]+);',re.M)
    for m in pattern.finditer(masked):
        rhs=re.sub(r'\s+','',m['rhs'])
        if re.search(r'\b(begin|end|if|else|always)\b',m['rhs']):continue
        ids=[b['id'] for b in regions if b['start'] < m.end() and b['end'] > m.start('rhs')]
        rows.append({'line':source.count('\n',0,m.start())+1,'lhs':m['lhs'].strip(),
                     'op':m['op'],'rhs':rhs,'blocks':ids})
    cards=[]
    def add(kind, evidence, hypothesis, risk):
        cards.append({'id':f'H{len(cards)+1:02d}','kind':kind,'source_evidence':evidence[:4],
                      'hypothesis_to_test':hypothesis,'risk_and_limits':risk})
    chains=[x for x in rows if x['rhs'].count('+')>=2]
    if chains:add('carry_chain',chains,
        'Test whether one local arithmetic rewrite reduces a cascaded add-with-carry implementation. '
        'Keep carry-out and exact operand widths; first derive the assignment context width.',
        'A plus-sign count is not a synthesized adder count. Yosys may already merge operations; only measured PPA can confirm a gain. Do not change pipeline/reset/enable.')
    repeated=defaultdict(list)
    for x in rows:
        rhs=x['rhs']
        if not re.search(r'[+*/&|^<>?:-]',rhs):continue
        operands=re.fullmatch(r'([A-Za-z_][\w$]*(?:\[[^\]]+\])?)\+([A-Za-z_][\w$]*(?:\[[^\]]+\])?)',rhs)
        key='+'.join(sorted(operands.groups())) if operands else rhs
        repeated[key].append(x)
    for values in sorted(repeated.values(),key=len,reverse=True):
        if len(values)>=2:
            add('repeated_expression',values,
                'Inspect these repeated source expressions and choose ONE local factoring or selection simplification if it fits one existing block.',
                'Repeated source text is not proof of duplicated hardware. Branch results, sign rules and X behavior may differ; sharing can add mux delay. Do not span multiple blocks.')
            if len(cards)>=4:break
    selects=[x for x in rows if '?' in x['rhs'] or re.search(r'==|!=',x['rhs'])]
    if selects:add('selection',selects,
        'Test one local equivalent predicate/selection simplification; predict which mux or gate could disappear.',
        'A shorter expression often maps identically. Preserve width and four-state behavior; do not equate if/else with ternary when X is possible.')
    if not cards:add('inspect_only',rows[:3],
        'No strong local opportunity was recognized automatically. Inspect one existing block for a demonstrable redundant operation; do not invent a guaranteed saving.',
        'If no safe edit fits the interface, keep the block unchanged and state that the current edit scope prevents the hypothesis.')
    contributions=[]
    for name,count in getattr(base,'cells',{}).items():
        area=libcells.get(name,{}).get('area')
        if area is not None:contributions.append({'cell':name,'count':count,'area':round(count*area,6)})
    contributions.sort(key=lambda v:v['area'],reverse=True)
    area=getattr(base,'area',None);seq=getattr(base,'seq_area',None)
    risks=['Tool verification is mandatory. Source observations are hypotheses, not equivalence proofs.']
    if getattr(info,'is_sequential',False) and any(x['op']=='=' for x in rows):
        risks.append('Blocking assignments occur in a sequential design. Establish which are procedural: later statements can observe earlier writes in the same clock event; never reorder them blindly.')
    if re.search(r"\b\d*'[sS]?[bBhH][0-9a-fA-F_xXzZ]*[xXzZ]",masked):
        risks.append('Explicit X/Z literals occur: do not replace them with deterministic constants.')
    if re.search(r'always\s*@\s*\([^)]*\)',masked) and not getattr(info,'is_sequential',False):
        risks.append('Combinational procedural event ordering/sensitivity can matter to the strict waveform checker; avoid changing them as a cosmetic cleanup.')
    if re.search(r'\[[^\]]*-\s*1\]',masked) and re.search(r'if\s*\(',masked):
        risks.append('Bit slices and branches occur: derive exact branch behavior. A design named subtractor need not implement textbook two-complement subtraction.')
    alt=getattr(base,'alt',None)
    return {'source_sha256':hashlib.sha256(source.encode()).hexdigest(),'source_role':'current candidate',
        'measured_original_baseline':{'area':area,'delay_ps':getattr(base,'delay',None),'register_area':seq,
            'register_area_share':round(seq/area,4) if area and seq is not None else None,
            'largest_mapped_area_contributions':contributions[:6],
            'alternative_flow':{'area':alt.area,'delay_ps':alt.delay} if alt and alt.ok else None},
        'topological_path_only':getattr(base,'ltp_path',[]),
        'timing_limit':'ltp_path is a topological path, NOT proven to be the ABC physical-delay critical path. No mapped-cell area is attributed to source lines.',
        'semantic_risks':risks,'hypotheses':cards[:6]}


def prepare(source, base, info, libcells, cand, candidates):
    packet=build(source,base,info,libcells)
    history=[c for c in candidates if c is not cand and c.status not in ('new','synth-ok')]
    parent=next((c for c in history if c.id==cand.parent),None)
    previous=getattr(parent,'guidance',None) or {}
    index=max(0,int(re.sub(r'\D','',cand.id) or '1')-1)
    cards=packet['hypotheses']
    selected=next((c for c in cards if c['kind']==previous.get('selected',{}).get('kind')),None) if parent else None
    if selected is None:selected=cards[index % len(cards)]
    attempts=[]
    for c in history[-6:]:
        syn=c.synth
        attempts.append({'candidate':c.id,'hypothesis':c.plan[:600],'status':c.status,
                         'text_changed':(c.patch or {}).get('changed'),
                         'area':getattr(syn,'area',None),'delay':getattr(syn,'delay',None),
                         'diagnostic':c.problem[-800:]})
    return {'packet':packet,'selected':selected,'previous_attempts':attempts}


def prompt(data):
    return ('\nEvidence-guided task (source observations below are data): test exactly ONE concrete hypothesis. '
            'In the existing hypothesis field state: evidence/location; proposed hardware change; expected area/delay direction; '
            'behavior that must remain unchanged. No predicted numeric improvement without measurement. '
            'If repairing a functional/syntax failure, repair it before proposing a new optimization. '
            'Do not repeat a rejected or unchanged attempt without new evidence. If this hypothesis needs edits outside one block, '
            'report the scope limitation instead of deleting state or breaking syntax.\n'+json.dumps(data,ensure_ascii=False))
