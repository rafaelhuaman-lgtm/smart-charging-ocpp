"""Ocupacion conocida del replay: sesiones admitidas, nunca potencia > 0."""
import json
from datetime import datetime


def seconds(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def load_occupancy(folder):
    cfg_path, sessions_path = folder/'config.json', folder/'sesiones.json'
    if not cfg_path.exists() or not sessions_path.exists():
        return {'available': False, 'reason': 'Sin registro completo de entradas/salidas; no se deduce disponibilidad de MeterValues.'}
    summary_path = folder/'resumen.json'
    if not summary_path.exists():
        return {'available': False, 'reason': 'Ensayo sin cierre verificado; no declarar libres horas futuras.'}
    summary = json.loads(summary_path.read_text(encoding='utf-8'))
    if summary.get('execution_error'):
        return {'available': False, 'reason': 'Ensayo incompleto: no se infiere ocupacion del periodo restante.'}
    cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
    if cfg.get('backend') != 'demo' or 'simulation_stop_exclusive' not in cfg:
        return {'available': False, 'reason': 'Este ensayo no contiene el registro de ocupacion del replay Trondheim.'}
    start, end = seconds(cfg['simulation_start']), seconds(cfg['simulation_stop_exclusive'])
    configs = cfg['evse_configuration']
    if isinstance(configs, dict): configs = list(configs.values())
    connectors = [{'id': c['id'], 'equipment_id': c.get('equipment_id',c['id'].split('/C')[0]),
                   'connector_id': c.get('connector_id',1)} for c in configs]
    sessions = json.loads(sessions_path.read_text(encoding='utf-8'))
    intervals = []
    for row in sessions:
        if not row.get('admitted'): continue
        a = max(start, seconds(row['connected_at']))
        b = min(end, seconds(row['closed_at']) if row.get('closed_at') else end)
        if b > a:
            intervals.append(dict(connector=row['box'], start=a, end=b,
                                  user=row['id_tag'], session=row['source_session']))
    for connector in connectors:
        spans = sorted((r['start'],r['end']) for r in intervals if r['connector']==connector['id'])
        if any(b > c for (_,b),(c,_) in zip(spans,spans[1:])):
            raise ValueError('Solapamiento de ocupacion en '+connector['id'])
    return dict(available=True,start=start,end=end,timezone='UTC',connectors=connectors,
                intervals=intervals,source='Entradas y salidas efectivas del replay Trondheim; sesiones admitidas',
                caveat='1 ocupado, aunque no consuma; 0 libre dentro del periodo registrado. Fuera del ensayo: desconocido. No es evidencia de ocupacion fisica real.')
