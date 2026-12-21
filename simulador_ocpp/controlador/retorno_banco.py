"""Reautorización exclusiva de las sesiones del guion de emulación."""
from progreso_corte import cierre_valido
from datos_control import epoch

def reanudar(api, web, previous, expected_tag, remaining_s, record):
    box=previous['charge_box_id']
    if (box not in {'ESP32_TEST_01','ESP32_TEST_02','ESP32_TEST_03'} or
            previous['id_tag']!=expected_tag or remaining_s<=45):
        return False
    ended=api.transaction_details(previous['transaction_pk'])['transaction']
    if ended.get('stopReason')!='PowerLoss' or not cierre_valido(ended,previous):
        return False
    if box not in web.connected_stations(): return False
    if any(r['charge_box_id']==box for r in api.transactions()): return False
    record('retorno_powerloss',box=box,tag=expected_tag,previous=previous['transaction_pk'],
           stop=ended['stopTimestamp'],meter_stop=ended['stopValue'])
    web.start(box,expected_tag,1)
    return True
