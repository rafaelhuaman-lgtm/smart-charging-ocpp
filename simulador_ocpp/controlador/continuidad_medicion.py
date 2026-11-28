"""Cobertura experimental breve ante huecos; nunca fabrica mediciones."""
import json
import math
from pathlib import Path


def load_continuity_policy(path=None):
    path = Path(path or Path(__file__).resolve().parents[1] / 'configuracion/continuidad.json')
    return validate_policy(json.loads(path.read_text(encoding='utf-8')))


def validate_policy(policy):
    if set(policy) != {'max_missing_s', 'minimum_growth_kw_per_s'} or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
            for v in policy.values()):
        raise ValueError('Politica de continuidad invalida')
    return dict(policy)


def degraded_reserve(last_reserve, age_s, horizon_s, policy):
    # El horizonte normal ya cubre la reaccion; solo se agrega la antiguedad.
    # Escalado empirico, NO cota fisica garantizada de la demanda desconocida.
    extra = age_s * max(policy['minimum_growth_kw_per_s'], last_reserve / horizon_s)
    return last_reserve + extra, extra
