"""Ensayo OCPP finito o continuo, con entradas programadas y cierre comprobado."""
import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/d) for d in ('controlador','simuladores')]
from datos_control import rows,iso,epoch,write_json,append_json,digest
from referencia import load_reference
from reserva_adaptativa import ReservaAdaptativa
from confirmacion_continua import BackendSteVeContinuo
from control_adaptativo import Controlador,print_state
from supervision_reserva import load_supervision_policy
from configuracion_evse import obtener_configuraciones_validacion
from steve_adapter import SteveAdapter,plain
from steve_api import SteveApiAdapter
from recepcion_medidor import ReplayMedidor
from escenario_continuo import ReferenciaRepetida, repetir_tramo, parse_duration
from resultados import RunResults,snapshot_inputs
from exportar_graficos import guardar_graficos
from plan_sesiones import validate_events, prepare_idle_vehicle, EventScheduler, check_idle_simulators
from asignacion_inteligente import load_users
from continuidad_ensayo import close_transactions, stop_after_faults

# Reingresos del mismo vehiculo: mantiene el SOC de su visita anterior.
EVENTS=[(0,'start','EVSE_01'),(5,'start','EVSE_02'),(12,'start','EVSE_03'),
 (20,'start','EVSE_04'),(35,'stop','EVSE_02'),(45,'start','EVSE_02'),
 (60,'stop','EVSE_01'),(70,'start','EVSE_01'),(85,'stop','EVSE_04'),
 (95,'start','EVSE_04'),(105,'stop','EVSE_03'),(115,'stop','EVSE_02'),
 (118,'stop','EVSE_01'),(119,'stop','EVSE_04')]
CAPACITIES=[(0,30),(40,20),(80,40)]

def capacity_at(seconds):
    return next(c for minute,c in reversed(CAPACITIES) if seconds>=minute*60)

