"""Baselines del ensayo: FIFO puro y ponderacion sin reserva inicial de minimos.

La necesidad energetica del usuario nunca interviene en estas decisiones.
El minimo tecnico sigue siendo una restriccion (cero o al menos el minimo),
no una garantia de asignacion a todos. No cambia el controlador de produccion.
"""
import math
from asignacion_inteligente import number
from topologia import groups, validate_targets


def allocate_baseline(configs, measured, budget, policy, users, method):
    if method not in ('fifo_puro', 'ponderado_puro'):
        raise ValueError('Metodo de comparacion desconocido: ' + str(method))
    budget = number(budget, 'presupuesto')
    units = math.floor(budget * 10000 + 1e-8)
    mapping, shared = groups(configs)
    group_caps = {g: math.floor(c['max_kw'] * 10000 + 1e-8) for g,c in shared.items()}
    detail, minima, maxima = {}, {}, {}
    for b,r in measured.items():
        c = configs[b]
        minimum = number(c['potencia_min_kw'], 'minimo', 1e-9)
        nominal = number(c['potencia_max_kw'], 'maximo', minimum)
        effective = number(c.get('potencia_disponible_kw', nominal), 'techo', 0, nominal)
        minima[b] = math.ceil(minimum * 10000 - 1e-8)
        maxima[b] = math.floor(effective * 10000 + 1e-8) if effective >= minimum else 0
        age = number(r['session_age_s'], 'antiguedad')
        energy = number(r['session_energy_kwh'], 'energia')
        tag = r.get('id_tag')
        if tag not in users:
            raise ValueError('Usuario desconocido: ' + str(tag))
        user = users[tag]
        soc = r.get('soc_percent') if c.get('reporta_soc', False) else None
        try:
            soc = number(soc, 'soc', 0, 100) if soc is not None else None
        except (TypeError, ValueError):
            soc = None
        mode = 'without_soc' if soc is None else 'with_soc'
        components = {'energy': 1 / (1 + energy / policy['energy_scale_kwh']),
                      'user': user['priority'] if policy.get('user_priority_enabled', True) else .5,
                      'age': age / (age + policy['age_scale_s']),
                      'soc': 0 if soc is None else 1 - soc / 100}
        score = sum(components[k] * policy[mode][k] for k in components)
        detail[b] = dict(id_tag=tag, session_age_s=age, session_energy_kwh=energy,
                         score=score, components=components, minimum_kw=minimum,
                         maximum_kw=maxima[b] / 10000, evse_maximum_kw=nominal,
                         allocation_stage=method, need_fifo_rank=None)
    arrival = sorted(detail, key=lambda b: (-detail[b]['session_age_s'], b))
    output = {b: 0 for b in arrival}
    excluded = []
    if method == 'fifo_puro':
        left, remaining, counts = dict(group_caps), units, {g:0 for g in shared}
        for b in arrival:
            g = mapping[b]
            grant = min(maxima[b], remaining, left[g])
            if grant >= minima[b] and counts[g] < shared[g]['slots']:
                output[b] = grant
                remaining -= grant
                left[g] -= grant
                counts[g] += 1
    else:
        rank = sorted(arrival, key=lambda b: (-detail[b]['score'], -detail[b]['session_age_s'], b))
        candidates = [b for b in rank if maxima[b] >= minima[b]]
        while candidates:
            # Limites de simultaneidad: mayor peso; empate por llegada e ID.
            counts, admitted = {g:0 for g in shared}, []
            for b in candidates:
                g = mapping[b]
                if counts[g] < shared[g]['slots']:
                    admitted.append(b)
                    counts[g] += 1
            trial = _weighted(admitted, units, maxima, mapping, group_caps, detail)
            too_small = [b for b in admitted if 0 < trial[b] < minima[b]]
            if not too_small:
                output.update(trial)
                break
            # Eliminar la menor prioridad inviable y recalcular desde cero.
            drop = max(too_small, key=lambda b: rank.index(b))
            candidates.remove(drop)
            excluded.append(drop)
    targets = {b:p / 10000 for b,p in output.items()}
    equipment = validate_targets(configs, targets)
    assert sum(output.values()) <= units
    for b,p in output.items():
        assert p == 0 or minima[b] <= p <= maxima[b]
        detail[b].update(target_kw=targets[b], admitted=p > 0)
    return targets, dict(method=method, required_energy_first=False,
                         minimum_reservation=False, order=arrival, sessions=detail,
                         equipment_limits=equipment, excluded_subminimum=excluded,
                         unallocated_kw=max(0, budget-sum(targets.values())))


def _weighted(ids, budget, maxima, mapping, group_caps, details):
    output = {b:0 for b in ids}
    left = dict(group_caps)
    active = list(ids)
    while active and budget:
        weights = {b:details[b]['score'] for b in active}
        if not sum(weights.values()):
            weights = {b:1 for b in active}
        active = [b for b in active if weights[b] > 0]
        scale = min(budget/sum(weights[b] for b in active),
                    min((maxima[b]-output[b])/weights[b] for b in active))
        for g in left:
            weight = sum(weights[b] for b in active if mapping[b] == g)
            if weight:
                scale = min(scale, left[g]/weight)
        grants = {b:min(maxima[b]-output[b], math.floor(scale*weights[b]+1e-9)) for b in active}
        if not any(grants.values()):
            tight = min({mapping[b] for b in active}, key=lambda g:left[g]/sum(weights[b] for b in active if mapping[b]==g))
            grants[next(b for b in active if mapping[b]==tight)] = 1
        for b,p in grants.items():
            output[b] += p
            budget -= p
            left[mapping[b]] -= p
        active = [b for b in active if output[b] < maxima[b] and left[mapping[b]] > 0]
    return output
