"""Ejemplo analitico reproducible; no calibra ni modifica el historico MFRED."""
import csv
import json
from datetime import datetime, timezone
from datos_control import ROOT, write_json
from referencia import ReferenciaHistorica
from reserva_adaptativa import ReservaAdaptativa


def scenario():
    # Cada nodo esta separado 15 minutos; el motor interpola igual que en produccion.
    # Referencia construida ANTES de observar la base; coincidencia deliberada del ensayo.
    model=dict(first_timestamp=0,last_timestamp=9000,horizon_s=40,interval_s=10,
        profile_interval_s=900,timezone='UTC',profile=[5,5,5,5,5,35,35,35,35,35,35],
        error_rise={},global_error_rise=.2,
        method='Referencia artificial de laboratorio. No estimada desde MFRED.')
    offset=1893456000  # 2030-01-01 UTC; reloj virtual, no fecha real del equipo.
    return ReferenciaHistorica(model,offset)


def evaluate():
    reference=scenario()
    reserve=ReservaAdaptativa(reference,recent_s=1800,minimum_kw=1,uncertainty_kw=.5)
    records=[]
    for elapsed in range(0,7201,10):
        t=reference.offset+elapsed
        base=reference.expected(t)
        row=reserve.update(t,base)
        c=[row['minimum_kw'],row['recent_rise_kw'],row['expected_rise_kw']+max(row['historical_error_rise_kw'],row['recent_error_rise_kw'])]
        winners=[i+1 for i,v in enumerate(c) if abs(v-max(c))<1e-8]
        row.update(elapsed_s=elapsed,source_timestamp_utc=datetime.fromtimestamp(t,timezone.utc).isoformat(),
            candidate_1_kw=c[0],candidate_2_kw=c[1],candidate_3_kw=c[2],winners=winners,
            formula_check_kw=max(c)+.5)
        records.append(row)
    return reference,records


def main():
    reference,records=evaluate()
    for candidate in (1,2,3):
        if not any(r['winners']==[candidate] for r in records):
            raise AssertionError('No se observo un ganador exclusivo: '+str(candidate))
    if any(abs(r['reserve_kw']-r['formula_check_kw'])>1e-9 for r in records):
        raise AssertionError('La formula no coincide')
    out=ROOT/'resultados_integracion'/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_criterios_reserva')
    out.mkdir(parents=True)
    write_json(out/'referencia_laboratorio.json',reference.model)
    write_json(out/'auditoria_reserva.json',records)
    with (out/'auditoria_reserva.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(records[0]),delimiter=';');writer.writeheader();writer.writerows(records)
    counts={str(i):sum(r['winners']==[i] for r in records) for i in (1,2,3)}
    write_json(out/'resumen.json',dict(samples=len(records),exclusive_winners=counts,formula_verified=True,
        scope='Ensayo analitico de la formula, sin OCPP ni latencias ni politicas de continuidad. No demuestra cobertura universal.'))
    payload=json.dumps(records).replace('<','\\u003c')
    html='''<!doctype html><meta charset="utf-8"><title>Tres criterios de reserva</title>
<style>body{background:#101e2c;color:#edf3fa;font:17px system-ui;margin:35px auto;max-width:1200px}svg{width:100%;background:#152638;border-radius:12px}text{fill:#d5e1ed;font:14px system-ui}section{margin:28px 0}input{width:85%}strong{color:#61daca}</style>
<h1>Cómo se selecciona la reserva</h1><p>Laboratorio virtual de dos horas. Referencia artificial con nodos cada 15 minutos; base cada 10 segundos, horizonte de 40 segundos y memoria de 30 minutos. No modifica MFRED ni se conecta a SteVe.</p>
<section><h2>Consumo base y referencia · kW</h2><p>Coinciden deliberadamente: 5 kW hasta el minuto 60, subida lineal a 35 kW hasta el minuto 75 y después estabilidad. La coincidencia elimina el residual y permite aislar el efecto de las subidas previstas y recientes.</p><svg id="base" viewBox="0 0 1100 300"></svg></section>
<section><h2>Tres candidatos y reserva nominal · kW</h2><p>Verde: mínimo. Amarillo: subida reciente. Violeta: prevista + residual. Blanco discontinuo: reserva nominal, incluido el extra de 0,5 kW.</p><svg id="criteria" viewBox="0 0 1100 300"></svg></section>
<label>Instante <input id="cursor" type="range" min="0" max="720" value="0"></label><p id="detail"></p>
<p>Al empezar domina el mínimo. Al acercarse la subida domina el tercer criterio porque la curva aumenta dentro de los próximos 40 s. Tras terminar la rampa, la subida prevista cae a cero, pero la memoria conserva subidas de 1,333 kW: domina el reciente. Cuando esas ventanas salen de la memoria, vuelve a dominar el mínimo.</p>
<p>Si añadimos un salto inesperado con referencia plana, puede subir tanto el candidato reciente como el residual y producirse un empate. No deben forzarse ganadores ni confundir elegir el máximo con demostrar seguridad eléctrica.</p>
<script>const rows=DATA;const ns='http://www.w3.org/2000/svg';function plot(id,series){const svg=document.getElementById(id),max=Math.max(...rows.flatMap(r=>series.map(s=>r[s[0]])))*1.1;function add(tag,a,txt){const n=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(a))n.setAttribute(k,v);if(txt)n.textContent=txt;svg.append(n)}for(let i=0;i<5;i++){let y=250-i*55;add('line',{x1:60,x2:1070,y1:y,y2:y,stroke:'#30485e'});add('text',{x:5,y:y+5},(max*i/4).toFixed(2))}for(const[key,color,dash]of series){let d=rows.map((r,i)=>(i?'L':'M')+(60+r.elapsed_s/7200*1010)+','+(250-r[key]/max*220)).join(' ');add('path',{d,fill:'none',stroke:color,'stroke-width':2,'stroke-dasharray':dash||''})}for(let i=0;i<=120;i+=15)add('text',{x:60+i/120*1010,y:280,'text-anchor':'middle'},i+' min')}plot('base',[['base_kw','#61daca'],['reference_base_kw','#b29af7','5 5']]);plot('criteria',[['candidate_1_kw','#61daca'],['candidate_2_kw','#ffc35a'],['candidate_3_kw','#b29af7'],['reserve_kw','#ffffff','5 5']]);function show(){const r=rows[+document.getElementById('cursor').value];document.getElementById('detail').textContent='Minuto '+(r.elapsed_s/60).toFixed(2)+' | Candidatos: '+[r.candidate_1_kw,r.candidate_2_kw,r.candidate_3_kw].map(v=>v.toFixed(3)).join(' / ')+' kW | Ganador(es): '+r.winners.join(', ')+' | Reserva: '+r.reserve_kw.toFixed(3)+' kW';}document.getElementById('cursor').oninput=show;show();</script>'''.replace('DATA',payload)
    (out/'graficos_criterios.html').write_text(html,encoding='utf-8')
    print(json.dumps(dict(folder=str(out),exclusive_winners=counts)))


if __name__=='__main__':main()
