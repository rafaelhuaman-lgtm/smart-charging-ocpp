"""Recalcula decisiones base registradas con el repartidor actual, sin OCPP."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controlador'))
from smc_core import allocate


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('runs',nargs='+',type=Path)
    p.add_argument('--output',required=True,type=Path)
    args=p.parse_args(); report=[]
    for folder in args.runs:
        cfg=json.loads((folder/'config.json').read_text(encoding='utf-8'))
        if cfg['algorithm'] not in ('fifo','uniforme','equidad'):
            raise ValueError('Solo metodos base')
        configs={c['id']:c for c in cfg['evse_configuration']}
        checked=skipped=differences=0; first=[]
        with (folder/'ciclos.ndjson').open(encoding='utf-8') as f:
            for line in f:
                s=json.loads(line); detail=s.get('demand_tracking'); measured=s.get('measurements',{})
                if detail is None or set(detail)!=set(measured):
                    skipped+=1;continue
                caps={b:v['estimated_acceptance_cap_kw'] for b,v in detail.items()}
                caps=dict(sorted(caps.items(),key=lambda x:(-measured[x[0]].get('session_age_s',0),x[0])))
                effective={b:dict(configs[b],potencia_disponible_kw=caps[b]) for b in caps}
                targets=allocate(caps,s['budget_kw'],cfg['algorithm'],
                                 {b:v['run_energy_kwh'] for b,v in measured.items()},configs=effective)
                checked+=1
                if targets!=s['targets_kw']:
                    differences+=1
                    if len(first)<5:first.append(s['cycle'])
        report.append(dict(folder=str(folder),algorithm=cfg['algorithm'],checked=checked,
                           skipped=skipped,differences=differences,first_different_cycles=first))
    args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))
    if any(r['differences'] for r in report):raise SystemExit(1)


if __name__=='__main__':main()
