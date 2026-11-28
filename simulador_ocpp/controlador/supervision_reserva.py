"""Unico propietario de la reserva: analiza cada muestra fuera del hilo OCPP.

El supervisor no envia ordenes. Publica instantaneas coherentes y vigila silencio;
el ejecutor consulta guardas entre operaciones. No interrumpe HTTP bloqueado.
"""
import copy
import json
import math
import threading
import time
from pathlib import Path


DEFAULT_POLICY = {
    'missing_step_kw': 0.5, 'missing_step_s': 10.0, 'max_missing_s': 60.0,
    'recovery_samples': 3, 'stabilization_kw': 2.0, 'stabilization_s': 300.0,
    'freshness_s': 15.0, 'supervisor_tick_s': 0.25, 'analysis_timeout_s': 2.0,
    'drop_absolute_kw': 3.0, 'drop_relative': 0.30,
    'drop_confirm_samples': 3, 'drop_tolerance_kw': 1.0,
    'dispatch_deadband_kw': 0.2, 'dispatch_total_deadband_kw': 0.5,
    'refresh_s': 20.0, 'increase_stable_s': 10.0,
}


def load_supervision_policy(path=None):
    path = Path(path or Path(__file__).resolve().parents[1] / 'configuracion/supervision.json')
    return validate_supervision_policy(json.loads(path.read_text(encoding='utf-8')))


def validate_supervision_policy(policy):
    if set(policy) != set(DEFAULT_POLICY):
        raise ValueError('Claves de supervision incompletas o desconocidas')
    for key, value in policy.items():
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
            raise ValueError('Parametro de supervision invalido: ' + key)
    for key in ('missing_step_s', 'freshness_s', 'supervisor_tick_s', 'analysis_timeout_s', 'refresh_s'):
        if policy[key] <= 0:
            raise ValueError('Parametro de tiempo debe ser positivo: ' + key)
    for key in ('recovery_samples', 'drop_confirm_samples'):
        if not isinstance(policy[key], int) or policy[key] < 1:
            raise ValueError('Contador invalido: ' + key)
    if policy['drop_relative'] > 1 or policy['supervisor_tick_s'] > policy['analysis_timeout_s']:
        raise ValueError('Fraccion o periodo de supervision invalido')
    return dict(policy)


