"""Evaluacion de un escenario anual SINTETICO: el futuro solo se usa para puntuar decisiones ya tomadas."""
import argparse
from collections import deque
from datos_control import INPUTS, ROOT, rows, write_json, iso
from referencia import load_reference
from importar_referencia import refresh_active
import json, math
from pathlib import Path
from reserva_adaptativa import ReservaAdaptativa


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--max-samples', type=int, default=0, help='0: todo el segundo periodo')
    args = parser.parse_args()
    args.scenario_dir=refresh_active()
    metadata=json.loads((args.scenario_dir/'escenario.json').read_text(encoding='utf-8'))
    interval=metadata['interval_s']
    horizon=math.ceil(40/interval)*interval
    reference, manifest = load_reference(args.scenario_dir,horizon)
    reserve = ReservaAdaptativa(reference,recent_s=max(1800,horizon))
    pending = deque()
    summary = dict(evaluated=0, covered=0, missing=0, missing_reference=0, max_uncovered_kw=0, reserve_sum_kw=0,
                   max_reserve_kw=0, first=None, last=None, uncovered_examples=[], horizon_s=horizon, recent_s=max(1800,horizon),
                   minimum_kw=1, uncertainty_kw=.5, reserve_formula='max_min_recent_predicted_residual_plus_extra_v2',
                   scope='Reserva sobre escenario sintetico anual. No demuestra prediccion en otro año real.', scenario=manifest)
    for i, row in enumerate(rows(args.scenario_dir / 'consumo_simulado.csv')):
        if args.max_samples and i >= args.max_samples:
            break
        t, p = row['t'], row['p']
        if p is None or row['quality'] != 'synthetic':
            pending.clear()
            reserve.reset_recent()
            summary['missing'] += 1
            continue
        if pending and t - pending[-1]['t'] != interval:
            pending.clear()
        # Solo las decisiones previas ven este dato como resultado, no como entrada futura.
        for decision in pending:
            decision['peak'] = max(decision['peak'], p)
        while pending and t - pending[0]['t'] >= reference.horizon:
            decision = pending.popleft()
            if t - decision['t'] != reference.horizon:
                continue
            missing_kw = max(0, decision['peak'] - decision['base'] - decision['reserve'])
            summary['evaluated'] += 1
            summary['covered'] += int(missing_kw <= .000001)
            summary['max_uncovered_kw'] = max(summary['max_uncovered_kw'], missing_kw)
            if missing_kw > .000001 and len(summary['uncovered_examples']) < 100:
                summary['uncovered_examples'].append(dict(timestamp=iso(decision['t']),
                    base_kw=decision['base'], peak_next_horizon_kw=decision['peak'],
                    reserve_kw=decision['reserve'], uncovered_kw=missing_kw))
            summary['reserve_sum_kw'] += decision['reserve']
            summary['max_reserve_kw'] = max(summary['max_reserve_kw'], decision['reserve'])
            summary['first'] = summary['first'] or iso(decision['t'])
            summary['last'] = iso(decision['t'])
        try:
            state = reserve.update(t, p)
        except ValueError:
            reserve.reset_recent()
            summary['missing_reference'] += 1
            continue
        pending.append(dict(t=t, base=p, peak=p, reserve=state['reserve_kw']))
        if i and i % 200000 == 0:
            print('Muestras procesadas:', i, flush=True)
    n = summary['evaluated']
    summary['coverage_percent'] = 100 * summary['covered'] / n if n else None
    summary['mean_reserve_kw'] = summary.pop('reserve_sum_kw') / n if n else None
    summary['claim'] = 'La cobertura observada no garantiza cobertura de eventos futuros o entre muestras.'
    path = ROOT / 'resultados_integracion' / 'evaluacion_reserva.json'
    write_json(path, summary)
    print({k:v for k,v in summary.items() if k not in ('scenario','uncovered_examples')}, '\nResultado:', path)


if __name__ == '__main__':
    main()
