"""Referencia y consumo SINTETICO reproducible, con duracion e intervalo del origen. No crea mediciones reales."""
import argparse
import csv
import json
import math
import random
from array import array
from pathlib import Path
from datos_control import INPUTS, rows, digest, iso, epoch, write_json


DEFAULT = dict(seed=42, simulation_start=None,
               scale=1.05, relative_std=.08, correlation_s=600, relative_bound=.25,
               delay_s=120, daily_event_probability=.3, event_min_kw=2, event_max_kw=8,
               event_min_duration_s=300, event_max_duration_s=1200, event_ramp_s=30)


def synthetic_samples(powers, cfg, interval_s=10):
    """Generador de escenarios; el controlador no accede a este estado ni a sus eventos futuros."""
    rng = random.Random(cfg['seed'])
    phi = math.exp(-interval_s / cfg['correlation_s'])
    sigma = cfg['relative_std'] * math.sqrt(1-phi*phi)
    noise = 0.
    event_start, duration, amplitude = -1e9, 1, 0
    delay = int(cfg['delay_s']//interval_s)
    for i, original in enumerate(powers):
        if i % max(1,86400//interval_s) == 0:
            if rng.random() < cfg['daily_event_probability']:
                event_start = i*interval_s + rng.randrange(0, max(1,84000//interval_s))*interval_s
                duration = rng.randint(cfg['event_min_duration_s'], cfg['event_max_duration_s'])
                amplitude = rng.uniform(cfg['event_min_kw'], cfg['event_max_kw'])
            else:
                amplitude = 0
        noise = max(-cfg['relative_bound'], min(cfg['relative_bound'], phi*noise+rng.gauss(0,sigma)))
        elapsed = i*interval_s-event_start
        event = amplitude * max(0, min(1, elapsed/cfg['event_ramp_s'], (duration-elapsed)/cfg['event_ramp_s']))
        shifted = powers[max(0, i-delay)]
        p = None if not math.isfinite(original) or not math.isfinite(shifted) else max(0, shifted*(cfg['scale']+noise)+event)
        yield p, noise, event


def generate_scenario(source, output, cfg, interval_s=10, timezone='UTC'):
    if set(cfg) != set(DEFAULT):
        raise ValueError('Parametro de escenario desconocido')
    numeric = [v for k,v in cfg.items() if k != 'simulation_start']
    if not all(math.isfinite(v) for v in numeric) or cfg['correlation_s']<=0 or cfg['event_ramp_s']<=0:
        raise ValueError('Parametros no finitos o tiempos invalidos')
    if cfg['relative_std']<0 or cfg['relative_bound']<0 or cfg['scale']<=cfg['relative_bound'] or cfg['delay_s']<0:
        raise ValueError('Variaciones/retardo invalidos')
    if not 0<=cfg['daily_event_probability']<=1 or not 0<=cfg['event_min_kw']<=cfg['event_max_kw'] or not 10<=cfg['event_min_duration_s']<=cfg['event_max_duration_s']<=2400:
        raise ValueError('Eventos invalidos')
    source=Path(source);output=Path(output)
    output.mkdir(parents=True,exist_ok=True)
    ref, current = output/'referencia.csv', output/'consumo_simulado.csv'
    if ref.exists() or current.exists():
        raise SystemExit('Escenario existente: se conserva. Usa --output datos/otro_escenario para generar otro.')
    powers = array('d')
    first=last=None
    with ref.with_suffix('.tmp').open('w',encoding='utf-8',newline='') as f:
        writer=csv.writer(f,delimiter=';')
        writer.writerow(['timestamp_utc','p_installation_kw','quality','source'])
        for row in rows(source):
            first = row['t'] if first is None else first
            if last is not None and row['t']-last != interval_s:
                raise ValueError('El origen debe tener filas con intervalo regular, incluso para mediciones ausentes')
            last=row['t']
            p=row['p'] if row['quality']=='observada' else None
            powers.append(float('nan') if p is None else p)
            writer.writerow([iso(last),'' if p is None else p,row['quality'],'referencia_importada'])
    if len(powers)<2:
        raise ValueError('Referencia demasiado corta')
    start=epoch(cfg['simulation_start']) if cfg['simulation_start'] else last+interval_s
    if start<=last:
        raise ValueError('El reloj sintetico debe comenzar despues del historico')
    missing=0
    with current.with_suffix('.tmp').open('w',encoding='utf-8',newline='') as f:
        writer=csv.writer(f,delimiter=';')
        writer.writerow(['timestamp_utc','p_installation_kw','quality','reference_timestamp_utc','relative_variation','event_kw'])
        for i,(p,noise,event) in enumerate(synthetic_samples(powers,cfg,interval_s)):
            missing+=p is None
            writer.writerow([iso(start+i*interval_s),'' if p is None else round(p,6),'missing' if p is None else 'synthetic',iso(first+i*interval_s),round(noise,6),round(event,6)])
    ref.with_suffix('.tmp').replace(ref)
    current.with_suffix('.tmp').replace(current)
    manifest=dict(effective_delay_s=int(cfg['delay_s']//interval_s)*interval_s,version=4,kind='synthetic_reference',interval_s=interval_s,timezone=timezone,parameters=cfg,rows=len(powers),missing_current=missing,
        reference_start=iso(first),reference_end=iso(last),simulation_start=iso(start),simulation_end=iso(start+(len(powers)-1)*interval_s),
        offset_s=start-first,source=str(source),source_sha256=digest(source),
        reference_sha256=digest(ref),current_sha256=digest(current),
        mapping='Mismo indice temporal del periodo de referencia. Fechas sinteticas: no reajusta calendarios, festivos ni estaciones de un segundo año real.',
        claim='Referencia importada + consumo sintetico derivado. No son dos periodos medidos independientes.',
        scope='Alcance de la columna o suma elegida por el operador. No se deduce capacidad electrica ni consumos no medidos.')
    write_json(output/'escenario.json',manifest)
    write_json(output/'parametros_generacion.json',cfg)
    print('Escenario anual creado:',output,'filas:',len(powers),'ausentes:',missing,flush=True)
