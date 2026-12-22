"""Transporte real SteVe y banco virtual explicitamente separado."""
import math
import time
from datetime import datetime, timezone
from steve_api import SteveApiAdapter
from datos_control import epoch, iso
from topologia import connector_key, validate_targets
from aislamiento_control import MissingPower, ConnectorFault, Isolation, ControlGuardError, load_isolation_policy


class BackendSteVe:
    kind = 'steve'

    def __init__(self, configs, journal, age_s=20, confirmation_s=12, isolation_policy=None):
        self.progress = None
        self.configs = {x['id']: x for x in configs}
        self.journal = journal
        self.age = age_s
        self.timeout = confirmation_s
        self.adapter = None
        self.cached = {}
        self.missing_sessions = {}
        self.offline = False
        self.unmanaged = False
        self.limit_bounds = {}  # (transaccion, techo anterior potencialmente vigente)
        self.guard = None  # Solo el hilo de control envia ordenes.
        self.increases_allowed = None
        self.timing = {}
        self.isolation = Isolation(self.configs, journal, **(isolation_policy or load_isolation_policy()))

    def check_guard(self):
        if self.guard is not None:
            try:
                self.guard()
            except Exception as exc:
                raise ControlGuardError(str(exc)) from exc

    def connect(self):
        if self.offline:
            raise ConnectionError('Fallo de comunicacion INYECTADO; no se envian ordenes')
        if self.adapter is None:
            self.adapter = SteveApiAdapter(timeout=4)
        return self.adapter

    def snapshot(self):
        adapter = self.connect()
        tx = adapter.transactions()
        keys = [connector_key(x['charge_box_id'], int(x.get('evse_id', 1))) for x in tx]
        unknown = [key for key in keys if key not in self.configs]
        self.unmanaged = bool(unknown) or len(set(keys)) != len(tx)
        if unknown:
            raise RuntimeError('Sesiones fuera de configuracion: ' + ', '.join(unknown))
        if len(set(keys)) != len(tx):
            raise RuntimeError('Hay mas de una sesion activa en el mismo conector')
        tx.sort(key=lambda x: (x['start_timestamp'], int(x['transaction_pk'])))
        current = {connector_key(x['charge_box_id'], int(x.get('evse_id', 1))): x for x in tx}
        for box, old in self.cached.items():
            if box not in current or current[box]['transaction_pk'] != old['transaction_pk']:
                self.missing_sessions[box] = old
        for box, previous in list(self.missing_sessions.items()):
            if box in current and current[box]['transaction_pk'] == previous['transaction_pk']:
                self.missing_sessions.pop(box)
                continue
            try:
                details = adapter.transaction_details(previous['transaction_pk'])
                ended = details['transaction']
                start = epoch(previous['start_timestamp'])
                stop = epoch(ended['stopTimestamp'])
                initial = float(previous['start_value'])
                final = float(ended['stopValue'])
                confirmed = (str(ended['id']) == str(previous['transaction_pk'])
                    and ended['chargeBoxId'] == previous['charge_box_id']
                    and int(ended['connectorId']) == int(previous['evse_id'])
                    and ended.get('stopEventActor') == 'station'
                    and start <= stop <= time.time()+2
                    and math.isfinite(initial) and math.isfinite(final) and final >= initial)
            except (KeyError, TypeError, ValueError, RuntimeError, OSError, AttributeError):
                confirmed = False
            if confirmed:
                if self.progress:
                    self.progress.close(box,previous,ended)
                self.journal(dict(event='sesion_finalizada_ocpp', box=box,
                    transaction_id=str(previous['transaction_pk']),
                    stop_timestamp=ended['stopTimestamp'], stop_value_wh=final))
                self.missing_sessions.pop(box)
                self.isolation.faults.pop(box, None)
                self.isolation.waiting.pop(box, None)
                self.limit_bounds.pop(box, None)
                for name in ('pending', 'verified', 'permissions'):
                    getattr(self, name, {}).pop(box, None)
            elif (box not in self.isolation.faults or
                  self.isolation.faults[box].get('link_tx') == str(previous['transaction_pk'])):
                self.isolation.fail(box, 'Sesion desaparecida sin StopTransaction de la estacion comprobado')
                self.isolation.faults[box].pop('link_tx', None)
        self.cached = current
        rows = self.isolation.snapshot(self)
        # Comparar todas las edades con el mismo reloj aunque una lectura se demore.
        at = time.time()
        for box, row in rows.items():
            row['session_age_s'] = max(0, at - epoch(current[box]['start_timestamp']))
            if 'fifo_start' in row:
                row['fifo_age_s'] = max(0, at - epoch(row['fifo_start']))
        return rows

    def held_power(self):
        return self.isolation.held_power()

    def isolated_configs(self, configs):
        return self.isolation.available_configs(configs)

    def read(self, transactions):
        adapter = self.connect()
        result = {}
        for box, tx in transactions.items():
            self.check_guard()
            rows = adapter.readings(tx['transaction_pk'])
            def latest(measurand):
                candidates = [r for r in rows if r['measurand'] == measurand and not r.get('phase')]
                return max(candidates, key=lambda r: epoch(r['valueTimestamp'])) if candidates else None
            p = latest('Power.Active.Import')
            if p is None:
                raise MissingPower('Sin medicion de potencia: ' + box)
            timestamp = epoch(p['valueTimestamp'])
            if not -2 <= time.time() - timestamp <= self.age:
                raise RuntimeError('Medicion EVSE vencida: ' + box)
            if timestamp < epoch(tx['start_timestamp']):
                raise MissingPower('Sin medicion de potencia de la nueva transaccion: ' + box)
            value = float(p['value'])
            if p['unit'] not in ('W', 'kW') or not math.isfinite(value) or value < 0:
                raise ValueError('Potencia EVSE invalida: ' + box)
            e = latest('Energy.Active.Import.Register')
            energy = None
            if e and e['unit'] in ('Wh', 'kWh') and -2 <= time.time() - epoch(e['valueTimestamp']) <= self.age:
                counter = float(e['value']) / (1000 if e['unit'] == 'Wh' else 1)
                if math.isfinite(counter) and counter >= 0:
                    energy = counter
            soc_value = None
            # Un SOC defectuoso no invalida potencia/energia que si son utilizables.
            try:
                soc = latest('SoC')
                if (self.configs[box].get('reporta_soc', False) and soc
                        and soc['unit'] == 'Percent'
                        and epoch(soc['valueTimestamp']) >= epoch(tx['start_timestamp'])
                        and -2 <= time.time() - epoch(soc['valueTimestamp']) <= self.age):
                    v = float(soc['value'])
                    if math.isfinite(v) and 0 <= v <= 100:
                        soc_value = v
            except (TypeError, ValueError, KeyError, OverflowError):
                pass
            start_value = tx.get('start_value')
            start_kwh = float(start_value) / 1000 if start_value not in (None, '') else None
            if start_kwh is not None and (not math.isfinite(start_kwh) or start_kwh < 0):
                raise ValueError('Contador inicial invalido: ' + box)
            session_energy = energy - start_kwh if energy is not None and start_kwh is not None else None
            if session_energy is not None and session_energy < 0:
                raise ValueError('Contador menor al inicio de sesion: ' + box)
            session_age = time.time() - epoch(tx['start_timestamp'])
            if session_age < -2:
                raise ValueError('Inicio de sesion en el futuro: ' + box)
            result[box] = {'equipment_id': tx.get('charge_box_id',box), 'connector_id': int(tx.get('evse_id',1)),
                          'transaction_id': tx['transaction_pk'], 'id_tag': tx['id_tag'],
                           'power_kw': value / (1000 if p['unit'] == 'W' else 1),
                           'timestamp_utc': iso(timestamp), 'meter_kwh': energy,
                           'session_energy_kwh': session_energy, 'session_age_s': max(0, session_age),
                           'soc_percent': soc_value, 'start_timestamp': tx['start_timestamp'],
                           'origin': 'MeterValues de EVSE; en este laboratorio los equipos son simulados'}
            if self.progress:
                carry = self.progress.open(box, tx, adapter) / 1000
                ledger = self.progress.state[box]
                result[box]['fifo_start'] = ledger.get('fifo_start',tx['start_timestamp'])
                result[box]['carried_energy_kwh'] = carry
                result[box]['request_energy_kwh'] = None if session_energy is None else carry + session_energy
            if hasattr(self, 'observe_readings'):
                self.observe_readings(box, tx, rows)
        return result

    def apply(self, targets, before):
        self.timing = {}
        self.applied_targets = dict(targets)
        self.actual_sent_targets = {}
        self.deferred_increases = {}
        validate_targets(self.configs, targets)
        adapter = self.connect()
        operations, delays = [], {}
        def bound(box):
            tx = str(self.cached[box]['transaction_pk'])
            previous = self.limit_bounds.get(box)
            return previous[1] if previous and previous[0] == tx else self.configs[box]['potencia_max_kw']
        # Ordenar por el permiso previo, no por la medida redondeada: una medida
        # 3.710 puede superar un nuevo permiso 3.7099 aunque el anterior sea 3.7098.
        # Ese caso ES un aumento y debe esperar las reducciones del otro conector.
        reduce = [b for b in targets if targets[b] < bound(b) - 1e-8]
        other = [b for b in targets if b not in reduce]
        confirmed = dict(before)
        for batch in [reduce, other]:
            phase = 'reductions' if batch is reduce else 'increases_refresh'
            phase_start = time.monotonic()
            send_seconds = 0.0
            polls = 0
            metric = self.timing[phase] = {'send_s': 0.0, 'confirmation_s': 0.0,
                'total_s': 0.0, 'polls': 0, 'connectors': len(batch), 'completed': False}
            sent = {}
            for box in batch:
                self.check_guard()
                previous_bound = bound(box)
                if targets[box] > previous_bound + 1e-8 and self.increases_allowed is not None and not self.increases_allowed():
                    self.deferred_increases[box] = targets[box]
                    self.applied_targets[box] = previous_bound
                    self.journal(dict(event='aumento_pospuesto_ciclo_lento', box=box,
                        requested_kw=targets[box], retained_limit_kw=previous_bound))
                    continue
                sent[box] = time.time()
                self.actual_sent_targets[box] = targets[box]
                # Si la respuesta se pierde, un aumento pudo aplicarse igualmente.
                self.limit_bounds[box] = (str(self.cached[box]['transaction_pk']), max(bound(box), targets[box]))
                op = {'box': box, 'transaction_id': self.cached[box]['transaction_pk'],
                      'equipment_id': self.cached[box]['charge_box_id'], 'connector_id': int(self.cached[box].get('evse_id',1)),
                      'target_kw': targets[box], 'sent_at': iso(sent[box]), 'event': 'solicitud',
                      'phase': 'reduce_permission' if box in reduce else 'increase_or_refresh'}
                self.journal(op)
                request_began = time.monotonic()
                try:
                    reply = self.send_limit(adapter, self.cached[box], targets[box])
                except Exception as exc:
                    self.journal({**op, 'event': 'error_orden', 'error': str(exc),
                                  'request_elapsed_s': time.monotonic()-request_began})
                    self.isolation.fail(box, exc)
                    raise ConnectorFault(str(exc)) from exc
                operation = {**op, **reply, 'event': 'respuesta',
                             'request_elapsed_s': time.monotonic()-request_began}
                self.journal(operation)
                operations.append(operation)
                send_seconds += operation['request_elapsed_s']
                metric.update(send_s=send_seconds, total_s=time.monotonic()-phase_start)
            deadline = time.monotonic() + self.timeout
            pending = set(sent)
            wait_start = time.monotonic()
            while pending:
                self.check_guard()
                # No volver a consultar conectores que ya confirmaron este lote.
                try:
                    measured = {}
                    for b in batch:
                        if b not in pending:
                            continue
                        self.check_guard()
                        try:
                            measured.update(self.read({b: self.cached[b]}))
                        except ControlGuardError:
                            raise
                        except Exception as exc:
                            self.isolation.fail(b, exc)
                            raise ConnectorFault(str(exc)) from exc
                finally:
                    polls += 1
                    metric.update(confirmation_s=time.monotonic()-wait_start,
                                  total_s=time.monotonic()-phase_start, polls=polls)
                self.check_guard()
                for box in list(pending):
                    row = measured[box]
                    # El limite es un techo: un EV real puede consumir menos.
                    if epoch(row['timestamp_utc']) >= sent[box] and row['power_kw'] <= targets[box] + .002:
                        pending.remove(box)
                        confirmed[box] = row
                        self.limit_bounds[box] = (str(self.cached[box]['transaction_pk']), targets[box])
                        delays[box] = epoch(row['timestamp_utc']) - sent[box]
                if pending and time.monotonic() >= deadline:
                    error = 'Limites sin confirmar: ' + ', '.join(sorted(pending))
                    for b in pending:
                        self.isolation.fail(b, error)
                    raise ConnectorFault(error)
                if pending:
                    time.sleep(.25)
            metric.update(confirmation_s=time.monotonic()-wait_start,
                          total_s=time.monotonic()-phase_start, completed=True)
        self.check_guard()
        return confirmed, operations, delays

    @staticmethod
    def send_limit(adapter, tx, value):
        connector = int(tx.get('evse_id',1))
        args = (tx['charge_box_id'], tx['transaction_pk'], value)
        return adapter.set_limit(*args, connector=connector) if connector != 1 else adapter.set_limit(*args)

    def zero(self):
        if self.offline:
            return {'confirmed': False, 'errors': ['Comunicacion interrumpida; potencia desconocida hasta recibir medicion'], 'measurements': {}}
        errors, sent = [], {}
        try:
            adapter = self.connect()
            # cached permite intentar cero aunque haya fallado la telemetria.
            for box, tx in self.cached.items():
                sent[box] = time.time()
                try:
                    reply = self.send_limit(adapter, tx, 0)
                    self.journal({'event': 'cero', 'box': box, 'equipment_id': tx['charge_box_id'],
                                  'connector_id': int(tx.get('evse_id',1)), 'transaction_id': tx['transaction_pk'], **reply})
                except Exception as exc:
                    errors.append(f'{box}: {exc}')
            if not self.cached:
                remaining = adapter.transactions()
                return {'confirmed': not remaining, 'errors': [] if not remaining else ['Hay sesiones sin telemetria/configuracion'], 'measurements': {}}
            deadline = time.monotonic() + self.timeout
            measured = {}
            while time.monotonic() < deadline:
                measured = self.read(self.cached)
                if all(epoch(v['timestamp_utc']) >= sent[b] and v['power_kw'] <= .002 for b, v in measured.items()):
                    if self.unmanaged:
                        return {'confirmed': False, 'errors': errors + ['Existen sesiones no gestionadas'], 'measurements': {}}
                    for box in self.cached:
                        self.limit_bounds[box] = (str(self.cached[box]['transaction_pk']), 0)
                    return {'confirmed': True, 'errors': errors, 'measurements': measured}
                time.sleep(.25)
            errors.append('Cero no confirmado por mediciones nuevas')
        except Exception as exc:
            errors.append(str(exc))
            self.adapter = None
        return {'confirmed': False, 'errors': errors, 'measurements': {}}


