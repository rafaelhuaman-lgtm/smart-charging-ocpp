from datetime import datetime, timezone
import time
import argparse
from pathlib import Path
from configuracion_evse import obtener_configuraciones_validacion
from steve_adapter import SteveAdapter


def cerrar_huerfana(adapter, row):
    _, page = adapter.request('/manager/chargingProfiles/add')
    url, _ = adapter.request(
        '/manager/transactions/stop/' + row['transaction_pk'],
        {'_csrf': adapter.csrf(page)},
    )
    print('Cierre administrativo de sesion huerfana', row['transaction_pk'], url, flush=True)


parser=argparse.ArgumentParser()
parser.add_argument("--infraestructura",type=Path)
parser.add_argument("--simulacion",type=Path,help="Parametros del banco simulado")
args=parser.parse_args()
configs=obtener_configuraciones_validacion(args.infraestructura, args.simulacion)
allowed={(c["equipment_id"],str(c["connector_id"]),c["demo_id_tag"]) for c in configs}
a = SteveAdapter()
for row in a.transactions():
    if (row['charge_box_id'],row['evse_id'],row['id_tag']) not in allowed:
        continue
    try:
        print(row['charge_box_id'], a.stop(row['charge_box_id'], row['transaction_pk']), flush=True)
    except ConnectionError:
        cerrar_huerfana(a, row)
    except RuntimeError as exc:
        # SteVe conserva sesiones antiguas aunque el EVSE se haya reiniciado.
        started = datetime.fromisoformat(row['start_timestamp'].replace('Z', '+00:00'))
        is_old = (datetime.now(timezone.utc) - started).total_seconds() > 3600
        if 'OCPP rechazado' not in str(exc) or not is_old:
            raise
        cerrar_huerfana(a, row)

time.sleep(2)
print('Activas restantes:', a.transactions())
