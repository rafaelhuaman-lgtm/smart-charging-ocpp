"""Audita objetivos por sesion y reproduce una muestra de repartos guardados.

No genera documentos ni modifica la corrida. No demuestra latencia OCPP.
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'controlador'))
from asignacion_inteligente import allocate_intelligent
from topologia import groups
import math


def audit(folder):
    cfg = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
    summary = json.loads((folder / 'resumen.json').read_text(encoding='utf-8'))
    if summary.get('execution_error') or summary['cycles'] != cfg['samples']:
        raise ValueError('La corrida no termino correctamente')
    configs = {c['id']: c for c in cfg['evse_configuration']}
    users, policy = cfg['user_registry'], cfg['allocation_policy']
    previous = None
    count = reproduced = differences = invalid_need = 0
    fifo_checked = fifo_errors = 0
    mapping, shared = groups(configs)
    powered_pending = powered_satisfied = 0
    held_source_timestamps = 0
    need_ever_pending, transitions = set(), set()
    with (folder / 'ciclos.ndjson').open(encoding='utf-8') as stream:
        for line in stream:
            row = json.loads(line)
            count += 1
            stamp = row['source_timestamp_utc']
            # En degradacion source_timestamp conserva la ultima base conocida.
            # base_age_s devuelve el reloj del ciclo sin fabricar una medicion.
            age = row.get('base_age_s') or 0
            held_source_timestamps += age > 0
            now = datetime.fromisoformat(stamp).timestamp() + age
            if previous is not None and now - previous != cfg['interval_s']:
                raise ValueError('Intervalo discontinuo en ciclo ' + str(count))
            previous = now
            sessions = row.get('allocation', {}).get('sessions', {})
            for b, s in sessions.items():
                required = users[s['id_tag']].get('required_energy_kwh')
                pending = bool(required and s['session_energy_kwh'] < required)
                if s.get('required_energy_kwh') != required or s.get('need_pending') != pending:
                    invalid_need += 1
                tx = (b, str(row.get('measurements', {}).get(b, {}).get('transaction_id')))
                if pending:
                    need_ever_pending.add(tx)
                elif tx in need_ever_pending:
                    transitions.add(tx)
                if row.get('targets_kw', {}).get(b, 0) > 0:
                    powered_pending += pending
                    powered_satisfied += not pending
            # Comprobar el orden FIFO y concesiones prioritarias en TODOS los ciclos.
            if sessions and policy.get('required_energy_order') == 'fifo':
                fifo_checked += 1
                pending = sorted((b for b,d in sessions.items() if d['need_pending']),
                                 key=lambda b:(-sessions[b]['session_age_s'],b))
                left = math.floor(row['budget_kw']*10000+1e-8)
                group_left = {g:math.floor(v['max_kw']*10000+1e-8) for g,v in shared.items()}
                slots = {g:0 for g in shared}
                bad = False
                for rank,b in enumerate(pending,1):
                    d=sessions[b];g=mapping[b]
                    low=math.ceil(d['minimum_kw']*10000-1e-8)
                    high=math.floor(d['maximum_kw']*10000+1e-8)
                    grant=min(left,group_left[g],high)
                    grant=grant if grant>=low and slots[g]<shared[g]['slots'] else 0
                    bad |= d.get('need_fifo_rank')!=rank or d.get('allocation_stage')!='required_fifo'
                    bad |= abs(d['target_kw']-grant/10000)>1e-7
                    if grant:
                        left-=grant;group_left[g]-=grant;slots[g]+=1
                for b,d in sessions.items():
                    if b not in pending:
                        bad |= d.get('allocation_stage')!='weighted_surplus'
                fifo_errors += bool(bad)
            # Reproducir cada 600 ciclos conserva el coste acotado del auditor.
            if sessions and count % 600 == 0:
                effective = {b: dict(configs[b], potencia_disponible_kw=s['maximum_kw'])
                             for b, s in sessions.items()}
                before = {b: dict(id_tag=s['id_tag'], session_energy_kwh=s['session_energy_kwh'],
                                 session_age_s=s['session_age_s'], soc_percent=s['soc_used_percent'])
                          for b, s in sessions.items()}
                expected, _ = allocate_intelligent(effective, before, row['budget_kw'], policy, users)
                recorded = {b: s['target_kw'] for b, s in sessions.items()}
                reproduced += 1
                differences += any(abs(expected[b] - recorded[b]) > 1e-7 for b in expected)
    outcomes = json.loads((folder / 'sesiones.json').read_text(encoding='utf-8'))
    admitted = [s for s in outcomes if s['admitted']]
    overlap = 0
    for box in configs:
        sessions = sorted((s for s in admitted if s['box'] == box), key=lambda s:s['connected_at'])
        for a, b in zip(sessions, sessions[1:]):
            if datetime.fromisoformat(a.get('closed_at') or cfg['simulation_stop_exclusive']) > datetime.fromisoformat(b['connected_at']):
                overlap += 1
    result = dict(cycles_read=count, required_energy_first=policy.get('required_energy_first'),
                  held_source_timestamps=held_source_timestamps,
                  fifo_cycles_checked=fifo_checked, fifo_priority_errors=fifo_errors,
                  registered_needs=sum(bool(u.get('required_energy_kwh')) for u in users.values()),
                  invalid_need_observations=invalid_need, reproduced_decisions=reproduced,
                  different_decisions=differences, powered_pending_observations=powered_pending,
                  powered_satisfied_observations=powered_satisfied,
                  sessions_observed_pending_then_satisfied=len(transitions), connector_overlaps=overlap,
                  allocation_violations=summary['allocation_violations'],
                  unknown_total_cycles=summary['unknown_total_cycles'],
                  limitation='Reloj virtual sin OCPP. Reproduccion del reparto muestreada; continuidad y objetivos revisados en todos los ciclos.')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    result = audit(args.folder)
    (args.folder / 'auditoria_necesidades.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))
    if any(result[k] for k in ('invalid_need_observations', 'different_decisions', 'connector_overlaps', 'allocation_violations', 'fifo_priority_errors')):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
