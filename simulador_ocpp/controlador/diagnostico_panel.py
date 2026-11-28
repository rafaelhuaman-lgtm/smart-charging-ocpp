"""Consulta acotada de tiempos y reserva. No envia instrucciones a los equipos."""
import json
from datetime import datetime, timezone

def tail_rows(path, limit=2000, max_bytes=4*1024*1024):
    if not path.exists():return []
    with path.open('rb') as f:
        f.seek(0,2);offset=max(0,f.tell()-max_bytes);f.seek(offset)
        if offset:f.readline()
        lines=f.read().splitlines()
    result=[]
    for line in lines[-limit:]:
        try:result.append(json.loads(line))
        except (ValueError,UnicodeDecodeError):continue
    return result

def seconds(value):
    return datetime.fromisoformat(value.replace('Z','+00:00')).timestamp() if value else None

def diagnostics(folder):
    cycles=tail_rows(folder/'ciclos.ndjson',120)
    operations=tail_rows(folder/'operaciones.ndjson')
    reserve=tail_rows(folder/'reserva_muestras.ndjson',180) or cycles
    view=json.loads((folder/'vista.json').read_text(encoding='utf-8'))
    orders={}
    for op in operations:
        if not op.get('sent_at'):continue
        key=(op.get('box'),op['sent_at'])
        item=orders.setdefault(key,dict(box=op.get('box'),sent_at=op['sent_at'],
            target_kw=op.get('target_kw'),phase=op.get('phase'),previous_bound_kw=op.get('previous_bound_kw'),count=0,status='Sin respuesta en ventana'))
        if op['event']=='respuesta':
            item.update(accept_s=op.get('request_elapsed_s'),status=op.get('status'),phase=op.get('phase'))
            item['preserves_evidence'] = op.get('confirmation_mode') == 'renewal_preserves_existing_evidence'
            if item['preserves_evidence']:
                item['status'] = 'Renovación aceptada; conserva evidencia'
        elif op['event']=='evidencia_perfil':
            if 'first_reading_utc' not in item:
                item.update(first_reading_utc=op.get('sample_utc'),first_reading_kw=op.get('measured_kw'))
            item.update(count=op['consecutive'],sample_delay_s=op['sample_delay_s'])
            if op['consecutive']==1:item['first_sample_s']=op['sample_delay_s']
            if op['consecutive']==4:item['fourth_sample_s']=op['sample_delay_s']
        elif op['event']=='perfil_verificado':
            item.update(status='Comprobada',verified_at=op.get('wall_utc'),
                        observed_s=op.get('observed_elapsed_s',seconds(op['wall_utc'])-seconds(op['sent_at']) if op.get('wall_utc') else None))
        elif op['event']=='error_orden':item.update(status='Error',error=op.get('error'))
    ordered=sorted(orders.values(),key=lambda o:o['sent_at'])
    for i,item in enumerate(ordered):
        if item['status']=='Accepted' and any(x['box']==item['box'] and not x.get('preserves_evidence') for x in ordered[i+1:]):
            item['status']='Sustituida antes de comprobar'
    redistributions=[]
    for event in [o for o in operations if o['event']=='aceptacion_reducida'][-12:]:
        start=seconds(event.get('wall_utc'))
        if start is None:continue
        reduction=next((o for o in ordered if o['box']==event['box'] and seconds(o['sent_at'])>=start
                        and o.get('phase')=='reduce_permission' and o.get('target_kw',9999)<=event['cap_kw']+.002),None)
        verified=seconds(reduction.get('verified_at')) if reduction else None
        increase=next((o for o in ordered if verified is not None and o['box']!=event['box']
                       and seconds(o['sent_at'])>=verified and o.get('phase')=='increase_or_refresh'
                       and o.get('previous_bound_kw') is not None and (o.get('target_kw') or 0)>o['previous_bound_kw']+1e-8),None)
        redistributions.append(dict(box=event['box'],detected_at=event['wall_utc'],cap_kw=event['cap_kw'],
            reduction_s=seconds(reduction['sent_at'])-start if reduction else None,
            verified_s=verified-start if verified else None,
            next_other_order_s=seconds(increase['sent_at'])-start if increase else None))
    return dict(run=folder.name,running=view.get('running'),error=view.get('error'),
        server_utc=datetime.now(timezone.utc).isoformat(),cycles=cycles,reserves=reserve,
        orders=ordered[-32:],redistributions=redistributions,events=tail_rows(folder/'eventos.ndjson',20))
