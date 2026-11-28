"""Identidad de conector y restricciones compartidas; sin datos futuros del EV."""
import math
import re


def connector_key(equipment, connector):
    if not isinstance(equipment, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', equipment):
        raise ValueError('Identificador de equipo invalido')
    if isinstance(connector, bool) or not isinstance(connector, int) or not 1 <= connector <= 1000:
        raise ValueError('Conector debe ser entero entre 1 y 1000')
    return equipment if connector == 1 else f'{equipment}/C{connector}'


def groups(configs):
    mapping, limits = {}, {}
    for key, cfg in configs.items():
        station = cfg.get('equipment_id', key)
        maximum = float(cfg.get('equipment_max_kw', cfg['potencia_max_kw']))
        slots = cfg.get('max_active_connectors', 1)
        if not math.isfinite(maximum) or maximum <= 0 or isinstance(slots, bool) or not isinstance(slots, int) or slots < 1:
            raise ValueError('Limite compartido invalido: ' + station)
        limit = {'max_kw': maximum, 'slots': slots}
        if station in limits and limits[station] != limit:
            raise ValueError('Configuracion compartida incoherente: ' + station)
        limits[station] = limit
        mapping[key] = station
    return mapping, limits


def validate_targets(configs, targets):
    mapping, limits = groups(configs)
    totals, counts = {}, {}
    for key, value in targets.items():
        if key not in configs or not math.isfinite(value) or not 0 <= value <= configs[key]['potencia_max_kw'] + 1e-8:
            raise ValueError('Objetivo de conector invalido: ' + key)
        station = mapping[key]
        totals[station] = totals.get(station, 0) + value
        counts[station] = counts.get(station, 0) + (value > 0)
    for station, total in totals.items():
        if total > limits[station]['max_kw'] + 1e-8 or counts[station] > limits[station]['slots']:
            raise ValueError('Objetivo excede limite compartido: ' + station)
    return {s: dict(limit, assigned_kw=totals.get(s, 0)) for s, limit in limits.items()}
