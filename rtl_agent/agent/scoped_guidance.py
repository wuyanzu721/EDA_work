"""Feasible, location-specific hypotheses for the unchanged block editing interface."""
import re
import json
from . import guidance
from .arithmetic import mask_comments
from .block_edit import blocks


def opportunities(source):
    regions=blocks(source);masked=mask_comments(source);cards=[];excluded=0;seen=set()
    # A constant part-select is wiring, not arithmetic hardware. Only recognize
    # explicit parameters conservatively; dynamic indexing remains eligible.
    constants=set(re.findall(r'\b(?:parameter|localparam)\s+(?:(?:integer|int|signed|unsigned)\s+)*(?:\[[^\]]+\]\s*)?([A-Za-z_]\w*)\s*=',masked))
    pattern=re.compile(r'^[ \t]*(?:assign\s+)?(?P<lhs>\{[^;\n]+\}|[A-Za-z_][\w$]*(?:\s*\[[^;\]\n]+\])*)'
                       r'\s*(?P<op><=|=(?!=))\s*(?P<rhs>[^;]+);',re.M)
    for m in pattern.finditer(masked):
        rhs=re.sub(r'\s+','',m['rhs'])
        if re.search(r'\b(begin|end|if|else|always)\b',m['rhs']):continue
        select=re.fullmatch(r'[A-Za-z_][\w$]*((?:\[[^\]]+\])+)',rhs)
        if select:
            indices=re.sub(r"\d*'[sS]?[bBoOdDhH][0-9a-fA-F_xXzZ?]+",'0',select[1])
            identifiers=set(re.findall(r'[A-Za-z_][\w$]*',indices))
            if identifiers <= constants:continue
        kind=('carry_chain' if rhs.count('+')>=2 else 'selection' if '?' in rhs or re.search(r'==|!=',rhs)
              else 'local_arithmetic' if re.search(r'[+*/&|^-]',rhs) else None)
        if not kind:continue
        # A hypothesis must fit its entire assignment into ONE existing block.
        block=next((b for b in regions if b['start']<=m.start() and m.end()<=b['end']),None)
        if block is None:
            excluded+=1;continue
        # Do not offer repeated source expressions as multiple initial opportunities.
        operands=re.fullmatch(r'([A-Za-z_][\w$]*(?:\[[^\]]+\])?)\+([A-Za-z_][\w$]*(?:\[[^\]]+\])?)',rhs)
        canonical='+'.join(sorted(operands.groups())) if operands else rhs
        if (kind,canonical) in seen:continue
        seen.add((kind,canonical))
        line=source.count('\n',0,m.start())+1
        cards.append({'id':f'L{len(cards)+1:02d}','kind':kind,'focus_key':f'{kind}:{line}:{m["lhs"].strip()}',
                      'line':line,'lhs':m['lhs'].strip(),'operator':m['op'],'rhs':rhs,'block_id':block['id'],
                      'hypothesis_to_test':('Simplify ONLY this assignment RHS to reduce mapped logic while preserving exact '
                         'width, signedness and X semantics. Keep its target/operator, all other statements, '
                         'assignment ordering and control structure byte-for-byte. No cross-branch hoisting or state removal.'),
                      'risk_and_limits':'Location/size feasibility is not semantic equivalence or guaranteed PPA gain.'})
    return cards,excluded


def prepare(source,base,info,libcells,cand,candidates):
    # Keep baseline measurements and risk observations, but omit unrelated hypotheses.
    packet=guidance.build(source,base,info,libcells)
    cards,excluded=opportunities(source)
    prior=[c for c in candidates if c is not cand]
    parent=next((c for c in prior if c.id==cand.parent),None)
    old=((getattr(parent,'guidance',None) or {}).get('selected') or {})
    selected=None
    if parent:
        selected=next((c for c in cards if c['focus_key']==old.get('focus_key')),None)
    # Earlier candidates reserve locations, including concurrent initial calls. Their
    # deterministic IDs determine slots; no dependence on thread completion order.
    used={((getattr(c,'guidance',None) or {}).get('selected') or {}).get('focus_key')
          for c in prior if c.status not in ('new','synth-ok')}
    fresh=[c for c in cards if c['focus_key'] not in used]
    if selected is None and cand.parent is None and cand.origin.startswith('init'):
        initials=sorted([c.id for c in candidates if c.parent is None])
        slot=initials.index(cand.id) if cand.id in initials else 0
        selected=cards[slot] if slot<len(cards) else None
    elif selected is None and fresh:
        selected=fresh[0]
    if selected is None:
        selected={'id':'NONE','kind':'scope_exhausted','focus_key':None,
                  'hypothesis_to_test':'No distinct supported opportunity remains. Return an unchanged block and explain scope exhaustion; do not repeat a failed edit.'}
    history=[]
    for c in prior:
        if c.status in ('new','synth-ok'):continue
        history.append({'id':c.id,'focus':((getattr(c,'guidance',None) or {}).get('selected') or {}).get('focus_key'),
                        'status':c.status,'hypothesis':c.plan[:350],'problem':c.problem[-600:],
                        'area':getattr(c.synth,'area',None),'delay':getattr(c.synth,'delay',None)})
    packet.pop('hypotheses',None)
    return {'packet':packet,'selected':selected,'previous_attempts':history[-6:],
            'scope_filter':{'offered_locations':len(cards),'cross_block_assignments_excluded':excluded,
                            'cross_branch_factoring_offered':False},'guidance_version':'scoped-v2-wire-filter'}


def prompt(data):
    return ('\nEvidence-guided task: use ONLY the selected location and block_id below. '
            'Return the entire selected block through the existing submit_edit tool, changing only the selected RHS. '
            'Do not delete/reorder assignments or alter begin/end/if/else. Explain the single hypothesis and expected '
            'hardware effect in the existing hypothesis field. If not feasible, return the block unchanged and say why. '
            'Repeated text at different times is NOT dead code; this task forbids cross-branch sharing.\n'+
            json.dumps(data,ensure_ascii=False))
