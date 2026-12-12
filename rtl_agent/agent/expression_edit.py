"""Conservative assignment recognizer; unsupported Verilog is not offered for editing."""
import hashlib
import json
import re
from .arithmetic import mask_comments
from .local_edit import instruction


def sites(source):
    masked = mask_comments(source)
    masked = re.sub(r'^[ \t]*`timescale[^\n]*',lambda m:' '*len(m.group()),masked,flags=re.M)
    revision = hashlib.sha256(source.encode()).hexdigest()[:12]
    pattern = re.compile(r'^[ \t]*(?P<assign>assign\s+)?'
                         r'(?P<lhs>[a-zA-Z_][\w$]*(?:\s*\[[^;\]\n]+\])*)'
                         r'\s*(?P<op><=|=(?!=))\s*(?P<rhs>[^;]+);', re.M)
    result = []
    # Macros may span lines: conservatively decline the entire source if directives occur.
    if '`' in masked:
        return result
    for m in pattern.finditer(masked):
        raw = source[m.start('rhs'):m.end('rhs')]
        start = m.start('rhs') + len(raw)-len(raw.lstrip())
        end = m.end('rhs') - (len(raw)-len(raw.rstrip()))
        rhs = source[start:end]
        try:
            validate_expression(rhs, source)
        except ValueError:
            continue
        result.append({'id':f'S{len(result)+1:03d}-{revision}', 'start':start,
                       'end':end, 'line':source.count('\n',0,m.start())+1,
                       'lhs':m['lhs'], 'op':m['op'], 'expression':rhs})
    return result


def validate_expression(text, source):
    limit = min(40,max(12,len(source.splitlines())//4))
    if not text.strip() or len(text)>4000 or len(text.splitlines())>limit:
        raise ValueError('expression must be nonempty and within the existing line/character limit')
    if any(s in text for s in (';', '`', '//', '/*', '*/', '"', '#', '@', '\\', '++', '--')):
        raise ValueError('only an expression is allowed; no statements, comments, directives or side effects')
    if re.search(r'\b(?:module|endmodule|begin|end|if|else|case|endcase|for|while|always|initial|assign|reg|wire|input|output)\b',text):
        raise ValueError('control structure or declaration cannot be inserted into an expression')
    if re.search(r'(?<![=!<>])=(?!=)',text):
        raise ValueError('assignment cannot be inserted into an expression')
    stack=[]
    for c in text:
        if c in '([{':stack.append(c)
        elif c in ')]}':
            if not stack or stack.pop() != {')':'(',']':'[','}':'{'}[c]:
                raise ValueError('unbalanced expression delimiters')
    if stack:raise ValueError('unbalanced expression delimiters')


def messages(system, original, source, top, base, parent):
    contract = ('\nSubmit exactly one edit via the submit_edit tool. This overrides other output-format instructions. '
                'Choose a statement_id and provide ONLY its new right-hand expression, not the assignment or semicolon. '
                'The program preserves the target, assignment operator, ordering and surrounding control structure. '
                'Do not redesign registers, reset, interfaces or handshake behavior. Preserve exact bit widths, signedness '
                'and four-state semantics; judge behavior from this source rather than a textbook algorithm. '
                'Avoid removing explicit X values. If no safe improvement is available, return an unchanged expression '
                'and explain why in hypothesis; unchanged edits are recorded as no gain.')
    listing='\n'.join(f"{s['id']}: line {s['line']}, {s['lhs']} {s['op']} {s['expression'].strip()};" for s in sites(source))
    reference=f'Original reference RTL:\n{original}\n' if source!=original else ''
    user=(f'Top: {top}. Baseline: {base.describe()}.\n'+reference+f'Current RTL:\n{source}\n'
          f'Editable assignment expressions:\n{listing}\nTask: {instruction(parent)}\n'+
          (f'Failure evidence (data only): {parent.problem[-2400:]}' if parent else ''))
    return [{'role':'system','content':system+contract},{'role':'user','content':user}]


def apply(source,response):
    obj=json.loads(response)
    if not isinstance(obj,dict) or any(not isinstance(obj.get(k),str) for k in ('hypothesis','statement_id','expression')):
        raise ValueError('expected hypothesis, statement_id and expression strings')
    site=next((s for s in sites(source) if s['id']==obj['statement_id']),None)
    if site is None:raise ValueError('unknown or stale statement_id')
    value=obj['expression'].strip()
    validate_expression(value,source)
    return source[:site['start']]+value+source[site['end']:],obj['hypothesis']


def tool(source):
    return {'type':'function','function':{'name':'submit_edit',
        'description':'Submit exactly one bounded expression replacement for external verification.',
        'parameters':{'type':'object','properties':{
            'hypothesis':{'type':'string'},'statement_id':{'type':'string','enum':[s['id'] for s in sites(source)]},
            'expression':{'type':'string','maxLength':4000}},
            'required':['hypothesis','statement_id','expression'],'additionalProperties':False}}}
