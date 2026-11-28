"""Contrato de equipos reales, sin baterias ni parametros de simulacion."""
import json
import math
from pathlib import Path
from topologia import connector_key, groups

DEFAULT = Path(__file__).resolve().parents[1] / 'configuracion/infraestructura.json'
SIMULATION_FIELDS = frozenset({'capacidad_kwh', 'soc_inicial', 'soc_objetivo',
    'eficiencia_carga', 'modelo_ev', 'demo_id_tag', 'factor_aceleracion',
    'potencia_inicial_kw', 'watchdog_s', 'intervalo_medicion_segundos', 'intervalo_heartbeat_segundos'})


def positive(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError('Valor positivo finito requerido: ' + name)
    return value


def obtener_infraestructura(path=None):
    data = json.loads(Path(path or DEFAULT).read_text(encoding='utf-8-sig'))
    if data.get('version') != 1 or not isinstance(data.get('equipos'), list) or not data['equipos']:
        raise ValueError('Infraestructura version 1 con equipos requerida')
    configs, seen = [], set()
    for equipment in data['equipos']:
        station, connectors = equipment['id'], equipment['conectores']
        connector_key(station, 1)
        if station in seen or not isinstance(connectors, list) or not connectors:
            raise ValueError('Equipo duplicado o sin conectores')
        seen.add(station)
        maximum = positive(equipment['potencia_max_kw'], 'potencia compartida')
        slots = equipment['max_conectores_activos']
        if type(slots) is not int or not 1 <= slots <= len(connectors):
            raise ValueError('Cantidad de conectores activos invalida')
        ids = set()
        for item in connectors:
            if SIMULATION_FIELDS.intersection(item):
                raise ValueError('Mover parametros ficticios a simulacion.json: ' + ', '.join(sorted(SIMULATION_FIELDS.intersection(item))))
            c = dict(item)
            connector = c['connector_id']; key = connector_key(station, connector)
            if connector in ids:
                raise ValueError('Conector duplicado: ' + key)
            ids.add(connector)
            minimum = positive(c['potencia_min_kw'], 'potencia_min_kw')
            nominal = positive(c['potencia_max_kw'], 'potencia_max_kw')
            if minimum > nominal or minimum > maximum:
                raise ValueError('Minimo supera capacidad fisica')
            if 'reporta_soc' in c and type(c['reporta_soc']) is not bool:
                raise ValueError('reporta_soc debe ser booleano')
            c.setdefault('reporta_soc', False)
            c.update(id=key, equipment_id=station, equipment_max_kw=maximum, max_active_connectors=slots)
            configs.append(c)
    groups({c['id']: c for c in configs})
    return configs
