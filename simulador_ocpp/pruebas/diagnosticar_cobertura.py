"""Reproduce clusters y peor deficit usando trazas e inputs congelados."""
import argparse
import csv
import gzip
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controlador'))
from datos_control import epoch,iso,rows,digest,write_json
from referencia import ReferenciaHistorica
from reserva_adaptativa import ReservaAdaptativa


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run',type=Path);args=p.parse_args()
    run=args.run.resolve();cfg=json.loads((run/'config.json').read_text(encoding='utf-8'))
    methods=cfg['methods'];info={m:dict(clusters=0,last=None,worst=None) for m in methods}
    paired=dict(both_uncovered=0,only_full_uncovered=0,only_fixed6_uncovered=0)
    with gzip.open(run/'anual_decisiones.csv.gz','rt',encoding='utf-8') as f:
        for r in csv.DictReader(f):
            t=epoch(r['t_utc']);base=float(r['base_kw']);peak=float(r['peak_next_H_kw']);bad={}
            for m in methods:
                gap=max(0,peak-base-float(r[m]));bad[m]=gap>1e-6;s=info[m]
                if bad[m]:
                    if s['last'] is None or t-s['last']!=10:s['clusters']+=1
                    s['last']=t
                    if s['worst'] is None or gap>s['worst']['uncovered_kw']:
                        s['worst']=dict(t=r['t_utc'],base_kw=base,peak_kw=peak,reserve_kw=float(r[m]),uncovered_kw=gap)
            if bad['completa'] and bad['fija_6']:paired['both_uncovered']+=1
            elif bad['completa']:paired['only_full_uncovered']+=1
            elif bad['fija_6']:paired['only_fixed6_uncovered']+=1
    for s in info.values():s.pop('last')
    write_json(run/'anual_diagnostico.json',dict(variants=info,paired_full_fixed6=paired,
        cluster_definition='Ventanas consecutivas a 10 s; no se interpretan como eventos fisicos independientes.'))
    worst=info['completa']['worst']
    if worst is None:return
    def frozen(name):
        s=cfg['input_snapshots'][name];path=(run/s['path']).resolve()
        if digest(path)!=s['sha256']:raise ValueError('Entrada congelada alterada: '+name)
        return path
    model=json.loads(frozen('profile.json').read_text(encoding='utf-8'))
    ref=ReferenciaHistorica(model,cfg['scenario']['offset_s'])
    reserve=ReservaAdaptativa(ref,recent_s=cfg['recent_s'],minimum_kw=cfg['minimum_kw'],uncertainty_kw=cfg['uncertainty_kw'])
    t0=epoch(worst['t']);case=[]
    for r in rows(frozen('current.csv')):
        if r['t']<t0-cfg['recent_s']-cfg['horizon_s']-10:continue
        if r['t']>t0+cfg['horizon_s']:break
        if r['p'] is None:reserve.reset_recent();continue
        s=reserve.update(r['t'],r['p'])
        if r['t']>=t0:case.append(dict(timestamp=iso(r['t']),**s))
    if abs(case[0]['reserve_kw']-worst['reserve_kw'])>1e-8:raise ValueError('El ejemplo no reproduce la decision original')
    write_json(run/'ejemplo_deficit_componentes.json',case)
    print('Diagnostico y ejemplo reproducidos:',run)


if __name__=='__main__':main()
