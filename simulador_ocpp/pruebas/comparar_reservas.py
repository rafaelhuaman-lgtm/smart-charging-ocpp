"""Evaluacion pareada anual y Trondheim mensual; sin comandos OCPP."""
import argparse
import csv
import gzip
import json
import math
import sys
from collections import deque, Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/x) for x in ('controlador','simuladores')]
from datos_control import rows, iso, digest, write_json
from referencia import load_reference
from reserva_adaptativa import ReservaAdaptativa
from reservas_experimentales import variants, value, ExperimentalReserve
from validar_mes_trondheim import read_sessions, TrondheimBackend
from configuracion_evse import obtener_configuraciones_validacion
from control_adaptativo import Controlador
from asignacion_inteligente import load_policy,load_users
from demanda_ev import load_demand_policy
from continuidad_medicion import load_continuity_policy
from resultados import snapshot_inputs


def historical_max(path,horizon,interval):
    window=deque();last=None;maximum=0.;valid=0
    for row in rows(path):
        t,p=row['t'],row['p']
        if p is None or row['quality']!='observada' or (last is not None and t-last!=interval):window.clear()
        last=t
        if p is None or row['quality']!='observada':continue
        window.append((t,p))
        while window and window[0][0]<t-horizon:window.popleft()
        if window and t-window[0][0]==horizon:
            maximum=max(maximum,max(x[1] for x in window)-window[0][1]);valid+=1
    if not valid:raise ValueError('No hay ventanas historicas validas')
    return maximum,valid