def main():
    parser=argparse.ArgumentParser(description='Ensayo SteVe en tiempo real con entradas programadas')
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--simulacion', type=Path)
    parser.add_argument('--validar-plan', action='store_true', help='Validar calendario sin conectar ni enviar ordenes')
    args=parser.parse_args()
    plan=json.loads(args.plan.read_text(encoding='utf-8')) if args.plan else {}
    duration=parse_duration(plan.get('duration_s',7200))
    events=plan.get('events',EVENTS)
    capacities=plan.get('capacities',CAPACITIES)
    if duration is not None and not events:
        raise ValueError('Duracion: multiplo de 10 s entre 60 s y un dia; requiere eventos')
    if any(len(e) not in (3,5) or e[0]<0 or (duration is not None and e[0]*60>=duration) or e[1] not in ('start','stop') for e in events):
        raise ValueError('Eventos invalidos')
    if events != sorted(events,key=lambda e:e[0]) or not capacities or capacities[0][0]!=0:
        raise ValueError('Plan sin orden temporal o capacidad inicial')
    if any(c[1]<=0 for c in capacities):raise ValueError('Capacidad invalida')
    samples=None if duration is None else int(duration/10)
    ref,manifest=load_reference(ROOT/'datos/actual',40)
    configs=obtener_configuraciones_validacion(simulation_path=args.simulacion);byid={c['id']:c for c in configs}
    if any(e[2] not in byid for e in events):raise ValueError('Equipo desconocido en plan')
    users=load_users()
    validate_events(events,configs,users,duration)
    if args.validar_plan:
        print(json.dumps(dict(valid=True,duration_s=duration,starts=sum(e[1]=='start' for e in events),events=events),ensure_ascii=False))
        return
    web=SteveAdapter();api=SteveApiAdapter()
    if api.transactions():raise RuntimeError('Existen sesiones activas: no se mezclan ensayos')
    check_idle_simulators([byid[box] for box in {e[2] for e in events if len(e)==5}])
    _,page=web.request('/manager/ocppTags')
    tags={e[3] if len(e)==5 else byid[e[2]]['demo_id_tag'] for e in events if e[1]=='start'}
    if any(tag not in plain(page) for tag in tags):raise RuntimeError('Faltan identificadores de demostracion registrados')
    out=ROOT/'resultados_integracion'/(datetime.now().strftime('%Y%m%d_%H%M%S')+'_steve_escalonado');out.mkdir()
    snap=snapshot_inputs({**({'plan.json':args.plan} if args.plan else {}), **({'simulacion.json':args.simulacion} if args.simulacion else {}), 'usuarios.csv':ROOT/'configuracion/usuarios.csv', 'infraestructura.json':ROOT/'configuracion/infraestructura.json', 'base.csv':ROOT/'datos/actual/consumo_simulado.csv',
        'reference.csv':ROOT/'datos/actual/referencia.csv','profile.json':ROOT/'datos/actual/perfil_40s.json',
        'scenario.json':ROOT/'datos/actual/escenario.json'},out.parent)
    start=epoch('2019-11-01T12:00:00+00:00')+manifest['offset_s']
    if duration is None:
        ref=ReferenciaRepetida(ref,start,86400)
    cfg=dict(scenario_name=plan.get('name','SteVe escalonado'),run_label='OCPP sin acelerar; guion de laboratorio',
        backend='steve',algorithm='inteligente',capacity=capacities[0][1],samples=samples,duration_s=duration,interval_s=10,
        simulation_start=iso(start),evse_configuration=configs,capacity_schedule=capacities,events=events,
        input_snapshots=snap,scenario=manifest,continuous=duration is None,
        replay_period_s=86400 if duration is None else None,
        claim='Guion de laboratorio, no horarios Trondheim. Base sintetica. Entradas con usuario/SOC explicitos preparan una nueva bateria simulada; entradas simples conservan SOC. Capacidad variable es consigna experimental, no empalme fisico.',
        code_sha256={str(p.relative_to(ROOT)):digest(p) for d in ('controlador','simuladores','pruebas') for p in (ROOT/d).glob('*.py')})
    supervision=load_supervision_policy()
    cfg.update(supervision_policy=supervision,architecture_version=3,
        demand_policy=json.loads((ROOT/'configuracion/demanda.json').read_text()),
        allocation_policy=json.loads((ROOT/'configuracion/reparto.json').read_text()))
    write_json(out/'config.json',cfg)
    journal=lambda x:append_json(out/'operaciones.ndjson',dict(wall_utc=datetime.now(timezone.utc).isoformat(),**x))
    backend=BackendSteVeContinuo(configs,journal,15,35)
    manager=Controlador(backend,ReservaAdaptativa(ref),capacities[0][1],'inteligente',supervision_policy=supervision)
    manager.analysis.journal=lambda state:append_json(out/'reserva_muestras.ndjson',state)
    results=RunResults(out,samples,720)
    iterator=iter(rows((out/snap['base.csv']['path']).resolve()))
    first=None
    for r in iterator:
        if r['t']<start-1840:continue
        if r['t']>=start:first=r;break
        if r['p'] is not None:
            try:manager.reserve.update(r['t'],r['p'])
            except ValueError:manager.reserve.reset_recent()
    if first is None:raise RuntimeError('Periodo sin datos')
    from itertools import chain,takewhile
    source=(repetir_tramo(chain([first],iterator),start,86400,10) if duration is None
            else takewhile(lambda r:r['t']<start+duration,chain([first],iterator)))
    receiver=None;error=None;stopped=False;event_index=0;created=set();consecutive=0;began=time.monotonic()
    def event(spec):
        minute,kind,box=spec[:3]
        tag=spec[3] if len(spec)==5 else byid[box]['demo_id_tag']
        c=byid[box];tx=[r for r in api.transactions() if r['charge_box_id']==c['equipment_id'] and int(r['evse_id'])==c['connector_id']]
        record=dict(planned_minute=minute,action=kind,box=box,id_tag=tag if kind=='start' else None,simulated_initial_soc=spec[4] if len(spec)==5 else None,elapsed_s=time.monotonic()-began,wall_utc=datetime.now(timezone.utc).isoformat())
        append_json(out/'eventos.ndjson',dict(record,event='solicitud'))
        if kind=='start':
            if tx:raise RuntimeError('Conector ocupado, no se inicia otra transaccion')
            if any(r['id_tag']==tag for r in api.transactions()):raise RuntimeError('Usuario ya conectado: '+tag)
            if len(spec)==5:prepare_idle_vehicle(c,tag,float(spec[4]))
            reply=web.start(c['equipment_id'],tag,c['connector_id'])
        else:
            if len(tx)!=1 or tx[0]['transaction_pk'] not in created:raise RuntimeError('Salida no corresponde a una sesion creada por este ensayo')
            reply=web.stop(c['equipment_id'],tx[0]['transaction_pk'])
        deadline=time.monotonic()+30
        while True:
            tx=[r for r in api.transactions() if r['charge_box_id']==c['equipment_id'] and int(r['evse_id'])==c['connector_id']]
            if kind=='stop' and not tx:break
            if kind=='start' and len(tx)==1:
                if tx[0]['id_tag']!=tag:raise RuntimeError('Transaccion de usuario inesperado')
                created.add(tx[0]['transaction_pk'])
                if any(v['measurand']=='Power.Active.Import' for v in api.readings(tx[0]['transaction_pk'])):break
            if time.monotonic()>deadline:raise TimeoutError('Evento no confirmado: '+box+' '+kind)
            time.sleep(.25)
        append_json(out/'eventos.ndjson',dict(record,event='confirmado',reply=reply,transactions=tx,confirmed_elapsed_s=time.monotonic()-began))
        print('EVENTO',record,flush=True)
    scheduler=EventScheduler(events,event)
    write_json(ROOT/'resultados_integracion/ultimo.json',{'folder':out.name})
    write_json(ROOT/'registros/ensayo_escalonado_actual.json',{'folder':str(out)})
    print('Salida:',out,flush=True)
    try:
        manager.analysis.start()
        receiver=ReplayMedidor(source,capacity=182,journal=lambda s:append_json(out/'mediciones_base.ndjson',s),analysis=manager.analysis).start()
        while duration is None or (time.monotonic()-began<duration and results.count<samples):
            if (out/'DETENER').exists():raise KeyboardInterrupt('Detenido mediante archivo DETENER')
            elapsed=time.monotonic()-began
            scheduler.tick(elapsed)
            event_index=scheduler.index
            manager.capacity=next(c for minute,c in reversed(capacities) if time.monotonic()-began>=minute*60)
            try:batch,overflow=receiver.take(15 if duration is None else min(15,max(.01,duration-(time.monotonic()-began))))
            except StopIteration:raise RuntimeError('El consumo termino antes del cierre previsto')
            if not batch:
                last=receiver.latest()
                if last is None:raise RuntimeError('Sin primera medicion')
                batch=[dict(last,p=None,quality='source_silence')]
            if overflow:raise RuntimeError('Desbordamiento de mediciones')
            manager.ingest_intermediate(batch[:-1]);r=batch[-1]
            live=dict(receiver=receiver,sample=r,skipped=len(batch)-1,growth=.05,max_age=15,max_cycle=20)
            s=manager.step(r['t'],r['p'],r['quality'],results.count+1,live)
            s.update(schema_version=5,interval_s=10,data_provenance=cfg['claim'],elapsed_wall_s=time.monotonic()-began)
            if duration is None:
                created.update(str(v['transaction_id']) for v in s.get('measurements',{}).values() if v.get('transaction_id') is not None)
            results.add(s);write_json(out/'vista.json',results.view(True,scenario_name=cfg['scenario_name'],run_label=cfg['run_label']))
            if results.count%6==0 or s['status'].startswith('FALLO'):print_state(s)
            consecutive=consecutive+1 if s['status'].startswith('FALLO') else 0
            if consecutive==3 and duration is None:
                append_json(out/'eventos.ndjson',dict(event='esperando_recuperacion',wall_utc=iso(time.time()),reason=s.get('reason')))
                print('Fallo persistente: ensayo continuo esperando recuperacion con protecciones activas.',flush=True)
            if stop_after_faults(duration,consecutive):raise RuntimeError('Tres ciclos consecutivos en fallo: ensayo detenido para diagnostico')
    except KeyboardInterrupt:
        stopped=True
        print('Detencion solicitada; comprobando cero y cerrando sesiones...',flush=True)
    except Exception as exc:
        error=str(exc) or 'Interrumpido';write_json(out/'error.json',{'error':error})
    finally:
        try:
            scheduler.close();event_index=scheduler.index
        except Exception as exc:
            error=error or str(exc)
        if receiver:receiver.close()
        manager.analysis.close()
        closure=backend.zero();close_errors=[]
        try:
            for tx in api.transactions():
                if duration is None and any(tx['charge_box_id']==c['equipment_id'] and int(tx['evse_id'])==c['connector_id'] for c in configs):
                    created.add(tx['transaction_pk'])
            closure.update(close_transactions(web,api,created))
            close_errors=closure['session_close_errors']
        except Exception as exc:
            close_errors.append(str(exc))
            closure.update(sessions_ended=False,session_close_errors=close_errors)
        results.record_closure(closure)
        write_json(out/'cierre.json',closure);results.export_json()
        view=results.view(False,closure=closure,error=error,scenario_name=cfg['scenario_name'],run_label=cfg['run_label'])
        write_json(out/'vista.json',view);guardar_graficos(out,view)
        write_json(out/'resumen.json',dict(cycles=results.count,**results.stats,elapsed_s=time.monotonic()-began,
            stopped_by_user=stopped,continuous=duration is None,
            completed=error is None and (stopped or event_index==len(events)) and not close_errors and closure['confirmed'],
            execution_error=error,events_confirmed=event_index,end_zero_confirmed=closure['confirmed'],sessions_ended=not close_errors))
    if error:raise SystemExit(error)
    if not closure['confirmed'] or close_errors:
        raise SystemExit('Cierre incompleto; revisar cierre.json en '+str(out))
    print('FINALIZADO',out,flush=True)

if __name__=='__main__':main()
