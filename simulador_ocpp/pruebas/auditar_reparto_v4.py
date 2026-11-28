"""Auditar limites y pesos de un ensayo registrado; no envia ordenes a SteVe."""
import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'controlador'))
from topologia import validate_targets


def audit(folder):
    cfg = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
    policy = cfg['allocation_policy']
    if policy['version'] != 4:
        raise ValueError('Este auditor requiere politica v4')
    configs = {c['id']: c for c in cfg['evse_configuration']}
    states = [json.loads(line) for line in (folder / 'ciclos.ndjson').read_text(encoding='utf-8').splitlines()]
    events = [json.loads(line) for line in (folder / 'operaciones.ndjson').read_text(encoding='utf-8').splitlines()]
    errors, counters = [], {}
    for s in states:
        cycle = s['cycle']
        desired = s.get('desired_targets_kw', {})
        if sum(desired.values()) > s.get('budget_kw', 0) + 1e-6:
            errors.append([cycle, 'presupuesto deseado excedido'])
        try:
            validate_targets(configs, desired)
        except ValueError as exc:
            errors.append([cycle, str(exc)])
        for box, d in s.get('allocation', {}).get('sessions', {}).items():
            p = desired.get(box, 0)
            if p > d['maximum_kw'] + 1e-6 or (p > 0 and p < d['minimum_kw'] - 1e-6):
                errors.append([cycle, box, 'techo o minimo infringido'])
            age = d['session_age_s']
            age_term = age / (age + policy['age_scale_s'])
            if abs(d['components']['age'] - age_term) > 1e-10:
                errors.append([cycle, box, 'factor de antiguedad incorrecto'])
            components = dict(d['components'], age=age_term)
            score = sum((components[k] or 0) * v for k, v in d['effective_weights'].items())
            if abs(score - d['score']) > 1e-10:
                errors.append([cycle, box, 'peso incorrecto'])
        for box, m in s.get('measurements', {}).items():
            energy = m.get('session_energy_kwh')
            if energy is None:
                continue
            key = (box, str(m['transaction_id']))
            if energy < counters.get(key, 0) - 1e-6:
                errors.append([cycle, box, 'contador decreciente'])
            counters[key] = energy
    durations = [s['cycle_wall_s'] for s in states if s.get('cycle_wall_s') is not None]
    report = dict(cycles=len(states), errors=errors,
        states=dict(Counter(s['status'] for s in states)),
        events=dict(Counter(e['event'] for e in events)),
        isolated=sorted({e['box'] for e in events if e['event'] == 'conector_aislado'}),
        recovered=sorted({e['box'] for e in events if e['event'] == 'conector_recuperado'}),
        cycle_max_s=max(durations, default=0),
        cycle_median_s=statistics.median(durations) if durations else None,
        measured_max_kw=max((s.get('measured_ev_total_kw') or 0 for s in states), default=0),
        unknown_power_max_kw=max((s.get('unknown_ev_reserved_kw') or 0 for s in states), default=0),
        scope='Auditoria de decisiones y telemetria registradas; no garantiza fallos no ensayados.')
    (folder / 'auditoria_reparto_v4.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    result = audit(parser.parse_args().folder)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    raise SystemExit(bool(result['errors']))
