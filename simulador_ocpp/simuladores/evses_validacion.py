"""Equipos y conectores configurados, a velocidad real para medir latencias."""
import asyncio
import argparse
import faulthandler
import time
import os
import sys
import traceback
from pathlib import Path
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from datos_control import ROOT, append_json
from configuracion_evse import obtener_configuraciones_validacion
from equipo_ocpp import ejecutar_equipo
from salida_async import AsyncOutput, current_stats

async def supervisar_equipo(items, corte_s=None):
    """Aislar una desconexion sin cancelar los equipos que siguen conectados."""
    station = items[0]['equipment_id']
    try:
        if corte_s is None:
            await ejecutar_equipo(items)
        else:
            await ejecutar_equipo(items, corte_s)
        return True
    except Exception as exc:
        record = {'wall_utc': datetime.now(timezone.utc).isoformat(),
                  'equipment_id': station, 'error_type': type(exc).__name__,
                  'error': str(exc), 'traceback': traceback.format_exc()}
        for name in ('sent', 'rcvd'):
            close = getattr(exc, name, None)
            if close is not None:
                record['close_' + name] = {'code': int(close.code), 'reason': close.reason}
        try:
            (ROOT/'registros').mkdir(parents=True, exist_ok=True)
            append_json(ROOT/'registros/desconexiones_evses.ndjson', record)
        except Exception as log_error:
            print('No se pudo guardar el diagnostico:', repr(log_error), flush=True)
        print(f'{station}: DESCONECTADO: {type(exc).__name__}: {exc}. '
              'Los demas equipos siguen conectados. Revisar registros/desconexiones_evses.ndjson.', flush=True)
        return False

async def main(infrastructure=None, simulation=None, corte_equipo=None, corte_s=75):
    configs=obtener_configuraciones_validacion(infrastructure, simulation)
    (ROOT/'registros').mkdir(exist_ok=True)
    append_json(ROOT/'registros/configuracion_simuladores.ndjson',
        {'wall_utc':datetime.now(timezone.utc).isoformat(), 'kind':'simulacion_no_hardware',
         'configs':configs})
    stations={}
    for c in configs:stations.setdefault(c["equipment_id"],[]).append(c)
    if corte_equipo is not None and corte_equipo not in stations:
        raise ValueError('Equipo de prueba desconocido: '+corte_equipo)
    results = await asyncio.gather(*(supervisar_equipo(items, corte_s if key==corte_equipo else None)
                                     for key,items in stations.items()))
    if not all(results):
        raise RuntimeError('Los simuladores terminaron con desconexiones; revisar registros/desconexiones_evses.ndjson')

async def monitor_loop():
    previous=time.monotonic()
    last_write=0.5
    while True:
        await asyncio.sleep(1)
        now=time.monotonic()
        lag=max(0,now-previous-1)
        if lag>0.5:
            append_json(ROOT/'registros/retardos_evses.ndjson',
                        {'wall_utc':datetime.now(timezone.utc).isoformat(),'loop_lag_s':lag})
        stats=current_stats()
        if stats and stats['max_write_s']>last_write:
            append_json(ROOT/'registros/salida_lenta_evses.ndjson',
                        {'wall_utc':datetime.now(timezone.utc).isoformat(),**stats})
            last_write=stats['max_write_s']
        previous=now


async def diagnosed_main(infrastructure=None, simulation=None, corte_equipo=None, corte_s=75):
    task=asyncio.create_task(monitor_loop())
    try: await main(infrastructure, simulation, corte_equipo, corte_s)
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)


def run_loop(diagnostics, infrastructure=None, simulation=None, corte_equipo=None, corte_s=75):
    if diagnostics:
        (ROOT/'registros').mkdir(exist_ok=True)
        environment={'wall_utc':datetime.now(timezone.utc).isoformat(), 'pid':os.getpid(),
                     'stdout_isatty':sys.stdout.isatty(), 'python':sys.version}
        if sys.platform=='win32':
            import ctypes
            import msvcrt
            from ctypes import wintypes
            get_type=ctypes.windll.kernel32.GetFileType
            get_type.argtypes=[wintypes.HANDLE];get_type.restype=wintypes.DWORD
            environment['stdout_windows_type']=get_type(msvcrt.get_osfhandle(sys.stdout.fileno()))
        append_json(ROOT/'registros/entorno_evses.ndjson',environment)
        with (ROOT/'registros/pilas_evses.log').open('w',encoding='utf-8') as trace:
            faulthandler.dump_traceback_later(2,repeat=True,file=trace)
            try: asyncio.run(diagnosed_main(infrastructure, simulation, corte_equipo, corte_s))
            finally: faulthandler.cancel_dump_traceback_later()
    else:
        asyncio.run(main(infrastructure, simulation, corte_equipo, corte_s))


def run(diagnostics, infrastructure=None, simulation=None, corte_equipo=None, corte_s=75):
    output=AsyncOutput()
    try:
        with output:
            run_loop(diagnostics, infrastructure, simulation, corte_equipo, corte_s)
    finally:
        (ROOT/'registros').mkdir(exist_ok=True)
        append_json(ROOT/'registros/salida_evses.ndjson',
                    {'wall_utc':datetime.now(timezone.utc).isoformat(), **output.stats()})


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--infraestructura",type=Path)
    parser.add_argument("--simulacion",type=Path,help="Parametros de vehiculos simulados")
    parser.add_argument('--diagnostics',action='store_true',help='Registrar pausas del bucle y pilas cada 2 s para diagnostico')
    parser.add_argument('--log-file',type=Path,help='Escribir directamente a un archivo, sin depender del lector de salida de la terminal')
    parser.add_argument('--corte-equipo',help='Desconectar una vez solo este simulador tras 30 s de consumo positivo')
    parser.add_argument('--corte-s',type=int,default=75,help='Segundos sin WebSocket antes de reconectar la misma sesion')
    args=parser.parse_args()
    if args.corte_s <= 0:
        parser.error('--corte-s debe ser positivo')
    if args.log_file:
        args.log_file.parent.mkdir(parents=True,exist_ok=True)
        print('Registro directo de EVSE:',args.log_file.resolve(),flush=True)
        with args.log_file.open('a',encoding='utf-8',buffering=1) as stream:
            with redirect_stdout(stream),redirect_stderr(stream):
                run(args.diagnostics,args.infraestructura,args.simulacion,args.corte_equipo,args.corte_s)
    else:
        run(args.diagnostics,args.infraestructura,args.simulacion,args.corte_equipo,args.corte_s)
