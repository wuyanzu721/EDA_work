"""Conservative complete combinational always-block editor; not a Verilog parser."""
import hashlib
import json
import re
from .arithmetic import mask_comments
from .local_edit import instruction


def blocks(source):
    masked = mask_comments(source)
    if '`' in source or '"' in source:
        return []
    result = []
    revision = hashlib.sha256(source.encode()).hexdigest()[:12]
    for m in re.finditer(r'\balways\s*@\s*(?:\([^)]*\)|\*)\s*begin\b', masked):
        if re.search(r'\b(posedge|negedge)\b', m[0]):
            continue
        depth = 1
        for token in re.finditer(r'\b(begin|end)\b', masked[m.end():]):
            depth += 1 if token[0] == 'begin' else -1
            if depth == 0:
                end = m.end()+token.end()
                body = masked[m.end():end-3]
                # Unsupported syntax is refused rather than guessed across boundaries.
                if (len(source[m.start():end]) <= 12000 and
                    not re.search(r'\b(case|casex|casez|for|while|repeat|fork|function|task)\b|[@#]', body)):
                    result.append({'id': f'C{len(result)+1:03d}-{revision}', 'start':m.start(),
                                   'end':end, 'header':source[m.start():m.end()],
                                   'text':source[m.start():end]})
                break
    return result


def tool(source):
    return {'type':'function','function':{'name':'submit_edit',
        'description':'Replace exactly one complete combinational always block.',
        'parameters':{'type':'object','properties':{'hypothesis':{'type':'string'},
            'block_id':{'type':'string','enum':[b['id'] for b in blocks(source)]},
            'replace':{'type':'string','maxLength':12000}},
            'required':['hypothesis','block_id','replace'],'additionalProperties':False}}}


def messages(system, original, source, top, base, parent):
    contract=('\nUse one submit_edit call with hypothesis, block_id, replace. Replace ONE complete '
              'combinational always block, up to 12000 characters. Preserve its event header exactly. '
              'Multi-statement restructuring, shared arithmetic and control simplification are allowed '
              'inside that block. Do not change interfaces, parameters, declarations, output latency, '
              'or drive new signals. Preserve the actual reference behavior, including truncation, sign '
              'selection, zero/overflow and X behavior; do not correct the reference algorithm. '
              'No loops, new processes, delays or nonblocking assignments. Complete proof and strict '
              'simulation are required. This tool contract supersedes full-file output instructions.')
    return [{'role':'system','content':system+contract}, {'role':'user','content':
        f'Top: {top}. Baseline: {base.describe()}.\nOriginal RTL:\n{original}\nCurrent RTL:\n{source}\n'
        +'Editable complete blocks:\n'+json.dumps(blocks(source))
        +'\nTask: '+instruction(parent)+'\n'+(parent.problem[-2400:] if parent else '')}]


def apply(source, response):
    obj=json.loads(response)
    if not isinstance(obj,dict) or any(not isinstance(obj.get(k),str) for k in ('block_id','replace','hypothesis')):
        raise ValueError('expected block_id, replace, hypothesis strings')
    b=next((b for b in blocks(source) if b['id']==obj['block_id']),None)
    if b is None:raise ValueError('unknown or stale combinational block ID')
    new=obj['replace'].strip();masked=mask_comments(new)
    parsed=blocks(new)
    if len(parsed)!=1 or parsed[0]['start']!=0 or parsed[0]['end']!=len(new):
        raise ValueError('replacement must be one complete supported combinational block')
    if parsed[0]['header']!=b['header']:
        raise ValueError('event header must remain unchanged')
    if re.search(r'\b(module|endmodule|initial|assign|reg|wire|logic|parameter|localparam|input|output|inout)\b',masked):
        raise ValueError('declarations, interfaces and new processes are forbidden')
    if re.search(r'\b\w+\s*(?:\[[^\]]+\])?\s*<=',masked):
        raise ValueError('nonblocking/ambiguous <= syntax unsupported')
    writes=lambda text:set(re.findall(r'\b([A-Za-z_]\w*)\s*(?:\[[^\]]+\])?\s*=(?!=)',mask_comments(text)))
    if not writes(new)<=writes(b['text']):raise ValueError('new assignment target forbidden')
    return source[:b['start']]+new+source[b['end']:],obj['hypothesis']
