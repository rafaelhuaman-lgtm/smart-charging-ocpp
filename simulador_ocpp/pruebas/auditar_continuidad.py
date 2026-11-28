"""Auditoria secuencial de resultados, sin cargar ciclos.json en memoria."""
import argparse
from collections import Counter
import json
from pathlib import Path
from datos_control import epoch, write_json
from topologia import validate_targets


def audit(folder):
    folder=Path(folder)
    cfg=json.loads((folder/'config.json').read_text(encoding='utf-8'))
    configs={c['id']:c for c in cfg['evse_configuration']}
    counts=Counter(); errors=[]; missing=[]; max_delay=None; max_wall=0; over_10=0; max_roundtrip=None
    previous=None; cycles=0; positive_degraded=0
    def check(condition,message):
        if not condition and len(errors)<100: errors.append(f'Ciclo {cycles}: {message}')
    with (folder/'ciclos.ndjson').open(encoding='utf-8') as f:
        for line in f:
            s=json.loads(line);cycles+=1;counts[s['status']]+=1
            check(s['cycle']==cycles,'numeracion')
            if previous:
                delta=epoch(s['source_timestamp_utc'])-epoch(previous['source_timestamp_utc'])
                interval=s.get('interval_s',10)
                if cfg.get('meter_clock')=='independent_absolute_monotonic':
                    check(delta>=interval and abs(delta/interval-round(delta/interval))<1e-6,'intervalo de fuente')
                    if s.get('source_sequence') is not None and previous.get('source_sequence') is not None:
                        check(s['source_sequence']-previous['source_sequence']==round(delta/interval),'secuencia del receptor')
                else:
                    check(delta==interval,'intervalo')
            assigned=sum(s['targets_kw'].values())
            try:
                validate_targets(configs, s['targets_kw'])
            except ValueError as exc:
                check(False,str(exc))
            check(assigned<=s['budget_kw']+1e-6,'presupuesto')
            for b,p in s['targets_kw'].items():
                c=configs[b]
                check(0<=p<=c['potencia_max_kw']+1e-6,'limite EVSE '+b)
                if s['algorithm']=='inteligente':
                    check(p==0 or p>=c.get('potencia_min_kw',0)-1e-6,'minimo '+b)
            ev=sum(v['power_kw'] for v in s['measurements'].values())
            if s['measured_total_kw'] is not None:
                check(s['base_kw'] is not None,'total real con base ausente')
                check(abs(s['measured_total_kw']-s['base_kw']-ev)<1e-6,'suma del total')
            if s['status']=='DEGRADADO_BASE':
                missing.append({'cycle':cycles,'time_utc':s['source_timestamp_utc'],
                                'age_s':s['base_age_s'],'assigned_kw':assigned,
                                'extra_kw':s['degraded_extra_kw']})
                positive_degraded+=assigned>0
                check(all(s[k] is None for k in ('base_kw','measured_total_kw','excess_kw','headroom_kw')),
                      'estimacion presentada como medicion')
                check(s['degraded_extra_kw']>0,'reserva sin extra')
                check(s['base_age_s']<=cfg['continuity_policy']['max_missing_s'],'edad excedida')
                check(abs(s['estimated_total_after_command_kw']-s['base_estimated_kw']-ev)<1e-6,'total estimado')
            if s['status'] in ('DEGRADADO_BASE','RECUPERANDO_BASE') and previous:
                check(assigned<=sum(previous['targets_kw'].values())+1e-6,'aumento durante degradacion/recuperacion')
            if s['status'].startswith('FALLO'):
                check(assigned==0,'objetivo de fallo no cero')
            for value in s['confirmation_sample_delay_s'].values():
                max_delay=value if max_delay is None else max(max_delay,value)
            for op in s['operations']:
                if 'request_elapsed_s' in op:
                    value=op['request_elapsed_s']
                    max_roundtrip=value if max_roundtrip is None else max(max_roundtrip,value)
            max_wall=max(max_wall,s['cycle_wall_s'])
            over_10+=s['cycle_wall_s']>10
            previous=s
    check(cycles==cfg['samples'],'periodo incompleto')
    result=dict(cycles=cycles,statuses=dict(counts),errors=errors,passed=not errors,
                degraded_samples=missing,positive_degraded_cycles=positive_degraded,
                max_cycle_wall_s=max_wall,
                cycles_over_10s=over_10,
                max_confirmation_sample_delay_s=max_delay,
                max_request_elapsed_s=max_roundtrip,
                scope='Coherencia del registro; no valida potencia real desconocida ni hardware fisico.')
    write_json(folder/'auditoria_continuidad.json',result)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('folder',type=Path)
    args=parser.parse_args();result=audit(args.folder)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    raise SystemExit(0 if result['passed'] else 1)
