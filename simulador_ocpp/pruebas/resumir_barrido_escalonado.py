"""Informes locales a partir de resultados terminados; no controla EVSE."""
import argparse,csv,gzip,html,json,sys,time
from collections import Counter,defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'controlador'))
from datos_control import write_json,epoch

def load(path):return json.loads(path.read_text(encoding='utf-8'))
def save_page(folder,title,body):
    (folder/'informe.html').write_text('<!doctype html><html lang="es"><meta charset="utf-8"><title>'+html.escape(title)+
        '</title><style>body{font:16px/1.6 system-ui;background:#0b1220;color:#eaf2ff;max-width:1150px;margin:35px auto;padding:20px}table{border-collapse:collapse;width:100%;font-size:14px}td,th{padding:8px;border-bottom:1px solid #41536a;text-align:right}th:first-child,td:first-child{text-align:left}h1{font-size:27px}svg{width:100%;background:#142338}a{color:#65d8dd}</style><h1>'+html.escape(title)+'</h1>'+body,encoding='utf-8')

def summarize_sweep(folder):
    cfg=load(folder/'config.json');data=load(folder/'comparacion.json')
    if len(data)!=81:raise ValueError('No se declara completo un barrido parcial')
    keys={(r['seed'],r['month'],r['capacity_kw'],r['method']) for r in data}
    if len(keys)!=81:raise ValueError('Casos repetidos')
    for r in data:
        start=datetime(2019,r['month'],cfg['start_day'],tzinfo=ZoneInfo(cfg['scenario']['timezone'])).timestamp()+cfg['scenario']['offset_s']
        stop=start+cfg['days_per_period']*86400
        sessions=load(folder/f"seed{r['seed']}_mes{r['month']:02}_C{r['capacity_kw']}"/f"mes_sesiones_{r['method']}.json")
        r['eligible_delivered_kwh']=sum(s['energy'] for s in sessions if s['admitted'] and s['arrival']>=start and s['departure']<=stop)
    groups=defaultdict(list)
    for r in data:groups[r['capacity_kw'],r['method']].append(r)
    summary=[]
    for (cap,method),items in sorted(groups.items()):
        summary.append(dict(capacity_kw=cap,method=method,cases=len(items),delivered_kwh=sum(x['delivered_kwh'] for x in items),
            eligible_delivered_kwh=sum(x['eligible_delivered_kwh'] for x in items),
            completed=sum(x['completed'] for x in items),evaluable=sum(x['evaluable'] for x in items),
            excess_before=sum(x['excess_before'] for x in items),excess_after=sum(x['excess_after'] for x in items),
            base_only_excess_cycles=sum(x['base_only_excess_cycles'] for x in items),budget_violations=sum(x['budget_violations'] for x in items),
            unknown_total=sum(x['unknown_total'] for x in items)))
    paired=[]
    for seed in cfg['seeds']:
        for month in cfg['months']:
            for cap in cfg['capacities_kw']:
                subset={r['method']:r for r in data if (r['seed'],r['month'],r['capacity_kw'])==(seed,month,cap)}
                for baseline in ('fija_6','fija_max_historico'):
                    a,b=subset['completa'],subset[baseline]
                    paired.append(dict(seed=seed,month=month,capacity_kw=cap,baseline=baseline,delta_kwh=a['delivered_kwh']-b['delivered_kwh'],
                        delta_eligible_kwh=a['eligible_delivered_kwh']-b['eligible_delivered_kwh'],
                        delta_completed=a['completed']-b['completed'],same_admissions=a['admitted']==b['admitted'] and a['rejected']==b['rejected']))
    coverage=[]
    for seed in cfg['seeds']:
        for month in cfg['months']:
            start=datetime(2019,month,cfg['start_day'],tzinfo=ZoneInfo(cfg['scenario']['timezone'])).timestamp()+cfg['scenario']['offset_s']
            stop=start+cfg['days_per_period']*86400
            stats={m:dict(windows=0,uncovered=0,max_deficit_kw=0.) for m in cfg['methods']}
            with gzip.open(folder/f'cobertura_seed{seed}_mes{month:02}'/'anual_decisiones.csv.gz','rt',encoding='utf-8') as f:
                for r in csv.DictReader(f):
                    t=epoch(r['t_utc'])
                    # Excluir carry-in y calentamiento; mismo periodo que energia.
                    if not start<=t<stop-cfg['horizon_s']:continue
                    rise=float(r['peak_next_H_kw'])-float(r['base_kw'])
                    for m,s in stats.items():
                        gap=max(0,rise-float(r[m]));s['windows']+=1;s['uncovered']+=gap>1e-6;s['max_deficit_kw']=max(s['max_deficit_kw'],gap)
            for m,s in stats.items():coverage.append(dict(seed=seed,month=month,method=m,**s))
    write_json(folder/'analisis.json',dict(aggregated=summary,paired=paired,coverage_scored_period_only=coverage))
    body='<p>81 casos terminados. Cada uno reproduce 7 dias (168 horas), sin OCPP ni latencia fisica. Tres capacidades, tres semillas, tres periodos y tres reservas. Los resultados agregados repiten las mismas sesiones bajo distintas semillas: no son usuarios independientes.</p>'
    body+='<h2>Energia entregada: suma de los nueve casos por capacidad y reserva</h2>'
    maximum=max(s['delivered_kwh'] for s in summary) or 1
    body+='<svg viewBox="0 0 1050 390" role="img" aria-label="Energia por capacidad y reserva">'
    colors={'completa':'#58d5cc','fija_6':'#ffcb72','fija_max_historico':'#a9b7ff'}
    for i,s in enumerate(summary):
        y=20+i*40;label=f"{s['capacity_kw']} kW / {s['method']}";width=s['delivered_kwh']/maximum*570
        body+=f'<text x="10" y="{y+18}" fill="white" font-size="14">{label}</text><rect x="270" y="{y}" width="{width}" height="25" fill="{colors[s["method"]]}"/><text x="{280+width}" y="{y+18}" fill="white" font-size="14">{s["delivered_kwh"]:.2f} kWh</text>'
    body+='</svg><p>Barras desde cero. No representa energia anual. Energia de ventana incluye sesiones que cruzan sus limites: una capacidad mayor puede entregarles mas energia ANTES de la ventana y aparentar menos dentro de ella. Por eso tambien se informa energia de sesiones completamente evaluables.</p><table><tr><th>Capacidad / reserva</th><th>kWh ventana</th><th>kWh sesiones evaluables</th><th>Completas / evaluables</th><th>Exceso antes</th><th>Exceso despues</th><th>Base sola excede</th><th>Presupuesto violado</th></tr>'
    for s in summary:
        body+=f'<tr><td>{s["capacity_kw"]} / {s["method"]}</td><td>{s["delivered_kwh"]:.3f}</td><td>{s["eligible_delivered_kwh"]:.3f}</td><td>{s["completed"]}/{s["evaluable"]}</td><td>{s["excess_before"]}</td><td>{s["excess_after"]}</td><td>{s["base_only_excess_cycles"]}</td><td>{s["budget_violations"]}</td></tr>'
    body+='</table><h2>Comparacion emparejada de la reserva completa</h2><p>Diferencia = completa menos fija, manteniendo semilla, periodo, sesiones y capacidad. Mejora/empate usa energia de sesiones completamente evaluables, con tolerancia numerica 0,000001 kWh; no prueba relevancia practica ni significacion estadistica.</p><table><tr><th>Capacidad / comparador</th><th>Delta kWh evaluables</th><th>Mejora / empate / empeora</th></tr>'
    for cap in cfg['capacities_kw']:
        for b in ('fija_6','fija_max_historico'):
            subset=[r for r in paired if r['capacity_kw']==cap and r['baseline']==b]
            pos=sum(x['delta_eligible_kwh']>1e-6 for x in subset);neg=sum(x['delta_eligible_kwh']< -1e-6 for x in subset)
            body+=f'<tr><td>{cap} / {b}</td><td>{sum(x["delta_eligible_kwh"] for x in subset):.3f}</td><td>{pos} / {len(subset)-pos-neg} / {neg}</td></tr>'
    body+='</table><h2>Cobertura a 40 segundos</h2><p>Calculada por separado, con futuro usado solo para evaluar decisiones anteriores, excluyendo calentamiento y ventanas incompletas. Las ventanas se solapan; no representan cortes independientes.</p><table><tr><th>Reserva</th><th>Ventanas no cubiertas</th><th>Ventanas validas</th><th>Deficit maximo kW</th></tr>'
    for m in cfg['methods']:
        ss=[x for x in coverage if x['method']==m]
        body+=f'<tr><td>{m}</td><td>{sum(x["uncovered"] for x in ss)}</td><td>{sum(x["windows"] for x in ss)}</td><td>{max(x["max_deficit_kw"] for x in ss):.3f}</td></tr>'
    body+='</table><p>No elegir ganador por kWh solamente. Revisar cobertura, excesos, datos desconocidos y servicio. Las semillas sinteticas se derivan de una misma referencia. El banco no valida fases ni protecciones fisicas.</p><p>Detalle reproducible: comparacion.csv, analisis.json, config.json y carpetas de cada caso.</p>'
    save_page(folder,'Comparacion de capacidades, semillas y periodos',body)