class SupervisionReserva:
    """Ingesta serial + reloj independiente; snapshots no mezclan base y reserva."""
    def __init__(self, reserve, policy=None, clock=time.monotonic, journal=None):
        self.reserve = reserve
        self.policy = validate_supervision_policy(policy or DEFAULT_POLICY)
        self.clock = clock
        self.journal = journal
        self.last_logged = None
        self.journal_lock = threading.Lock()
        self.lock = threading.RLock()
        self.last_row = None
        self.last_valid = None
        self.result = None
        self.sequence = 0
        self.good = 0
        self.ready = False
        self.episode = None
        self.episode_floor = 0.0
        self.suspended = True
        self.stable_until = None
        self.reason = 'arranque'
        self.drop = None
        self.error = None
        self.transient_error = None
        self.analysis_started = None
        self.compute_s = None
        self.ingest_started_utc = None
        self.heartbeat = clock()
        self.stop_event = threading.Event()
        self.thread = None
        self.status = 'ARRANQUE'

    def start(self):
        if self.thread is not None:
            raise RuntimeError('Supervisor ya iniciado')
        self.heartbeat = self.clock()
        self.thread = threading.Thread(target=self._run, name='supervision-reserva', daemon=True)
        self.thread.start()
        return self

    def _run(self):
        while not self.stop_event.wait(self.policy['supervisor_tick_s']):
            if self.clock()-self.heartbeat > self.policy['analysis_timeout_s']:
                self.transient_error = 'Supervisor de reserva sin latido'
            self.heartbeat = self.clock()
            try:
                self.record(self.snapshot())
            except TimeoutError as exc:
                self.transient_error = str(exc)
            except Exception as exc:
                self.error = str(exc)
            self.heartbeat = self.clock()

    def close(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2)

    def fail(self, reason):
        self.error = str(reason)

    def record(self, state):
        """Registro por muestra/transicion, no una nueva medicion por cada tick."""
        if self.journal is None:
            return
        key = (state['meter_sequence'], state['analysis_state'], state['missing_extra_kw'],
               state['stabilization_extra_kw'], state['drop_hold_kw'])
        with self.journal_lock:
            if key != self.last_logged:
                self.journal(state)
                self.last_logged = key

    def _gap(self, now):
        if self.episode is None:
            self.episode = self.last_valid['received_monotonic'] if self.last_valid else now
            self.episode_floor = 0.0
        self.good = 0
        self.ready = False
        self.drop = None
        # Una recaida durante estabilizacion exige recuperar desde cero.
        if self.stable_until is not None:
            self.suspended = True
            self.stable_until = None

    def _age_policy(self, now, grow=True):
        q = self.policy
        if self.last_valid is None:
            return 0.0
        age = max(0.0, now - self.last_valid['received_monotonic'])
        # Detectar silencio incluso si no llega ningun mensaje.
        if age > q['freshness_s']:
            self._gap(now)
        if self.episode is not None:
            if now - self.episode >= q['max_missing_s']:
                self.suspended = True
            steps = math.floor((age + 1e-6) / q['missing_step_s'])
            if grow:
                self.episode_floor = max(self.episode_floor, steps * q['missing_step_kw'])
        return age

    def ingest(self, row):
        compute_started = time.perf_counter()
        self.ingest_started_utc = time.time()
        self.analysis_started = self.clock()
        try:
            with self.lock:
                now = self.clock()
                self._age_policy(now, grow=False)
                t = row.get('t')
                stamp = row.get('received_monotonic', now)
                if (not isinstance(t, (int, float)) or not math.isfinite(t) or
                        not math.isfinite(stamp) or stamp > now + 1e-6):
                    raise ValueError('Tiempo de adquisicion invalido')
                if self.last_row is not None and t <= self.last_row['t']:
                    raise ValueError('Medicion repetida o retroceso temporal')
                consecutive = self.last_row is not None and abs(t-self.last_row['t']-self.reserve.interval_s) < 1e-6
                wall_consecutive = self.last_valid is not None and stamp-self.last_valid['received_monotonic'] >= self.reserve.interval_s * 0.5
                if self.last_row is not None and not consecutive:
                    self.reserve.reset_recent()
                    self._gap(now)
                self.sequence += 1
                self.last_row = dict(row, received_monotonic=stamp, source_sequence=self.sequence)
                p = row.get('p')
                valid = (not isinstance(p, bool) and isinstance(p, (int, float)) and
                         math.isfinite(p) and p >= 0 and
                         row.get('quality') in ('observada', 'synthetic', 'synthetic_surge') and
                         now-stamp <= self.policy['freshness_s'])
                if not valid:
                    self._gap(now)
                    self._age_policy(now)
                    self.record(self.snapshot())
                    return
                previous = self.last_valid
                # Actualizar toda muestra valida aunque el controlador siga en HTTP.
                result = self.reserve.update(t, p)
                if self.transient_error is not None:
                    self._gap(now)
                    self.suspended = True
                    self.stable_until = None
                    self.reason = 'recuperacion'
                    self.transient_error = None
                self.compute_s = time.perf_counter()-compute_started
                q = self.policy
                if self.drop is not None:
                    d = self.drop
                    if p >= d['anchor'] - max(q['drop_absolute_kw'], d['anchor']*q['drop_relative']):
                        self.drop = None
                    elif consecutive and wall_consecutive and abs(p-d['candidate']) <= q['drop_tolerance_kw']:
                        d['count'] += 1
                        if d['count'] >= q['drop_confirm_samples']:
                            self.drop = None
                    else:
                        d.update(candidate=p, count=0)
                elif previous is not None and p < previous['p'] - max(q['drop_absolute_kw'], previous['p']*q['drop_relative']):
                    self.drop = dict(anchor=previous['p'], candidate=p, count=0)
                self.result = result
                self.last_valid = dict(self.last_row)
                if not consecutive or not wall_consecutive:
                    self.good = 0
                self.good += 1
                if not self.ready and self.good >= q['recovery_samples']:
                    if self.suspended:
                        self.stable_until = now + q['stabilization_s']
                        self.reason = 'arranque' if self.episode is None else 'recuperacion'
                    self.ready = True
                    self.suspended = False
                    self.episode = None
                    self.episode_floor = 0.0
        except TimeoutError as exc:
            self.transient_error = str(exc)
            raise
        except Exception as exc:
            self.fail(exc)
            raise
        finally:
            self.analysis_started = None
        self.record(self.snapshot())

    def snapshot(self):
        now = self.clock()
        # No esperar indefinidamente un calculo bloqueado: el ejecutor ira a cero.
        if self.analysis_started is not None and now-self.analysis_started > self.policy['analysis_timeout_s']:
            self.transient_error = 'Calculo de reserva bloqueado'
            raise TimeoutError('Calculo de reserva bloqueado')
        if self.thread is not None and now-self.heartbeat > self.policy['analysis_timeout_s']:
            self.transient_error = 'Supervisor de reserva sin latido'
            raise TimeoutError('Supervisor de reserva sin latido')
        if not self.lock.acquire(timeout=self.policy['analysis_timeout_s']):
            self.transient_error = 'Instantanea de reserva no disponible'
            raise TimeoutError('Instantanea de reserva no disponible')
        try:
            if self.error:
                raise RuntimeError('Analisis de medidor: ' + self.error)
            if self.transient_error:
                raise TimeoutError(self.transient_error)
            age = self._age_policy(now)
            if self.stable_until is not None and now >= self.stable_until and self.ready:
                self.stable_until = None
            stabilization = self.policy['stabilization_kw'] if self.stable_until is not None and self.ready else 0.0
            blocked = self.suspended or self.result is None
            mode = ('SIN_DATOS_FIABLES' if blocked else 'DEGRADADO' if self.episode is not None
                    else 'ESTABILIZACION' if stabilization else 'NORMAL')
            drop_held = max(0, self.drop['anchor']-self.last_valid['p']) if self.drop else 0.0
            self.status = mode
            nominal = self.result['reserve_kw'] if self.result else 0.0
            return copy.deepcopy((self.result or {}) | dict(
                sample=self.last_valid, meter_sequence=self.sequence,
                latest_input=self.last_row, analysis_state=mode, analysis_reason=self.reason,
                recovery_valid_samples=self.good, base_age_s=age, force_zero=blocked,
                forbid_increase=self.episode is not None, base_estimated=self.episode is not None,
                nominal_reserve_kw=nominal, missing_extra_kw=self.episode_floor,
                stabilization_extra_kw=stabilization, drop_hold_kw=drop_held,
                drop_confirmation=self.drop, stabilization_remaining_s=max(0,(self.stable_until or now)-now),
                reserve_kw=nominal+self.episode_floor+stabilization+drop_held,
                reserve_compute_s=self.compute_s, reserve_ingest_wall_epoch=self.ingest_started_utc,
                analysis_timestamp_monotonic=now))
        finally:
            self.lock.release()


