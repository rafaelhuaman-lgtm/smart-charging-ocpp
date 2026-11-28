"""Ensayo del watchdog local; requiere sesiones activas y ningun otro controlador."""
import time
import argparse
from pathlib import Path
from smc_core import allocate
from backend_control import BackendSteVe
from configuracion_evse import obtener_configuraciones_validacion
from datos_control import ROOT,write_json

def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument("--infraestructura",type=Path)
 parser.add_argument("--simulacion",type=Path,help="Parametros del banco simulado")
 args=parser.parse_args()
 configs=obtener_configuraciones_validacion(args.infraestructura, args.simulacion)
 backend=BackendSteVe(configs,lambda event:None)
 before=backend.snapshot()
 if len(before)!=len(configs): raise ValueError('Se requiere una sesion por conector configurado')
 watchdog=max(c['watchdog_s'] for c in configs)
 result={'watchdog_configured_s':watchdog}
 try:
  minima={b:backend.configs[b]['potencia_min_kw'] for b in before}
  targets=allocate(minima,sum(minima.values()),configs=backend.configs)
  if any(p<=0 for p in targets.values()):
   raise ValueError('La topologia no permite probar todos los watchdog simultaneamente')
  measured,operations,delays=backend.apply(targets,before)
  if any(m['power_kw']<=.002 for m in measured.values()):
   raise ValueError('Watchdog no evaluable: falta consumo positivo inicial en algun conector')
  result['before']=measured
  print('Limites confirmados. Esperando',watchdog+7,'s sin renovar ordenes...',flush=True)
  time.sleep(watchdog+7)
  result['after']=backend.snapshot()
  result['passed']=set(result['after'])==set(before) and all(m['power_kw']<=.002 for m in result['after'].values())
 finally:
  result['closure']=backend.zero()
  write_json(ROOT/'resultados_integracion'/'watchdog.json',result)
 if not result['passed'] or not result['closure']['confirmed']: raise AssertionError('Watchdog o cierre no confirmado')
 print('Watchdog confirmado; revisar en el registro que conectores recibieron potencia positiva.')
if __name__=='__main__':main()
