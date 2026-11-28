"""Replay de 30 dias, reloj virtual: mismo Controlador, sin transporte OCPP.

El_kWh es energia historicamente entregada, usada como objetivo experimental;
no es demanda solicitada medida. Sin SOC inventado. Salidas conocidas solo por
el reproductor, nunca comunicadas al repartidor.
"""
import argparse
import csv
import json
import math
import hashlib
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from datos_control import ROOT, rows, iso, write_json, digest
from referencia import load_reference
from reserva_adaptativa import ReservaAdaptativa
from control_adaptativo import Controlador
from supervision_reserva import load_supervision_policy
from configuracion_evse import obtener_configuraciones_validacion
from asignacion_inteligente import load_users, load_policy
from demanda_ev import load_demand_policy
from resultados import RunResults, snapshot_inputs
from exportar_graficos import guardar_graficos
from acceso import motivo_denegacion
from continuidad_medicion import load_continuity_policy


def read_sessions(source, mapping, start, stop):
    with mapping.open(encoding='utf-8-sig') as f:
        identities = {r['source_user_id']: 'SIM'+r['user_id'][3:].zfill(4)
                      for r in csv.DictReader(f, delimiter=';')}
    sessions, rejected = [], []
    def stamp(value):
        naive = datetime.strptime(value, '%d.%m.%Y %H:%M')
        zone = ZoneInfo('Europe/Oslo')
        a, b = naive.replace(tzinfo=zone, fold=0), naive.replace(tzinfo=zone, fold=1)
        if a.utcoffset() != b.utcoffset():
            raise ValueError('Fecha ambigua por DST')
        return a.timestamp()
    with source.open(encoding='utf-8-sig') as f:
        for r in csv.DictReader(f, delimiter=';'):
            if r['User_ID'] not in identities:
                continue
            try:
                arrival = stamp(r['Start_plugin'])
                departure = stamp(r['End_plugout'])
                energy = float(r['El_kWh'].replace(',', '.'))
                if departure <= arrival or not math.isfinite(energy) or energy < 0:
                    raise ValueError('Duracion/energia invalida')
            except ValueError as exc:
                rejected.append({'source_session': r['session_ID'], 'reason': str(exc)})
                continue
            if arrival < stop and departure > start:
                sessions.append(dict(source_session=r['session_ID'], id_tag=identities[r['User_ID']],
                                     source_user=r['User_ID'], arrival=arrival, departure=departure,
                                     target_kwh=energy))
    sessions.sort(key=lambda r:(r['arrival'], int(r['source_session'])))
    return sessions, rejected