def summarize_live(folder):
    summary=load(folder/'resumen.json');cfg=load(folder/'config.json');counts=Counter();max_cycle=0.;violations=0;overruns=0;confirmed=[];responses=Counter();sessions={};transitions=[];previous_capacity=None
    with (folder/'ciclos.ndjson').open(encoding='utf-8') as f:
        for line in f:
            s=json.loads(line);counts[s['status']]+=1;max_cycle=max(max_cycle,s['cycle_wall_s']);overruns+=s['cycle_wall_s']>10
            if previous_capacity is not None and previous_capacity!=s['capacity_kw']:
                transitions.append({k:s.get(k) for k in ('cycle','elapsed_wall_s','capacity_kw','estimated_total_before_command_kw','measured_total_kw','estimated_excess_before_command_kw','excess_kw')})
            previous_capacity=s['capacity_kw']
            violations+=sum(s['targets_kw'].values())>s['budget_kw']+1e-6
            for box,m in s.get('measurements',{}).items():
                key=str(m['transaction_id'])
                sessions[key]=dict(box=box,id_tag=m.get('id_tag'),last_meter_timestamp=m.get('timestamp_utc'),
                    last_observed_session_kwh=m.get('session_energy_kwh'),last_soc_percent=m.get('soc_percent'))
    with (folder/'operaciones.ndjson').open(encoding='utf-8') as f:
        for line in f:
            s=json.loads(line);responses[s.get('event','unknown')]+=1
    with (folder/'eventos.ndjson').open(encoding='utf-8') as f:
        for line in f:
            s=json.loads(line)
            if s['event']=='confirmado':confirmed.append(s)
    audit=dict(summary=summary,statuses=dict(counts),max_cycle_s=max_cycle,cycles_over_10s=overruns,budget_violations=violations,operations=dict(responses),confirmed_events=confirmed,last_observed_sessions=sessions,capacity_transitions=transitions)
    write_json(folder/'auditoria.json',audit)
    body='<p>Ensayo con SteVe y EVSE simulados. Base sintetica, reloj normal y eventos de laboratorio. No es validacion de vehiculos fisicos.</p>'
    body+=f'<p>Finalizacion declarada por ejecutor: <strong>{summary["completed"]}</strong>. Ciclos: {summary["cycles"]}. Duracion registrada: {summary["elapsed_s"]/60:.1f} minutos. Fallos: {summary["fault_cycles"]}. Maximo ciclo: {max_cycle:.3f} s. Ciclos superiores a 10 s: {overruns}. Violaciones de presupuesto: {violations}.</p>'
    body+='<p>Error de ejecucion: '+html.escape(str(summary.get('execution_error')))+'</p><h2>Entradas y salidas confirmadas</h2><table><tr><th>Equipo</th><th>Evento</th><th>Minuto previsto</th><th>Minuto confirmado</th></tr>'
    for e in confirmed:body+=f'<tr><td>{e["box"]}</td><td>{e["action"]}</td><td>{e["planned_minute"]}</td><td>{e["confirmed_elapsed_s"]/60:.2f}</td></tr>'
    body+='</table><p>Los reingresos mantienen el SOC del mismo vehiculo. El limite de la instalacion cambia a los minutos 40 y 80: es demostracion funcional, no comparacion controlada de rendimiento entre tramos.</p>'
    body+='<h2>Cambios de consigna de capacidad</h2><p>Una bajada abrupta del limite experimental puede dejar el total anterior por encima del NUEVO limite durante la respuesta. No atribuir ese transitorio automaticamente a una subida de demanda ni a una desconexion.</p><pre>'+html.escape(json.dumps(transitions,indent=2))+'</pre>'
    body+='<h2>Ultima medicion observada por transaccion</h2><p>No es necesariamente meterStop: puede faltar la energia de los segundos entre la ultima lectura del controlador y la salida. Consultar el cierre de la transaccion en SteVe para su contador final.</p><table><tr><th>Transaccion / equipo</th><th>kWh observados</th><th>SOC observado</th></tr>'
    for key,m in sessions.items():body+=f'<tr><td>{html.escape(key)} / {html.escape(m["box"])}</td><td>{m["last_observed_session_kwh"]}</td><td>{m["last_soc_percent"]}</td></tr>'
    body+='</table>'
    body+='<p>Estados: '+html.escape(json.dumps(dict(counts)))+'</p><p>Registro de operaciones: '+html.escape(json.dumps(dict(responses)))+'</p>'
    body+=f'<p>Cero al cierre confirmado: {summary["end_zero_confirmed"]}. Transacciones propias cerradas: {summary["sessions_ended"]}.</p><p><a href="graficos.html">Abrir graficos completos</a></p>'
    save_page(folder,'Auditoria del ensayo SteVe escalonado',body)

def main():
    p=argparse.ArgumentParser();p.add_argument('--watch',action='store_true');args=p.parse_args()
    live=Path(load(ROOT/'registros/ensayo_escalonado_actual.json')['folder'])
    sweep=Path(load(ROOT/'registros/barrido_actual.json')['folder'])
    done=set();deadline=time.monotonic()+3*3600
    while True:
        for name,folder,marker,fn in [('barrido',sweep,'finalizado.json',summarize_sweep),('steve',live,'resumen.json',summarize_live)]:
            if name not in done and (folder/marker).exists():
                fn(folder);done.add(name);print('INFORME',folder/'informe.html',flush=True)
        if len(done)==2 or not args.watch:break
        if time.monotonic()>deadline:raise TimeoutError('Analisis pendiente: no finalizaron ambos ensayos en tres horas')
        time.sleep(15)

if __name__=='__main__':main()
