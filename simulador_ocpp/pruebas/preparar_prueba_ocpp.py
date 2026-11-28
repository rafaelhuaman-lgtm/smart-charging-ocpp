from steve_adapter import SteveAdapter,plain
import re,time,json,argparse
from pathlib import Path
from configuracion_evse import obtener_configuraciones_validacion
from steve_api import SteveApiAdapter
parser=argparse.ArgumentParser()
parser.add_argument("--infraestructura",type=Path)
parser.add_argument("--simulacion",type=Path,help="Parametros del banco simulado")
args=parser.parse_args()
configs=obtener_configuraciones_validacion(args.infraestructura, args.simulacion)
a=SteveAdapter()
if a.transactions(): raise RuntimeError('Hay sesiones activas. Finalizarlas antes de preparar el ensayo.')
tags=[c['demo_id_tag'] for c in configs]
if len(set(tags))!=len(tags):raise ValueError('Preparacion requiere un usuario ficticio distinto por conector')
_,page=a.request('/manager/ocppTags')
for tag in tags:
    if tag not in plain(page):
        _,form=a.request('/manager/ocppTags/add')
        url,result=a.request('/manager/ocppTags/add/single',{'idTag':tag,'maxActiveTransactionCount':1,'note':'Residente ficticio; validacion SMC','add':'Add','_csrf':a.csrf(form)})
        if '/add' in url: raise RuntimeError('No se pudo registrar '+tag)
for c in configs:
    print(c['id'],a.start(c['equipment_id'],c['demo_id_tag'],connector=c['connector_id']),flush=True)
api=SteveApiAdapter()
expected={(c['equipment_id'],str(c['connector_id']),c['demo_id_tag']) for c in configs}
deadline=time.monotonic()+30
# Accepted a RemoteStart no significa que StartTransaction y MeterValues
# hayan terminado. Esperar evidencia de todos los conectores, sin reenviar.
while True:
    tx=api.transactions()
    found={(r['charge_box_id'],r['evse_id'],r['id_tag']) for r in tx}
    if found==expected and len(tx)==len(expected) and all(
        any(v['measurand']=='Power.Active.Import' for v in api.readings(r['transaction_pk'])) for r in tx):
        break
    if time.monotonic()>=deadline:
        raise TimeoutError('Preparacion incompleta: faltan sesiones o primeras mediciones; revisar antes de reintentar')
    time.sleep(.25)
print('Transacciones:',json.dumps(tx),flush=True)
for row in tx:
    print(row['charge_box_id'],row['evse_id'],api.set_limit(row['charge_box_id'],row['transaction_pk'],0,connector=int(row['evse_id'])),flush=True)
time.sleep(5)
if tx: print('Ejemplo MeterValues:',json.dumps(a.readings(tx[0]['transaction_pk'])[-4:]),flush=True)
