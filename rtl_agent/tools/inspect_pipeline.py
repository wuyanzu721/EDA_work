"""Read-only pipeline optimization discovery. Never modifies input RTL."""
import argparse
import hashlib
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent.config import Config
from agent.pipeline_discovery import discover
from agent.synth import design_json
from agent.util import write_json

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--rtl',nargs='+',required=True);p.add_argument('--top',required=True);p.add_argument('--out',required=True)
    args=p.parse_args();out=Path(args.out)
    if out.exists():p.error('output exists; choose a new report file')
    cfg=Config();cfg.llm_key=''
    data,error=design_json(cfg,args.rtl,args.top,flatten=True)
    if data is None:p.error(error)
    report=discover(data['modules'][args.top])
    report['inputs']={str(Path(f).resolve()):hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in args.rtl}
    report['top']=args.top
    write_json(str(out),report)
    print({s:sum(r['status']==s for r in report['opportunities']) for s in ('recommended','explore','rejected')})
    return 0

if __name__=='__main__':raise SystemExit(main())
