"""Exporta solo la reserva y una cronología de órdenes basada en registros del ensayo."""
import argparse
import csv
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def rows(path):
    with path.open(encoding='utf8') as f:
        for line in f:
            yield json.loads(line)


def stamp(s):
    return datetime.fromisoformat(s).timestamp()


def write_csv(path, data, fields):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fields, delimiter=';')
        w.writeheader()
        w.writerows(data)


def reserve_graph(folder):
    day_values = defaultdict(list)
    # [segundo UTC, kW] conserva huecos y la resolución original.
    for r in rows(folder/'ciclos.ndjson'):
        date = datetime.fromisoformat(r['source_timestamp_utc'])
        value = r.get('reserve_kw')
        day_values[date.date().isoformat()].append([date.hour*3600+date.minute*60+date.second, value])
    template = """<!doctype html><html lang="es"><meta charset="utf-8"><title>Reserva aplicada</title>
<style>body{background:#101d2e;color:#eff6ff;max-width:1160px;margin:4vh auto;padding:16px;font:16px system-ui}select{padding:6px}svg{width:100%}text{fill:#cadbea;font:13px system-ui}line{stroke:#405169}path{fill:none;stroke:#ffc761;stroke-width:2}</style>
<h1>Reserva adaptativa aplicada · kW</h1><label>Día UTC <select id="dia"></select></label><p id="stats"></p>
<svg id="chart" viewBox="0 0 1080 340" aria-label="Reserva por instante"></svg>
<script>const days=DAYDATA,sel=document.querySelector('#dia'),svg=document.querySelector('#chart');
for(const d of Object.keys(days))sel.add(new Option(d,d));
function draw(){const a=days[sel.value],v=a.map(x=>x[1]).filter(Number.isFinite);
const max=Math.max(1,...v)*1.05,min=v.length?Math.min(...v):null;
const t0=a[0][0],t1=Math.max(t0+10,a[a.length-1][0]);let seg='',prev=null,grid='';
for(let i=0;i<=5;i++){const y=285-48*i;grid+='<line x1="62" x2="1036" y1="'+y+'" y2="'+y+'"/><text x="4" y="'+y+'">'+(max*i/5).toFixed(2)+'</text>';
const t=Math.round(t0+(t1-t0)*i/5);grid+='<text x="'+(62+974*i/5)+'" text-anchor="middle" y="316">'+new Date(t*1000).toISOString().slice(11,19)+'</text>';}
for(const [t,p] of a){if(!Number.isFinite(p)){prev=null;continue;}seg+=(prev===null||t-prev>10?' M':' L')+(62+974*(t-t0)/(t1-t0)).toFixed(2)+' '+(285-240*p/max).toFixed(2);prev=t;}
svg.innerHTML=grid+'<path d="'+seg+'"/>';document.querySelector('#stats').textContent=v.length+' valores · '+(a.length-v.length)+' sin reserva · mínimo '+(min?.toFixed(2)??'—')+' kW · máximo '+(v.length?Math.max(...v).toFixed(2):'—')+' kW';}
sel.onchange=draw;draw();</script></html>"""
    (folder/'reserva_por_dia.html').write_text(template.replace('DAYDATA',json.dumps(day_values,separators=(',',':'))), encoding='utf8')


def audit_orders(folder):
    cycles=list(rows(folder/'ciclos.ndjson'))
    decisions=[(stamp(c['allocation_wall_utc']),c['cycle']) for c in cycles if c.get('allocation_wall_utc')]
    events=list(rows(folder/'operaciones.ndjson'))
    orders={}
    for e in events:
        if e.get('sent_at') and e.get('box'):
            key=(e['box'],e['sent_at'])
            if e['event']=='solicitud':
                orders[key]={'equipo':key[0],'sesion':e['transaction_id'],'fase':e['phase'],
                             'limite_kw':e['target_kw'],'envio_utc':key[1]}
            elif key in orders:
                o=orders[key]
                if e['event']=='respuesta':
                    o.update(aceptacion_utc=e['wall_utc'],aceptacion_s=round(e['request_elapsed_s'],3))
                if e['event']=='evidencia_perfil':
                    if e['consecutive']==1 and 'primera_muestra_utc' not in o:
                        o['primera_muestra_utc']=e['sample_utc']
                        o['primera_s']=round(e['sample_delay_s'],3)
                    if e['consecutive']==4:
                        a,b=stamp(key[1]),stamp(e['wall_utc'])
                        o.update(cuarta_muestra_utc=e['sample_utc'],cuarta_kw=e['measured_kw'],
                                 cuarta_s=round(e['sample_delay_s'],3),observada_utc=e['wall_utc'],
                                 observada_s=round(e['observed_delay_s'],3),
                                 ciclos_intermedios=','.join(str(i) for t,i in decisions if a<t<b))
    for o in orders.values():
        if o['fase'] in ('seguridad','cierre'):
            continue
        prior = [(t,i) for t,i in decisions if t <= stamp(o['envio_utc'])]
        if prior:
            when,cycle=prior[-1]
            o.update(ciclo_decision=cycle,decision_utc=cycles[cycle-1]['allocation_wall_utc'])
    fields=['equipo','sesion','fase','limite_kw','ciclo_decision','decision_utc','envio_utc','aceptacion_utc','aceptacion_s','primera_muestra_utc','primera_s','cuarta_muestra_utc','cuarta_kw','cuarta_s','observada_utc','observada_s','ciclos_intermedios']
    write_csv(folder/'tiempos_ordenes.csv',orders.values(),fields)
    fields=['cycle','source_timestamp_utc','wall_utc','allocation_wall_utc','base_kw','reserve_kw','budget_kw','assigned_total_kw','status','cycle_wall_s']
    write_csv(folder/'tiempos_ciclos.csv',({k:c.get(k) for k in fields} for c in cycles),fields)
    return list(orders.values())


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    folder=parser.parse_args().folder
    reserve_graph(folder)
    if (folder/'operaciones.ndjson').exists():
        audit_orders(folder)
