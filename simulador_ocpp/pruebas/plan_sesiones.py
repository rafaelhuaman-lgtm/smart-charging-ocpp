"""Validacion del calendario y preparacion local de un vehiculo en un punto libre."""
import json
import math
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from acceso import motivo_denegacion
from cambio_vehiculo import DIRECTORY, write_json


def read_mailbox(path, deadline=None):
    """Reintentar solo la lectura local; nunca reutilizar un valor en cache."""
    end = min(time.monotonic()+2, deadline) if deadline is not None else time.monotonic()+2
    while True:
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (PermissionError, FileNotFoundError, json.JSONDecodeError) as exc:
            remaining=end-time.monotonic()
            if remaining<=0:
                raise RuntimeError('No se pudo leer el buzon local: '+str(path)) from exc
            time.sleep(min(.05,remaining))


def validate_events(events, configs, users, duration=None):
    byid={c['id']:c for c in configs}
    active={}; previous=-1
    for e in events:
        if len(e) not in (3,5): raise ValueError('Evento requiere minuto, accion, punto y opcionalmente usuario/SOC')
        minute,kind,box=e[:3]
        if not isinstance(minute,(int,float)) or not math.isfinite(minute) or minute<previous or minute<0:
            raise ValueError('Minutos invalidos o desordenados')
        previous=minute
        if duration is not None and minute*60>=duration: raise ValueError('Evento fuera de duracion')
        if box not in byid or kind not in ('start','stop'): raise ValueError('Equipo o accion invalido')
        if kind=='stop':
            if len(e)!=3 or box not in active: raise ValueError('Salida sin sesion anterior')
            del active[box]
            continue
        if box in active: raise ValueError('Dos sesiones simultaneas en el mismo punto')
        c=byid[box];tag=e[3] if len(e)==5 else c['demo_id_tag']
        if tag not in users: raise ValueError('Usuario no registrado: '+tag)
        if tag in active.values(): raise ValueError('Usuario simultaneo en dos puntos')
        reason=motivo_denegacion(c,tag)
        if reason: raise ValueError(reason)
        if len(e)==5 and (not isinstance(e[4],(int,float)) or not math.isfinite(e[4]) or not 0<=e[4]<c['soc_objetivo']):
            raise ValueError('SOC interno invalido')
        active[box]=tag
    return active


def check_idle_simulators(configs):
    """Fallar antes de iniciar sesiones si un buzon requerido no esta operativo."""
    for c in configs:
        station=c['equipment_id']
        data=read_mailbox(DIRECTORY/(station+'.status.json'))
        if not 0 <= time.time()-data['updated'] <= 5:
            raise RuntimeError('Simulador sin estado reciente: '+station)
        local=data['connectors'].get(str(c['connector_id']))
        if local is None or local['transaction'] is not None or local['busy']:
            raise RuntimeError('Conector local no disponible: '+station)


def prepare_idle_vehicle(c, tag, soc):
    station=c['equipment_id'];connector=str(c['connector_id'])
    status_path=DIRECTORY/(station+'.status.json')
    def status(deadline=None):
        data=read_mailbox(status_path,deadline)
        if not 0 <= time.time()-data['updated'] <= 5: raise RuntimeError('Simulador sin estado reciente: '+station)
        return data
    state=status();local=state['connectors'][connector]
    if local['transaction'] is not None or local['busy']: raise RuntimeError('Punto no libre: '+station)
    reason=motivo_denegacion({'acceso':local['access']},tag)
    if reason: raise ValueError(reason)
    if not math.isfinite(soc) or not 0<=soc<local['target_soc']: raise ValueError('SOC fuera de rango')
    request=DIRECTORY/(station+'.request.json');reply=DIRECTORY/(station+'.reply.json')
    if request.exists(): raise RuntimeError('Orden de cambio pendiente: '+station)
    identifier=uuid.uuid4().hex
    write_json(request,dict(id=identifier,instance=state['instance'],expires=time.time()+10,
        connector=int(connector),tag=tag,soc=soc))
    deadline=time.monotonic()+12
    while time.monotonic()<deadline:
        current=status(deadline)
        if current['instance']!=state['instance']: raise RuntimeError('Simulador reconectado durante preparacion')
        if reply.exists():
            response=read_mailbox(reply,deadline)
            if response.get('id')==identifier:
                if time.monotonic()>=deadline:break
                current=status(deadline)
                if current['instance']!=state['instance']:raise RuntimeError('Simulador reconectado durante preparacion')
                if not response.get('ok'): raise RuntimeError(response.get('error','Preparacion rechazada'))
                return
        time.sleep(.25)
    raise TimeoutError('Preparacion de vehiculo no confirmada: '+station)


class EventScheduler:
    """Un solo evento en curso; el hilo de control no espera las respuestas OCPP."""
    def __init__(self, events, callback):
        self.events=events;self.callback=callback;self.index=0;self.future=None
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='sesiones')
    def tick(self, elapsed):
        if self.future is not None:
            if not self.future.done(): return
            self.future.result();self.index+=1;self.future=None
        if self.index<len(self.events) and elapsed>=self.events[self.index][0]*60:
            self.future=self.pool.submit(self.callback,self.events[self.index])
    def close(self):
        try:
            if self.future is not None:
                self.future.result();self.index+=1;self.future=None
        finally:
            self.pool.shutdown(wait=True)
