"""Compara ensayos terminados con entradas y condiciones identicas."""
import argparse
import csv
import json
from pathlib import Path
from statistics import mean


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def signature(config):
    keys = ('capacity', 'simulation_start', 'simulation_stop_exclusive', 'interval_s',
            'evse_configuration', 'allocation_policy', 'user_registry', 'demand_policy', 'continuity_policy')
    result = {k: config[k] for k in keys}
    result['inputs'] = {k:v['sha256'] for k,v in config['input_snapshots'].items()}
    result['code'] = {k:v for k,v in config['code_sha256'].items()
                      if k.startswith(('controlador', 'simuladores')) or k.endswith('validar_mes_trondheim.py')}
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('runs', nargs='+', type=Path)
    p.add_argument('--output', required=True, type=Path)
    args = p.parse_args()
    configs = [read(r/'config.json') for r in args.runs]
    if any(signature(c) != signature(configs[0]) for c in configs[1:]):
        raise ValueError('Entradas, codigo o condiciones distintas: no es una comparacion controlada')
    if len(set(c['algorithm'] for c in configs)) != len(configs):
        raise ValueError('Metodo repetido; comparar replicas por separado')
    records=[]
    for folder, config in zip(args.runs, configs):
        s=read(folder/'resumen.json')
        if s['execution_error'] or s['cycles'] != config['samples']:
            raise ValueError('Ensayo incompleto: '+str(folder))
        sessions=read(folder/'sesiones.json')
        eligible=[x for x in sessions if x['admitted'] and not x['carry_in'] and not x['censored_end'] and x['target_kwh']>0]
        ratios=[min(1, x['energy']/x['target_kwh']) for x in eligible]
        by_user={}
        for x in eligible:
            energy,target=by_user.get(x['id_tag'],(0,0))
            by_user[x['id_tag']]=(energy+x['energy'],target+x['target_kwh'])
        user_ratios=[e/t for e,t in by_user.values()]
        jain=lambda v: sum(v)**2/(len(v)*sum(x*x for x in v)) if v and sum(x*x for x in v)>0 else None
        records.append(dict(algorithm=config['algorithm'],folder=str(folder.resolve()),
            cycles=s['cycles'],fault_cycles=s['fault_cycles'],allocation_violations=s['allocation_violations'],
            excess_before_cycles=s['excess_before_cycles'],excess_after_cycles=s['excess_after_cycles'],
            max_observed_excess_kw=s['max_observed_excess_kw'],admitted=s['admitted'],
            rejected=sum(s['rejected'].values()),month_delivered_kwh=s['month_delivered_kwh'],
            completed_full_sessions=s['completed_full_sessions'],evaluable_full_sessions=s['evaluable_full_sessions'],
            mean_session_target_fraction=mean(ratios) if ratios else None,
            jain_user_target_fraction=jain(user_ratios),mean_reserve_kw=s['mean_reserve_kw']))
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'comparacion.json').write_text(json.dumps(records,indent=2),encoding='utf-8')
    with (args.output/'comparacion.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(records[0]));writer.writeheader();writer.writerows(records)
    note='''# Comparación de métodos: 30 días virtuales

Entradas, código relevante, infraestructura y políticas comunes comprobados por contenido. Cada método comienza con estado independiente. FIFO aquí significa mínimos factibles y excedente por antigüedad; no es FIFO estricto que deja a todos los posteriores a cero.

El objetivo de energía es El_kWh histórico, no una necesidad declarada por el usuario. La fracción cubierta y Jain se calculan solo para sesiones admitidas completas con objetivo positivo. Jain utiliza energía/objetivo agregados por usuario; no mide satisfacción subjetiva. Los rechazos se informan aparte para no ocultarlos.

Este banco no envía OCPP, no tiene latencia de comunicaciones y no reproduce temperatura ni SOC de Trondheim. Una réplica de un mes no establece superioridad general ni valida cada componente de la reserva.

| Método | kWh del mes | Completas/ evaluables | Excesos antes/después | Violaciones reparto | Jain por usuario |
|---|---:|---:|---:|---:|---:|
'''
    for r in records:
        note+=f"| {r['algorithm']} | {r['month_delivered_kwh']:.3f} | {r['completed_full_sessions']}/{r['evaluable_full_sessions']} | {r['excess_before_cycles']}/{r['excess_after_cycles']} | {r['allocation_violations']} | {r['jain_user_target_fraction']:.4f} |\n"
    note+='\n## Carpetas auditables\n'+''.join(f"- {r['algorithm']}: `{r['folder']}`\n" for r in records)
    (args.output/'LEEME.md').write_text(note,encoding='utf-8')
    print(note)


if __name__=='__main__':main()
