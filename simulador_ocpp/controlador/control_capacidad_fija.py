"""Reparto de un presupuesto exclusivo EV, sin medidor de edificio ni reserva."""
import argparse
import math
import shutil
import json
import time
from datetime import datetime
from pathlib import Path
from datos_control import ROOT, write_json, append_json, iso, digest
from infraestructura import obtener_infraestructura, DEFAULT
from configuracion_evse import obtener_configuraciones_validacion
from backend_control import BackendDemo
from confirmacion_continua import BackendSteVeContinuo
from control_adaptativo import Controlador
from supervision_reserva import load_supervision_policy
from resultados import RunResults
from exportar_graficos import guardar_graficos


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capacity', type=float, required=True, help='kW exclusivos para recarga')
    parser.add_argument('--backend', choices=['demo', 'steve'], default='demo')
    parser.add_argument('--samples', type=int, default=360)
    parser.add_argument('--interval-s', type=float, default=10)
    parser.add_argument('--infraestructura', type=Path)
    parser.add_argument('--plan-entradas',type=Path,help='Solo eventos de entrada del calendario de laboratorio; capacidad y duracion vienen del comando')
    parser.add_argument('--simulacion',type=Path,help='Configuracion declarada de los simuladores del laboratorio; usar con --plan-entradas')
    args = parser.parse_args()
    if args.plan_entradas and args.backend != 'steve' or args.simulacion and not args.plan_entradas:
        parser.error('--plan-entradas requiere SteVe; --simulacion requiere un plan')
    entries = schedule = None
    if not math.isfinite(args.capacity) or args.capacity <= 0 or args.samples < 1 or not math.isfinite(args.interval_s) or args.interval_s <= 0:
        parser.error('Capacidad, muestras e intervalo deben ser positivos y finitos')
    # El transporte real exige solo infraestructura, no baterias inventadas.
    configs = (obtener_infraestructura(args.infraestructura) if args.backend == 'steve'
               else obtener_configuraciones_validacion(path=args.infraestructura))
    if args.plan_entradas:
        from entradas_programadas import load_entries, EntrySchedule
        infrastructure = args.infraestructura or DEFAULT
        simulation = args.simulacion or infrastructure.with_name(infrastructure.name.replace('infraestructura','simulacion',1))
        lab = obtener_configuraciones_validacion(infrastructure,simulation)
        entries = load_entries(args.plan_entradas,lab,args.samples*args.interval_s)
    out = ROOT/'resultados_integracion'/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_capacidad_fija')
    out.mkdir(parents=True)
    evidence = {}
    if entries:
        schedule = EntrySchedule(entries,out)
        sources = {'calendario.json':args.plan_entradas,'simulacion_declarada.json':simulation,
                   'infraestructura.json':infrastructure,'usuarios.csv':ROOT/'configuracion/usuarios.csv'}
        folder=out/'entradas_ensayo'
        folder.mkdir()
        log=ROOT/'registros/configuracion_simuladores.ndjson'
        if log.is_file():
            # Declaracion escrita al arrancar los simuladores; no es una medicion OCPP.
            with log.open(encoding='utf-8') as f:
                last=next((line for line in reversed(f.readlines()) if line.strip()),None)
            if last:
                started=json.loads(last)
                if started.get('configs') != lab:
                    raise ValueError('La configuracion declarada no coincide con el ultimo arranque registrado de los simuladores. Verifique --simulacion y reinicie el banco.')
                startup=folder/'ultimo_arranque_registrado.json'
                write_json(startup,started)
                evidence[startup.name]={'path':str(startup.relative_to(out)),'sha256':digest(startup)}
        for name,source in sources.items():
            dest=folder/name
            shutil.copyfile(source,dest)
            evidence[name]={'path':str(dest.relative_to(out)),'sha256':digest(dest)}
    journal = lambda e: append_json(out/'operaciones.ndjson', dict(wall_utc=iso(time.time()), **e))
    backend = BackendSteVeContinuo(configs,journal,15,35) if args.backend == 'steve' else BackendDemo(configs,journal)
    controller = Controlador(backend,None,args.capacity,'inteligente',supervision_policy=load_supervision_policy(),capacity_mode='fixed_ev')
    controller.interval_s = args.interval_s
    results = RunResults(out,args.samples)
    write_json(out/'config.json',dict(scenario_name='Capacidad exclusiva EV',algorithm='inteligente',capacity_mode='fixed_ev',capacity_ev_kw=args.capacity,
        input_snapshots=evidence,scheduled_entries=entries,backend=args.backend,samples=args.samples,interval_s=args.interval_s,evse_configuration=configs,
        claim='Presupuesto exclusivo EV. Sin consumo de edificio ni reserva. Demo no valida latencia OCPP.',
        allocation_policy=controller.policy,demand_policy=controller.demand.policy))
    write_json(ROOT/'resultados_integracion/ultimo.json',{'folder':out.name})
    began=time.monotonic();start=time.time();error=None
    try:
        if schedule: schedule.start(began)
        for i in range(args.samples):
            if schedule and schedule.error: raise RuntimeError(schedule.error)
            if (out/'DETENER').exists():break
            if args.backend == 'steve':
                time.sleep(max(0,began+i*args.interval_s-time.monotonic()))
                t=time.time()
            else:
                t=start+i*args.interval_s
                backend.advance(t)
            s=controller.step(t,None,cycle=i+1)
            s['interval_s']=args.interval_s
            results.add(s)
            write_json(out/'vista.json',results.view(True,scenario_name='Capacidad exclusiva EV'))
            if s['status'].startswith('FALLO'):raise RuntimeError(s['reason'])
    except (Exception,KeyboardInterrupt) as exc:
        error=str(exc) or 'Interrumpido por operador'
    finally:
        if schedule:
            schedule.close()
            if schedule.error or schedule.confirmed != len(entries):
                error = error or schedule.error or 'Calendario incompleto'
        closure=backend.zero()
        results.record_closure(closure)
        write_json(out/'cierre.json',closure)
        results.export_json()
        view=results.view(False,error=error,closure=closure,scenario_name='Capacidad exclusiva EV')
        write_json(out/'vista.json',view);guardar_graficos(out,view)
        write_json(out/'resumen.json',dict(**results.stats,cycles=results.count,error=error,
            completed=error is None and results.count==args.samples and closure['confirmed'],
            note='El cierre reduce y comprueba cero; no desconecta vehiculos ni termina sus transacciones.'))
    print(out)
    if error:raise SystemExit(error)


if __name__=='__main__':main()
