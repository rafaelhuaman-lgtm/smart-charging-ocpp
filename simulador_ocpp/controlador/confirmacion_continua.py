"""Confirmación por cuatro MeterValues sin detener el reloj entre muestras."""
import math
import time
from backend_control import BackendSteVe
from aislamiento_control import ConnectorFault
from datos_control import epoch, iso
from topologia import validate_targets


class BackendSteVeContinuo(BackendSteVe):
    samples_needed = 4

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pending = {}
        self.verified = {}
        self.permissions = {}
        self.increase_guard = None
        self.isolation.recovery_samples = max(self.samples_needed, self.isolation.recovery_samples)

    def permission_valid(self, box, sample_epoch=None):
        permit = self.permissions.get(box)
        if not permit or permit['tx'] != str(self.cached[box]['transaction_pk']):
            return False
        watchdog = self.configs[box].get('watchdog_s', 0)
        return (not watchdog or time.monotonic()-permit['sent_mono'] < watchdog) and (
            sample_epoch is None or sample_epoch >= permit['valid_from'])

    def renew_due(self, desired, before, exclude=()):
        """Renovar el permiso existente no concede el aumento que esta esperando."""
        sent = {}
        for box, permit in list(self.permissions.items()):
            if box in exclude or box not in before or box not in desired or box in self.isolation.faults:
                continue
            if permit['tx'] != str(self.cached[box]['transaction_pk']):
                continue
            watchdog = self.configs[box].get('watchdog_s', 0)
            interval = min(20.0, watchdog*.5) if watchdog else 20.0
            if time.monotonic()-permit['sent_mono'] < interval or desired[box] < permit['kw']-1e-8:
                continue
            self.check_guard()
            sent[box] = self.issue(box, permit['kw'], 'renew_permission')
        return sent

    def observe_readings(self, box, tx, rows):
        order = self.pending.get(box)
        if not order:
            return
        if box in self.isolation.faults or order['tx'] != str(tx['transaction_pk']):
            del self.pending[box]
            self.verified.pop(box, None)
            return
        now = time.time()
        readings = {}
        for r in rows:
            if r.get('measurand') != 'Power.Active.Import' or r.get('phase'):
                continue
            stamp = epoch(r['valueTimestamp'])
            if stamp < order['sent'] or stamp <= order['last'] or stamp > now:
                continue
            try:
                power = float(r['value']) / {'W': 1000, 'kW': 1}[r['unit']]
            except (KeyError, ValueError, TypeError, OverflowError):
                power = math.nan
            if stamp in readings and readings[stamp] != power:
                power = math.nan
            readings[stamp] = power
        for stamp, power in sorted(readings.items()):
            if stamp > order['deadline']:
                break
            if now-stamp > self.age or (order['count'] and stamp-order['last'] > self.age):
                order['count'] = 0
            order['last'] = stamp
            valid = now-stamp <= self.age and math.isfinite(power) and 0 <= power <= order['kw']+.002
            order['count'] = order['count']+1 if valid else 0
            self.journal(dict(event='evidencia_perfil', box=box, transaction_id=order['tx'],
                              sent_at=iso(order['sent']), sample_utc=iso(stamp), target_kw=order['kw'],
                              measured_kw=power if math.isfinite(power) else None, consecutive=order['count'],
                              sample_delay_s=stamp-order['sent'], observed_delay_s=time.monotonic()-order['sent_mono']))
        if order['count'] >= self.samples_needed:
            self.limit_bounds[box] = (order['tx'], order['kw'])
            self.verified[box] = self.limit_bounds[box]
            del self.pending[box]
            self.journal(dict(event='perfil_verificado', box=box, sent_at=iso(order['sent']),
                              transaction_id=order['tx'], target_kw=order['kw'],
                              observed_elapsed_s=time.monotonic()-order['sent_mono']))
            return
        if time.monotonic() > order['deadline_mono']:
            self.pending.pop(box, None)
            raise ConnectorFault('Cuatro lecturas consecutivas sin confirmar: '+box)

    def issue(self, box, target, phase):
        tx = self.cached[box]
        identity = str(tx['transaction_pk'])
        bound = self.bound(box)
        sent = time.time()
        sent_mono = time.monotonic()
        previous = self.permissions.get(box)
        equivalent = bool(previous and previous['tx'] == identity and
                          abs(previous['kw']-target) < 1e-8 and self.permission_valid(box))
        self.limit_bounds[box] = identity, max(bound, target)
        if not equivalent:
            self.verified.pop(box, None)
        op = dict(box=box, transaction_id=identity, sent_at=iso(sent), target_kw=target, phase=phase, previous_bound_kw=bound)
        self.journal(dict(op, event='solicitud'))
        try:
            reply = self.send_limit(self.connect(), tx, target)
        except Exception as exc:
            self.pending.pop(box, None)
            self.verified.pop(box, None)
            self.permissions.pop(box, None)
            self.isolation.fail(box, exc)
            self.journal(dict(op, event='error_orden', error=str(exc)))
            raise ConnectorFault(str(exc)) from exc
        self.permissions[box] = dict(tx=identity, kw=target, sent=sent, sent_mono=sent_mono,
            valid_from=previous['valid_from'] if equivalent else sent)
        if not equivalent:
            self.pending[box] = dict(tx=identity, kw=target, sent=sent, last=sent-0.000001, count=0,
                                     deadline=sent+self.timeout, sent_mono=sent_mono,
                                     deadline_mono=sent_mono+self.timeout, reduction=target < bound-1e-8)
        else:
            op['confirmation_mode'] = 'renewal_preserves_existing_evidence'
        op.update(reply, event='respuesta', request_elapsed_s=time.monotonic()-sent_mono)
        self.journal(op)
        return op

    def bound(self, box):
        old = self.limit_bounds.get(box)
        if old and old[0] == str(self.cached[box]['transaction_pk']):
            return old[1]
        return self.configs[box]['potencia_max_kw']

    def apply(self, targets, before):
        validate_targets(self.configs, targets)
        self.applied_targets, self.actual_sent_targets, self.deferred_increases = {}, {}, {}
        operations = []
        def last_target(box):
            p = self.pending.get(box)
            return p['kw'] if p else self.bound(box)
        for box in sorted(targets, key=lambda b: targets[b] >= last_target(b)-1e-8):
            self.check_guard()
            target = targets[box]
            old = last_target(box)
            p = self.pending.get(box)
            if p and abs(target-old) < 1e-8:
                self.applied_targets[box] = old
                continue
            increase = target > old+1e-8
            budget_blocks = (not self.increase_guard(box, target) if self.increase_guard is not None
                             else any(v['reduction'] for v in self.pending.values())) if increase else False
            if increase and (p or budget_blocks
                             or (self.increases_allowed and not self.increases_allowed())):
                self.deferred_increases[box] = target
                self.applied_targets[box] = old
                continue
            op = self.issue(box, target, 'reduce_permission' if target < old else 'increase_or_refresh')
            self.actual_sent_targets[box] = self.applied_targets[box] = target
            operations.append(op)
        return before, operations, {}

    def snapshot(self):
        for box in list(self.verified):
            if box not in self.cached or not self.permission_valid(box):
                self.verified.pop(box, None)
        records = super().snapshot()
        self.latest_snapshot = records
        for box in list(self.pending):
            if box not in records:
                self.pending.pop(box)
                self.verified.pop(box, None)
        return records

    def request_safe_zero(self):
        """Durante la operación se vuelve al ciclo; solo el cierre espera en línea."""
        errors = []
        verified_zero = {}
        for box, tx in self.cached.items():
            ident = str(tx['transaction_pk'])
            row = getattr(self, 'latest_snapshot', {}).get(box)
            if box in self.isolation.faults:
                errors.append(box + ': aislado, potencia desconocida')
                continue
            if self.pending.get(box, {}).get('kw') == 0:
                continue
            if (self.verified.get(box) == (ident, 0) and row and row['power_kw'] <= .002
                    and 0 <= time.time()-epoch(row['timestamp_utc']) <= self.age):
                verified_zero[box] = row
                continue
            try:
                self.issue(box, 0, 'seguridad')
            except Exception as exc:
                errors.append(str(exc))
        confirmed = bool(self.cached) and len(verified_zero) == len(self.cached) and not self.unmanaged
        return dict(confirmed=confirmed, errors=errors, measurements=verified_zero)

    def zero(self):
        if self.offline or self.unmanaged:
            return dict(confirmed=False, errors=['Sin evidencia de cero para todos los puntos'], measurements={})
        unknown = sorted(self.isolation.faults.keys() | self.isolation.waiting.keys() | self.missing_sessions.keys())
        errors = ['Potencia desconocida al cierre: '+box for box in unknown]
        measured = {}
        try:
            active = self.connect().transactions()
            owned = {(t['charge_box_id'], int(t['evse_id']), str(t['transaction_pk'])) for t in self.cached.values()}
            if {(t['charge_box_id'], int(t['evse_id']), str(t['transaction_pk'])) for t in active} != owned:
                raise RuntimeError('Sesiones cambiaron; verificar cierre')
            sent = set()
            for box in self.cached:
                try:
                    self.issue(box, 0, 'cierre')
                    sent.add(box)
                except Exception as exc:
                    errors.append(box+': '+str(exc))
            deadline = time.monotonic()+self.timeout
            while sent and time.monotonic() < deadline:
                for box in list(sent):
                    try:
                        measured.update(self.read({box:self.cached[box]}))
                        if self.verified.get(box) == (str(self.cached[box]['transaction_pk']),0):
                            sent.remove(box)
                    except Exception as exc:
                        errors.append(box+': '+str(exc))
                        sent.remove(box)
                if sent: time.sleep(.5)
            for box, tx in self.cached.items():
                if self.verified.get(box) != (str(tx['transaction_pk']), 0):
                    errors.append('Cero sin cuatro lecturas: '+box)
        except Exception as exc:
            errors.append(str(exc))
        return dict(confirmed=not errors, errors=errors, measurements=measured, unknown_connectors=unknown)
