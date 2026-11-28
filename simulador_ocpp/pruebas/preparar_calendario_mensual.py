"""Materializa las solicitudes Trondheim y su ocupacion prevista, sin inventar entregas."""
import argparse
import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from datos_control import ROOT, iso, digest, write_json
from asignacion_inteligente import load_users
from configuracion_evse import obtener_configuraciones_validacion
from acceso import motivo_denegacion
from validar_mes_trondheim import read_sessions, TrondheimBackend


def read_calendar(path, users, start, stop, configs):
    """Lee solo entradas del ensayo. Las salidas no se entregan al controlador."""
    with Path(path).open(encoding='utf-8-sig', newline='') as f:
        records = list(csv.DictReader(f, delimiter=';'))
    sessions = []
    points={(c.get('equipment_id',c['id']),str(c.get('connector_id',1))):c for c in configs}
    for index,r in enumerate(records,1):
        sid, tag = str(index), r['id_tag']
        if tag not in users or r['usuario']!=users[tag]['name']:
            raise ValueError('Usuario/idTag no coincide con usuarios.csv: ' + tag)
        cfg=points.get((r['evse'],r['conector']))
        if cfg is None or motivo_denegacion(cfg,tag) is not None:
            raise ValueError('Punto inexistente o acceso no autorizado: '+tag)
        dates = [datetime.fromisoformat(r[k]) for k in ('entrada', 'salida')]
        if any(d.tzinfo is None for d in dates):
            raise ValueError('Las fechas deben incluir zona horaria')
        arrival, departure = [d.timestamp() for d in dates]
        if departure <= arrival or not (arrival < stop and departure > start):
            raise ValueError('Sesion fuera del periodo o estancia invalida: ' + sid)
        sessions.append(dict(source_session=sid,id_tag=tag,requested_point=cfg['id'],
                             arrival=arrival,departure=departure,target_kwh=0))
    sessions.sort(key=lambda s:(s['arrival'],int(s['source_session'])))
    ends={}
    for s in sessions:
        for key in (('usuario',s['id_tag']),('punto',s['requested_point'])):
            if ends.get(key,float('-inf'))>s['arrival']:
                raise ValueError('Conexiones superpuestas: '+str(key))
            ends[key]=s['departure']
    return sessions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, default=Path.home()/'OneDrive/Documentos/Proyecto de titulacion simulacion')
    parser.add_argument('--output', type=Path, default=ROOT/'datos/sesiones/trondheim_30dias')
    parser.add_argument('--infraestructura', type=Path)
    parser.add_argument('--simulacion', type=Path)
    args = parser.parse_args()
    source = args.source_dir/'Dataset 1_EV charging reports.csv'
    mapping = args.source_dir/'configuracion_simulacion/asignaciones_trondheim.csv'
    manifest = json.loads((ROOT/'datos/actual/escenario.json').read_text(encoding='utf-8'))
    original_start = datetime(2019, 11, 1, tzinfo=ZoneInfo('Europe/Oslo')).timestamp()
    original_stop = original_start + 30*86400
    start = datetime(2019, 11, 1, tzinfo=ZoneInfo(manifest['timezone'])).timestamp()+manifest['offset_s']
    stop = start + 30*86400
    sessions, exclusions = read_sessions(source, mapping, original_start, original_stop)
    users = load_users()
    configs = obtener_configuraciones_validacion(args.infraestructura, args.simulacion)
    config_map = {c['id']: c for c in configs}
    for s in sessions:
        s['source_arrival_utc'], s['source_departure_utc'] = iso(s['arrival']), iso(s['departure'])
        s['arrival'] += start-original_start
        s['departure'] += start-original_start
        if s['id_tag'] not in users:
            raise ValueError('Usuario sin registro: '+s['id_tag'])
    # La admision depende de ocupacion y acceso, nunca de energia ni prioridades.
    backend = TrondheimBackend(configs, sessions)
    for t in sorted({s[k] for s in sessions for k in ('arrival', 'departure')}):
        backend.advance(t)
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    fields = ['id_tag','usuario','entrada','salida','evse','conector']
    with (output/'calendario_mensual.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fields, delimiter=';')
        writer.writeheader()
        for s in backend.outcomes:
            if not s['admitted']:
                continue
            u = users[s['id_tag']]
            cfg = config_map.get(s.get('box'), {})
            writer.writerow(dict(id_tag=s['id_tag'],usuario=u['name'],
                entrada=iso(s['arrival']),salida=iso(s['departure']),
                evse=cfg.get('equipment_id',s['box']),conector=cfg.get('connector_id',1)))
    info = dict(simulation_start=iso(start),simulation_stop_exclusive=iso(stop),interval_s=10,
                timezone=manifest['timezone'],source_start=iso(original_start),source_stop_exclusive=iso(original_stop),
                requests=len(sessions),expected_admitted=sum(s['admitted'] for s in backend.outcomes),
                reasons=dict(Counter(s['reason'] for s in backend.outcomes)),
                source_sha256=digest(source),mapping_sha256=digest(mapping),
                users_sha256=digest(ROOT/'configuracion/usuarios.csv'),infrastructure=configs,
                calendar_sha256=digest(output/'calendario_mensual.csv'))
    info['format_version']=2
    info['meaning']='Conexiones admitidas y puntos fijados; no solicitudes rechazadas. Horas UTC.'
    write_json(output/'calendario.json',info)
    write_json(output/'exclusiones_fuente.json',exclusions)
    (output/'LEEME.txt').write_text(
        'CALENDARIO MENSUAL DE CONEXIONES\n\n'
        'Columnas: id_tag;usuario;entrada;salida;evse;conector.\n'
        'Entrada y salida incluyen fecha completa y zona UTC (+00:00), igual que el panel.\n'
        'La estancia se calcula por diferencia; no se duplica en otra columna.\n'
        'La energia requerida se consulta en configuracion/usuarios.csv mediante el idTag.\n'
        'No hay datos de bateria ni energia historica en este archivo.\n'
        'Cada fila representa una conexion efectiva con un punto fijado.\n'
        'Se conservaron 205 conexiones de las 267 solicitudes originales adaptadas.\n'
        'Las 62 solicitudes sin punto libre no son conexiones; el recuento esta en calendario.json.\n'
        'El lector comprueba permisos, puntos, fechas y ausencia de superposiciones por usuario o conector.\n'
        'Si cambia la infraestructura debe regenerarse el calendario o adaptar explicitamente sus puntos.\n'
        'La procedencia de Trondheim y las huellas de los archivos quedan separadas en calendario.json.\n\n'
        'Ejecutar desde simulador_ocpp:\n'
        'python ejecutar.py validar-mes --calendar datos/sesiones/trondheim_30dias/calendario_mensual.csv\n'
        'El calendario activa demanda simulada durante la estancia, sin modelar bateria ni enlace EV-EVSE.\n'
        'El banco aun necesita producir consumo y contadores ficticios para probar el controlador.\n'
        'Los limites de aceptacion del banco se mantienen en su configuracion, no en el calendario.\n'
        'Solo el reproductor conoce las futuras salidas. El controlador recibe las sesiones presentes.\n'
        'La energia entregada y las asignaciones son resultados del ensayo y se muestran en el panel.\n',encoding='utf-8')
    print(json.dumps(info,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
