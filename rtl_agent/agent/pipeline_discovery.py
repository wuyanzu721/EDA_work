"""Read-only precomputed-sum opportunities from elaborated Yosys connectivity.

Recommendations authorize exploration, never certify an RTL rewrite or PPA gain.
"""
import hashlib
import json
from collections import defaultdict

FFS={'$dff','$dffe','$adff','$adffe','$sdff','$sdffe','$sdffce'}


def number(value):
    if isinstance(value,int):return value
    try:return int(value,2)
    except (ValueError,TypeError):return None


def discover(module):
    cells=module.get('cells',{})
    registers={n:c for n,c in cells.items() if c['type'] in FFS}
    qmap=defaultdict(list);consumers=defaultdict(set)
    for name,c in registers.items():qmap[tuple(c['connections']['Q'])].append(name)
    for name,c in cells.items():
        for port,bits in c.get('connections',{}).items():
            if c.get('port_directions',{}).get(port)=='input':
                for bit in bits:
                    if isinstance(bit,int):consumers[bit].add((name,port))
    for name,p in module.get('ports',{}).items():
        if p['direction'] in ('output','inout'):
            for bit in p['bits']:
                if isinstance(bit,int):consumers[bit].add(('@port',name))
    def labels(bits):
        return sorted(n for n,v in module.get('netnames',{}).items()
                      if not v.get('hide_name') and v['bits']==list(bits))
    def trace(bits):
        chain=[];seen=set()
        while len(qmap.get(tuple(bits),[]))==1:
            name=qmap[tuple(bits)][0]
            if name in seen:return chain,list(bits),True
            seen.add(name);c=registers[name];chain.append(name);bits=c['connections']['D']
        return chain,list(bits),False
    def operand(bits):
        if tuple(bits) in qmap:return bits,False
        # Yosys may explicitly repeat the sign bit (or insert zeroes).
        matches=[list(q) for q in qmap if q and len(q)<len(bits)
                 and list(q)==bits[:len(q)]
                 and (all(v==q[-1] for v in bits[len(q):])
                      or all(v=='0' for v in bits[len(q):]))]
        return (matches[0],True) if len(matches)==1 else (bits,False)
    def control(c):
        p=c['parameters'];conn=c['connections']
        # Exact signal identities and polarities, including reset/enable priority.
        return {'cell_type':c['type'],
                'signals':{k:conn[k] for k in ('CLK','EN','ARST','SRST') if k in conn},
                'polarities':{k:p[k] for k in ('CLK_POLARITY','EN_POLARITY','ARST_POLARITY','SRST_POLARITY') if k in p}}
    rows=[]
    for name,add in cells.items():
        if add['type']!='$add':continue
        a,exta=operand(add['connections']['A']);b,extb=operand(add['connections']['B'])
        ca,ra,loopa=trace(a);cb,rb,loopb=trace(b)
        if not ca or not cb:continue
        wa,wb=len(a),len(b);depth=min(len(ca),len(cb));full=max(wa,wb)+1
        blockers=[];obligations=[];stages=[];extras=[];clocks=set()
        signed=bool(number(add['parameters'].get('A_SIGNED')) and number(add['parameters'].get('B_SIGNED')))
        if exta or extb:obligations.append('explicit operand extension: preserve sign/zero extension and context width')
        if signed:obligations.append('signed operands: sign extension and exact context width must be proved')
        if wa!=wb:obligations.append('unequal widths: explicitly preserve operand extension and truncation')
        if len(ca)!=len(cb):obligations.append('unequal source-chain lengths: only the matched suffix may be compressed')
        if loopa or loopb:blockers.append('register feedback cycle: not a feed-forward operand delay chain')
        if set(ca)&set(cb):blockers.append('operand chains overlap; independent storage-saving estimate invalid')
        if len(add['connections']['Y'])<full:obligations.append('truncated sum: preserve original modulo width and all downstream uses')
        for k in range(depth):
            an,bn=ca[k],cb[k];ac,bc=registers[an],registers[bn]
            if control(ac)!=control(bc):blockers.append(f'stage {k+1}: capture/reset/enable controls differ')
            for c in (ac,bc):
                clocks.add((tuple(c['connections'].get('CLK',[])),c['parameters'].get('CLK_POLARITY')))
            aval=number(ac['parameters'].get('ARST_VALUE',ac['parameters'].get('SRST_VALUE')))
            bval=number(bc['parameters'].get('ARST_VALUE',bc['parameters'].get('SRST_VALUE')))
            reset_sum=None
            if aval is None or bval is None:obligations.append(f'stage {k+1}: unreset or unknown initial/reset value needs an initialization proof')
            else:
                if signed:
                    aval=aval-(1<<wa) if aval&(1<<(wa-1)) else aval
                    bval=bval-(1<<wb) if bval&(1<<(wb-1)) else bval
                reset_sum=(aval+bval)%(1<<full)
            stages.append({'a_register':an,'b_register':bn,'a_names':labels(ac['connections']['Q']),
                           'b_names':labels(bc['connections']['Q']),'control':control(ac),
                           'reset_sum':reset_sum,'reset_sum_width':full})
            for reg,allowed in ((an,(name,'A') if k==0 else (ca[k-1],'D')),
                                (bn,(name,'B') if k==0 else (cb[k-1],'D'))):
                for bit in registers[reg]['connections']['Q']:
                    for target in consumers[bit]-{allowed}:
                        extras.append({'register':reg,'bit':bit,'consumer':target})
        if len(clocks)>1:blockers.append('multiple clocks or edges occur within the selected chains')
        if extras:blockers.append('original operand bits have consumers outside the selected add/delay chains')
        saved=(wa+wb-full)*depth
        if saved<=0:obligations.append('no estimated register-bit saving; only consider if measured timing improves')
        status='rejected' if blockers else 'explore' if obligations else 'recommended'
        rows.append({'id':'P-'+hashlib.sha256(json.dumps([name,ca,cb]).encode()).hexdigest()[:12],
            'status':status,'adder':name,'source':add.get('attributes',{}).get('src'),
            'operand_widths':[wa,wb],'signed':signed,'matched_delay':depth,
            'full_sum_width':full,'estimated_saved_bits':saved,'stages':stages,
            'upstream_a_bits':registers[ca[depth-1]]['connections']['D'],
            'upstream_b_bits':registers[cb[depth-1]]['connections']['D'],'blockers':sorted(set(blockers)),
            'proof_obligations':sorted(set(obligations)),'extra_consumers':extras,
            'verification_required':['interface/parameters','reset and invalid cycles','formal equivalence',
                                     'strict simulation including directed X/Z','two synthesis flows'],
            'note':'structural opportunity only; no code generated, no correctness or PPA guarantee'})
    rows.sort(key=lambda r:({'recommended':0,'explore':1,'rejected':2}[r['status']],-r['estimated_saved_bits'],r['id']))
    # Savings are not additive if two opportunities share storage.
    used=set();total=0
    for row in rows:
        regs={s[k] for s in row['stages'] for k in ('a_register','b_register')}
        row['overlaps_prior_recommended']=bool(regs&used)
        if row['status']=='recommended' and not regs&used:
            total+=max(0,row['estimated_saved_bits']);used|=regs
    return {'schema_version':1,'analysis':'read_only_yosys_connectivity','opportunities':rows,
            'nonoverlapping_recommended_saved_bits':total,
            'scope':'whole-register direct delay chains feeding adders, including explicit sign/zero extension; unsupported/sliced forms may be missed'}
