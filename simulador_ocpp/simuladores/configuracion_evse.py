"""Componer infraestructura y escenario EV exclusivamente para simuladores."""
import json
import math
from pathlib import Path
from infraestructura import DEFAULT, SIMULATION_FIELDS, obtener_infraestructura, positive


def obtener_configuraciones(path=None, simulation_path=None):
    infrastructure = Path(path or DEFAULT)
    configs = obtener_infraestructura(infrastructure)
    if simulation_path is None:
        if not infrastructure.stem.startswith('infraestructura'):
            raise ValueError('Indicar --simulacion para una infraestructura con nombre personalizado')
        simulation_path = infrastructure.with_name(infrastructure.name.replace('infraestructura', 'simulacion', 1))
    data = json.loads(Path(simulation_path).read_text(encoding='utf-8-sig'))
    if data.get('version') != 1 or not isinstance(data.get('conectores'), dict):
        raise ValueError('Simulacion version 1 con mapa de conectores requerida')
    scenarios = data['conectores']
    if set(scenarios) != {c['id'] for c in configs}:
        raise ValueError('Los conectores de simulacion deben coincidir exactamente con la infraestructura')
    result = []
    for cfg in configs:
        s = scenarios[cfg['id']]
        if not isinstance(s, dict) or set(s) - SIMULATION_FIELDS:
            raise ValueError('Simulacion contiene campos desconocidos o intenta alterar infraestructura')
        for key in ['capacidad_kwh', 'intervalo_medicion_segundos', 'intervalo_heartbeat_segundos', 'watchdog_s', 'factor_aceleracion']:
            positive(s[key], key)
        for key in ['soc_inicial', 'soc_objetivo', 'eficiencia_carga', 'potencia_inicial_kw']:
            value = s[key]
            if isinstance(value, bool) or not isinstance(value, (int,float)) or not math.isfinite(value):
                raise ValueError('Parametro simulado no finito: ' + key)
        if not (0 <= s['soc_inicial'] < s['soc_objetivo'] <= 100 and
                0 < s['eficiencia_carga'] <= 1 and 0 <= s['potencia_inicial_kw'] <= cfg['potencia_max_kw']):
            raise ValueError('SOC, eficiencia o potencia inicial invalidos')
        if not isinstance(s.get('demo_id_tag'), str) or not s['demo_id_tag'].strip():
            raise ValueError('Identificador ficticio requerido para simulacion')
        result.append(dict(cfg, **s))
    return result


def obtener_configuraciones_validacion(path=None, simulation_path=None):
    """Banco OCPP a tiempo real y arranque sin potencia; no configura hardware."""
    return [dict(c, factor_aceleracion=1.0, potencia_inicial_kw=0.0)
            for c in obtener_configuraciones(path, simulation_path)]
