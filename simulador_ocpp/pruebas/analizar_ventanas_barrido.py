"""Autopsia causal de ventanas sin cobertura; no cambia control ni envia OCPP."""
import csv,gzip,json,sys,math
from array import array
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'controlador'))
from datos_control import rows,epoch,iso,digest,write_json
from referencia import ReferenciaHistorica
from reserva_adaptativa import ReservaAdaptativa
from escenarios import synthetic_samples

def main():
    run=Path(sys.argv[1]).resolve();cfg=json.loads((run/'config.json').read_text())
    out=run/'diagnostico_14_ventanas';out.mkdir(exist_ok=True)
    snap=cfg['input_snapshots']['profile.json'];pp=(run/snap['path']).resolve()
    assert digest(pp)==snap['sha256']
    for name in ('controlador/reserva_adaptativa.py','controlador/referencia.py'):
        expected=cfg['code_sha256'].get(name.replace('/','\\'),cfg['code_sha256'].get(name))
        assert digest(ROOT/name)==expected, name+' cambio respecto al ensayo'
    ref=ReferenciaHistorica(json.loads(pp.read_text()),cfg['scenario']['offset_s'])
    details=[];valid=0;cluster=0
    for seed in cfg['seeds']:
      for month in cfg['months']:
        start=datetime(2019,month,cfg['start_day'],tzinfo=ZoneInfo(cfg['scenario']['timezone'])).timestamp()+cfg['scenario']['offset_s'];stop=start+cfg['days_per_period']*86400
        bad=[]
        with gzip.open(run/f'cobertura_seed{seed}_mes{month:02}'/'anual_decisiones.csv.gz','rt') as f:
          for row in csv.DictReader(f):
            t=epoch(row['t_utc'])
            if not start<=t<stop-40:continue
            valid+=1
            gap=float(row['peak_next_H_kw'])-float(row['base_kw'])-float(row['completa'])
            if gap>1e-6:bad.append((t,row,gap))
        if not bad:continue
        basepath=run/f'base_seed{seed}_mes{month:02}.csv'
        casecfg=json.loads((run/f'seed{seed}_mes{month:02}_C20/config.json').read_text())
        assert digest(basepath)==casecfg['base_sha256']
        data=list(rows(basepath));bytime={r['t']:r for r in data};last=None
        for t,row,gap in bad:
            if last is None or t-last!=10:cluster+=1
            last=t
            model=ReservaAdaptativa(ref);trace=[];state=None
            # W+H pasados permiten reconstruir tambien las rampas que aun viven en memoria.
            for r in data:
                if r['t']<t-1840:continue
                if r['t']>t+120:break
                if r['p'] is None:model.reset_recent();continue
                s=model.update(r['t'],r['p'])
                if r['t']==t:
                    state=s.copy()
                    ramp=max(model.ramps,key=lambda v:v[1]);erramp=max(model.ramps,key=lambda v:v[2])
                    memory=dict(rise_window_end=iso(ramp[0]),rise_window_start=iso(ramp[0]-40),residual_window_end=iso(erramp[0]))
                trace.append(dict(t=iso(r['t']),**s))
            assert state and abs(state['reserve_kw']-float(row['completa']))<1e-8
            future=[bytime[t+u] for u in range(0,41,10)];peak=max(future,key=lambda x:x['p'])
            assert abs(peak['p']-float(row['peak_next_H_kw']))<1e-8
            branch=state['expected_rise_kw']+max(state['historical_error_rise_kw'],state['recent_error_rise_kw'])
            thresholds={str(h):max(bytime[t+u]['p'] for u in range(0,h+1,10))-state['base_kw']-state['reserve_kw'] for h in (10,20,30,40)}
            d=dict(id=len(details)+1,cluster=cluster,seed=seed,month=month,t_utc=iso(t),t_reference=iso(t-ref.offset),
                **state,**memory,combined_branch_kw=branch,peak_kw=peak['p'],peak_after_s=peak['t']-t,rise_kw=peak['p']-state['base_kw'],deficit_kw=gap,
                first_exceed_s=next(u for u in (10,20,30,40) if bytime[t+u]['p']>state['base_kw']+state['reserve_kw']+1e-6),
                frozen_reserve_deficits_by_horizon=thresholds,historical_group=ref.key(t-ref.offset),historical_fallback=ref.key(t-ref.offset) not in ref.model['error_rise'],trace=trace)
            d['memory_sensitivity']={}
            for memory_s in (3600,7200):
                alt=ReservaAdaptativa(ref,recent_s=memory_s)
                for r in data:
                    if r['t']<t-memory_s-40:continue
                    if r['t']>t:break
                    if r['p'] is None:alt.reset_recent();continue
                    alternative=alt.update(r['t'],r['p'])
                d['memory_sensitivity'][str(memory_s)]=dict(reserve_kw=alternative['reserve_kw'],deficit_kw=max(0,d['rise_kw']-alternative['reserve_kw']),complete=alternative['recent_window_complete'])
            details.append(d)
    assert len(details)==14 and valid==542511,(len(details),valid)
    snap=cfg['input_snapshots']['reference.csv'];rp=(run/snap['path']).resolve();assert digest(rp)==snap['sha256']
    powers=array('d',(r['p'] if r['p'] is not None and r['quality']=='observada' else math.nan for r in rows(rp)))
    origin=epoch(cfg['scenario']['simulation_start']);delay=int(cfg['scenario']['parameters']['delay_s']//10)
    for seed in cfg['seeds']:
        selected=[d for d in details if d['seed']==seed];wanted=set()
        for d in selected:
            idx=int((epoch(d['t_utc'])-origin)/10);wanted.update(range(idx,idx+5))
        recovered={}
        for i,(p,noise,event) in enumerate(synthetic_samples(powers,dict(cfg['scenario']['parameters'],seed=seed),10)):
            if i in wanted:recovered[i]=dict(t=iso(origin+i*10),p_kw=round(p,6),shifted_historical_kw=powers[max(0,i-delay)],noise=noise,event_kw=event)
            if i>=max(wanted):break
        for d in selected:
            idx=int((epoch(d['t_utc'])-origin)/10);d['synthetic_components']=[recovered[i] for i in range(idx,idx+5)]
            for c in d['synthetic_components']:
                actual=next(x for x in d['trace'] if x['t']==c['t'])
                assert abs(c['p_kw']-actual['base_kw'])<1e-8
            a=d['synthetic_components'][0];b=d['synthetic_components'][int(d['peak_after_s']/10)]
            d['event_delta_to_peak_kw']=b['event_kw']-a['event_kw']
            d['historical_scaled_delta_to_peak_kw']=(b['shifted_historical_kw']-a['shifted_historical_kw'])*cfg['scenario']['parameters']['scale']
            d['noise_delta_to_peak_kw']=b['shifted_historical_kw']*b['noise']-a['shifted_historical_kw']*a['noise']
            assert abs(sum(d[k] for k in ('event_delta_to_peak_kw','historical_scaled_delta_to_peak_kw','noise_delta_to_peak_kw'))-d['rise_kw'])<2e-6
    write_json(out/'ventanas.json',dict(valid_windows=valid,uncovered=len(details),clusters=cluster,details=details))
    fields=[k for k,v in details[0].items() if not isinstance(v,(dict,list))]
    with (out/'ventanas.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(details)
    print('Validas',valid,'Sin cobertura',len(details),'Grupos consecutivos',cluster)
    for d in details:print(d['id'],d['cluster'],d['seed'],d['t_utc'], 'base/reserva/subida/deficit',*[round(d[k],4) for k in ('base_kw','reserve_kw','rise_kw','deficit_kw')], 'prev/hist/rec/res',*[round(d[k],4) for k in ('expected_rise_kw','historical_error_rise_kw','recent_rise_kw','recent_error_rise_kw')], 'excede',d['first_exceed_s'])

if __name__=='__main__':main()
