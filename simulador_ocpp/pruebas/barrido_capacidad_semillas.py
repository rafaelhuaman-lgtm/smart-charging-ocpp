"""Comparacion predefinida: 3 capacidades x 3 semillas x 3 semanas x 3 reservas."""
import csv,json,sys,math,zipfile
from array import array
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/d) for d in ('controlador','simuladores','pruebas')]
from datos_control import rows,iso,write_json,digest
from referencia import load_reference
from escenarios import synthetic_samples
from comparar_reservas import historical_max,score_month,score_annual
from validar_mes_trondheim import read_sessions
from configuracion_evse import obtener_configuraciones_validacion
from asignacion_inteligente import load_policy,load_users
from demanda_ev import load_demand_policy
from continuidad_medicion import load_continuity_policy
from resultados import snapshot_inputs

def main():
    out=ROOT/'resultados_integracion'/(datetime.now().strftime('%Y%m%d_%H%M%S')+'_barrido_capacidad_semillas');out.mkdir()
    print('Salida:',out,flush=True)
    write_json(ROOT/'registros/barrido_actual.json',{'folder':str(out)})
    ref,manifest=load_reference(ROOT/'datos/actual',40)
    source_root=Path.home()/'OneDrive/Documentos/Proyecto de titulacion simulacion'
    source=source_root/'Dataset 1_EV charging reports.csv';mapping=source_root/'configuracion_simulacion/asignaciones_trondheim.csv'
    snapshots=snapshot_inputs({'reference.csv':ROOT/'datos/actual/referencia.csv','profile.json':ROOT/'datos/actual/perfil_40s.json',
        'scenario.json':ROOT/'datos/actual/escenario.json','trondheim.csv':source,'mapping.csv':mapping},out.parent)
    source=(out/snapshots['trondheim.csv']['path']).resolve();mapping=(out/snapshots['mapping.csv']['path']).resolve()
    reference_path=(out/snapshots['reference.csv']['path']).resolve()
    maximum,n=historical_max(reference_path,40,10)
    methods={'completa':None,'fija_6':6.,'fija_max_historico':max(1,maximum)+.5}
    caps=[20,30,40];seeds=[42,73,101];months=[1,5,11];days=7;day=8
    configs=obtener_configuraciones_validacion()
    cfg=dict(capacities_kw=caps,seeds=seeds,months=months,start_day=day,days_per_period=days,methods=methods,
        horizon_s=40,recent_s=1800,allocation='inteligente',input_snapshots=snapshots,scenario=manifest,
        evse_configuration=configs,allocation_policy=load_policy(),users=load_users(),demand_policy=load_demand_policy(),continuity_policy=load_continuity_policy(),
        claim='81 casos virtuales sin OCPP. Semanas de 168 h desde el dia 8 de enero, mayo y noviembre. Semillas cambian base, nunca sesiones. Sin cola ni SOC inventado. Misma referencia; escenarios sinteticos no independientes del historico.',
        historical_max_rise_kw=maximum,historical_windows=n,
        code_sha256={str(p.relative_to(ROOT)):digest(p) for d in ('controlador','simuladores','pruebas') for p in (ROOT/d).glob('*.py')})
    write_json(out/'config.json',cfg)
    with zipfile.ZipFile(out/'fuentes.zip','w',zipfile.ZIP_DEFLATED) as z:
        for name in cfg['code_sha256']:z.write(ROOT/name,name)
    powers=array('d',(r['p'] if r['p'] is not None and r['quality']=='observada' else math.nan for r in rows(reference_path)))
    periods={}
    for month in months:
        orig=datetime(2019,month,day,tzinfo=ZoneInfo('Europe/Oslo')).timestamp()
        start=datetime(2019,month,day,tzinfo=ZoneInfo(manifest['timezone'])).timestamp()+manifest['offset_s']
        sessions,_=read_sessions(source,mapping,orig,orig+days*86400)
        warm=min([start-1840]+[s['arrival']+start-orig-1840 for s in sessions if s['arrival']<orig])
        periods[month]=(warm,start,start+days*86400)
    origin=datetime.fromisoformat(manifest['simulation_start']).timestamp();combined=[]
    # El ruido se genera desde el comienzo anual para conservar su memoria y semilla.
    for seed in seeds:
        paths={};handles={};writers={}
        try:
            for month in months:
                p=out/f'base_seed{seed}_mes{month:02}.csv';paths[month]=p
                handles[month]=p.open('w',encoding='utf-8',newline='');writers[month]=csv.writer(handles[month],delimiter=';')
                writers[month].writerow(['timestamp_utc','p_installation_kw','quality'])
            for i,(p,noise,event) in enumerate(synthetic_samples(powers,dict(manifest['parameters'],seed=seed),10)):
                t=origin+i*10
                for month,(warm,start,stop) in periods.items():
                    if warm<=t<stop:writers[month].writerow([iso(t),'' if p is None else round(p,6),'missing' if p is None else 'synthetic'])
                if t>=max(v[2] for v in periods.values()):break
        finally:
            for f in handles.values():f.close()
        for month in months:
            for cap in caps:
                case=out/f'seed{seed}_mes{month:02}_C{cap}';case.mkdir()
                print('CASO',case.name,flush=True)
                write_json(case/'config.json',dict(seed=seed,month=month,capacity_kw=cap,days=days,base_sha256=digest(paths[month]),protocol='../config.json'))
                stats=score_month(ref,manifest,paths[month],methods,cap,source,mapping,configs,case,month,day,days)
                for method,s in stats.items():combined.append(dict(seed=seed,month=month,capacity_kw=cap,method=method,**s))
                write_json(out/'comparacion.json',combined)
                write_json(out/'progreso.json',dict(completed_cases=len(combined),planned_cases=81,last_case=case.name))
            # Cobertura durante H es distinta de exceso instantaneo del banco sin latencia.
            coverage=out/f'cobertura_seed{seed}_mes{month:02}';coverage.mkdir()
            score_annual(ref,paths[month],methods,30,coverage)
    columns=['seed','month','capacity_kw','method','delivered_kwh','completed','evaluable','admitted','rejected','excess_before','excess_after','base_only_excess_cycles','unknown_total','budget_violations','mean_reserve_kw']
    with (out/'comparacion.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore');w.writeheader();w.writerows(combined)
    write_json(out/'finalizado.json',dict(completed=True,cases=len(combined),cycles_per_case=days*8640))
    print('COMPLETADO',out,flush=True)

if __name__=='__main__':main()
