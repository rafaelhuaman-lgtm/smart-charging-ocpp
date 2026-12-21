"""Minimos por llegada, adicional FIFO de necesidad y sobrante ponderado.

Las potencias son techos: no obligan a una bateria a consumir el minimo.
"""
import csv
import json
import math
from pathlib import Path
from topologia import groups, validate_targets

CONFIG_DIR = Path(__file__).resolve().parents[1] / 'configuracion'


def number(value, name, low=0, high=math.inf):
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError('Valor invalido: ' + name)
    return value


def load_policy(path=None):
    policy = json.loads(Path(path or CONFIG_DIR / 'reparto.json').read_text(encoding='utf-8'))
    for mode, dominant in [('with_soc', 'soc'), ('without_soc', 'energy')]:
        weights = policy[mode]
        if set(weights) != {'energy', 'user', 'age', 'soc'}:
            raise ValueError('Se requieren pesos energy, user, age y soc')
        for k, v in weights.items():
            number(v, k, 0, 1)
        if abs(sum(weights.values()) - 1) > 1e-9 or weights[dominant] <= .5:
            raise ValueError('Pesos deben sumar 1 y el factor principal superar 0.5')
        if mode == 'without_soc' and weights['soc'] != 0:
            raise ValueError('Sin SOC su peso debe ser cero')
    for k in ('energy_scale_kwh', 'age_scale_s'):
        number(policy[k], k, 1e-9)
    for k in ('user_priority_enabled', 'required_energy_first'):
        if k in policy and not isinstance(policy[k], bool):
            raise ValueError('Politica debe ser booleana: ' + k)
    if policy.get('required_energy_order', 'weighted') not in ('weighted', 'fifo'):
        raise ValueError('Orden de necesidad invalido')
    return policy


