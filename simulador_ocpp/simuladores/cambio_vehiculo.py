"""Buzon local de ensayo: sustituir la bateria solo en un conector libre."""
import asyncio
import json
import math
import time
import uuid
import traceback
from acceso import motivo_denegacion
from datos_control import ROOT

DIRECTORY = ROOT / 'registros' / 'vehiculos_control'


def write_json(path, value):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(value), encoding='utf-8')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare(child, tag, soc):
    soc = float(soc)
    if not math.isfinite(soc) or not 0 <= soc < child.soc_objetivo:
        raise ValueError('SOC inicial debe estar entre 0 y el objetivo interno (excluido).')
    reason = motivo_denegacion(child.config, tag)
    if reason:
        raise ValueError('Usuario no autorizado: ' + reason)
    if (child.transaccion_activa is not None or child.stop_pendiente is not None
            or child.inicio_programado or child.detencion_programada):
        raise ValueError('El conector todavia tiene una sesion u operacion pendiente.')
    child.potencia_asignada_kw = 0.0
    child.perfil_carga_id = None
    child.soc_actual = soc
    child.energia_sesion_wh = 0.0
    child.energia_monotonic = None
    child.tiempo_sesion_simulado_s = 0.0
    child.id_tag_activo = None


async def serve(equipment, station):
    """Supervisar el buzon sin interrumpir la comunicacion OCPP del equipo."""
    from datos_control import append_json, iso
    while True:
        try:
            await _serve(equipment, station)
            return
        except Exception as exc:
            record = dict(wall_utc=iso(time.time()), equipment_id=station,
                          error=repr(exc), traceback=traceback.format_exc(),
                          event='reinicio_buzon_local', retry_s=1)
            print(station, 'fallo del buzon local; reintento en 1 s:', repr(exc), flush=True)
            try:
                append_json(ROOT/'registros/fallos_buzon_vehiculos.ndjson', record)
            except OSError:
                traceback.print_exc()
            await asyncio.sleep(1)


async def _serve(equipment, station):
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    instance = uuid.uuid4().hex
    status = DIRECTORY / (station + '.status.json')
    request = DIRECTORY / (station + '.request.json')
    reply = DIRECTORY / (station + '.reply.json')
    try:
        while True:
            write_json(status, dict(instance=instance, updated=time.time(),
                       connectors={str(n): dict(transaction=c.transaccion_activa,
                           busy=bool(c.inicio_programado or c.detencion_programada or c.stop_pendiente is not None),
                           target_soc=c.soc_objetivo, access=c.config.get('acceso'))
                           for n, c in equipment.connectors.items()}))
            if request.exists():
                raw = request.read_text(encoding='utf-8')
                request.unlink()
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError('Solicitud local debe ser un objeto JSON')
                result = dict(id=data.get('id'), instance=instance, ok=False)
                try:
                    if data.get('instance') != instance or time.time() > data['expires']:
                        raise ValueError('Orden caducada o de otra conexion del simulador.')
                    child = equipment.connectors[int(data['connector'])]
                    prepare(child, data['tag'], data['soc'])
                    result['ok'] = True
                except (ValueError, KeyError, TypeError) as exc:
                    result['error'] = str(exc)
                write_json(reply, result)
            await asyncio.sleep(.5)
    finally:
        try:
            write_json(status, dict(instance=instance, updated=0, connectors={}))
        except OSError:
            # Conservar la excepcion original; el estado anterior caduca por edad.
            traceback.print_exc()
