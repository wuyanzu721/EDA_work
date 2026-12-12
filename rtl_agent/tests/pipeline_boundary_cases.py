"""Synthetic semantic fixtures, NOT a recognizer or transformer for arbitrary RTL."""
from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class Case:
    name: str
    width: int = 4
    delay: int = 2
    reset: str = 'async_low'
    capture: str = 'always'
    output_enable: bool = True
    reset_a: int = 0
    reset_b: int = 0
    extra_consumer: bool = False
    signed: bool = False
    mutation: str = ''
    expected: bool = True

    def contract(self):
        reasons=[]
        if self.signed: reasons.append('signed arithmetic requires a separate width/sign proof')
        if self.capture=='independent': reasons.append('operand capture events differ')
        if self.extra_consumer: reasons.append('original operand has another observable consumer')
        if self.reset_a or self.reset_b: reasons.append('nonzero reset needs an explicitly mapped reset sum')
        if self.reset=='none': reasons.append('unreset initialization requires a separate proof')
        if self.width<=1: reasons.append('no register-bit saving at width one')
        return {'fixture':asdict(self),'eligible_for_initial_rule':not reasons,'reasons':reasons,
                'expected_saved_bits':(self.width-1)*self.delay,
                'metadata_source':'explicit fixture specification, not inferred from RTL'}


def fixtures():
    return [Case('w1_d1',1,1), Case('w2_d1',2,1), Case('w4_d2',4,2),
            Case('w8_d3',8,3), Case('w16_d3',16,3),
            Case('shared_capture',capture='shared'), Case('output_always',output_enable=False),
            Case('sync_low',reset='sync_low'), Case('async_high',reset='async_high'),
            Case('sync_high',reset='sync_high'), Case('no_reset',reset='none'),
            Case('nonzero_reset',reset_a=1,reset_b=2),
            Case('independent_capture',capture='independent',expected=False),
            Case('extra_consumer',extra_consumer=True,expected=False),
            Case('signed_operands',signed=True,expected=False),
            Case('dropped_carry_bit',mutation='truncate',expected=False),
            Case('wrong_delay',delay=3,mutation='delay',expected=False),
            Case('wrong_reset_sum',reset_a=1,reset_b=2,mutation='reset',expected=False),
            Case('lost_output_hold',mutation='hold',expected=False)]


def render(case, candidate):
    w,d=case.width,case.delay
    active='rst' if case.reset.endswith('high') else '!rst'
    event='posedge clk'
    if case.reset.startswith('async'):event+=', '+('posedge' if case.reset.endswith('high') else 'negedge')+' rst'
    sign='signed ' if case.signed else ''
    lines=[f'module dut(input clk,rst,en_a,en_b,out_en,ci, input {sign}[{w-1}:0] a,b, output reg [{w}:0] y, output [{w-1}:0] tap);']
    pw=w if case.mutation=='truncate' and candidate else w+1
    for k in range(d):
        if candidate:lines.append(f'reg [{pw-1}:0] p{k};')
        else:lines.append(f'reg {sign}[{w-1}:0] aa{k},bb{k};')
    # tap makes the otherwise-hidden information requirement observable.
    lines.append(f'assign tap = '+(f'aa{d-1};' if case.extra_consumer and not candidate else f"{w}'d0;"))
    lines.append(f'always @({event}) begin')
    reset=[];updates=[]
    for k in range(d):
        if candidate:
            rv=0 if case.mutation=='reset' else (case.reset_a+case.reset_b)%(1<<pw)
            reset.append(f"p{k} <= {pw}'d{rv};")
            expr="{1'b0,a} + {1'b0,b}" if k==0 else f'p{k-1}'
            cond='en_a' if case.capture!='always' else None
            updates.append((f'if ({cond}) ' if cond else '')+f'p{k} <= {expr};')
        else:
            for prefix,inp,rv,enable in [('aa','a',case.reset_a,'en_a'),('bb','b',case.reset_b,'en_b' if case.capture=='independent' else 'en_a')]:
                reset.append(f"{prefix}{k} <= {w}'d{rv};")
                expr=inp if k==0 else f'{prefix}{k-1}'
                cond=enable if case.capture!='always' else None
                updates.append((f'if ({cond}) ' if cond else '')+f'{prefix}{k} <= {expr};')
    reset.append("y <= 'd0;")
    if candidate:
        idx=d-2 if case.mutation=='delay' else d-1
        expr=f'p{idx} + ci'
    elif case.signed:
        expr=f'$signed(aa{d-1}) + $signed(bb{d-1}) + $signed({{1\'b0,ci}})'
    else:expr=f'aa{d-1} + bb{d-1} + ci'
    cond=case.output_enable and not (candidate and case.mutation=='hold')
    updates.append(('if (out_en) ' if cond else '')+f'y <= {expr};')
    if case.reset!='none':lines.extend([f'if ({active}) begin','\n'.join(reset),'end else begin','\n'.join(updates),'end'])
    else:lines.extend(updates)
    lines.extend(['end','endmodule'])
    return '\n'.join(lines)+'\n'


def testbench(case):
    w=case.width
    idle=0 if case.reset.endswith('high') else 1
    active=1-idle
    return f'''`timescale 1ns/1ps
module tb;
reg clk=0,rst={idle},en_a=0,en_b=0,out_en=0,ci=0;
reg [{w-1}:0] a=0,b=0;wire [{w}:0] y;wire [{w-1}:0] tap;
dut dut_i(clk,rst,en_a,en_b,out_en,ci,a,b,y,tap);
always #5 clk=~clk;
integer k;reg [31:0] state=32'h23659;
initial begin
 $dumpfile("__VCD__");$dumpvars(1,dut_i);
 for(k=0;k<400;k=k+1) begin
  @(negedge clk);#2;
  state=state*1664525+1013904223;a=state;
  state=state*1664525+1013904223;b=state;
  en_a=(k%7!=0);en_b=(k%3!=0);out_en=(k%11<7);ci=k%2;
  if(k%16==0)begin a='1;b='1;ci=1;end
  if(k%16==1)begin a='1;b=1;ci=0;end
  if(k%16==2)begin a=0;b=0;ci=1;end
  if(k==8||k==123||k==219)rst={active};
  if(k==10||k==124||k==222)rst={idle};
  if(k==50)a='x;if(k==51)b='z;
  if(k==60)en_a=1'bx;if(k==61)out_en=1'bz;
 end
 #50;$finish;
end endmodule
'''
