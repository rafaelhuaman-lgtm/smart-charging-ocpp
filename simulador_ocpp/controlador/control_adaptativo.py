"""Controlador: dos entradas, reserva explicable, degradacion y recuperacion."""
import argparse
import json
import math
import time
from itertools import chain
from datetime import datetime, timezone
from pathlib import Path
from datos_control import ROOT, INPUTS, rows, epoch, iso, digest, write_json, append_json
from importar_referencia import refresh_active
from referencia import load_reference
from reserva_adaptativa import ReservaAdaptativa
from backend_control import BackendSteVe, BackendDemo
from confirmacion_continua import BackendSteVeContinuo
from aislamiento_control import ConnectorFault, load_isolation_policy
from infraestructura import obtener_infraestructura
from smc_core import allocate
from asignacion_inteligente import load_policy, load_users, allocate_intelligent
from acceso import motivo_denegacion
from resultados import RunResults, snapshot_inputs
from demanda_ev import DemandTracker, load_demand_policy
from continuidad_medicion import load_continuity_policy, validate_policy, degraded_reserve
from topologia import validate_targets
from recepcion_medidor import ReplayMedidor, delay_margin, check_live_decision
from supervision_reserva import SupervisionReserva, EnvioSelectivo, load_supervision_policy


class Controlador:
    def __init__(self, backend, reserve, capacity=30, algorithm='uniforme', recovery_samples=3, policy=None, users=None, demand_policy=None, continuity_policy=None, supervision_policy=None, capacity_mode='adaptive'):
        if capacity_mode not in ('adaptive', 'fixed_ev'):
            raise ValueError('Modo de capacidad desconocido')
        if capacity_mode == 'fixed_ev' and reserve is not None:
            raise ValueError('Capacidad fija no utiliza reserva ni referencia')
        self.capacity_mode = capacity_mode
        if not math.isfinite(capacity) or capacity <= 0 or recovery_samples < 1:
            raise ValueError('Capacidad o recuperacion invalidas')
        self.backend, self.reserve = backend, reserve
        self.capacity, self.algorithm = capacity, algorithm
        self.recovery_samples = recovery_samples
        self.good = 0
        self.last_t = None
        self.energy_start = {}
        self.last_energy = {}
        self.initial_soc = {}
        self.continuity = load_continuity_policy() if continuity_policy is None else validate_policy(continuity_policy)
        self.last_valid_base = None
        self.last_reserve_state = None
        self.last_valid_t = None
        self.last_valid_wall = None
        self.last_authorized_kw = 0.0
        self.continuity_allowed = False
        self.soft_recovery = False
        self.demand = DemandTracker(demand_policy, backend.progress if isinstance(backend,BackendSteVeContinuo) else None)
        self.policy = policy if policy is not None else (load_policy() if algorithm == "inteligente" else None)
        self.users = users if users is not None else (load_users() if algorithm == "inteligente" else None)
        self.previous_cycle_s = 0.0
        self.last_acceptance_caps = {}
        self.interval_s = getattr(getattr(reserve, 'reference', None), 'interval_s', 10)
        # El camino anterior solo se conserva para regresiones/ensayos versionados.
        self.analysis = SupervisionReserva(reserve, supervision_policy) if supervision_policy is not None and capacity_mode == 'adaptive' else None
        if self.analysis is not None:
            self.recovery_samples = supervision_policy['recovery_samples']
        self.dispatch = EnvioSelectivo(supervision_policy) if supervision_policy is not None else None
        self.virtual_now = 0.0
        if self.analysis is not None and backend.kind != 'steve':
            self.analysis.clock = lambda: self.virtual_now

    def ingest_intermediate(self, samples):
        """Conservar historia recibida sin emitir ordenes para instantes pasados."""
        if self.analysis is not None:
            return  # El productor ya incorporo estas muestras una sola vez.
        for row in samples:
            if row.get('quality') == 'source_silence' or row['t'] == self.last_t:
                continue
            if self.last_t is not None and row['t'] - self.last_t != self.interval_s:
                self.reserve.reset_recent()
                self.good = 0
                self.soft_recovery = True
            self.last_t = row['t']
            if row['p'] is not None and row['quality'] in ('observada', 'synthetic', 'synthetic_surge'):
                result = self.reserve.update(row['t'], row['p'])
                self.last_valid_base, self.last_valid_t = row['p'], row['t']
                self.last_valid_wall = row.get('received_monotonic', time.monotonic())
                self.last_reserve_state = result
            else:
                self.good = 0
                self.soft_recovery = True
                if row['quality'] not in ('missing', 'base_missing', 'base_stale'):
                    self.continuity_allowed = False

    def continuity_context(self):
        return dict(allowed=self.continuity_allowed, last_wall=self.last_valid_wall,
            source_age=max(0, (self.last_t or 0) - (self.last_valid_t or 0)),
            base=self.last_valid_base, reserve=(self.last_reserve_state or {}).get('reserve_kw'),
            horizon=self.reserve.reference.horizon, policy=self.continuity,
            authorized=self.last_authorized_kw + (self.backend.held_power() if hasattr(self.backend, 'held_power') else 0))

    def check_analysis(self, targets_kw, began, max_cycle_s, extra_kw=0):
        # La demora es una advertencia, no evidencia de sobrecarga por si sola.
        self.slow_cycle = time.monotonic()-began > max_cycle_s
        state = self.analysis.snapshot()
        if state['force_zero']:
            raise TimeoutError('Supervisor exige cero: ' + state['analysis_state'])
        if state['latest_input'] and any(e['kind']=='communication_loss' for e in state['latest_input'].get('injected_events', [])):
            raise ConnectionError('Fallo de comunicacion inyectado')
        held = self.backend.held_power() if hasattr(self.backend, 'held_power') else 0
        if state['forbid_increase'] and targets_kw > self.last_authorized_kw + held + .002:
            raise RuntimeError('Continuidad impide aumentar autorizacion')
        if state['base_kw'] + state['reserve_kw'] + extra_kw + targets_kw > self.capacity + .002:
            raise RuntimeError('Nueva base/reserva invalida el reparto pendiente')

    def energy(self, measured):
        for box, row in measured.items():
            key = str(row['transaction_id'])
            value = row['meter_kwh']
            if value is not None:
                if value < self.last_energy.get(key, value):
                    raise ValueError('Contador de energia retrocede: ' + box)
                self.energy_start.setdefault(key, value)
                self.last_energy[key] = value
            self.initial_soc.setdefault(key, row.get('soc_percent'))
            row['run_energy_kwh'] = value - self.energy_start[key] if value is not None else None
            row['run_initial_soc_percent'] = self.initial_soc[key]
        return measured

    def step(self, t, base, quality='observada', cycle=1, live=None):
        began = time.monotonic()
        self.slow_cycle = False
        state = {'schema_version': 2, 'cycle': cycle, 'backend': self.backend.kind,
                 'source_timestamp_utc': iso(t), 'wall_utc': datetime.now(timezone.utc).isoformat(),
                 'capacity_kw': self.capacity, 'algorithm': self.algorithm, 'base_kw': None,
                 'reserve_kw': None, 'reference_base_kw': None,
                 'budget_kw': 0, 'targets_kw': {}, 'measurements': {}, 'operations': [],
                 'measured_total_kw': None, 'excess_kw': None, 'headroom_kw': None,
                 'estimated_total_before_command_kw': None, 'estimated_excess_before_command_kw': None,
                 'confirmation_sample_delay_s': {}, 'zero_confirmed': False, 'reason': ''}
        state.update(base_quality=quality, base_estimated_kw=None, base_age_s=None,
                     degraded_extra_kw=0.0, estimated_total_after_command_kw=None,
                     estimated_excess_after_command_kw=None)
        state['timing_s'] = {}
        state['delay_extra_kw'] = 0.0
        if live is not None:
            state.update(source_sequence=live['sample']['source_sequence'],
                         skipped_control_samples=live['skipped'])
        targets = {}
        try:
            # Mientras consultamos SteVe el receptor sigue avanzando. Antes de
            # calcular, recoger lo que haya llegado y decidir sobre lo mas reciente.
            if live is not None:
                query_start = time.monotonic()
                try:
                    before = self.energy(self.backend.snapshot())
                finally:
                    state['timing_s']['snapshot'] = time.monotonic()-query_start
                try:
                    arrived, overflow = live['receiver'].take(0)
                except StopIteration:
                    arrived, overflow = [], False
                if overflow:
                    raise RuntimeError('Desbordamiento del receptor durante consulta')
                if arrived:
                    self.ingest_intermediate([live['sample'], *arrived[:-1]])
                    live['skipped'] += len(arrived)
                    live['sample'] = arrived[-1]
                    t, base, quality = arrived[-1]['t'], arrived[-1]['p'], arrived[-1]['quality']
                    state.update(source_timestamp_utc=iso(t), base_quality=quality,
                                 source_sequence=live['sample']['source_sequence'],
                                 skipped_control_samples=live['skipped'])
                state['injected_events'] = live['sample'].get('injected_events', [])
            if self.capacity_mode == 'fixed_ev':
                if live is not None:
                    raise ValueError('Modo fijo no admite receptor de consumo base')
                base, degraded = 0.0, False  # Elemento neutro del balance, no medicion fabricada.
                self.good = self.recovery_samples
                state.update(reserve_kw=0.0, base_quality='not_applicable', analysis_state='CAPACIDAD_FIJA_EV')
            elif self.analysis is not None:
                if live is None:
                    self.virtual_now = t
                    self.analysis.ingest(dict(t=t, p=base, quality=quality, received_monotonic=t))
                analysis = self.analysis.snapshot()
                if analysis['sample'] is None:
                    raise ValueError('Arranque: sin primera medicion fiable')
                sample = analysis['sample']
                t, base = sample['t'], sample['p']
                quality = sample['quality']
                if live is not None:
                    live['sample'] = sample
                state.update({k:v for k,v in analysis.items() if k not in ('sample','latest_input')})
                state['source_timestamp_utc'] = iso(t)
                state['base_quality'] = quality
                self.good = analysis['recovery_valid_samples']
                self.last_valid_base, self.last_valid_t = base, t
                self.last_valid_wall = sample['received_monotonic']
                self.last_reserve_state = dict(analysis)
                degraded = analysis['base_estimated']
                self.soft_recovery = analysis['forbid_increase']
                if degraded:
                    state.update(base_kw=None, base_estimated_kw=base)
                if analysis['force_zero']:
                    raise ValueError('Medidor: ' + analysis['analysis_state'] + '; carga retenida en cero')
            else:
                silence = quality == 'source_silence'
                gap = not silence and self.last_t is not None and t - self.last_t != self.interval_s
                if not silence:
                    old_t, self.last_t = self.last_t, t
                state['reference_base_kw'] = self.reserve.reference.expected(t)
                if gap:
                    self.reserve.reset_recent()
                    if t <= old_t or (t-old_t) % self.interval_s:
                        raise ValueError('Salto temporal en las mediciones de la instalacion')
                    self.good = 0
                    self.soft_recovery = True
                stale = live is not None and time.monotonic()-live['sample']['received_monotonic'] > live['max_age']
                if base is not None and (not math.isfinite(base) or base < 0):
                    raise ValueError('Medicion base numericamente invalida')
                degraded = (base is None and quality in ('missing', 'base_missing', 'base_stale', 'source_silence')) or stale
                if degraded:
                    age = t - self.last_valid_t if self.last_valid_t is not None else math.inf
                    if self.backend.kind == 'steve' and self.last_valid_wall is not None:
                        age = max(age, time.monotonic() - self.last_valid_wall)
                    if not self.continuity_allowed or not 0 < age <= self.continuity['max_missing_s']:
                        raise ValueError('Medicion base ausente: tolerancia agotada o sin estado fiable previo')
                    base = self.last_valid_base
                    reserve, extra = degraded_reserve(self.last_reserve_state['reserve_kw'], age,
                                                       self.reserve.reference.horizon, self.continuity)
                    state.update(reserve_kw=reserve, base_estimated_kw=base, base_age_s=age,
                                 degraded_extra_kw=extra)
                    self.good = 0
                    self.soft_recovery = True
                else:
                    if base is None or not math.isfinite(base) or base < 0 or quality not in ('observada', 'synthetic', 'synthetic_surge'):
                        raise ValueError('Medicion base ausente, invalida o vencida: ' + quality)
                    state.update(self.reserve.update(t, base))
                    state['base_kw'] = base
                    state['base_age_s'] = 0.0
                    self.last_valid_base, self.last_valid_t = base, t
                    self.last_valid_wall = live['sample']['received_monotonic'] if live else time.monotonic()
                    self.last_reserve_state = dict(state)
            if live is None:
                query_start = time.monotonic()
                try:
                    before = self.energy(self.backend.snapshot())
                finally:
                    state['timing_s']['snapshot'] = time.monotonic() - query_start
            allocation_start = time.monotonic()
            if live is not None:
                sample = live['sample']
                age = max(0, time.monotonic()-sample['received_monotonic'])
                extra = delay_margin(state['reserve_kw'], self.reserve.reference.horizon, age,
                                     self.previous_cycle_s, self.interval_s, live['growth'])
                if self.analysis is not None and degraded:
                    extra = delay_margin(state['nominal_reserve_kw'], self.reserve.reference.horizon,
                                         0, self.previous_cycle_s, self.interval_s, live['growth'])
                if degraded and self.analysis is None:
                    extra = delay_margin(self.last_reserve_state['reserve_kw'], self.reserve.reference.horizon,
                        0, self.previous_cycle_s, self.interval_s, live['growth'])
                state.update(base_age_s=max(age, state['base_age_s'] or 0), delay_extra_kw=extra, nominal_reserve_kw=state.get('nominal_reserve_kw', state['reserve_kw']),
                             source_sequence=sample['source_sequence'], skipped_control_samples=live['skipped'],
                             previous_cycle_s=self.previous_cycle_s)
                state['reserve_kw'] += extra
                # Comprobar caducidad despues de las consultas y antes de autorizar potencia.
                if self.analysis is None:
                    check_live_decision(live['receiver'], sample, 0, self.capacity, 0, 0,
                                        began, live['max_age'], live['max_cycle'], continuity=self.continuity_context())
                else:
                    self.check_analysis(0, began, live['max_cycle'], extra)
            for box, row in before.items():
                cfg = self.backend.configs[box]
                if 'acceso' in cfg:
                    denied = motivo_denegacion(cfg, row.get('id_tag'))
                    if denied:
                        raise ValueError('Sesion no autorizada en ' + box + ': ' + denied)
            state['estimated_total_before_command_kw'] = base + sum(v['power_kw'] for v in before.values())
            state['estimated_excess_before_command_kw'] = max(0, state['estimated_total_before_command_kw'] - self.capacity)
            if not degraded and self.analysis is None:
                self.good += 1
            recovering = self.good < self.recovery_samples
            held = self.backend.held_power() if hasattr(self.backend, 'held_power') else 0
            state['isolated_connectors'] = dict(getattr(getattr(self.backend, 'isolation', None), 'faults', {}))
            state['unknown_ev_reserved_kw'] = held
            budget = max(0, self.capacity - base - state['reserve_kw'] - held)
            if degraded or (recovering and self.soft_recovery):
                budget = min(budget, self.last_authorized_kw)
            elif recovering:
                budget = 0
            if isinstance(self.backend, BackendSteVeContinuo):
                verified = {b: kw for b, (tx, kw) in self.backend.verified.items()
                            if b in before and str(before[b]['transaction_id']) == tx}
                for b, row in before.items():
                    row['link_return'] = b in getattr(self.backend,'reconnected',set())
                    row['permission_valid'] = self.backend.permission_valid(b, epoch(row['timestamp_utc']))
                    row['limit_evidence_ready'] = b in verified and row['permission_valid']
                self.demand.confirmed(verified, before)
            caps, demand_detail = self.demand.observe(self.backend.configs, before)
            effective_configs = {b: dict(self.backend.configs[b], potencia_disponible_kw=caps[b]) for b in before}
            if hasattr(self.backend, 'isolated_configs'):
                effective_configs = self.backend.isolated_configs(effective_configs)
                caps = {b: cfg['potencia_disponible_kw'] for b, cfg in effective_configs.items()}
            state['demand_tracking'] = demand_detail
            if isinstance(self.backend, BackendSteVeContinuo):
                for box, detail in demand_detail.items():
                    identity = str(detail['transaction_id'])
                    cap = detail['estimated_acceptance_cap_kw']
                    previous = self.last_acceptance_caps.get((box, identity), detail['evse_max_kw'])
                    if cap < previous-1e-8:
                        self.backend.journal(dict(event='aceptacion_reducida', box=box,
                            transaction_id=identity, previous_cap_kw=previous, cap_kw=cap,
                            measured_kw=detail['measured_kw'], reason=detail['reason'], cycle=cycle))
                    self.last_acceptance_caps[(box, identity)] = cap
            if self.algorithm == 'equidad' and any(v['run_energy_kwh'] is None for v in before.values()):
                raise ValueError('Equidad requiere medicion de energia; no se sustituye por cero')
            if self.algorithm == 'inteligente':
                targets, allocation = allocate_intelligent(effective_configs, before, budget, self.policy, self.users)
                state['allocation'] = allocation
            elif self.algorithm in ('fifo_puro', 'ponderado_puro'):
                from reparto_comparacion import allocate_baseline
                targets, allocation = allocate_baseline(effective_configs, before, budget, self.policy, self.users, self.algorithm)
                state['allocation'] = allocation
            else:
                # Antiguedad observable; no depender del orden de un diccionario/API.
                caps = dict(sorted(caps.items(), key=lambda item: (-before[item[0]].get('session_age_s', 0), item[0])))
                targets = allocate(caps, budget, self.algorithm, {b: v['run_energy_kwh'] for b, v in before.items()}, configs=effective_configs)
            state['desired_targets_kw'] = dict(targets)
            if self.backend.kind == 'steve':
                state['allocation_wall_utc'] = iso(time.time())
            send_targets = dict(targets)
            if self.dispatch is not None:
                decision_now = time.monotonic() if self.backend.kind == 'steve' else t
                targets, send_targets, reasons = self.dispatch.select(
                    targets, before, effective_configs, budget, decision_now)
                for b in getattr(self.backend, 'reconnected', set()).intersection(targets):
                    send_targets[b] = targets[b]
                    reasons[b] = 'retorno_misma_transaccion'
                state['dispatch_reasons'] = reasons
                state['sent_targets_kw'] = dict(send_targets)
                state['dispatch_skipped'] = not bool(send_targets)
            state['equipment_limits'] = validate_targets(effective_configs, targets)
            state['budget_kw'], state['targets_kw'] = budget, targets
            state['timing_s']['allocation'] = time.monotonic()-allocation_start
            if live is not None:
                self.backend.guard = lambda: check_live_decision(
                    live['receiver'], live['sample'], sum(targets.values()) + held, self.capacity,
                    self.reserve.minimum + self.reserve.uncertainty, state['delay_extra_kw'],
                    began, live['max_age'], live['max_cycle'], continuity=self.continuity_context())
            if live is not None and self.analysis is not None:
                self.backend.guard = lambda: self.check_analysis(
                    sum(targets.values()) + held, began, live['max_cycle'], state['delay_extra_kw'])
                self.backend.increases_allowed = lambda: time.monotonic()-began <= live['max_cycle']
            apply_start = time.monotonic()
            if isinstance(self.backend, BackendSteVeContinuo):
                def available_without_pending_reductions(box, target):
                    potential = {b:self.backend.bound(b) for b in before}
                    potential[box] = max(potential[box], target)
                    if sum(potential.values()) > budget + .002:
                        return False
                    try:
                        # Limites compartidos ya reducidos por conectores aislados.
                        physical = {b:dict(effective_configs[b], potencia_disponible_kw=self.backend.configs[b]['potencia_max_kw']) for b in potential}
                        validate_targets(physical, potential)
                        if live is not None and self.analysis is not None:
                            self.check_analysis(sum(potential.values())+held,began,live['max_cycle'],state['delay_extra_kw'])
                    except (ValueError, RuntimeError, TimeoutError):
                        return False
                    return True
                self.backend.increase_guard = available_without_pending_reductions
            if self.capacity_mode == 'fixed_ev' and self.backend.kind == 'steve':
                def fixed_guard():
                    if sum(targets.values()) + held > self.capacity + .002:
                        raise ValueError('Reparto supera la capacidad EV configurada')
                self.backend.guard = fixed_guard
                self.backend.increases_allowed = lambda: time.monotonic()-began <= 20
            try:
                if self.dispatch is not None and not send_targets:
                    if live is not None:
                        self.backend.check_guard()
                    measured, operations, delays = before, [], {}
                else:
                    selected = send_targets if self.backend.kind == 'steve' else targets
                    measured, operations, delays = self.backend.apply(selected, before)
                    if self.backend.kind == 'steve' and hasattr(self.backend, 'applied_targets'):
                        deferred = dict(self.backend.deferred_increases)
                        state['deferred_increases_kw'] = deferred
                        targets.update(self.backend.applied_targets)
                        send_targets = dict(self.backend.actual_sent_targets)
                        state['targets_kw'] = dict(targets)
                        state['sent_targets_kw'] = dict(send_targets)
                        state['equipment_limits'] = validate_targets(effective_configs, targets)
                # Renovar solo lo que no recibio ya un perfil en este ciclo.
                renewals = (self.backend.renew_due(targets,before,exclude={o['box'] for o in operations})
                            if isinstance(self.backend,BackendSteVeContinuo) else {})
                operations += list(renewals.values())
                for b, op in renewals.items():
                    send_targets.setdefault(b, op['target_kw'])
                state['sent_targets_kw'] = dict(send_targets)
                if self.dispatch is not None:
                    self.dispatch.commit(send_targets, measured, time.monotonic() if self.backend.kind == 'steve' else t)
            finally:
                state['timing_s']['apply'] = time.monotonic()-apply_start
                if isinstance(self.backend, BackendSteVeContinuo):
                    self.backend.increase_guard = None
                if live is not None or self.capacity_mode == 'fixed_ev':
                    self.backend.guard = None
                    self.backend.increases_allowed = None
                state['transport_timing'] = dict(getattr(self.backend, 'timing', {}))
            if isinstance(self.backend, BackendSteVeContinuo):
                state['pending_confirmations'] = {b: dict(v) for b, v in self.backend.pending.items()}
                state['verified_limits'] = dict(self.backend.verified)
                state['measurement_stage'] = 'snapshot anterior al envio; comprobacion en ciclos posteriores'
            else:
                self.demand.confirmed(send_targets if self.dispatch is not None else targets, measured)
            self.last_authorized_kw = sum(targets.values())
            if not recovering and not degraded:
                self.continuity_allowed = True
                self.soft_recovery = False
            state['assigned_total_kw'] = sum(targets.values())
            state['measured_ev_total_kw'] = sum(v['power_kw'] for v in measured.values())
            state['unused_assigned_kw'] = sum(max(0, targets[b] - measured[b]['power_kw']) for b in targets)
            state['unallocated_budget_kw'] = max(0, budget - state['assigned_total_kw'])
            self.energy(measured)
            for station, shared in state['equipment_limits'].items():
                shared['measured_kw'] = sum(v['power_kw'] for b,v in measured.items()
                    if self.backend.configs[b].get('equipment_id',b)==station)
                shared['headroom_kw'] = shared['max_kw'] - shared['measured_kw']
            total = base + sum(v['power_kw'] for v in measured.values())
            state.update(measurements=measured, operations=operations,
                         confirmation_sample_delay_s=delays, measured_total_kw=total,
                         excess_kw=max(0, total - self.capacity), headroom_kw=self.capacity - total)
            state['zero_confirmed'] = all(v['power_kw'] <= .002 for v in measured.values())
            if isinstance(self.backend, BackendSteVeContinuo):
                state['zero_confirmed'] &= all(self.backend.verified.get(b) == (str(v['transaction_id']), 0)
                                               for b, v in measured.items())
            if degraded:
                state.update(status='DEGRADADO_BASE',
                    reason='Base ausente: ultima medida como estimacion, reserva creciente y sin aumentar autorizacion EV.',
                    estimated_total_after_command_kw=total,
                    estimated_excess_after_command_kw=max(0, total-self.capacity),
                    measured_total_kw=None, excess_kw=None, headroom_kw=None)
            elif base > self.capacity:
                state['status'] = 'BASE_SUPERA_CAPACIDAD'
                state['reason'] = 'La demanda base sola supera el limite. Reducir EVSE no resuelve ese exceso.'
            elif recovering:
                state['status'] = 'RECUPERANDO_BASE' if self.soft_recovery else 'RECUPERANDO'
                state['reason'] = f'{self.good}/{self.recovery_samples} muestras validas; ' + ('sin aumentar autorizacion EV' if self.soft_recovery else 'carga retenida en cero')
            elif state['excess_kw'] > .002 or state['estimated_excess_before_command_kw'] > .002:
                state['status'] = 'EXCESO_OBSERVADO'
                state['reason'] = 'Hubo exceso estimado antes o medido despues de aplicar la orden'
            elif not measured:
                state['status'] = 'SIN_SESIONES'
                state['reason'] = 'Sin transacciones activas en los equipos configurados'
            elif budget == 0:
                state['status'] = 'SIN_MARGEN'
                state['reason'] = 'Reserva y consumo base dejan cero disponible para EVSE'
            elif caps and all(v == 0 for v in caps.values()):
                state['status'] = 'SIN_DEMANDA_EV'
                state['reason'] = 'Sin consumo sostenido observado; conectores ocupados, con sondeos de recuperacion presupuestados.'
            elif self.algorithm == 'inteligente' and not state['allocation']['all_minima_feasible']:
                state['status'] = 'MINIMOS_INSUFICIENTES'
                state['reason'] = 'No alcanza para todos los minimos: seleccion por puntuacion; otros quedan a cero.'
            else:
                state['status'] = 'CONTROLADO'
                state['reason'] = 'Limites confirmados. Este estado no garantiza ausencia de picos entre muestras.'
            if self.analysis is not None and not degraded and state.get('analysis_state') == 'ESTABILIZACION':
                state['reason'] += ' Margen temporal de estabilizacion activo.'
            waiting = dict(getattr(getattr(self.backend, 'isolation', None), 'waiting', {}))
            state['waiting_first_meter'] = waiting
            if waiting or state['isolated_connectors']:
                state.update(status='DEGRADADO_CONECTOR',
                    reason='Conectores aislados; potencia desconocida retenida. Otros operan con el margen restante.',
                    conservative_total_upper_kw=total + held,
                    measured_healthy_ev_kw=sum(v['power_kw'] for v in measured.values()),
                    measured_total_kw=None, excess_kw=None, headroom_kw=None,
                    estimated_total_before_command_kw=None, estimated_excess_before_command_kw=None,
                    zero_confirmed=False)
                if waiting and not state['isolated_connectors']:
                    state.update(status='ESPERANDO_PRIMERA_MEDICION',
                        reason='Sesion nueva sin primera potencia; se conserva el maximo del punto hasta disponer de telemetria.')
        except ConnectorFault as exc:
            renewal = any(f.get('renewal') and f.get('link_tx') for f in self.backend.isolation.faults.values())
            if self.dispatch is not None and not renewal:
                self.dispatch.invalidate()
            # La reduccion no confirmada nunca financia aumentos. El siguiente
            # ciclo excluye ese conector y descuenta su techo nominal completo.
            state.update(status='RECALCULAR_CONECTOR_AISLADO', reason=str(exc),
                isolated_connectors=dict(self.backend.isolation.faults),
                unknown_ev_reserved_kw=self.backend.held_power(),
                targets_kw={}, measurements={}, measured_total_kw=None,
                excess_kw=None, headroom_kw=None, zero_confirmed=False)
            state['requested_targets_kw'] = targets
            state['potential_limits_kw'] = {b: value[1] for b, value in self.backend.limit_bounds.items()}
            if not renewal:
                self.demand.reset()
        except Exception as exc:
            if self.dispatch is not None:
                self.dispatch.invalidate()
            self.good = 0
            self.continuity_allowed = False
            self.soft_recovery = False
            self.last_authorized_kw = 0.0
            self.demand.reset()
            zero_start = time.monotonic()
            if hasattr(self.backend, 'guard'):
                self.backend.guard = None
            zero = (self.backend.request_safe_zero() if isinstance(self.backend, BackendSteVeContinuo)
                    else self.backend.zero())
            state['timing_s']['zero'] = time.monotonic()-zero_start
            state.update(status='FALLO_CARGA_CERO' if zero['confirmed'] else 'FALLO_SIN_CONFIRMACION',
                         reason=str(exc), budget_kw=0, zero_confirmed=zero['confirmed'],
                         zero_errors=zero['errors'], measurements=zero['measurements'],
                         targets_kw={b: 0 for b in self.backend.configs})
            if zero['confirmed'] and str(exc).startswith('Medidor: SIN_DATOS_FIABLES;'):
                state['status'] = 'ESPERANDO_MEDIDOR_FIABLE'
            # Nunca reutilizar una potencia antigua como si fuera una medicion actual.
            state['measured_total_kw'] = None
            state['excess_kw'] = None
            state['headroom_kw'] = None
            if zero['confirmed'] and state['base_kw'] is not None and not state.get('base_estimated'):
                state['measured_total_kw'] = state['base_kw'] + sum(v['power_kw'] for v in zero['measurements'].values())
                state['headroom_kw'] = self.capacity - state['measured_total_kw']
                state['excess_kw'] = max(0, -state['headroom_kw'])
        if isinstance(self.backend, BackendSteVeContinuo) and self.backend.pending:
            state['pending_confirmations'] = {b: dict(v) for b, v in self.backend.pending.items()}
            if state.get('status') == 'CONTROLADO':
                state.update(status='ESPERANDO_METERVALUE', reason='Reparto calculado; hay órdenes pendientes de cuatro mediciones.')
            elif state.get('status') == 'FALLO_SIN_CONFIRMACION' and not state.get('zero_errors'):
                state.update(status='CERO_PENDIENTE', reason=state['reason']+' Esperando evidencia de cero.')
        state['cycle_wall_s'] = time.monotonic() - began
        state['slow_cycle_warning'] = bool(live is not None and self.analysis is not None and state['cycle_wall_s'] > live['max_cycle'])
        if state['slow_cycle_warning']:
            state['reason'] += ' Ciclo lento: demora registrada; seguridad reevaluada con reserva actual. No implica orden cero por tiempo.'
        state['cycle_warning_s'] = live['max_cycle'] if live is not None else None
        self.previous_cycle_s = state['cycle_wall_s']
        state['cycle_overrun_s'] = max(0, state['cycle_wall_s']-self.interval_s)
        if live is not None:
            state['decision_base_age_end_s'] = max(0, time.monotonic()-live['sample']['received_monotonic'])
        state['recovery_valid_samples'] = self.good
        state['capacity_mode'] = self.capacity_mode
        if self.capacity_mode == 'fixed_ev':
            state.update(base_kw=None, reference_base_kw=None, reserve_kw=None,
                         base_quality='not_applicable', reserve_applicable=False,
                         total_scope='ev_only', capacity_ev_kw=self.capacity)
        return state


