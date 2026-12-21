"""Prueba supervisada solo para el banco ESP32, sin manipular sesiones ajenas."""
import sys,time,fcntl,os
from pathlib import Path
root=Path(__file__).resolve().parents[1]
os.chdir(root)
sys.path.insert(0,str(root/'controlador'))
from steve_api import SteveApiAdapter
from steve_adapter import SteveAdapter
from progreso_corte import Progreso
from retorno_banco import reanudar
from datos_control import epoch

def log(*a): print(time.strftime('%T'),*a,flush=True)
def check(ok,s):
    if not ok:raise RuntimeError(s)
def wait(fn,seconds=35):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        value=fn()
        if value:return value
        time.sleep(1)
    raise TimeoutError('No se cumplio '+fn.__name__)
def active():
    return next((r for r in api.transactions() if r['charge_box_id']==box and r['evse_id']=='1' and r['id_tag']==tag),None)
def measured(tx):
    data=api.readings(tx['transaction_pk'])
    values=[v for v in data if v['measurand']=='Power.Active.Import' and v['unit']=='W']
    energy=[v for v in data if v['measurand']=='Energy.Active.Import.Register' and v['unit']=='Wh']
    if not values or not energy:return None
    return max(values,key=lambda v:v['valueTimestamp']),max(energy,key=lambda v:v['valueTimestamp'])
def sample(tx):
    v=measured(tx)
    if v and float(v[0]['value'])==2000 and float(v[1]['value'])>float(tx['start_value']):
        return float(v[1]['value'])
def close(tx):
    if not tx:return
    r=active()
    if r and r['transaction_pk']==tx['transaction_pk']:
        web.stop(box,r['transaction_pk'])
        wait(lambda:not active())
        log('Cierre remoto',r['transaction_pk'])
def main():
    global api,web,box,tag
    lock=open('registros/esp32_auto.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    api,web=SteveApiAdapter(),SteveAdapter()
    check(not api.transactions(),'Banco ocupado')
    for p in Path('/proc').glob('[0-9]*/cmdline'):
        try:args=p.read_bytes().split(b'\0')
        except OSError:continue
        check(not (b'control' in args and any(v.endswith(b'ejecutar.py') for v in args)),'Otro controlador')
    policy=Progreso(root/'registros'/('validacion-'+str(time.time_ns())+'.json'),log)
    for i in (2,3,1):
        box,tag=f'ESP32_TEST_{i:02d}',f'U{i:02d}'
        check(not api.transactions() and box in web.connected_stations(),'Ocupado o desconectado')
        tx=None
        try:
            web.start(box,tag,1)
            tx=wait(active)
            policy.open(box,tx,api)
            api.set_limit(box,tx['transaction_pk'],2)
            e=wait(lambda:sample(tx))
            log('Potencia 2000 W',box,tx['transaction_pk'],e)
            if i==2:
                log('VENTANA WIFI 75 s')
                time.sleep(75)
                latest=measured(tx)
                check(active()['transaction_pk']==tx['transaction_pk'] and latest and float(latest[1]['value'])>e,'Revisar continuidad')
                log('Tras ventana WiFi',latest[1]['value'],'Wh')
            if i!=1:continue
            log('VENTANA CORTE ELECTRICO 240 s: desconectar solo ESP32_TEST_01 y volver a conectar')
            wait(lambda:not active(),240)
            last=api.transaction_details(tx['transaction_pk'])['transaction']
            log('Cierre registrado',last.get('stopReason'),last.get('stopValue'),last.get('stopTimestamp'),last.get('stopEventActor'))
            check(last.get('stopReason')=='PowerLoss','Revisar motivo')
            policy.close(box,tx,last)
            wait(lambda:box in web.connected_stations())
            check(reanudar(api,web,tx,tag,120,lambda ev,**kw:log(ev,kw)),'Sin reautorizacion')
            old=tx
            tx=wait(active)
            check(tx['transaction_pk']!=old['transaction_pk'],'Se repitio ID')
            carry=policy.open(box,tx,api)
            check(carry>0 and carry==float(last['stopValue'])-float(old['start_value']),'Revisar energia')
            api.set_limit(box,tx['transaction_pk'],2)
            new=wait(lambda:sample(tx))
            log('RECUPERACION OK',old['transaction_pk'],tx['transaction_pk'],'intervalo_s',epoch(tx['start_timestamp'])-epoch(last['stopTimestamp']),'previo_Wh',carry,'acumulado_Wh',carry+new-float(tx['start_value']))
        finally:close(tx)
    check(not api.transactions(),'Quedan transacciones')
    log('FIN OK sin transacciones activas')
if __name__=='__main__':main()
