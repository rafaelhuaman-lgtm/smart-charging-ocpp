"""Cuarentena por conector. Desconexion no equivale a potencia cero."""
import time
import json
import math
from pathlib import Path
from datos_control import epoch
from topologia import groups


def load_isolation_policy(path=None):
    policy = json.loads(Path(path or Path(__file__).resolve().parents[1] /
        'configuracion/aislamiento.json').read_text(encoding='utf-8'))
    if (set(policy) != {'retry_s', 'recovery_samples'} or
        isinstance(policy['retry_s'], bool) or not isinstance(policy['retry_s'], (int,float)) or
        not math.isfinite(policy['retry_s']) or policy['retry_s'] <= 0 or
        type(policy['recovery_samples']) is not int or policy['recovery_samples'] < 2):
        raise ValueError('Politica de aislamiento invalida')
    return policy


class MissingPower(RuntimeError):
    """La transaccion existe, pero aun no hay una muestra de potencia."""


class ConnectorFault(TimeoutError):
    """Orden parcial: no aumentar otros permisos ni cerrar todo por defecto."""


class ControlGuardError(TimeoutError):
    """La seguridad global no se debe clasificar como averia individual."""


class Isolation:
    def __init__(self, configs, journal, retry_s=60, recovery_samples=3):
        self.configs, self.journal = configs, journal
        self.retry_s, self.recovery_samples = retry_s, recovery_samples
        self.faults = {}
        self.waiting = {}
        self.seen_tx = {}

    def fail(self, box, error, *, accepted_kw=None, expires=None):
        self.waiting.pop(box, None)
        state = self.faults.setdefault(box, dict(since=time.monotonic(), next_retry=0,
            zero_sent=None, zero_accepted=False, good=0, last_stamp=None))
        state.update(error=str(error), good=0)
        # Una avería distinta del corte de enlace invalida la retención reducida.
        maximum = self.configs[box]['potencia_max_kw']
        state['held_kw'] = maximum if accepted_kw is None else accepted_kw
        state['held_until'] = expires
        self.journal(dict(event='conector_aislado', box=box, reason=str(error),
            held_kw=self.retained_kw(box)))

    def retained_kw(self, box):
        maximum = self.configs[box]['potencia_max_kw']
        state = self.faults.get(box)
        if not state or box in self.waiting:
            return maximum
        deadline = state.get('held_until')
        if deadline is not None and time.monotonic() >= deadline:
            state.update(held_kw=maximum, held_until=None)
            self.journal(dict(event='retencion_vencida', box=box, held_kw=maximum))
        return state.get('held_kw', maximum)

    def held_power(self):
        # Aplicar la misma retención al presupuesto global y al de la estación.
        mapping, limits = groups(self.configs)
        by_station = {}
        for box in self.faults.keys() | self.waiting.keys():
            station = mapping[box]
            by_station[station] = by_station.get(station, 0) + self.retained_kw(box)
        return sum(min(p, limits[s]['max_kw']) for s, p in by_station.items())

    def available_configs(self, configs):
        mapping, limits = groups(self.configs)
        result = {}
        for box, cfg in configs.items():
            station = mapping[box]
            failed = [b for b in self.faults.keys() | self.waiting.keys() if mapping[b] == station]
            held = sum(self.retained_kw(b) for b in failed)
            remaining = max(0, limits[station]['max_kw'] - held)
            slots = max(0, limits[station]['slots'] - len(failed))
            result[box] = dict(cfg, equipment_max_kw=max(1e-9, remaining),
                max_active_connectors=max(1, slots),
                potencia_disponible_kw=min(cfg.get('potencia_disponible_kw', cfg['potencia_max_kw']),
                    remaining if slots else 0))
        return result

    def snapshot(self, backend):
        result = {}
        for box, tx in backend.cached.items():
            backend.check_guard()
            try:
                if hasattr(type(backend), 'read_link'):
                    row = backend.read_link(box, tx)
                    if row is None:
                        continue
                else:
                    row = backend.read({box: tx})[box]
            except ControlGuardError:
                raise
            except Exception as exc:
                ident = str(tx['transaction_pk'])
                if isinstance(exc, MissingPower) and box not in self.faults and self.seen_tx.get(box) != ident:
                    age = time.time() - epoch(tx['start_timestamp'])
                    if 0 <= age < backend.age:
                        if self.waiting.get(box) != ident:
                            self.journal(dict(event='esperando_primera_medicion', box=box, transaction_id=ident))
                        self.waiting[box] = ident
                        continue
                self.fail(box, exc)
                row = None
            if row is not None:
                self.seen_tx[box] = str(tx['transaction_pk'])
                if self.waiting.pop(box, None) is not None:
                    self.journal(dict(event='primera_medicion_recibida', box=box, transaction_id=self.seen_tx[box]))
            if box not in self.faults:
                result[box] = row
                continue
            state = self.faults[box]
            transaction = str(tx['transaction_pk'])
            if state.get('transaction') != transaction:
                state.update(transaction=transaction, zero_accepted=False, good=0,
                    last_stamp=None, next_retry=0)
            # Tres muestras distintas posteriores a una orden cero aceptada.
            if row is not None and state['zero_accepted']:
                stamp = epoch(row['timestamp_utc'])
                if stamp >= state['zero_sent'] and (state['last_stamp'] is None or stamp > state['last_stamp']):
                    state['last_stamp'] = stamp
                    state['good'] = state['good'] + 1 if row['power_kw'] <= .002 else 0
                if state['good'] >= self.recovery_samples:
                    backend.limit_bounds[box] = (str(tx['transaction_pk']), 0)
                    del self.faults[box]
                    result[box] = row
                    self.journal(dict(event='conector_recuperado', box=box))
                    continue
            if time.monotonic() >= state['next_retry']:
                state['next_retry'] = time.monotonic() + self.retry_s
                state['zero_sent'], state['zero_accepted'] = time.time(), False
                state['good'] = 0
                try:
                    reply = backend.send_limit(backend.connect(), tx, 0)
                    state['zero_accepted'] = reply.get('status') == 'Accepted'
                    self.journal(dict(event='cero_conector_aislado', box=box, **reply))
                except Exception as exc:
                    state['error'] = str(exc)
        # Una transaccion desaparecida no demuestra por si sola consumo cero.
        # Mantener la cuarentena hasta ver recuperacion o reiniciar tras inspeccion.
        return result
