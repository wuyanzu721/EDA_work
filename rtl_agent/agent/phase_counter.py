"""Offline candidates for a four-phase accumulator with a completion pulse.

Match the whole control/data recurrence, including every consumer of phase.
Only emit proposals. The normal simulator, prover and timing checks decide.
"""
import re
from .arithmetic import mask_comments


def candidates(src, top):
    code = mask_comments(src)
    if len(re.findall(r'\bmodule\b', code)) != 1:
        return
    head = re.match(r'\s*(?:\x60timescale[^\n]*\n\s*)?module\s+' + re.escape(top)
                    + r'\s*\(([^;]+)\)\s*;', code)
    if not head:
        return
    ports = {}
    for spec in head[1].split(','):
        port = re.fullmatch(r'\s*(input|output\s+reg)\s+(\[\s*\d+\s*:\s*0\s*\]\s*)?([A-Za-z_]\w*)\s*', spec)
        if not port or port[3] in ports:
            return
        ports[port[3]] = ('input' if port[1] == 'input' else 'output', bool(port[2]))
    # A small, deliberately closed syntax. Do not drop unrecognized logic,
    # directives, state consumers, alternate priorities or extra clocks.
    body = re.sub(r'\s+', '', code[head.end():])
    decls = {}
    while True:
        m = re.match(r'(reg|wire)(\[\d+:0\])?(\w+);', body)
        if not m:
            break
        if m[3] in decls or m[3] in ports:
            return
        decls[m[3]] = (m[1], m[2])
        body = body[m.end():]
    assigns = {}
    blocks = []
    while body != 'endmodule':
        m = re.match(r'assign(\w+)=([^;]+);', body)
        if m:
            if m[1] in assigns:
                return
            assigns[m[1]] = m[2]
        else:
            m = re.match(r'always@\(posedge(\w+)ornegedge(\w+)\)begin'
                         r'if\(!\2\)begin(\w+)<=0;endelseif\((\w+)(.*?)endend', body)
            if not m:
                return
            blocks.append(m.groups())
        body = body[m.end():]
    if not blocks or len({b[:2] for b in blocks}) != 1:
        return
    clk, rst = blocks[0][:2]
    if len({b[2] for b in blocks}) != len(blocks):
        return
    count = pulse = enable = finish = None
    loads = []
    for _, _, dest, cond, tail in blocks:
        if tail == f')begin{dest}<=1;endelsebegin{dest}<=0;':
            if pulse:
                return
            pulse, terminal = dest, cond
            continue
        step = re.fullmatch(r'\)begin(\w+)<=0;endelseif\((\w+)\)begin\1<=\1\+1;', tail)
        if step and step[1] == dest and not count:
            count, finish, enable = dest, cond, step[2]
            continue
        add = re.fullmatch(r'&&(\w+)==0\)begin(\w+)<=([a-zA-Z_]\w*);endelseif\((\w+)\)begin\2<=\2\+\3;', tail)
        if not add or add[2] != dest or add[4] != cond:
            return
        loads.append((dest, add[3], add[1], cond))
    if not (count and pulse and loads and terminal == finish):
        return
    if decls.get(count) != ('reg', '[1:0]') or any(x[2:] != (count, enable) for x in loads):
        return
    ready = assigns.get(enable, '')
    if ready.startswith('!'):
        ready = enable
    if not ready or set(assigns) != {enable, ready, finish}:
        return
    gate = re.fullmatch('!' + re.escape(pulse) + r'\|(\w+)', assigns[ready])
    compare = re.fullmatch(re.escape(ready) + r"&&\(" + re.escape(count) + r"==(?:2?'d)?3\)", assigns[finish])
    if not gate or not compare or any(decls.get(w) != ('wire', None) for w in assigns):
        return
    # The counter is internal. Only the load at phase zero and the pulse at
    # phase three observe it. No isolated phase bit may be exported.
    if any(ports.get(k) != ('input', False) for k in (clk, rst, gate[1])):
        return
    if ports.get(pulse) != ('output', False) or len({clk, rst, gate[1]}) != 3:
        return
    if any(ports.get(v, (None,))[0] != 'input' or
           (ports.get(d, (None,))[0] != 'output' and decls.get(d, (None,))[0] != 'reg')
           for d, v, *_ in loads):
        return
    active = [(d, value) for d, value, *_ in loads if d in ports]
    if not active or {d for d, _ in active} | {pulse} != {k for k, v in ports.items() if v[0] == 'output'}:
        return
    for gray in (False, True):
        # 00 -> 01 -> 11 -> 10 -> 00. A stall is possible only when
        # pulse=1, immediately after returning to 00. Phase 10 always advances.
        step = f'{{{count}[0], ~{count}[1]}}' if gray else f"{count} + 2'd1"
        last = f"{count} == 2'd2" if gray else finish
        lines = [*(line.rstrip() for line in src[:head.end()].splitlines()), f'    reg [1:0] {count};',
                 f'    wire {ready} = !{pulse} | {gate[1]};']
        if not gray:
            lines.append(f"    wire {finish} = {ready} && ({count} == 2'd3);")
        lines += ['', f'    always @(posedge {clk} or negedge {rst}) begin',
                  f'        if (!{rst}) begin', f'            {count} <= 0;']
        lines += [f'            {d} <= 0;' for d, _ in active]
        lines += [f'            {pulse} <= 0;', '        end else begin',
                  f'            if ({ready}) {count} <= {step};',
                  f'            if ({ready}) begin']
        for d, value in active:
            lines += [f'                if ({count} == 0) {d} <= {value};',
                      f'                else {d} <= {d} + {value};']
        lines += ['            end', f'            if ({last}) {pulse} <= 1;',
                  f'            else {pulse} <= 0;', '        end', '    end', 'endmodule']
        yield ('phase_gray' if gray else 'phase_wrap'), '\n'.join(lines) + '\n'
