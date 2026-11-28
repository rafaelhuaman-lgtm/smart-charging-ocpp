"""Cerrar una vez cada transaccion y reconciliar respuestas tardias por consulta."""
import time


def close_transactions(web, api, ids, timeout=60, clock=time.monotonic, sleep=time.sleep):
    ids={str(x) for x in ids}
    warnings=[]
    try:
        active=api.transactions()
    except Exception as exc:
        return dict(sessions_ended=False,session_close_errors=[str(exc)],session_close_warnings=[])
    for tx in active:
        if str(tx['transaction_pk']) in ids:
            try:web.stop(tx['charge_box_id'],tx['transaction_pk'])
            except Exception as exc:warnings.append(tx['charge_box_id']+': '+str(exc))
    deadline=clock()+timeout
    pending=set(ids);last_error=None
    while True:
        try:
            pending={str(t['transaction_pk']) for t in api.transactions()} & ids
            last_error=None
            if not pending:
                return dict(sessions_ended=True,session_close_errors=[],session_close_warnings=warnings)
        except Exception as exc:last_error=str(exc)
        if clock()>=deadline:
            errors=['Cierre no confirmado: '+', '.join(sorted(pending))]
            if last_error:errors.append(last_error)
            return dict(sessions_ended=False,session_close_errors=errors,session_close_warnings=warnings)
        sleep(.5)


def stop_after_faults(duration, consecutive):
    # El modo continuo mantiene las protecciones del controlador y espera recuperacion.
    return duration is not None and consecutive>=3
