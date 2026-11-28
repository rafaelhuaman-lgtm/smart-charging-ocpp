"""Informe reproducible de FIFO, ponderado y propuesta combinada (reloj virtual)."""
from __future__ import annotations
import argparse
import csv
import html
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median
from urllib.parse import quote

LABELS = {'fifo_puro': 'FIFO', 'ponderado_puro': 'Reparto ponderado', 'inteligente': 'Propuesta combinada'}


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def stamp(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def percentile(values, q):
    if not values:
        return None
    a = sorted(values)
    pos = (len(a)-1)*q
    lo = int(pos)
    return a[lo] + (a[min(lo+1, len(a)-1)]-a[lo])*(pos-lo)


def metric_sessions(sessions):
    admitted = [s for s in sessions if s.get('admitted')]
    eligible = [s for s in admitted if not s.get('carry_in') and not s.get('censored_end')
                and (s.get('user_required_energy_kwh') or 0) > 0]
    fulfilled = [s for s in eligible if (s.get('user_need_pending_kwh') or 0) <= 1e-6]
    zero = [s['zero_pending_s']/60 for s in eligible if s.get('zero_pending_s') is not None]
    wait = [(stamp(s['first_power_at'])-s['arrival'])/60 for s in eligible if s.get('first_power_at') is not None]
    need_time = [(stamp(s['need_met_at'])-s['arrival'])/60 for s in eligible if s.get('need_met_at') is not None]
    return dict(evaluated=len(eligible), fulfilled=len(fulfilled),
                fulfillment_pct=100*len(fulfilled)/len(eligible) if eligible else None,
                deficit_kwh=sum(s.get('user_need_pending_kwh', 0) for s in eligible),
                zero_pending_mean_min=mean(zero) if len(zero)==len(eligible) and zero else None,
                first_power_median_min=median(wait) if wait else None,
                first_power_p95_min=percentile(wait, .95),
                never_power=sum(s.get('first_power_at') is None for s in eligible),
                need_time_median_min=median(need_time) if need_time else None,
                delivered_month_kwh=sum(s.get('month_energy', 0) for s in admitted),
                admitted=len(admitted), carry_in=sum(bool(s.get('carry_in')) for s in admitted),
                carry_out=sum(bool(s.get('censored_end')) for s in admitted),
                rejected=len(sessions)-len(admitted))


def write_csv(path, rows, fields=None):
    fields = fields or list(rows[0]) if rows else fields or []
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w=csv.DictWriter(f, fieldnames=fields, delimiter=';')
        w.writeheader()
        for row in rows:
            w.writerow({k: (format(v,'.8f').rstrip('0').rstrip('.').replace('.',',') if isinstance(v,float) else v) for k,v in row.items()})


def compact_day(path):
    rows=[]
    with path.open(encoding='utf-8') as f:
        for line in f:
            r=json.loads(line)
            rows.append([r['source_timestamp_utc'], r.get('targets_kw', {}),
                         {k:v.get('transaction_id') for k,v in r.get('measurements', {}).items()}])
    return rows


def representative(sessions, days):
    """Choose greatest concurrent occupancy, using arrivals only (not favorable outcomes)."""
    events=[]
    for s in sessions:
        if s.get('admitted'):
            events.extend([(s['arrival'],1),(s['departure'],-1)])
    active=0; best=(-1, None)
    for t,delta in sorted(events):
        active+=delta
        day=datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%d')
        if day in days and active>best[0]:
            best=(active,t)
    if best[1] is None:
        return days[0], 'all'
    d=datetime.fromtimestamp(best[1],timezone.utc)
    return d.strftime('%Y-%m-%d'), str((d.hour//2)*2)


def build_report(run_paths: list[Path], output: Path) -> Path:
    output=Path(output)
    output.mkdir(parents=True,exist_ok=True)
    runs=[]; combined=[]; day_sets=[]; eligible_sets=[]
    for p in run_paths:
        p=Path(p)
        cfg=read(p/'config.json'); summary=read(p/'resumen.json'); sessions=read(p/'sesiones.json')
        algorithm=cfg['algorithm']
        if summary.get('execution_error'):
            raise ValueError('Ensayo fallido: '+p.name)
        data=dict(run=p.name, method=algorithm, label=LABELS.get(algorithm,algorithm),
                  metrics=metric_sessions(sessions), cycles=summary.get('cycles'),
                  violations=summary.get('allocation_violations'), capacity=cfg.get('capacity'),
                  energy_model=cfg.get('energy_model'), summary=summary)
        configs={c['id']:c for c in cfg.get('evse_configuration',[])}
        impossible=0
        for session in sessions:
            if not session.get('admitted') or session.get('carry_in') or session.get('censored_end'):
                continue
            required=session.get('user_required_energy_kwh')
            c=configs.get(session.get('box'))
            if required and c:
                maximum=min(c['potencia_max_kw'],c.get('modelo_ev',{}).get('max_kw',c['potencia_max_kw']))
                impossible += required > maximum*(session['departure']-session['arrival'])/3600+1e-9
        data['metrics']['infeasible_need_sessions']=impossible
        runs.append(data)
        day_sets.append({x.stem.removeprefix('instalacion_') for x in p.glob('instalacion_*.ndjson')})
        eligible_sets.append({str(s['source_session']) for s in sessions if s.get('admitted') and not s.get('carry_in') and not s.get('censored_end') and (s.get('user_required_energy_kwh') or 0)>0})
        for s in sessions:
            combined.append(dict(method=algorithm, source_session=s['source_session'], id_tag=s['id_tag'],
                evse=s.get('box'), arrival_utc=datetime.fromtimestamp(s['arrival'],timezone.utc).isoformat(),
                departure_utc=datetime.fromtimestamp(s['departure'],timezone.utc).isoformat(),
                admitted=s.get('admitted'), carry_in=s.get('carry_in'), carry_out=s.get('censored_end'),
                required_kwh=s.get('user_required_energy_kwh'), delivered_kwh=s.get('energy'),
                delivered_month_kwh=s.get('month_energy'), deficit_kwh=s.get('user_need_pending_kwh'),
                first_power_utc=datetime.fromtimestamp(stamp(s['first_power_at']),timezone.utc).isoformat() if s.get('first_power_at') is not None else None,
                need_met_utc=datetime.fromtimestamp(stamp(s['need_met_at']),timezone.utc).isoformat() if s.get('need_met_at') is not None else None,
                zero_pending_min=s.get('zero_pending_s',0)/60 if s.get('zero_pending_s') is not None else None))
    if len(runs)!=3 or len({r['method'] for r in runs})!=3:
        raise ValueError('Se requieren los tres métodos diferentes')
    if not all(s==eligible_sets[0] for s in eligible_sets):
        raise ValueError('Los métodos no evalúan las mismas sesiones completas')
    days=sorted(set.intersection(*day_sets))
    if not days:
        raise ValueError('Sin días comunes')
    selected, window=representative(read(Path(run_paths[0])/'sesiones.json'),days)
    embedded={str(Path(p).name):compact_day(Path(p)/('instalacion_'+selected+'.ndjson')) for p in run_paths}
    summary_rows=[dict(method=r['method'],label=r['label'],cycles=r['cycles'],allocation_violations=r['violations'],**r['metrics']) for r in runs]
    write_csv(output/'resumen_comparacion.csv',summary_rows)
    write_csv(output/'sesiones_comparacion.csv',combined)
    payload=dict(runs=runs,days=days,selected=selected,window=window,embedded=embedded,
                 session_ids=sorted(eligible_sets[0]),
                 csv_summary=(output/'resumen_comparacion.csv').read_text(encoding='utf-8-sig'),
                 csv_sessions=(output/'sesiones_comparacion.csv').read_text(encoding='utf-8-sig'))
    (output/'resumen_comparacion.json').write_text(json.dumps(summary_rows,ensure_ascii=False,indent=2),encoding='utf-8')
    body=TEMPLATE.replace('__DATA__',json.dumps(payload,ensure_ascii=False,allow_nan=False).replace('</','<\\/'))
    target=output/'comparacion.html';target.write_text(body,encoding='utf-8')
    return target


TEMPLATE=r'''<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Comparación mensual · Estrategias de reparto</title>
<style>
:root{color-scheme:dark;font-family:Arial,sans-serif;background:#0b1421;color:#e8f0fb}body{max-width:1420px;margin:auto;padding:34px 26px}h1{font-size:32px;margin:0 0 12px}h2{font-size:21px;margin:0 0 16px}h3{font-size:18px}.intro{color:#b1c3dc;line-height:1.65;max-width:1120px}section,.card{border:1px solid #30425b;background:#122034;border-radius:14px;padding:24px;margin:22px 0}.tag{color:#6ce4d7;font-size:12px;letter-spacing:1.8px;font-weight:bold}.cards{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}.cards .card{margin:0}.metric{font-size:31px;font-weight:bold}.muted,small{color:#b1c3dc;line-height:1.6}.tools{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:18px 0}select,button,a.btn{border:1px solid #536984;background:#1b3049;color:#e8f0fb;padding:10px 14px;border-radius:7px;font:inherit;cursor:pointer;text-decoration:none}button:hover,a.btn:hover{background:#294464}a{color:#7ee6db}table{width:100%;border-collapse:collapse;font-size:14px}th,td{padding:14px 12px;border-bottom:1px solid #30425b;text-align:right}th:first-child,td:first-child{text-align:left}th{color:#d5e6fb}svg{display:block;width:100%;height:auto}svg text{fill:#bfd0e6;font:14px Arial}.legend{display:flex;gap:24px;flex-wrap:wrap;font-size:14px;margin:8px 0}.legend span:before{content:'';display:inline-block;width:23px;height:3px;background:var(--c);vertical-align:middle;margin-right:7px}.rule{padding:14px 16px;border-left:3px solid #60d6ca;background:#182b3d;line-height:1.65}.charts .chart{margin:20px 0 30px}.charthead{display:flex;justify-content:space-between;align-items:center;gap:10px}.charthead .tools{margin:0}.charthead button{font-size:12px;padding:8px 10px}.warn{color:#ffd387}#loading{min-height:24px}.scroll{overflow:auto}@media(max-width:850px){.cards{grid-template-columns:1fr}body{padding:20px 12px}.charthead{display:block}}@media print{button,.tools{display:none}body{color:#000;background:white}section,.card{break-inside:avoid;background:white;color:#111}svg text{fill:#222}}
</style>
<div class="tag">ENSAYO MENSUAL · RELOJ VIRTUAL · SIN OCPP</div>
<h1>¿Qué aporta la estrategia combinada?</h1>
<p class="intro">Tres ejecuciones del mismo calendario: FIFO, reparto ponderado y mínimos + atención de necesidades por llegada + ponderación. La energía requerida es una referencia común de evaluación; únicamente la propuesta combinada la utiliza para decidir las prioridades.</p>
<div class="tools"><button id="summaryCsv">Descargar indicadores · CSV</button><button id="sessionsCsv">Descargar sesiones · CSV</button><a class="btn" href="/">Abrir panel individual</a></div>
<div class="cards" id="cards"></div>
<section><h2>Resultados del mes</h2><div class="scroll"><table id="metrics"></table></div></section>
<section><h2>Indicadores para la presentación</h2><div id="bars"></div></section>
<section class="charts"><h2>Comparación del reparto en un mismo intervalo</h2><p class="muted">Las cuatro curvas muestran potencia asignada. Colores, eje temporal y escala de potencia idénticos entre métodos. Valores originales cada 10 s, sin promedios visuales. Los huecos no se convierten en ceros.</p><div class="tools"><label>Día del escenario (UTC) <select id="day"></select></label><label>Intervalo <select id="window"><option value="all">Día completo</option></select></label></div><p id="selectionReason" class="muted"></p><p id="loading" class="muted"></p><div id="curves"></div></section>

<script>const DATA=__DATA__;
const $=id=>document.getElementById(id), fmt=(x,n=2)=>Number.isFinite(x)?x.toLocaleString('es-CL',{maximumFractionDigits:n,minimumFractionDigits:n}):'—', colors=['#54ded0','#ffcb70','#a79bff','#fb93ba'], methodColors=['#9baeff','#ffc674','#51d9c7'];
const el=(tag,parent,text,attrs={})=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;for(const[k,v]of Object.entries(attrs))e.setAttribute(k,v);parent.appendChild(e);return e;};
function download(name,text,mime='text/plain'){const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([text],{type:mime}));a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);}
$('summaryCsv').onclick=()=>download('resumen_comparacion.csv','\uFEFF'+DATA.csv_summary,'text/csv;charset=utf-8');$('sessionsCsv').onclick=()=>download('sesiones_comparacion.csv','\uFEFF'+DATA.csv_sessions,'text/csv;charset=utf-8');
const specs=[['Sesiones que cumplen / evaluadas','count',0],['Cumplimiento antes de salir (%)','fulfillment_pct',2],['Déficit energético al salir (kWh)','deficit_kwh',3],['Sesiones completas sin ninguna asignación positiva','never_power',0]];
const tr=el('tr',el('thead',$('metrics')));el('th',tr,'Indicador');for(const r of DATA.runs)el('th',tr,r.label);const tbody=el('tbody',$('metrics'));for(const[label,key,n]of specs){const row=el('tr',tbody);el('td',row,label);for(const r of DATA.runs)el('td',row,key==='count'?r.metrics.fulfilled+' / '+r.metrics.evaluated:fmt(r.metrics[key],n));}
for(const r of DATA.runs){const c=el('div',$('cards'),undefined,{class:'card'});el('h3',c,r.label);el('div',c,fmt(r.metrics.fulfillment_pct)+' %',{class:'metric'});el('p',c,r.metrics.fulfilled+' de '+r.metrics.evaluated+' sesiones completas cumplen su necesidad.',{class:'muted'});}
const NS='http://www.w3.org/2000/svg';function S(tag,p,attrs={},text){const e=document.createElementNS(NS,tag);for(const[k,v]of Object.entries(attrs))e.setAttribute(k,v);if(text!==undefined)e.textContent=text;p.appendChild(e);return e;}
function svg(parent,id,title,height=350){const e=S('svg',parent,{id,viewBox:'0 0 1150 '+height,role:'img','aria-label':title});S('rect',e,{width:1150,height,fill:'#122034'});return e;}
function exportButtons(parent,id,name){const wrap=el('div',parent,undefined,{class:'tools'});for(const kind of ['SVG','PNG']){el('button',wrap,'Guardar '+kind).onclick=()=>{const original=$(id),clone=original.cloneNode(true);clone.setAttribute('xmlns',NS);const style=S('style',clone,{},'text{fill:#bfd0e6;font:14px Arial}');const str=new XMLSerializer().serializeToString(clone);if(kind==='SVG'){download(name+'.svg',str,'image/svg+xml');return;}const img=new Image();const url=URL.createObjectURL(new Blob([str],{type:'image/svg+xml'}));img.onload=()=>{const box=original.viewBox.baseVal,c=document.createElement('canvas');c.width=box.width*2;c.height=box.height*2;c.getContext('2d').drawImage(img,0,0,c.width,c.height);c.toBlob(b=>{const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=name+'.png';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);});URL.revokeObjectURL(url);};img.src=url;};}}
for(const[key,title,unit]of [['fulfillment_pct','Cumplimiento de necesidades','%'],['deficit_kwh','Déficit energético al salir','kWh']]){const box=el('div',$('bars'),undefined,{class:'chart'}),head=el('div',box,undefined,{class:'charthead'});el('h3',head,title);const id='bar_'+key;exportButtons(head,id,key);const v=svg(box,id,title,235),max=key==='fulfillment_pct'?100:Math.max(1,...DATA.runs.map(r=>r.metrics[key]||0));DATA.runs.forEach((r,i)=>{const y=32+i*65,value=r.metrics[key];S('text',v,{x:245,y:y+23,'text-anchor':'end'},r.label);if(Number.isFinite(value))S('rect',v,{x:270,y,width:value/max*700,height:34,rx:5,fill:methodColors[i]});S('text',v,{x:280+(value||0)/max*700,y:y+23},fmt(value)+' '+unit);});}
for(const d of DATA.days)el('option',$('day'),d,{value:d});for(let h=0;h<24;h+=2)el('option',$('window'),String(h).padStart(2,'0')+':00–'+String(h+2).padStart(2,'0')+':00',{value:h});$('day').value=DATA.selected;$('window').value=DATA.window;
$('selectionReason').textContent='Intervalo inicial seleccionado por máxima ocupación simultánea del calendario, sin utilizar los resultados para favorecer un método. Puede cambiar el día y la hora.';
let cache={},serial=0;
async function getDay(run,day){const key=run+'|'+day;if(cache[key])return cache[key];if(location.protocol!=='file:'){const r=await fetch('/api/installation-day?run='+encodeURIComponent(run)+'&date='+day);if(!r.ok)throw Error('No se pudo recuperar '+run);cache[key]=(await r.json()).map(r=>[r.source_timestamp_utc,r.targets_kw||{},Object.fromEntries(Object.entries(r.measurements||{}).map(([k,v])=>[k,v.transaction_id]))]);}else if(day===DATA.selected)cache[key]=DATA.embedded[run];else throw Error('Para otros días abra el informe en el panel local. El archivo conserva el día inicial completo.');return cache[key];}
async function render(){const seq=++serial,day=$('day').value,w=$('window').value;$('loading').textContent='Cargando las muestras originales…';try{const data=await Promise.all(DATA.runs.map(r=>getDay(r.run,day)));if(seq!==serial)return;const day0=Date.parse(day+'T00:00:00Z'),a=day0+(w==='all'?0:Number(w)*3600000),z=a+(w==='all'?86400000:7200000);const rows=data.map(rs=>rs.filter(r=>Date.parse(r[0])>=a&&Date.parse(r[0])<z));const keys=[...new Set(rows.flatMap(rs=>rs.flatMap(r=>Object.keys(r[1]))))].sort();const high=Math.max(1,...rows.map(rs=>rs.reduce((m,r)=>Math.max(m,...Object.values(r[1]).filter(Number.isFinite)),0)))*1.08;$('curves').replaceChildren();DATA.runs.forEach((run,i)=>{const box=el('div',$('curves'),undefined,{class:'chart'}),head=el('div',box,undefined,{class:'charthead'});el('h3',head,run.label);const id='curve_'+i;exportButtons(head,id,run.method+'_'+day+'_'+w);const v=svg(box,id,run.label+' · potencia asignada',370);S('text',v,{x:80,y:24},run.label+' · '+day+' · UTC · potencia asignada (kW)');const x=t=>80+(t-a)/(z-a)*1010,y=value=>310-value/high*245;for(let n=0;n<5;n++){const val=high*n/4;S('line',v,{x1:80,x2:1090,y1:y(val),y2:y(val),stroke:'#30425b'});S('text',v,{x:66,y:y(val)+5,'text-anchor':'end'},fmt(val,1));}for(let n=0;n<=6;n++){const t=a+(z-a)*n/6;S('text',v,{x:x(t),y:340,'text-anchor':n===0?'start':n===6?'end':'middle'},t===day0+86400000?'24:00':new Date(t).toISOString().slice(11,16));}keys.forEach((key,k)=>{let path='',last=null,tx;for(const row of rows[i]){const t=Date.parse(row[0]),value=row[1][key],nextTx=row[2]?.[key];if(!Number.isFinite(value)){last=null;continue;}if(last===null||t-last>30000||nextTx!==tx)path+='M'+x(t)+','+y(value)+' ';else path+='H'+x(t)+' V'+y(value)+' ';last=t;tx=nextTx;}const p=S('path',v,{d:path,fill:'none',stroke:colors[k%colors.length],'stroke-width':2,'vector-effect':'non-scaling-stroke'});S('title',p,{},key);});if(!rows[i].length)S('text',v,{x:575,y:180,'text-anchor':'middle'},'Sin muestras en este intervalo');const legend=el('div',box,undefined,{class:'legend'});keys.forEach((k,n)=>el('span',legend,k,{style:'--c:'+colors[n%colors.length]}));});$('loading').textContent=rows.map((r,i)=>DATA.runs[i].label+': '+r.length+' muestras').join(' · ');}catch(e){$('loading').textContent=e.message;$('loading').className='warn';}}
$('day').onchange=render;$('window').onchange=render;render();
</script></html>'''

if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('runs',nargs=3,type=Path)
    p.add_argument('--output',required=True,type=Path)
    a=p.parse_args()
    print(build_report(a.runs,a.output))
