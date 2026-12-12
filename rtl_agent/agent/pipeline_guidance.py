"""Fresh connectivity evidence for whole-design representation changes."""
import hashlib
import json
from pathlib import Path
import tempfile
from .pipeline_discovery import discover
from .synth import design_json


def prepare(cfg, source, top):
    with tempfile.TemporaryDirectory(prefix='pipeline_guidance_') as tmp:
        p=Path(tmp)/'current.v';p.write_text(source,encoding='utf-8')
        data,error=design_json(cfg,[str(p)],top)
    report=discover(data['modules'][top]) if data else {'opportunities':[], 'error':error}
    report['source_sha256']=hashlib.sha256(source.encode()).hexdigest()
    report['guidance_version']='pipeline-connectivity-v1'
    return report


def prompt(report):
    rows=[]
    for row in report['opportunities']:
        rows.append({k:row[k] for k in ('id','status','operand_widths','matched_delay',
                    'full_sum_width','estimated_saved_bits','stages','blockers','proof_obligations')})
    return ('\nPIPELINE CONNECTIVITY EVIDENCE (analysis data, not a proof):\n'+json.dumps(rows)+
        '\nPrioritize recommended opportunities; explore entries are explicitly allowed when you address their proof obligations. '
        'You may jointly rewrite register declarations and all corresponding delay/update logic, and combine independent opportunities. '
        'For rejected entries do not directly discard operands that still have consumers or independent capture events. '
        'Preserve every parameter setting, output cycle (including invalid cycles), reset, enable and X/Z behavior. '
        'Retain full carry and sign extension, and map reset values into the new representation. '
        'Operand delay chains may advance even while output arithmetic holds: preserve those distinct enables. '
        'Do not add the incoming carry earlier unless its alignment is proved. '
        'Do not copy default elaborated widths as constants into parameterized RTL. '
        'Estimated saved bits are only a hypothesis: moved arithmetic may worsen delay. '
        'If no opportunity is listed, ordinary optimization remains allowed. Keep the requested complete-design response format.')