STRESS = [
    {'first': 4, 'last': 6, 'kind': 'base_missing'},
    {'first': 10, 'last': 11, 'kind': 'surge', 'kw': 15},
    {'first': 14, 'last': 18, 'kind': 'communication_loss'},
    {'first': 23, 'last': 24, 'kind': 'base_stale'},
]


def print_state(s):
    def number(v):
        return '--' if v is None else f'{v:.3f}'
    print(f"\nCiclo {s['cycle']:04} | {s['source_timestamp_utc']} | {s['status']}", flush=True)
    print('Base / referencia / reserva / disponible (kW): ' + ' / '.join(number(s.get(k)) for k in ['base_kw', 'reference_base_kw', 'reserve_kw', 'budget_kw']))
    print(f"{'EVSE':12} {'Limite kW':>10} {'Medida kW':>10} {'Energia sesion kWh':>19} {'SOC %':>7}")
    for b in sorted(s['targets_kw']):
        m = s['measurements'].get(b, {})
        print(f"{b:12} {number(s['targets_kw'][b]):>10} {number(m.get('power_kw')):>10} {number(m.get('session_energy_kwh')):>19} {number(m.get('soc_percent')):>7}")
    print('Total / holgura (kW):', number(s['measured_total_kw']), '/', number(s['headroom_kw']))
    print(s['reason'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--infraestructura", type=Path, help="JSON de equipos y conectores; por defecto configuracion/infraestructura.json")
    parser.add_argument('--simulacion', type=Path, help='Parametros EV solo para --backend demo; no se leen en SteVe')
    parser.add_argument('--start', help='Fecha UTC del reloj simulado; por defecto 1 hora despues del inicio anual')
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--capacity', type=float, default=30)
    parser.add_argument('--algorithm', choices=['inteligente', 'uniforme', 'fifo', 'equidad'], default='inteligente')
    parser.add_argument('--policy', type=Path, help='JSON de pesos; por defecto configuracion/reparto.json')
    parser.add_argument('--users', type=Path, help='CSV id_tag,name,priority; por defecto configuracion/usuarios.csv')
    parser.add_argument('--demand-policy', type=Path, help='Parametros de estimacion de aceptacion EV; configuracion/demanda.json')
    parser.add_argument('--continuity-policy', type=Path, help='Tolerancia de huecos; configuracion/continuidad.json; max_missing_s=0 desactiva')
    parser.add_argument('--supervision-policy', type=Path, help='Politica de reserva independiente y envio selectivo')
    parser.add_argument('--legacy-control', action='store_true', help='Reproducir arquitectura anterior para comparacion; no usar para nuevos ensayos')
    parser.add_argument('--isolation-policy', type=Path, help='Reintentos y recuperacion por conector; configuracion/aislamiento.json')
    parser.add_argument('--backend', choices=['steve', 'demo'], default='steve')
    parser.add_argument('--mode', choices=['normal', 'stress'], default='normal')
    parser.add_argument('--faults', type=Path, help='Archivo JSON con fallos por numero de ciclo')
    parser.add_argument('--horizon-s', type=int, default=None)
    parser.add_argument('--recent-s', type=int, default=None)
    parser.add_argument('--minimum-kw', type=float, default=1)
    parser.add_argument('--uncertainty-kw', type=float, default=.5)
    parser.add_argument('--recovery-samples', type=int, default=3)
    parser.add_argument('--confirmation-s', type=float, default=35, help='Plazo para cuatro mediciones consecutivas por orden en SteVe')
    parser.add_argument('--telemetry-age-s', type=float, default=20)
    parser.add_argument('--base-age-s', type=float, default=15, help='Edad maxima de la base usada por una decision en SteVe')
    parser.add_argument('--receiver-wait-s', type=float, default=10, help='Espera de nueva muestra; al vencer se evalua continuidad, no se fabrica una medicion')
    parser.add_argument('--max-cycle-s', type=float, default=20, help='Umbral de ciclo lento: advertir, reevaluar y posponer aumentos; legado conserva suspension por plazo')
    parser.add_argument('--delay-growth-kw-per-s', type=float, default=.05, help='Crecimiento minimo experimental del margen por retraso')
    parser.add_argument('--pace-s', type=float, default=None, help='En SteVe usa intervalo de origen; 0 acelera el banco demo')
    parser.add_argument('--scenario-name', default='instalacion', help='Nombre descriptivo de la instalacion/escenario')
    parser.add_argument('--run-label', default='', help='Etiqueta para distinguir ensayos')
    parser.add_argument('--view-bins', type=int, default=300, help='Bloques de resumen grafico para toda la duracion')
    parser.add_argument('--view-refresh-s', type=float, default=2, help='Intervalo minimo entre escrituras del panel')
    parser.add_argument('--log-every', type=int, default=1, help='Mostrar en terminal cada N ciclos; todos se guardan')
    args = parser.parse_args()
    if any(not math.isfinite(v) or v <= 0 for v in [args.base_age_s, args.max_cycle_s, args.receiver_wait_s]) or not math.isfinite(args.delay_growth_kw_per_s) or args.delay_growth_kw_per_s < 0:
        parser.error('Limites de antiguedad, duracion o crecimiento invalidos')
    if args.view_bins < 1 or args.log_every < 1 or not math.isfinite(args.view_refresh_s) or args.view_refresh_s <= 0:
        parser.error('Bloques, frecuencia de registro y refresco deben ser positivos')
    args.scenario_dir=refresh_active()
    metadata=json.loads((args.scenario_dir/'escenario.json').read_text(encoding='utf-8'))
    interval=metadata['interval_s']
    args.horizon_s=math.ceil(40/interval)*interval if args.horizon_s is None else args.horizon_s
    args.recent_s=max(1800,args.horizon_s) if args.recent_s is None else args.recent_s
    args.pace_s=interval if args.pace_s is None else args.pace_s
    if args.samples<1 or args.horizon_s<interval or args.horizon_s%interval or args.pace_s<0:
        parser.error('Muestras, horizonte o ritmo invalidos para el intervalo de origen')
    if any(not math.isfinite(v) for v in [args.capacity,args.pace_s,args.confirmation_s,args.telemetry_age_s]) or min(args.confirmation_s,args.telemetry_age_s)<=0:
        parser.error('Valores de tiempo invalidos')
    if args.backend=='steve' and (interval>10 or args.pace_s!=interval):
        parser.error('El laboratorio OCPP requiere referencia de 10 s o mas fina y ritmo real. Datos mas lentos: usa --backend demo; no validan control rapido.')
    args.reference=args.scenario_dir/'referencia.csv'
    args.data=args.scenario_dir/'consumo_simulado.csv'
    reference,scenario=load_reference(args.scenario_dir,args.horizon_s)
    warm=min(3600,max(0,(metadata['rows']-args.samples)*interval))
    args.start=args.start or iso(epoch(scenario['simulation_start'])+warm)
    if not args.reference.exists() or not args.data.exists():
        parser.error('Faltan entradas: ejecuta python ejecutar.py datos')
    start = epoch(args.start)
    first = next(rows(args.data))
    if first['t'] <= reference.end or start <= reference.end:
        parser.error('Referencia y evaluacion deben estar separadas cronologicamente')
    reserve = ReservaAdaptativa(reference, args.recent_s, args.minimum_kw, args.uncertainty_kw)
    configs = obtener_infraestructura(args.infraestructura)
    if args.backend == 'demo':
        from configuracion_evse import obtener_configuraciones_validacion
        configs = obtener_configuraciones_validacion(args.infraestructura, args.simulacion)
    elif args.simulacion is not None:
        parser.error('--simulacion corresponde al simulador; el controlador SteVe solo lee infraestructura')
    policy = load_policy(args.policy) if args.algorithm == 'inteligente' else None
    users = load_users(args.users)  # Identidad y objetivos tambien para evaluar comparadores.
    demand_policy = load_demand_policy(args.demand_policy)
    continuity_policy = load_continuity_policy(args.continuity_policy)
    isolation_policy = load_isolation_policy(args.isolation_policy)
    supervision_policy = None if args.legacy_control else load_supervision_policy(args.supervision_policy)
    out = ROOT / 'resultados_integracion' / datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    out.mkdir(parents=True)
    faults = json.loads(args.faults.read_text(encoding='utf-8')) if args.faults else (STRESS if args.mode == 'stress' else [])
    for f in faults:
        if f['kind'] not in ['base_missing', 'base_stale', 'surge', 'communication_loss'] or f['first'] < 1 or f['last'] < f['first']:
            raise ValueError('Escenario de fallo invalido')
        if f['kind'] == 'surge' and (not math.isfinite(f['kw']) or f['kw'] < 0):
            raise ValueError('Incremento sintetico invalido')
    configuration = vars(args) | {'schema_version': 5, 'evse_configuration': configs,
        'allocation_policy': policy, 'user_registry': users,
        'demand_policy': demand_policy,
        'continuity_policy': continuity_policy,
        'supervision_policy': supervision_policy,
        'architecture_version': 2 if supervision_policy else 1,
        'isolation_policy': isolation_policy,
        'control_transport': 'steve-json-v1' if args.backend == 'steve' else 'demo',
        'reference_sha256': reference.model['source_sha256'], 'current_sha256': digest(args.data),
        'reference_period': [iso(reference.model['first_timestamp']), iso(reference.end)],
        'faults': faults, 'profile_method': reference.model['method'],
        'scenario': scenario,
        'provenance': scenario['claim'],
        'scope': 'Potencia activa por conector y limites compartidos por equipo. Protecciones/fases/servicios comunes no modelados.',
        'meter_clock': 'independent_absolute_monotonic' if args.backend == 'steve' else 'virtual',
        'demo_warning': 'El banco demo no usa SteVe ni mide latencias fisicas' if args.backend == 'demo' else None}
    configuration['input_snapshots'] = snapshot_inputs({
        'referencia.csv': args.reference, 'consumo_simulado.csv': args.data,
        'perfil.json': args.scenario_dir / f'perfil_{args.horizon_s}s.json',
        'escenario.json': args.scenario_dir / 'escenario.json'}, out.parent)
    if configuration['input_snapshots']['referencia.csv']['sha256'] != configuration['reference_sha256'] or configuration['input_snapshots']['consumo_simulado.csv']['sha256'] != configuration['current_sha256']:
        raise ValueError('Las entradas cambiaron durante la preparacion del ensayo')
    # Ejecutar sobre la copia conservada, no sobre datos/actual que puede reemplazarse.
    input_data = (out / configuration['input_snapshots']['consumo_simulado.csv']['path']).resolve()
    configuration['storage_version'] = 2
    configuration['code_sha256'] = {str(p.relative_to(ROOT)): digest(p) for d in ['controlador', 'simuladores'] for p in (ROOT/d).glob('*.py')}
    write_json(out / 'config.json', json.loads(json.dumps(configuration, default=str)))
    def journal(data):
        append_json(out / 'operaciones.ndjson', {'wall_utc': datetime.now(timezone.utc).isoformat(), **data})
    backend = BackendDemo(configs, journal) if args.backend == 'demo' else BackendSteVeContinuo(configs, journal, args.telemetry_age_s, args.confirmation_s, isolation_policy)
    if args.backend=='steve' and all(k.startswith('ESP32_TEST_') for k in backend.configs):
        from progreso_corte import Progreso
        (ROOT/'registros').mkdir(exist_ok=True)
        backend.progress=Progreso(ROOT/'registros/progreso-esp32.json',journal)
    manager = Controlador(backend, reserve, args.capacity, args.algorithm, args.recovery_samples, policy, users, demand_policy, continuity_policy, supervision_policy)
    results = RunResults(out, args.samples, args.view_bins)
    if manager.analysis is not None:
        manager.analysis.journal = lambda state: append_json(out / 'reserva_muestras.ndjson', state)
    last_view = -math.inf
    write_json(ROOT / 'resultados_integracion' / 'ultimo.json', {'folder': out.name})
    print('Panel: http://127.0.0.1:8092 (iniciar con python ejecutar.py panel)', flush=True)
    exit_error = None
    receiver = None
    def apply_events(row, index):
        events = [f for f in faults if f['first'] <= index <= f['last']]
        row = dict(row, injected_events=events)
        for f in events:
            if f['kind'] in ('base_missing', 'base_stale'):
                row['p'], row['quality'] = None, f['kind']
            elif f['kind'] == 'surge' and row['p'] is not None:
                row['p'] += f['kw']
                row['quality'] = 'synthetic_surge'
        return row
    try:
        source_rows = iter(rows(input_data))
        first_control_row = None
        for row in source_rows:
            t = row['t']
            if t < start - args.recent_s - args.horizon_s:
                continue
            if t < start:
                if row['p'] is not None and row['quality'] in ('observada','synthetic'):
                    try: reserve.update(t, row['p'])
                    except ValueError: reserve.reset_recent()
                continue
            first_control_row = row
            break
        if first_control_row is None:
            raise ValueError('No hay datos desde el inicio solicitado')
        remaining_rows = chain([first_control_row], source_rows)
        if args.backend == 'steve':
            if manager.analysis is not None:
                manager.analysis.start()
            receiver = ReplayMedidor(remaining_rows, capacity=max(10, math.ceil(args.recent_s/interval)+2),
                journal=lambda sample: append_json(out/'mediciones_base.ndjson', sample),
                transform=apply_events, analysis=manager.analysis).start()
        for _ in range(args.samples):
            tick = time.monotonic()
            cycle = results.count + 1
            live = None
            if receiver is not None:
                batch, overflow = receiver.take(args.receiver_wait_s)
                if not batch:
                    latest = receiver.latest()
                    if latest is None:
                        raise TimeoutError('Sin primera medicion; no existe base fiable')
                    # Evento del controlador, NO nueva muestra del medidor.
                    row = dict(latest, p=None, quality='source_silence')
                else:
                    row = batch[-1]
                if overflow:
                    if manager.analysis is not None:
                        manager.analysis.fail('Desbordamiento de recepcion; no asumir historial completo')
                    if manager.analysis is None:
                        manager.reserve.reset_recent()
                        manager.last_t = None
                    row = dict(row, p=None, quality='reception_buffer_overflow')
                else:
                    manager.ingest_intermediate(batch[:-1])
                live = dict(receiver=receiver, sample=row, skipped=max(0,len(batch)-1),
                            growth=args.delay_growth_kw_per_s, max_age=args.base_age_s, max_cycle=args.max_cycle_s)
            else:
                row = apply_events(next(remaining_rows), cycle)
            t = row['t']
            events = row['injected_events']
            backend.offline = any(f['kind'] == 'communication_loss' for f in events)
            if args.backend == 'demo':
                backend.advance(t)
            base, quality = row['p'], row['quality']
            state = manager.step(t, base, quality, cycle, live=live)
            state['schema_version'] = 5
            state['data_provenance'] = configuration['provenance']
            state['interval_s'] = interval
            if scenario:
                state['reference_timestamp_utc'] = iso(epoch(state['source_timestamp_utc'])-scenario['offset_s'])
            state.setdefault('injected_events', events)
            results.add(state)
            if time.monotonic() - last_view >= args.view_refresh_s:
                write_json(out / 'vista.json', results.view(True, scenario_name=args.scenario_name, run_label=args.run_label))
                last_view = time.monotonic()
            if cycle == 1 or cycle % args.log_every == 0:
                print_state(state)
            if args.pace_s and receiver is None:
                time.sleep(max(0, args.pace_s - (time.monotonic() - tick)))
        if results.count != args.samples:
            raise ValueError(f'Periodo insuficiente: {results.count} de {args.samples} muestras')
    except (Exception, KeyboardInterrupt) as exc:
        exit_error = str(exc) or 'Interrumpido por operador'
        write_json(out / 'error.json', {'error': exit_error})
    finally:
        if receiver is not None:
            receiver.close()
        if manager.analysis is not None:
            manager.analysis.close()
        zero = backend.zero()
        if zero['measurements']:
            try:
                manager.energy(zero['measurements'])
            except ValueError as exc:
                zero['errors'].append(str(exc))
        zero['sessions_ended'] = False
        zero['note'] = 'Cero confirmado requiere mediciones nuevas. Las transacciones se cierran con ejecutar.py cerrar.'
        results.record_closure(zero)
        write_json(out / 'cierre.json', zero)
        results.export_json()
        view = results.view(False, closure=zero, error=exit_error, scenario_name=args.scenario_name, run_label=args.run_label)
        write_json(out / 'vista.json', view)
        from exportar_graficos import guardar_graficos
        guardar_graficos(out, view)
        write_json(out / 'resumen.json', {'cycles': results.count, 'backend': args.backend,
            **results.stats,
            'scenario_name': args.scenario_name, 'run_label': args.run_label,
            'algorithm': args.algorithm, 'capacity_kw': args.capacity,
            'input_snapshots': configuration['input_snapshots'],
            'end_zero_confirmed': zero['confirmed'], 'execution_error': exit_error,
            'claim': 'Ensayo limitado; no garantiza ausencia de cortes ni valida hardware real.'})
    print('\nResultados:', out, flush=True)
    if exit_error:
        raise SystemExit(exit_error)


if __name__ == '__main__':
    main()