class EnvioSelectivo:
    """Compara contra permisos confirmados; no pospone ninguna reduccion."""
    def __init__(self, policy):
        self.policy = policy
        self.confirmed = {}
        self.pending_increase = {}

    def invalidate(self):
        self.confirmed.clear()
        self.pending_increase.clear()

    def select(self, desired, measured, configs, budget, now, force=False):
        from topologia import validate_targets
        q = self.policy
        actual, send, reasons = {}, {}, {}
        for b, target in desired.items():
            tx = str(measured[b]['transaction_id'])
            old = self.confirmed.get(b)
            if old is None or old['tx'] != tx:
                actual[b] = send[b] = target
                reasons[b] = 'sesion_nueva_o_limite_desconocido'
                continue
            delta = target-old['kw']
            refresh = now-old['sent'] >= q['refresh_s']
            significant = delta > q['dispatch_deadband_kw']
            if delta > 1e-8:
                started, previous = self.pending_increase.get(b, (now, target))
                if abs(previous-target) > q['dispatch_deadband_kw']:
                    started = now
                self.pending_increase[b] = (started, target)
            else:
                self.pending_increase.pop(b, None)
            stable = delta <= 0 or now-self.pending_increase[b][0] >= q['increase_stable_s']
            if force or delta < -1e-8 or (significant and stable):
                actual[b] = send[b] = target
                reasons[b] = 'seguridad_o_reduccion' if delta < 0 or force else 'cambio_significativo'
            else:
                actual[b] = old['kw']
                reasons[b] = 'mantener_permiso_confirmado'
                if refresh:
                    send[b] = old['kw']
                    reasons[b] = 'renovacion'
        # Diferencias pequenas acumuladas tambien pueden ser relevantes.
        if sum(max(0,desired[b]-actual[b]) for b in desired) > q['dispatch_total_deadband_kw']:
            for b in desired:
                pending = self.pending_increase.get(b)
                if desired[b] > actual[b] and pending and now-pending[0] >= q['increase_stable_s']:
                    actual[b] = send[b] = desired[b]
                    reasons[b] = 'cambio_total_acumulado'
        # Nunca mantener una mezcla que exceda presupuesto, topologia o techo EV.
        valid = sum(actual.values()) <= budget+1e-8 and all(actual[b] <= configs[b].get('potencia_disponible_kw', configs[b]['potencia_max_kw'])+1e-8 for b in actual)
        try:
            validate_targets(configs, actual)
        except ValueError:
            valid = False
        if not valid:
            actual, send = dict(desired), dict(desired)
            reasons = {b: 'recalculo_por_restricciones' for b in desired}
        return actual, send, reasons

    def commit(self, targets, measured, now):
        for b, kw in targets.items():
            self.confirmed[b] = dict(tx=str(measured[b]['transaction_id']), kw=kw, sent=now)