class TrondheimBackend:
    kind = 'demo'

    def __init__(self, configs, sessions, users=None):
        self.users = users or {}
        self.configs = {c['id']: c for c in configs}
        self.queue = iter(sessions)
        self.next = next(self.queue, None)
        self.active = {}
        self.outcomes = []
        self.t = None
        self.window_start = None
        self.offline = False

    def actual(self, box, s):
        cap = self.configs[box].get('modelo_ev', {}).get('max_kw', self.configs[box]['potencia_max_kw'])
        return 0.0 if s['energy'] >= s['target_kwh']-1e-9 else min(s['permission'], cap)

    def advance(self, t):
        if self.t is not None:
            for box,s in list(self.active.items()):
                end = min(t,s['departure'])
                seconds = max(0,end-self.t)
                added = min(max(0,s['target_kwh']-s['energy']), self.actual(box,s)*seconds/3600)
                required = self.users.get(s['id_tag'], {}).get('required_energy_kwh')
                if required and s['energy'] < required:
                    if self.actual(box,s) <= 1e-9:
                        s['zero_pending_s'] += seconds
                    elif s['energy'] + added >= required and s['need_met_at'] is None:
                        s['need_met_at'] = self.t + (required-s['energy']) / self.actual(box,s) * 3600
                s['energy'] += added
                if self.window_start is not None and self.t >= self.window_start:
                    s['month_energy'] += added
        self.t=t
        for box,s in list(self.active.items()):
            if s['departure'] <= t:
                s['closed_at']=iso(t)
                s['pending_kwh']=max(0,s['target_kwh']-s['energy'])
                del self.active[box]
        while self.next is not None and self.next['arrival'] <= t:
            request=self.next
            self.next=next(self.queue,None)
            row=dict(request, energy=0.0, month_energy=0.0, permission=0.0, admitted=False, first_power_at=None, need_met_at=None, zero_pending_s=0.0)
            self.outcomes.append(row)
            if row['departure'] <= t:
                row['reason']='sesion_menor_que_paso'
                continue
            candidates=[b for b,c in self.configs.items() if motivo_denegacion(c,row['id_tag']) is None]
            if row.get('requested_point'):
                candidates=[b for b in candidates if b==row['requested_point']]
            candidates.sort(key=lambda b: (self.configs[b]['acceso']['tipo']!='privado',b))
            available=[b for b in candidates if b not in self.active]
            if any(s['id_tag']==row['id_tag'] for s in self.active.values()):
                row['reason']='usuario_ya_conectado'
            elif not available:
                row['reason']='ocupado_sin_cola'
            else:
                box=available[0]
                row.update(admitted=True,box=box,connected_at=iso(t),reason='admitida')
                self.active[box]=row

    def snapshot(self):
        return {b:dict(equipment_id=self.configs[b].get('equipment_id',b),connector_id=self.configs[b].get('connector_id',1),
                       transaction_id='TR_'+s['source_session'],id_tag=s['id_tag'],
                       power_kw=self.actual(b,s),timestamp_utc=iso(self.t),meter_kwh=s['energy'],
                       session_energy_kwh=s['energy'],session_age_s=max(0,self.t-s['arrival']),
                       soc_percent=None,origin='Calendario Trondheim + modelo EV '+s.get('energy_model','historica')+'; sin OCPP')
                for b,s in self.active.items()}

    def apply(self, targets, before):
        for b,s in self.active.items():
            s['permission']=targets.get(b,0)
            if s['permission'] > 0 and s['first_power_at'] is None:
                s['first_power_at'] = self.t
        return self.snapshot(), [], {}

    def zero(self):
        for s in self.active.values(): s['permission']=0
        return dict(confirmed=True,errors=[],measurements=self.snapshot())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--infraestructura",type=Path)
    parser.add_argument("--simulacion",type=Path,help="Parametros del banco simulado")
    parser.add_argument('--output', type=Path, help='Directorio nuevo para resultados')
    parser.add_argument('--source-dir',type=Path,default=Path.home()/'OneDrive/Documentos/Proyecto de titulacion simulacion')
    parser.add_argument('--capacity',type=float,default=30)
    parser.add_argument('--algorithm',choices=['inteligente','uniforme','fifo','equidad','fifo_puro','ponderado_puro'],default='inteligente')
    parser.add_argument('--continuity-policy',type=Path)
    parser.add_argument('--calendar',type=Path,help='Calendario mensual CSV preparado, con llegada/salida e idTag')
    parser.add_argument('--energy-model',choices=['historica','estancia'],default=None,
                        help='historica limita por El_kWh; estancia permite demanda durante toda la conexion (supuesto)')
    args=parser.parse_args()
    if args.energy_model is None:
        args.energy_model='estancia' if args.calendar else 'historica'
    if args.calendar and args.energy_model!='estancia':
        parser.error('El calendario de conexiones no contiene energia historica. Utilizar --energy-model estancia.')
    source=args.source_dir/'Dataset 1_EV charging reports.csv'
    mapping=args.source_dir/'configuracion_simulacion/asignaciones_trondheim.csv'
    original_start=datetime(2019,11,1,tzinfo=ZoneInfo('Europe/Oslo')).timestamp()
    original_stop=original_start+30*86400
    sessions,invalid=([],[]) if args.calendar else read_sessions(source,mapping,original_start,original_stop)
    reference,manifest=load_reference(ROOT/'datos/actual',40)
    if manifest['interval_s'] != 10: raise ValueError('Este ensayo exige datos cada 10 s')
    # Alinear inicio por posicion de noviembre del historico; 720 h exactas.
    start=datetime(2019,11,1,tzinfo=ZoneInfo(manifest['timezone'])).timestamp()+manifest['offset_s']
    stop=start+30*86400
    offset=start-original_start
    for s in sessions:
        s['arrival']+=offset; s['departure']+=offset
    # Inicializar tambien sesiones que ya estaban conectadas antes del mes.
    warm=min([start-1840]+[s['arrival']-1840 for s in sessions if s['arrival']<start])
    configs=obtener_configuraciones_validacion(args.infraestructura, args.simulacion)
    policy,users,demand=load_policy(),load_users(),load_demand_policy()
    if args.calendar:
        from preparar_calendario_mensual import read_calendar
        sessions=read_calendar(args.calendar,users,start,stop,configs)
    if not sessions:
        raise ValueError('El calendario no contiene sesiones')
    for s in sessions:
        if not args.calendar:
            s['historical_energy_kwh']=s['target_kwh']
        if args.energy_model=='estancia':
            # Cota energetica teorica de la estancia, sin utilizar la necesidad como tope.
            # Solo la conoce el modelo del EV, nunca el controlador.
            caps=[min(c['potencia_max_kw'],c.get('modelo_ev',{}).get('max_kw',c['potencia_max_kw']))
                  for c in configs if motivo_denegacion(c,s['id_tag']) is None]
            s['target_kwh']=max(caps,default=0)*(s['departure']-s['arrival'])/3600
        s['energy_model']=args.energy_model
    warm=min([start-1840]+[s['arrival']-1840 for s in sessions if s['arrival']<start])
    continuity=load_continuity_policy(args.continuity_policy)
    folder=args.output or ROOT/'resultados_integracion'/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_trondheim_30dias')
    folder.mkdir(parents=True)
    cfg=dict(scenario_name='Trondheim noviembre 2019, 30 dias virtuales',run_label=f'{args.algorithm}; {len(configs)} conectores; sin cola',
             backend='demo',algorithm=args.algorithm,capacity=args.capacity,samples=259200,
             source_start=iso(original_start),source_stop_exclusive=iso(original_stop),
             simulation_start=iso(start),simulation_stop_exclusive=iso(stop),interval_s=10,
             evse_configuration=configs,allocation_policy=policy,user_registry=users,demand_policy=demand,
             continuity_policy=continuity,
             claim='Ensayo virtual sin OCPP. El_kWh limita la aceptacion del EV simulado; necesidades por km son supuestos configurados por usuario, no solicitudes medidas.',
             assumptions=['Mapeo existente de 30 usuarios ficticios, 2 grupos de 15; 4 conectores.',
                          'Llegadas/salidas de Trondheim trasladadas por segundos desde inicio Oslo, sin pretender coincidencia geografica.',
                          '30 dias = 720 h exactas; el mes local MFRED incluye un cambio horario y es mas largo.',
                          'El_kWh como objetivo en punto de medida; permanece ocupado hasta salida aunque complete energia.',
                          'Necesidad por sesion convertida desde km ficticios en usuarios.csv; independiente de El_kWh y sin modificar la fuente Trondheim.',
                          'Aceptacion constante por modelo_ev.max_kw hasta objetivo; sin SOC ni temperatura inferidos.',
                          'Latencia nula en banco mensual; tiempos reales se verifican en ensayo SteVe separado.',
                          'Sesiones presentes al inicio se precalientan desde llegada; no historial de ocupacion anterior a esas sesiones.',
                          'Llegadas simultaneas ordenadas por session_ID; si ocupado se rechaza sin cola.'])
    supervision=load_supervision_policy()
    cfg['supervision_policy']=supervision
    cfg['architecture_version']=2
    cfg['energy_model']=args.energy_model
    if args.energy_model=='estancia':
        cfg['claim']='Ensayo virtual sin OCPP. Demanda hipotetica durante toda la estancia, limitada por potencia del modelo EV. Necesidad por usuario independiente; sin modelo fisico de bateria.'
        cfg['assumptions']=[a for a in cfg['assumptions'] if not a.startswith(('El_kWh como','Aceptacion constante'))]
        cfg['assumptions'].append('El_kWh se conserva como antecedente, no limita la energia. Demanda constante hipotetica durante la estancia; puede seguir recibiendo despues de cubrir la necesidad.')
    if args.calendar:
        cfg['assumptions']=[a for a in cfg['assumptions'] if not a.startswith(('El_kWh se conserva','Llegadas simultaneas'))]
        cfg['assumptions'].append('Calendario de conexiones efectivas con punto fijado, sin energia historica en la entrada. Necesidad exclusivamente del registro de usuarios. Salidas conocidas solo por el reproductor.')
    source_inputs=({'calendario_mensual.csv':args.calendar} if args.calendar else {'trondheim.csv':source,'mapping.csv':mapping})
    cfg['input_snapshots']=snapshot_inputs({**source_inputs,
        'referencia.csv':ROOT/'datos/actual/referencia.csv','consumo.csv':ROOT/'datos/actual/consumo_simulado.csv',
        'perfil.json':ROOT/'datos/actual/perfil_40s.json','escenario.json':ROOT/'datos/actual/escenario.json',
        'usuarios.csv':ROOT/'configuracion/usuarios.csv','reparto.json':ROOT/'configuracion/reparto.json'},folder.parent)
    cfg['code_sha256']={str(p.relative_to(ROOT)):digest(p) for d in ('controlador','simuladores','pruebas') for p in (ROOT/d).glob('*.py')}
    write_json(folder/'config.json',cfg)
    write_json(folder/'solicitudes.json',sessions)
    write_json(folder/'exclusiones_fuente.json',invalid)
    backend=TrondheimBackend(configs,sessions,users); backend.window_start=start
    manager=Controlador(backend,ReservaAdaptativa(reference),args.capacity,args.algorithm,3,policy,users,demand,continuity,supervision)
    results=RunResults(folder,259200,300)
    write_json(folder/'vista.json',results.view(True,scenario_name=cfg['scenario_name'],run_label=cfg['run_label']))
    write_json(folder.parent/'ultimo.json',{'folder':folder.name})
    budget_hash=hashlib.sha256()
    counts=Counter(); reasons=Counter(); reserve_sum=0; reserve_n=0; violations=0
    before_excess=after_excess=0
    # Escritura agrupada exclusiva del replay virtual; mantiene todos los ciclos.
    # Evita abrir/cerrar tres archivos por cada intervalo de 10 s.
    import resultados as results_module
    import consumo_medido as consumption_module
    streams = {}
    original_append = results_module.append_json
    def buffered_append(path, value):
        path = Path(path)
        if path not in streams:
            streams[path] = path.open('a', encoding='utf-8', buffering=1024*1024)
        streams[path].write(json.dumps(value, ensure_ascii=False, allow_nan=False)+'\n')
    results_module.append_json = consumption_module.append_json = buffered_append
    error=None
    try:
        for r in rows((folder/cfg['input_snapshots']['consumo.csv']['path']).resolve()):
            if r['t']<warm:continue
            if r['t']>=stop:break
            backend.advance(r['t'])
            state=manager.step(r['t'],r['p'],r['quality'],results.count+1)
            if r['t']<start:continue
            budget_hash.update(f"{r['t']:.0f}:{state['budget_kw']:.8f}\n".encode())
            state['data_provenance']=cfg['claim'];state['interval_s']=10
            results.add(state)
            counts[state['status']]+=1
            if state['status'].startswith('FALLO'):reasons[state['reason']]+=1
            if state.get('reserve_kw') is not None:reserve_sum+=state['reserve_kw'];reserve_n+=1
            before_excess+=int((state.get('estimated_excess_before_command_kw') or 0)>.002)
            after_excess+=int((state.get('excess_kw') or 0)>.002)
            targets=state['targets_kw']
            if sum(targets.values())>state['budget_kw']+1e-6:violations+=1
            for b,p in targets.items():
                c=backend.configs[b]
                if p<0 or p>c['potencia_max_kw']+1e-6 or (0<p<c['potencia_min_kw']-1e-6):violations+=1
            if results.count%8640==0:
                for stream in streams.values(): stream.flush()
                write_json(folder/'vista.json',results.view(True,scenario_name=cfg['scenario_name'],run_label=cfg['run_label']))
                print(json.dumps({'day':results.count//8640,'cycles':results.count,'status':dict(counts)}),flush=True)
        if results.count!=259200:raise ValueError('Periodo incompleto: '+str(results.count))
        backend.advance(stop)
    except BaseException as exc:
        error=str(exc) or type(exc).__name__
        raise
    finally:
        for stream in streams.values(): stream.close()
        results_module.append_json = consumption_module.append_json = original_append
        closure=backend.zero()
        write_json(folder/'cierre.json',closure)
        results.export_json()
        view=results.view(False,closure=closure,error=error,scenario_name=cfg['scenario_name'],run_label=cfg['run_label'])
        write_json(folder/'vista.json',view);guardar_graficos(folder,view)
        for s in backend.outcomes:
            s['pending_kwh']=max(0,s['target_kwh']-s['energy'])
            s['censored_end']=s['departure']>stop
            s['carry_in']=s['arrival']<start
            required=users[s['id_tag']].get('required_energy_kwh')
            s['user_required_energy_kwh']=required
            s['user_need_pending_kwh']=max(0,required-s['energy']) if required else None
            s['user_need_fulfillment']=min(1,s['energy']/required) if required else None
        write_json(folder/'sesiones.json',backend.outcomes)
        with (folder/'energia_por_sesion.csv').open('w',encoding='utf-8-sig',newline='') as f:
            fields=['source_session','id_tag','usuario','point','arrival_utc','departure_utc','stay_minutes',
                    'admitted','reason','required_energy_kwh','delivered_session_kwh','delivered_period_kwh',
                    'pending_user_need_kwh','fulfillment','carry_in','carry_out','energy_model']
            writer=csv.DictWriter(f,fields,delimiter=';');writer.writeheader()
            for s in backend.outcomes:
                writer.writerow(dict(source_session=s['source_session'],id_tag=s['id_tag'],usuario=users[s['id_tag']]['name'],
                    point=s.get('box',''),arrival_utc=iso(s['arrival']),departure_utc=iso(s['departure']),
                    stay_minutes=(s['departure']-s['arrival'])/60,admitted=int(s['admitted']),reason=s['reason'],
                    required_energy_kwh=s['user_required_energy_kwh'],delivered_session_kwh=s['energy'],
                    delivered_period_kwh=s['month_energy'],pending_user_need_kwh=s['user_need_pending_kwh'],
                    fulfillment=s['user_need_fulfillment'],carry_in=int(s['carry_in']),carry_out=int(s['censored_end']),
                    energy_model=args.energy_model))
        admitted=[s for s in backend.outcomes if s['admitted']]
        eligible=[s for s in admitted if not s['censored_end'] and not s['carry_in']]
        need_eligible=[s for s in eligible if s['user_required_energy_kwh']]
        summary=dict(budget_series_sha256=budget_hash.hexdigest(),cycles=results.count,execution_error=error,backend='demo',**results.stats,
                     statuses=dict(counts),fault_reasons=dict(reasons),allocation_violations=violations,
                     excess_before_cycles=before_excess,excess_after_cycles=after_excess,
                     mean_reserve_kw=reserve_sum/reserve_n if reserve_n else None,
                     sessions_total=len(backend.outcomes),admitted=len(admitted),
                     rejected=dict(Counter(s['reason'] for s in backend.outcomes if not s['admitted'])),
                     month_delivered_kwh=sum(s['month_energy'] for s in admitted),
                     completed_full_sessions=sum(s['pending_kwh']<1e-6 for s in eligible),
                     evaluable_full_sessions=len(eligible),
                     full_sessions_delivered_kwh=sum(s['energy'] for s in eligible),
                     full_sessions_target_kwh=sum(s['target_kwh'] for s in eligible),
                     user_need_evaluable_sessions=len(need_eligible),
                     user_need_satisfied_sessions=sum(s['user_need_pending_kwh']<1e-6 for s in need_eligible),
                     user_need_total_kwh=sum(s['user_required_energy_kwh'] for s in need_eligible),
                     user_need_deficit_kwh=sum(s['user_need_pending_kwh'] for s in need_eligible),
                     carry_in=sum(s['carry_in'] for s in backend.outcomes),
                     carry_out=sum(s['censored_end'] for s in backend.outcomes),claim=cfg['claim'])
        write_json(folder/'resumen.json',summary)
        # Sesiones cerradas ya disponibles: incorporar ocupacion binaria exportada.
        guardar_graficos(folder,view)
        print(json.dumps({'folder':str(folder),'summary':summary},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
