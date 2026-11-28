"""Leer de SteVe los contadores finales de las transacciones propias del ensayo."""
import json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'controlador'))
from steve_api import SteveApiAdapter
from datos_control import write_json

def main():
    folder=Path(sys.argv[1]);summary=json.loads((folder/'resumen.json').read_text(encoding='utf-8'))
    events=[json.loads(x) for x in (folder/'eventos.ndjson').read_text(encoding='utf-8').splitlines()]
    identifiers={int(t['transaction_pk']) for e in events if e['event']=='confirmado' and e['action']=='start' for t in e['transactions']}
    api=SteveApiAdapter();transactions=[]
    for identifier in sorted(identifiers):
        t=api.request(f'/api/v1/transactions/{identifier}')['transaction']
        if t['id']!=identifier:raise ValueError('Respuesta de transaccion distinta')
        if t.get('stopTimestamp') is None or t.get('stopValue') is None:raise ValueError(f'Transaccion {identifier} no cerrada')
        t['delivered_kwh']=(float(t['stopValue'])-float(t['startValue']))/1000
        if t['delivered_kwh']<0:raise ValueError('Contador final menor que inicial')
        transactions.append(t)
    remaining=[t for t in api.transactions() if int(t['transaction_pk']) in identifiers]
    write_json(folder/'transacciones_finales_steve.json',dict(source='GET /api/v1/transactions/{id}; contadores Wh del EVSE simulado',
        transactions=transactions,remaining_active=remaining,total_delivered_kwh=sum(t['delivered_kwh'] for t in transactions)))
    text='# Contadores finales confirmados en SteVe\n\nLectura de las transacciones propias, sin modificar la base de datos. Energia = (stopValue - startValue) / 1000; contadores OCPP en Wh. Son equipos simulados.\n\n| Transaccion | Equipo | Inicio UTC | Fin UTC | kWh | Cierre |\n|---|---|---|---|---:|---|\n'
    for t in transactions:text+=f"| {t['id']} | {t['chargeBoxId']} | {t['startTimestamp']} | {t['stopTimestamp']} | {t['delivered_kwh']:.3f} | {t['stopReason']} / {t['stopEventActor']} |\n"
    text+=f"\nTotal de las {len(transactions)} sesiones: **{sum(t['delivered_kwh'] for t in transactions):.3f} kWh**. Transacciones propias aun activas: **{len(remaining)}**.\n"
    (folder/'TRANSACCIONES_FINALES.md').write_text(text,encoding='utf-8')
    print(text,flush=True)

if __name__=='__main__':main()