def load_users(path=None):
    with Path(path or CONFIG_DIR / 'usuarios.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    users = {}
    for row in rows:
        tag = row['id_tag'].strip()
        if not tag or tag in users:
            raise ValueError('id_tag vacio o duplicado')
        target = row.get('required_energy_kwh', '').strip()
        km = row.get('required_km', '').strip()
        consumption = row.get('consumption_kwh_per_100km', '').strip()
        efficiency = row.get('charging_efficiency', '').strip()
        if target and (km or consumption or efficiency):
            raise ValueError('Elegir energia directa o conversion desde km: ' + tag)
        required = number(target, 'energia requerida', 1e-9) if target else None
        if km or consumption or efficiency:
            if not all((km, consumption, efficiency)):
                raise ValueError('Conversion requiere km, kWh/100km y eficiencia: ' + tag)
            required = number(km, 'km', 1e-9) * number(consumption, 'kWh/100km', 1e-9) / 100 / number(efficiency, 'eficiencia', 1e-9, 1)
        users[tag] = {'name': row['name'], 'priority': number(row['priority'], 'prioridad usuario', 0, 1),
                      'required_energy_kwh': required,
                      'required_km': float(km) if km else None,
                      'consumption_kwh_per_100km': float(consumption) if consumption else None,
                      'charging_efficiency': float(efficiency) if efficiency else None,
                      'requirement_source': 'km_estimated' if km else 'declared_kwh' if target else 'unspecified'}
    return users


def allocate_intelligent(configs, measured, budget, policy, users):
    """Resolucion 0.1 W. Necesidad FIFO o politica historica ponderada, sin subminimos.

    Admision: mayor antiguedad, luego identificador estable. No hay componente
    de espera sin carga ni hora de salida. No se optimiza el numero de admitidos.
    """
    budget = number(budget, 'budget')
    mapping, shared = groups(configs)
    group_left = {s: math.floor(v['max_kw']*10000+1e-8) for s,v in shared.items()}
    group_count = {s: 0 for s in shared}
    remaining = math.floor(budget * 10000 + 1e-8)
    details, minima, maxima = {}, {}, {}
    for box, row in measured.items():
        cfg = configs[box]
        minimum = number(cfg['potencia_min_kw'], 'minimo ' + box, 1e-9)
        maximum = number(cfg['potencia_max_kw'], 'maximo ' + box, minimum)
        effective = number(cfg.get('potencia_disponible_kw', maximum), 'techo efectivo ' + box, 0, maximum)
        maximum = effective if effective >= minimum else 0
        minima[box] = math.ceil(minimum * 10000 - 1e-8)
        maxima[box] = math.floor(maximum * 10000 + 1e-8)
        if maximum > 0 and minima[box] > maxima[box]:
            raise ValueError('Rango no representable a 0.1 W: ' + box)
        if row.get('session_energy_kwh') is None or row.get('session_age_s') is None:
            raise ValueError('Reparto inteligente requiere energia y antiguedad de sesion: ' + box)
        energy = number(row.get('request_energy_kwh',row['session_energy_kwh']), 'energia ' + box)
        age = number(row['session_age_s'], 'antiguedad ' + box)
        tag = row.get('id_tag')
        if tag not in users:
            raise ValueError('Usuario no registrado en configuracion/usuarios.csv: ' + str(tag))
        user = users[tag]
        soc = row.get('soc_percent') if cfg.get('reporta_soc', False) else None
        try:
            soc = number(soc, 'soc ' + box, 0, 100) if soc is not None else None
        except (TypeError, ValueError):
            soc = None
        mode = 'without_soc' if soc is None else 'with_soc'
        weights = policy[mode]
        components = {
            'energy': 1 / (1 + energy / policy['energy_scale_kwh']),
            'user': user['priority'] if policy.get('user_priority_enabled', True) else 0.5,
            'age': age / (age + policy['age_scale_s']),
            'soc': None if soc is None else 1 - soc / 100,
        }
        weighted = {k: (v * weights[k] if v is not None else 0) for k, v in components.items()}
        details[box] = {'id_tag': tag, 'user_name': user['name'], 'user_priority': user['priority'],
                        'session_energy_kwh': row['session_energy_kwh'], 'request_energy_kwh': energy, 'session_age_s': age,
                        'soc_used_percent': soc, 'soc_source': 'fresh_measurement' if soc is not None else 'unavailable',
                        'priority_mode': mode, 'effective_weights': dict(weights),
                        'charge_type': cfg.get('tipo_carga'), 'minimum_kw': minima[box]/10000,
                        'evse_maximum_kw': cfg['potencia_max_kw'],
                        'maximum_kw': maxima[box]/10000, 'components': components,
                        'weighted_components': weighted, 'score': sum(weighted.values())}
        required = user.get('required_energy_kwh')
        details[box].update(required_energy_kwh=required,
                            pending_energy_kwh=max(0.0, required-energy) if required else None,
                            required_km=user.get('required_km'),
                            effective_user_priority_enabled=policy.get('user_priority_enabled', True),
                            fulfillment=min(1.0, energy / required) if required else None,
                            requirement_source=user.get('requirement_source', 'unspecified'),
                            need_pending=bool(required and energy < required))
    priority_need = policy.get('required_energy_first', False)
    # Admitir minimos por llegada, independientemente de energia o peso.
    fifo = priority_need and policy.get('required_energy_order', 'weighted') == 'fifo'
    for b, detail in details.items():
        detail['fifo_age_s'] = number(measured[b].get('fifo_age_s',detail['session_age_s']), 'turno '+b)
    rank_age = 'fifo_age_s' if fifo else 'session_age_s'
    arrival = sorted(details, key=lambda b: (-details[b][rank_age], b))
    out = {b: 0 for b in details}
    for rank, b in enumerate(arrival, 1):
        g = mapping[b]
        details[b].update(admission_rank=rank, need_fifo_rank=None,
                          allocation_stage='weighted_surplus')
        if (maxima[b] >= minima[b] and minima[b] <= min(remaining, group_left[g])
                and group_count[g] < shared[g]['slots']):
            out[b] = minima[b]
            remaining -= minima[b]
            group_left[g] -= minima[b]
            group_count[g] += 1
    pending = [b for b in arrival if details[b]['need_pending']] if fifo else []
    ordinary = [b for b in arrival if b not in pending]
    # Los pendientes reciben el adicional FIFO, sin quitar minimos ya concedidos.
    for rank, b in enumerate(pending, 1):
        details[b].update(need_fifo_rank=rank, allocation_stage='required_fifo')
        if not out[b]:
            continue
        g = mapping[b]
        grant = min(maxima[b]-out[b], remaining, group_left[g])
        out[b] += grant
        remaining -= grant
        group_left[g] -= grant
    order = arrival
    active = [b for b in (ordinary if fifo else order)
              if out[b] and out[b] < maxima[b] and group_left[mapping[b]] > 0]
    # Reparto proporcional con saturacion: redistribuye lo que un equipo no admite.
    while active and remaining:
        eligible = active
        if priority_need and any(details[b]['need_pending'] for b in active):
            active = [b for b in active if details[b]['need_pending']]
        weights = {b: details[b]['score'] for b in active}
        if sum(weights.values()) == 0:
            weights = {b: 1 for b in active}
        active = [b for b in active if weights[b] > 0]
        scale = min(remaining / sum(weights.values()), min((maxima[b]-out[b])/weights[b] for b in active))
        for g in shared:
            weight = sum(weights[b] for b in active if mapping[b] == g)
            if weight:
                scale = min(scale, group_left[g]/weight)
        grants = {b: min(maxima[b]-out[b], math.floor(scale*weights[b] + 1e-9)) for b in active}
        if not any(grants.values()):
            # Agotar el residuo del grupo saturado permite seguir en otros equipos.
            tight = min({mapping[b] for b in active}, key=lambda g:
                        group_left[g]/sum(weights[b] for b in active if mapping[b]==g))
            grants[next(b for b in active if mapping[b]==tight)] = 1
        for b, grant in grants.items():
            out[b] += grant
            remaining -= grant
            group_left[mapping[b]] -= grant
        active = [b for b in eligible if out[b] < maxima[b] and group_left[mapping[b]] > 0]
    targets = {b: units / 10000 for b, units in out.items()}
    for b in details:
        details[b].update(admitted=bool(out[b]), target_kw=targets[b], surplus_kw=max(0,targets[b]-minima[b]/10000),
                          demand_enabled=maxima[b] >= minima[b])
    needed = sum(minima[b] for b in minima if maxima[b] >= minima[b])
    all_fit = needed <= math.floor(budget*10000+1e-8) and all(
        sum(minima[b] for b in minima if mapping[b]==g and maxima[b]>=minima[b]) <= math.floor(v['max_kw']*10000+1e-8)
        and sum(1 for b in minima if mapping[b]==g and maxima[b]>=minima[b]) <= v['slots'] for g,v in shared.items())
    equipment = validate_targets(configs, targets)
    return targets, {'method': 'arrival_minima_then_required_fifo_then_weighted_surplus' if fifo else 'minimum_then_weighted_surplus', 'required_energy_first': priority_need,
                     'required_energy_order': policy.get('required_energy_order', 'weighted'),
                     'all_minima_feasible': all_fit, 'equipment_limits': equipment,
                     'sum_minima_kw': needed/10000, 'unallocated_kw': max(0,budget-sum(targets.values())),
                     'order': order, 'sessions': details}
