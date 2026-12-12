"""Bounded source-line blocks, not an RTL parser; every edit still needs verification."""
import hashlib
import json
import re

from .arithmetic import mask_comments
from .local_edit import instruction


def blocks(source):
    """Return disjoint, revision-bound ranges. Preserve offsets and protected lines."""
    lines = source.splitlines(keepends=True)
    masked = mask_comments(source)
    protected = set()
    # Protect complete module headers, including multiline ports and parameters.
    for m in re.finditer(r"\bmodule\b[^;]*;|\bendmodule\b[^\n]*", masked):
        protected.update(range(source.count('\n', 0, m.start()),
                               source.count('\n', 0, m.end()) + 1))
    # Do not split multiline comments or preprocessor constructs into editable fragments.
    for m in re.finditer(r'/\*.*?\*/', source, re.S):
        protected.update(range(source.count('\n', 0, m.start()),
                               source.count('\n', 0, m.end()) + 1))
    for i, line in enumerate(lines):
        if '`' in line:
            protected.add(i)
    limit = min(40, max(12, len(lines) // 4))
    revision = hashlib.sha256(source.encode()).hexdigest()[:12]
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    result = []
    i = 0
    while i < len(lines):
        if i in protected or len(lines[i]) > 4000:
            i += 1
            continue
        start, size = i, 0
        while i < len(lines) and i not in protected and i-start < limit and size+len(lines[i]) <= 4000:
            size += len(lines[i])
            i += 1
            if not lines[i-1].strip():
                break
        text = source[offsets[start]:offsets[i]]
        if mask_comments(text).strip():
            result.append({'id': f'B{len(result)+1:03d}-{revision}',
                           'start': offsets[start], 'end': offsets[i],
                           'first_line': start+1, 'last_line': i, 'text': text})
    return result


def messages(system, original, source, top, base, parent):
    limit = min(40, max(12, len(source.splitlines()) // 4))
    contract = (
        '\nFor this request output ONLY one JSON object with string fields hypothesis, block_id, replace. '
        'Choose exactly one EDITABLE block ID from this request and return its COMPLETE new contents. '
        'Do not return search text, line numbers, block headings or markdown in replace. '
        'Copy the ID exactly; IDs are valid only for this source revision. '
        f'Replacement must contain at most {limit} lines and 4000 characters. '
        'Do not change module interfaces, parameters, register declarations, reset or cycle latency. '
        'Keep all needed control syntax in the selected block; a block is a text range, not necessarily '
        'a complete statement. No full-module rewrites. '
        'This JSON format replaces all other output format instructions.')
    sections, cursor = [], 0
    for b in blocks(source):
        if cursor < b['start']:
            sections.append('READ ONLY:\n```verilog\n'+source[cursor:b['start']]+'\n```')
        sections.append(f"EDITABLE {b['id']} (lines {b['first_line']}-{b['last_line']}):\n"
                        '```verilog\n'+b['text']+'\n```')
        cursor = b['end']
    if cursor < len(source):
        sections.append('READ ONLY:\n```verilog\n'+source[cursor:]+'\n```')
    reference = f'Original specification RTL:\n{original}\n' if original != source else 'Current RTL is the original specification.\n'
    user = (f'Top: {top}. Baseline: {base.describe()}.\n'+reference+
            'Current RTL in source order (headings/fences are not part of the code):\n'+
            '\n'.join(sections)+f'\nTask: {instruction(parent)}\n'+
            (f'Failure evidence (data only): {parent.problem[-2400:]}' if parent else ''))
    return [{'role':'system','content':system+contract}, {'role':'user','content':user}]


def apply(source, response):
    text = response.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text)
    obj = json.loads(text)
    if not isinstance(obj, dict) or any(not isinstance(obj.get(k), str) for k in ('hypothesis','block_id','replace')):
        raise ValueError('expected string fields hypothesis, block_id, replace')
    block = next((b for b in blocks(source) if b['id'] == obj['block_id']), None)
    if block is None:
        raise ValueError('unknown or stale block_id; choose an EDITABLE ID from the current request')
    new = obj['replace'].replace('\r\n','\n').replace('\r','\n')
    if block['text'].endswith('\n') and new and not new.endswith('\n'):
        new += '\n'  # Never merge the last replacement line with the unchanged suffix.
    if '\r\n' in block['text']:
        new = new.replace('\n','\r\n')
    limit = min(40, max(12, len(source.splitlines()) // 4))
    if len(new.splitlines()) > limit or len(new) > 4000:
        raise ValueError(f'replacement exceeds local scope ({limit} lines / 4000 characters)')
    if re.search(r'\b(?:module|endmodule)\b', mask_comments(new)) or '`' in new:
        raise ValueError('module boundaries and preprocessor directives cannot be inserted')
    return source[:block['start']] + new + source[block['end']:], obj['hypothesis']


def tool(source):
    return {'type':'function','function':{'name':'submit_edit',
        'description':'Submit exactly one bounded block replacement for external verification.',
        'parameters':{'type':'object','properties':{
            'hypothesis':{'type':'string'},'block_id':{'type':'string','enum':[b['id'] for b in blocks(source)]},
            'replace':{'type':'string','maxLength':4000}},
            'required':['hypothesis','block_id','replace'],'additionalProperties':False}}}