class BackendDemo:
    """Modelo de potencia instantanea para probar decisiones; no usa OCPP ni latencia fisica."""
    kind = 'demo'

    def __init__(self, configs, journal, watchdog_s=35):
        self.configs = {x['id']: x for x in configs}
        self.journal = journal
        self.power = {b: 0.0 for b in self.configs}
        self.energy = {b: 0.0 for b in self.configs}
        self.t = None
        self.started = None
        self.last_order = None
        self.watchdog = watchdog_s
        self.offline = False

    def advance(self, t):
        if self.t is not None:
            active_s = max(0, min(t, (self.last_order or self.t) + self.watchdog) - self.t)
            for b in self.power:
                self.energy[b] += self.power[b] * active_s / 3600
            if self.last_order is not None and t - self.last_order >= self.watchdog:
                self.power = {b: 0.0 for b in self.power}
        self.t = t
        if self.started is None:
            self.started = t

    def snapshot(self):
        if self.offline:
            raise ConnectionError('Comunicacion interrumpida en banco virtual')
        return {b: {'equipment_id': self.configs[b].get('equipment_id', b), 'connector_id': self.configs[b].get('connector_id',1),
                    'transaction_id': 'DEMO_' + b, 'id_tag': self.configs[b].get('demo_id_tag'), 'power_kw': self.power[b],
                    'timestamp_utc': iso(self.t), 'meter_kwh': self.energy[b], 'soc_percent': None,
                    'session_energy_kwh': self.energy[b], 'session_age_s': self.t-self.started,
                    'origin': 'Banco virtual sin OCPP ni modelo de bateria'} for b in self.power}

    def apply(self, targets, before):
        validate_targets(self.configs, targets)
        if self.offline:
            raise ConnectionError('Comunicacion interrumpida')
        self.last_order = self.t
        self.power = dict(targets)
        operations = [{'box': b, 'target_kw': p, 'status': 'Aplicado en modelo virtual', 'event': 'demo'} for b, p in targets.items()]
        for op in operations:
            self.journal(op)
        return self.snapshot(), operations, {}

    def zero(self):
        if self.offline:
            return {'confirmed': False, 'errors': ['Canal virtual interrumpido'], 'measurements': {}}
        self.power = {b: 0.0 for b in self.power}
        self.last_order = self.t
        return {'confirmed': True, 'errors': [], 'measurements': self.snapshot()}
