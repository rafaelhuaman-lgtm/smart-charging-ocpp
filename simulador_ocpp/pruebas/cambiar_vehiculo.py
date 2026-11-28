"""Cerrar una sesion y simular otro vehiculo, sin reiniciar los demas equipos."""
import argparse
import json
import math
import re
import time
import uuid
from cambio_vehiculo import DIRECTORY, write_json
from acceso import motivo_denegacion
from steve_adapter import SteveAdapter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--equipo', required=True)
    parser.add_argument('--conector', type=int, default=1)
    parser.add_argument('--usuario', required=True)
    parser.add_argument('--soc', type=float, required=True,
                        help='Porcentaje interno del simulador; no se entrega al controlador')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', args.equipo):
        parser.error('Identificador de equipo invalido')
    status_path = DIRECTORY / (args.equipo + '.status.json')

    def status():
        if not status_path.exists():
            raise RuntimeError('Reinicia los simuladores con la nueva version antes de usar esta orden.')
        data = json.loads(status_path.read_text(encoding='utf-8'))
        if time.time() - data['updated'] > 5:
            raise RuntimeError('El simulador no esta conectado o no responde; no se modifica la sesion.')
        return data

    state = status()
    connector = state['connectors'][str(args.conector)]
    reason = motivo_denegacion({'acceso': connector['access']}, args.usuario)
    if reason:
        raise ValueError('Usuario no autorizado: ' + reason)
    if not math.isfinite(args.soc) or not 0 <= args.soc < connector['target_soc']:
        raise ValueError('SOC fuera del intervalo permitido para este vehiculo.')
    adapter = SteveAdapter()
    rows = adapter.transactions()
    if any(r['id_tag'] == args.usuario for r in rows):
        raise RuntimeError('El nuevo usuario ya tiene una transaccion activa.')
    selected = [r for r in rows if r['charge_box_id'] == args.equipo
                and int(r['evse_id']) == args.conector]
    if len(selected) > 1:
        raise RuntimeError('Hay varias transacciones para el conector; revisar antes de continuar.')
    if selected:
        transaction = selected[0]['transaction_pk']
        if str(connector['transaction']) != str(transaction):
            raise RuntimeError('SteVe y el simulador no coinciden en la transaccion activa.')
        print('Cerrando solamente', args.equipo, 'transaccion', transaction, flush=True)
        adapter.stop(args.equipo, transaction)
    deadline = time.monotonic() + 45
    while True:
        current = status()
        if current['instance'] != state['instance']:
            raise RuntimeError('El equipo se reconecto durante el cambio; revisar y repetir.')
        active = [r for r in adapter.transactions() if r['charge_box_id'] == args.equipo
                  and int(r['evse_id']) == args.conector]
        local = current['connectors'][str(args.conector)]
        if not active and local['transaction'] is None and not local['busy']:
            break
        if time.monotonic() > deadline:
            raise RuntimeError('Cierre no confirmado; no se prepara otro vehiculo.')
        time.sleep(1)
    request = DIRECTORY / (args.equipo + '.request.json')
    reply = DIRECTORY / (args.equipo + '.reply.json')
    identifier = uuid.uuid4().hex
    if request.exists():
        raise RuntimeError('Hay otra orden local pendiente para este equipo.')
    write_json(request, dict(id=identifier, instance=state['instance'], expires=time.time()+10,
                            connector=args.conector, tag=args.usuario, soc=args.soc))
    deadline = time.monotonic()+12
    while True:
        if reply.exists():
            response = json.loads(reply.read_text(encoding='utf-8'))
            if response.get('id') == identifier:
                if not response['ok']:
                    raise RuntimeError(response['error'])
                break
        if time.monotonic() > deadline:
            raise RuntimeError('Sin confirmacion del cambio de bateria; no se solicita inicio.')
        time.sleep(.5)
    print('Bateria preparada. Solicitando nueva sesion para', args.usuario, flush=True)
    adapter.start(args.equipo, args.usuario, args.conector)
    deadline = time.monotonic()+30
    while time.monotonic() < deadline:
        for row in adapter.transactions():
            if (row['charge_box_id'] == args.equipo and int(row['evse_id']) == args.conector
                    and row['id_tag'] == args.usuario):
                print('Nueva transaccion confirmada:', row['transaction_pk'])
                return
        time.sleep(1)
    raise RuntimeError('Inicio enviado, pero transaccion aun no confirmada. Consultar SteVe antes de repetir.')


if __name__ == '__main__':
    main()
