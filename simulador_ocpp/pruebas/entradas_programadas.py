"""Guion opcional del laboratorio. El controlador no recibe el calendario ni las baterias."""
import json
import math
import time
from pathlib import Path
from threading import Event, Thread
from datos_control import append_json, iso
from steve_adapter import SteveAdapter, plain
from steve_api import SteveApiAdapter


def load_entries(path, configs, duration):
    plan = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    by_id = {c['id']: c for c in configs}
    entries, used = [], set()
    for event in plan['events']:
        if not isinstance(event, list) or len(event) != 3:
            raise ValueError('Evento invalido')
        minute, action, point = event
        if (type(minute) not in (int, float) or not math.isfinite(minute)
                or not 0 <= minute * 60 < duration or action != 'start'
                or point not in by_id or point in used
                or entries and minute < entries[-1][0]):
            raise ValueError('Se requieren entradas ordenadas, unicas y dentro del ensayo')
        c = by_id[point]
        entries.append((minute, point, c['equipment_id'], c['connector_id'], c['demo_id_tag']))
        used.add(point)
    if not entries:
        raise ValueError('Calendario sin entradas')
    return entries


class EntrySchedule:
    def __init__(self, entries, out):
        self.entries, self.out = entries, out
        self.stop = Event()
        self.error = None
        self.confirmed = 0
        self.entry_errors = []
        self.thread = None
        self.web, self.api = SteveAdapter(), SteveApiAdapter()
        if self.api.transactions():
            raise RuntimeError('Existen sesiones activas; no se inicia el calendario')
        missing = {row[2] for row in entries} - self.web.connected_stations()
        if missing:
            raise RuntimeError('Conectar antes del ensayo: '+', '.join(sorted(missing)))
        _, page = self.web.request('/manager/ocppTags')
        if any(row[4] not in plain(page) for row in entries):
            raise RuntimeError('Faltan tags de laboratorio en SteVe')

    def start(self, began):
        def worker():
            try:
                for minute, point, box, connector, tag in self.entries:
                    if self.stop.wait(max(0, began+minute*60-time.monotonic())):
                        return
                    def log(event, **more):
                        append_json(self.out/'eventos.ndjson', dict(event=event, action='start',
                            planned_minute=minute, box=point, id_tag=tag, wall_utc=iso(time.time()),
                            elapsed_s=time.monotonic()-began, **more))
                    def matches(r):
                        return r['charge_box_id']==box and int(r['evse_id'])==connector
                    try:
                        if any(matches(r) for r in self.api.transactions()):
                            raise RuntimeError('Punto ya ocupado: '+point)
                        if self.stop.is_set(): return
                        log('solicitud')
                        reply = self.web.start(box, tag, connector)
                        if reply.get('status') != 'Accepted':
                            raise RuntimeError('Inicio no aceptado: '+point)
                        deadline = time.monotonic()+30
                        while True:
                            found=[r for r in self.api.transactions() if matches(r) and r['id_tag']==tag]
                            if len(found)==1:
                                self.confirmed+=1
                                log('confirmado', transaction_id=found[0]['transaction_pk'],
                                    confirmed_elapsed_s=time.monotonic()-began)
                                break
                            if time.monotonic()>=deadline:
                                raise TimeoutError('Sin transaccion confirmada: '+point)
                            if self.stop.wait(.25): return
                    except Exception as exc:
                        self.entry_errors.append(dict(box=point, error=str(exc)))
                        log('entrada_fallida', error=str(exc))
            except Exception as exc:
                self.error = str(exc)
                append_json(self.out/'eventos.ndjson',dict(event='error',action='start',
                    box=point,planned_minute=minute,error=self.error,wall_utc=iso(time.time())))
        self.thread=Thread(target=worker,name='entradas-laboratorio',daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread: self.thread.join()