def score_annual(reference,path,methods,capacity,out):
    model=ReservaAdaptativa(reference);pending=deque();last=None
    counts=Counter();stats={m:dict(n=0,covered=0,reserve_sum=0.,budget_sum=0.,
        uncovered_max=0.,budget_hold_excess_cycles=0,base_only_excess_cycles=0) for m in methods}
    daily={};examples={m:[] for m in methods}
    with gzip.open(out/'anual_decisiones.csv.gz','wt',encoding='utf-8',newline='',compresslevel=1) as f:
        writer=csv.writer(f);writer.writerow(['t_utc','base_kw','peak_next_H_kw',*methods])
        for i,row in enumerate(rows(path)):
            counts['input_rows']+=1;t,p=row['t'],row['p']
            if last is not None and t-last!=reference.interval_s:
                counts['windows_discarded_gap']+=len(pending);pending.clear();model.reset_recent()
            last=t
            if p is None or row['quality'] not in ('synthetic','synthetic_surge','observada'):
                counts['invalid_samples']+=1;counts['windows_discarded_invalid']+=len(pending)
                pending.clear();model.reset_recent();continue
            for d in pending:d['peak']=max(d['peak'],p)
            while pending and t-pending[0]['t']>=reference.horizon:
                d=pending.popleft()
                if t-d['t']!=reference.horizon:raise ValueError('Ventana de puntuacion no continua')
                day=iso(d['t'])[:10]
                for m,r in d['reserves'].items():
                    s=stats[m];gap=max(0,d['peak']-d['base']-r);budget=max(0,capacity-d['base']-r)
                    s['n']+=1;s['covered']+=gap<=1e-6;s['reserve_sum']+=r;s['budget_sum']+=budget
                    s['uncovered_max']=max(s['uncovered_max'],gap)
                    s['budget_hold_excess_cycles']+=d['peak']+budget>capacity+1e-6
                    s['base_only_excess_cycles']+=d['peak']>capacity+1e-6
                    bucket=daily.setdefault((day,m),dict(n=0,uncovered=0,reserve_sum=0.,budget_sum=0.))
                    bucket['n']+=1;bucket['uncovered']+=gap>1e-6;bucket['reserve_sum']+=r;bucket['budget_sum']+=budget
                    if gap>1e-6 and len(examples[m])<20:
                        examples[m].append(dict(t=iso(d['t']),base_kw=d['base'],future_peak_kw=d['peak'],reserve_kw=r,uncovered_kw=gap))
                writer.writerow([iso(d['t']),d['base'],d['peak'],*[d['reserves'][m] for m in methods]])
            try:s=model.update(t,p)
            except ValueError:
                counts['missing_reference']+=1;model.reset_recent();continue
            if not s['recent_window_complete']:
                counts['warmup_decisions_excluded']+=1;continue
            pending.append(dict(t=t,base=p,peak=p,reserves={m:value(s,m,fixed) for m,fixed in methods.items()}))
            if i and i%250000==0:print('Anual: muestras',i,flush=True)
    counts['right_censored_windows']=len(pending)
    for s in stats.values():
        n=s['n'];s['coverage_percent']=100*s['covered']/n if n else None
        s['mean_reserve_kw']=s.pop('reserve_sum')/n if n else None
        s['mean_available_budget_kw']=s.pop('budget_sum')/n if n else None
        s['uncovered_windows']=n-s['covered']
    write_json(out/'anual_resumen.json',dict(counts=dict(counts),methods=stats,examples=examples,
        scope='Ventanas completas pareadas, tras calentamiento W. Futuro usado solo para puntuar. Presupuesto es oportunidad, no energia entregada.'))
    with (out/'anual_diario.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['day_utc','method','windows','uncovered','mean_reserve_kw','mean_budget_kw'])
        for (day,m),s in sorted(daily.items()):w.writerow([day,m,s['n'],s['uncovered'],s['reserve_sum']/s['n'],s['budget_sum']/s['n']])
    return stats,dict(counts)


def score_month(reference,manifest,path,methods,capacity,source,mapping,configs,out,month=11,day=1,days=30):
    original_start=datetime(2019,month,day,tzinfo=ZoneInfo('Europe/Oslo')).timestamp()
    sessions,invalid=read_sessions(source,mapping,original_start,original_start+days*86400)
    start=datetime(2019,month,day,tzinfo=ZoneInfo(manifest['timezone'])).timestamp()+manifest['offset_s'];stop=start+days*86400
    for s in sessions:s['arrival']+=start-original_start;s['departure']+=start-original_start
    warm=min([start-1840]+[s['arrival']-1840 for s in sessions if s['arrival']<start])
    write_json(out/'sesiones_entrada.json',sessions);write_json(out/'exclusiones_fuente.json',invalid)
    policy,users,demand,continuity=load_policy(),load_users(),load_demand_policy(),load_continuity_policy()
    banks={};managers={};counts={m:Counter() for m in methods};stats={m:dict(cycles=0,excess_before=0,excess_after=0,
        unknown_total=0,reserve_sum=0.,reserve_n=0,budget_violations=0,max_excess_kw=0.,base_only_excess_cycles=0) for m in methods}
    for m,fixed in methods.items():
        b=TrondheimBackend(configs,[dict(s) for s in sessions]);b.window_start=start;banks[m]=b
        managers[m]=Controlador(b,ExperimentalReserve(reference,m,fixed),capacity,'inteligente',3,policy,users,demand,continuity)
    with gzip.open(out/'mes_ciclos.csv.gz','wt',encoding='utf-8',newline='',compresslevel=1) as f:
        w=csv.writer(f);w.writerow(['t_utc','method','status','base_kw','reserve_kw','budget_kw','assigned_kw','measured_ev_kw','total_kw','excess_before_kw','excess_after_kw'])
        for row in rows(path):
            t=row['t']
            if t<warm:continue
            if t>=stop:break
            for m in methods:
                b=banks[m];b.advance(t);s=managers[m].step(t,row['p'],row['quality'])
                if t<start:continue
                a=stats[m];a['cycles']+=1;counts[m][s['status']]+=1
                a['unknown_total']+=s['measured_total_kw'] is None
                a['base_only_excess_cycles']+=s['base_kw'] is not None and s['base_kw']>capacity+.002
                a['excess_before']+=(s.get('estimated_excess_before_command_kw') or 0)>.002
                a['excess_after']+=(s.get('excess_kw') or 0)>.002
                a['max_excess_kw']=max(a['max_excess_kw'],s.get('excess_kw') or 0)
                a['budget_violations']+=sum(s['targets_kw'].values())>s['budget_kw']+1e-6
                if s['reserve_kw'] is not None:a['reserve_sum']+=s['reserve_kw'];a['reserve_n']+=1
                w.writerow([iso(t),m,s['status'],s['base_kw'],s['reserve_kw'],s['budget_kw'],sum(s['targets_kw'].values()),
                    sum(x['power_kw'] for x in s['measurements'].values()) if s['measured_total_kw'] is not None else None,
                    s['measured_total_kw'],s['estimated_excess_before_command_kw'],s['excess_kw']])
            n=stats['completa']['cycles']
            if n and n%8640==0:print('Trondheim: dia',n//8640,flush=True)
    for m,b in banks.items():
        if stats[m]['cycles']!=days*86400//reference.interval_s:raise ValueError('Periodo incompleto')
        b.advance(stop);closure=b.zero();outcomes=b.outcomes
        for s in outcomes:s['pending_kwh']=max(0,s['target_kwh']-s['energy'])
        admitted=[s for s in outcomes if s['admitted']]
        eligible=[s for s in admitted if s['arrival']>=start and s['departure']<=stop]
        stats[m].update(statuses=dict(counts[m]),admitted=len(admitted),rejected=len(outcomes)-len(admitted),
            delivered_kwh=sum(s['month_energy'] for s in admitted),completed=sum(s['pending_kwh']<1e-6 for s in eligible),
            evaluable=len(eligible),mean_reserve_kw=stats[m].pop('reserve_sum')/stats[m]['reserve_n'],closure_confirmed=closure['confirmed'])
        write_json(out/f'mes_sesiones_{m}.json',outcomes)
    write_json(out/'mes_resumen.json',stats)
    return stats


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--capacity',type=float,default=30)
    p.add_argument('--source-dir',type=Path,default=Path.home()/'OneDrive/Documentos/Proyecto de titulacion simulacion')
    args=p.parse_args()
    if not math.isfinite(args.capacity) or args.capacity<=0:p.error('Capacidad invalida')
    out=ROOT/'resultados_integracion'/(datetime.now().strftime('%Y%m%d_%H%M%S')+'_comparacion_reservas');out.mkdir()
    ref,manifest=load_reference(ROOT/'datos/actual',40)
    if ref.interval_s!=10:raise ValueError('Este protocolo requiere muestras de 10 s')
    print('Salida:',out,flush=True)
    maximum,n=historical_max(ROOT/'datos/actual/referencia.csv',40,10)
    methods=variants(max(1,maximum)+.5)
    source=args.source_dir/'Dataset 1_EV charging reports.csv';mapping=args.source_dir/'configuracion_simulacion/asignaciones_trondheim.csv'
    configs=obtener_configuraciones_validacion()
    snapshots=snapshot_inputs({'reference.csv':ROOT/'datos/actual/referencia.csv','current.csv':ROOT/'datos/actual/consumo_simulado.csv',
        'profile.json':ROOT/'datos/actual/perfil_40s.json','scenario.json':ROOT/'datos/actual/escenario.json',
        'trondheim.csv':source,'mapping.csv':mapping},out.parent)
    config=dict(capacity_kw=args.capacity,horizon_s=40,recent_s=1800,minimum_kw=1,uncertainty_kw=.5,
        methods=methods,historical_max_rise_kw=maximum,historical_windows=n,input_snapshots=snapshots,
        evse_configuration=configs,allocation_policy=load_policy(),users=load_users(),demand_policy=load_demand_policy(),
        continuity_policy=load_continuity_policy(),monthly_algorithm='inteligente',scenario=manifest,
        protocol='Fijas predefinidas; fija_max_historico usa maximo de subida bruta historica H mas 0.5 kW. Sin seleccion sobre resultados futuros.',
        code_sha256={str(f.relative_to(ROOT)):digest(f) for d in ('controlador','pruebas','simuladores') for f in (ROOT/d).glob('*.py')})
    write_json(out/'config.json',config)
    current=(out/snapshots['current.csv']['path']).resolve()
    annual,counts=score_annual(ref,current,methods,args.capacity,out)
    monthly=score_month(ref,manifest,current,methods,args.capacity,(out/snapshots['trondheim.csv']['path']).resolve(),
                        (out/snapshots['mapping.csv']['path']).resolve(),configs,out)
    write_json(out/'finalizado.json',dict(completed=True,annual_rows=counts['input_rows'],monthly_cycles_per_method=259200))
    print('COMPLETADO',out,flush=True)


if __name__=='__main__':main()
