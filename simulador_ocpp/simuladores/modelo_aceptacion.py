"""Curva EV sintetica para pruebas, no inferida de Trondheim ni modelo termico fisico.

max_kw es limite EV referido al mismo punto de medida de potencia que el EVSE.
El controlador NO recibe este estado ni consulta esta funcion.
"""
import math


def acceptance_limit(config, soc, target, elapsed_s=0):
    if soc >= target:
        return 0.0
    model = config.get('modelo_ev', {})
    maximum = float(model.get('max_kw', config['potencia_max_kw']))
    thermal = float(model.get('thermal_factor', 1))
    start = float(model.get('taper_start_soc', 100))
    end = float(model.get('taper_end_soc', 100))
    fraction = float(model.get('end_fraction', .1))
    if (any(not math.isfinite(v) for v in [maximum, thermal, start, end, fraction])
            or maximum <= 0 or not 0 <= thermal <= 1 or not 0 <= start <= end <= 100
            or not 0 <= fraction <= 1):
        raise ValueError('Modelo EV sintetico invalido')
    previous = -1
    for event in model.get('thermal_events', []):
        when, factor = float(event['after_s']), float(event['factor'])
        if not math.isfinite(when) or not math.isfinite(factor) or when < 0 or when <= previous or not 0 <= factor <= 1:
            raise ValueError('Eventos termicos sinteticos invalidos')
        previous = when
        if elapsed_s >= when:
            thermal = factor
    taper = 1.0
    if end > start and soc > start:
        taper = max(fraction, 1 - (1-fraction) * (soc-start)/(end-start))
    return max(0, maximum * thermal * taper)
