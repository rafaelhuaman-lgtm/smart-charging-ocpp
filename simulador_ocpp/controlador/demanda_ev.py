"""Estimar aceptacion desde telemetria, nunca confundirla con el maximo BMS conocido.

No consulta SOC ni demanda futura. Limites y mediciones permanecen separados.
La reduccion del permiso anterior debe confirmarse ANTES de ceder presupuesto.
"""
import json
import math
from collections import deque
from pathlib import Path
from datos_control import epoch


def load_demand_policy(path=None):
    cfg = json.loads(Path(path or Path(__file__).resolve().parents[1] / 'configuracion' / 'demanda.json').read_text(encoding='utf-8'))
    keys = {'samples', 'observation_s', 'settle_s', 'startup_s', 'max_gap_s',
            'deadband_kw', 'relative_deadband', 'headroom_kw', 'zero_kw',
            'probe_interval_s', 'probe_step_kw'}
    if set(cfg) != keys or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in cfg.values()):
        raise ValueError('Parametros de demanda invalidos')
    if (not isinstance(cfg['samples'], int) or cfg['samples'] < 2 or cfg['observation_s'] <= 0
            or cfg['max_gap_s'] <= 0 or cfg['probe_interval_s'] < cfg['observation_s'] + cfg['settle_s']
            or cfg['probe_step_kw'] <= 0 or cfg['relative_deadband'] >= 1
            or cfg['headroom_kw'] >= cfg['deadband_kw']):
        raise ValueError('Ventanas o tolerancias de demanda invalidas')
    return cfg


class DemandTracker:
    def __init__(self, policy=None, progress=None):
        self.progress = progress
        self.policy = load_demand_policy() if policy is None else policy
        self.sessions = {}

    def reset(self):
        self.sessions.clear()

    def observe(self, configs, measured):
        self.sessions = {b: s for b, s in self.sessions.items() if b in measured}
        caps, detail, checkpoints = {}, {}, {}
        q = self.policy
        for box, row in sorted(measured.items(), key=lambda item:self.sessions.get(item[0],{}).get('last_probe',-1)):
            now = epoch(row['timestamp_utc'])  # reloj de telemetria; no el año del CSV en SteVe
            p = float(row['power_kw'])
            nominal = float(configs[box]['potencia_max_kw'])
            minimum = float(configs[box].get('potencia_min_kw', 0))
            if not math.isfinite(p) or p < 0 or nominal <= 0 or not 0 <= minimum <= nominal:
                raise ValueError('Potencia o limites invalidos: ' + box)
            key = str(row['transaction_id'])
            s = self.sessions.get(box)
            tag = row.get('id_tag')
            restored = False
            if (s is None or s['transaction'] != key or s.get('tag') != tag or
                    (self.progress is not None and s['last_sample'] is not None and
                     (row.get('link_return') or now-s['last_sample'] > q['max_gap_s']))):
                s = dict(transaction=key, cap=nominal, created=now, last_sample=None,
                         target=None, changed=now, last_probe=now, lows=deque(maxlen=q['samples']),
                         reason='sin_evidencia_suficiente', learned_cap=nominal, probe=None, failures=0)
                s['tag'] = tag
                if self.progress is not None:
                    saved = self.progress.learning(box,key,tag)
                    if saved and saved['nominal_kw']==nominal and saved['minimum_kw']==minimum:
                        cap = saved['learned_kw']
                        failures = saved['failures']
                        left = saved['remaining_s']
                        if not (type(failures) is int and failures>=0 and math.isfinite(left) and left>=0
                                and (cap==0 or minimum<=cap<=nominal)):
                            raise ValueError('Estado de sondeo invalido')
                        wait = q['probe_interval_s']*min(4,2**min(failures,2))
                        s.update(learned_cap=cap, cap=cap, failures=failures,
                                 last_probe=now-wait+min(left,wait),reason='aceptacion_recuperada')
                        restored = True
                self.sessions[box] = s
            fresh = s['last_sample'] is None or now > s['last_sample']
            if fresh:
                if s['last_sample'] is not None and now - s['last_sample'] > q['max_gap_s']:
                    s['lows'].clear()
                    s['changed'] = now
                s['last_sample'] = now
                offered = s['target']
                ready = (row.get('permission_valid', True) and row.get('limit_evidence_ready', True) and offered is not None and offered > 0
                         and now - s['changed'] >= q['settle_s'] and now - s['created'] >= q['startup_s'])
                if ready:
                    gap = offered - p
                    low = p <= q['zero_kw'] or gap > max(q['deadband_kw'], q['relative_deadband'] * offered)
                    if low:
                        if not s['lows']:
                            s['low_start'], s['low_peak'] = now, p
                        else:
                            s['low_peak'] = max(s['low_peak'], p)
                        s['lows'].append((now, p))
                        if len(s['lows']) >= q['samples'] and now - s['low_start'] >= q['observation_s']:
                            peak = s['low_peak']
                            s['last_observed_peak_kw'] = peak
                            # No ordenar subminimos: para consumo pequeno conservar minimo tecnico.
                            old_cap = s['cap']
                            s['cap'] = 0 if peak <= q['zero_kw'] else min(nominal, max(minimum, peak + q['headroom_kw']))
                            s['reason'] = 'sin_demanda_observada' if s['cap'] == 0 else 'aceptacion_observada'
                            if abs(old_cap - s['cap']) > 1e-8:
                                s['last_probe'] = now
                            if s['probe'] is not None:
                                s['failures'] = s['failures']+1 if s['cap'] <= s['learned_cap']+q['deadband_kw'] else 0
                                s['probe'] = None
                                s['last_probe'] = now
                            s['learned_cap'] = s['cap']
                            s['lows'].clear()
                    else:
                        s['lows'].clear()
                elif offered is None or offered == 0:
                    s['lows'].clear()  # No aprender bateria llena de una suspension propia.
                if not row.get('permission_valid', True):
                    s['lows'].clear()
                    s['changed'] = now
                    s['reason'] = 'permiso_incierto_no_aprender'
                probe = s['probe']
                if probe is not None:
                    if ready and offered >= probe['target']-1e-8:
                        if probe['observed_since'] is None: probe['observed_since'] = now
                        probe['samples'] += 1
                        if p >= probe['target']-max(q['deadband_kw'],q['relative_deadband']*offered):
                            probe['good'] += 1
                        else: probe['good'] = 0
                        if probe['good'] >= q['samples'] and now-probe['observed_since'] >= q['observation_s']:
                            s['learned_cap'] = s['cap']
                            s['probe'] = None
                            s['failures'] = 0
                            s['last_probe'] = now
                            s['reason'] = 'sondeo_aceptado'
                    # No monopolizar la prueba si no se pudo asignar/evaluar. No apilar aumentos.
                    if s['probe'] is not None and now-probe['requested'] >= max(60,q['observation_s']+q['settle_s']+30):
                        s['cap'] = s['learned_cap']
                        s['probe'] = None
                        s['last_probe'] = now
                        s['failures'] += 1
                        s['lows'].clear()
                        s['reason'] = 'sondeo_sin_evidencia_revertido'
                wait = q['probe_interval_s'] * min(4,2**min(s['failures'],2))
                if (not restored and s['probe'] is None and s['cap'] < nominal and now-s['last_probe'] >= wait
                        and row.get('permission_valid', True)
                        and not any(x['probe'] is not None for x in self.sessions.values())):
                    proposed = min(nominal,max(minimum,s['learned_cap']+q['probe_step_kw']))
                    s['probe'] = dict(target=proposed,requested=now,observed_since=None,samples=0,good=0)
                    s['cap'] = proposed
                    s['last_probe'] = now
                    s['reason'] = 'sondeo_recuperacion'
                    s['lows'].clear()
            # No elevar el permiso mientras se completa una diferencia persistente.
            # Es una restriccion temporal del reparto, NO un techo aprendido.
            hold_limit, hold_remaining = self.increase_hold(s, row, now, p)
            caps[box] = s['cap'] if hold_limit is None else min(s['cap'], hold_limit)
            observation = ('permiso_incierto' if not row.get('permission_valid',True) else
                'esperando_comprobacion' if not row.get('limit_evidence_ready',True) else
                'arranque' if now-s['created'] < q['startup_s'] else
                'sin_permiso_positivo' if not s['target'] else
                'estabilizando' if now-s['changed'] < q['settle_s'] else
                'observando_diferencia' if s['lows'] else 'sin_diferencia_persistente')
            interval = q['probe_interval_s']*min(4,2**min(s['failures'],2))
            remaining = max(0.,interval-(s['last_sample']-s['last_probe']))
            if self.progress is not None:
                # Una prueba en curso nunca cambia el limite confirmado por si sola.
                checkpoints[box]=(key,tag,dict(learned_kw=s['learned_cap'],remaining_s=remaining,
                    failures=s['failures'],nominal_kw=nominal,minimum_kw=minimum))
            detail[box] = dict(acceptance_restored=restored,probe_remaining_s=remaining,transaction_id=key, evse_max_kw=nominal, estimated_acceptance_cap_kw=s['cap'],
                               increase_hold_active=hold_limit is not None,
                               increase_hold_limit_kw=hold_limit,
                               increase_hold_remaining_s=hold_remaining,
                               allocation_cap_kw=caps[box],
                               observation_state=observation,
                               previous_confirmed_limit_kw=s['target'], measured_kw=p,
                               assigned_minus_measured_kw=None if s['target'] is None else max(0, s['target']-p),
                               learned_acceptance_cap_kw=s['learned_cap'], probe_active=s['probe'] is not None,
                               probe_wait_s=q['probe_interval_s']*min(4,2**min(s['failures'],2)),
                               reason=s['reason'], fresh_sample=fresh, evidence_samples=len(s['lows']),
                               source='estimacion_por_telemetria_no_maximo_BMS',
                               probe_target_kw=s['probe']['target'] if s['probe'] else None,
                last_observed_peak_kw=s.get('last_observed_peak_kw'), minimum_permission_kw=minimum, occupied=True, battery_full_confirmed=False)
        if self.progress is not None and checkpoints:
            self.progress.checkpoint_learning(checkpoints)
        return caps, detail

    def increase_hold(self, s, row, now, power):
        q = self.policy
        target = s['target']
        valid = row.get('permission_valid', True)
        below = target is not None and target > 0 and target-power > max(
            q['deadband_kw'], q['relative_deadband']*target)
        if not valid or not below or not s['lows'] or s['probe'] is not None:
            s.pop('increase_hold', None)
            return None, 0
        hold = s.get('increase_hold')
        if len(s['lows']) >= 2 and (hold is None or hold['episode'] != s['low_start']):
            # Plazo fijo, sin renovarlo con cada ciclo: 20+10 = 30 s actualmente.
            hold = dict(episode=s['low_start'], limit=target,
                        until=now+q['observation_s']+q['settle_s'])
            s['increase_hold'] = hold
        if hold is None or now >= hold['until']:
            return None, 0
        # Una reduccion siempre puede ejecutarse y no se deshace por esta espera.
        hold['limit'] = min(hold['limit'], target)
        return hold['limit'], hold['until']-now

    def confirmed(self, targets, measured):
        for box, target in targets.items():
            s = self.sessions.get(box)
            if s is None or s['transaction'] != str(measured[box]['transaction_id']):
                continue
            stamp = epoch(measured[box]['timestamp_utc'])
            if s['target'] is None or abs(target-s['target']) > self.policy['deadband_kw']:
                # Un cambio de reparto no invalida evidencia si ambos permisos
                # siguen claramente por encima de toda la potencia observada.
                peak = max(s.get('low_peak', 0), float(measured[box]['power_kw']))
                def unconstrained(limit):
                    return limit is not None and limit > 0 and limit - peak > max(
                        self.policy['deadband_kw'], self.policy['relative_deadband'] * limit)
                preserve = unconstrained(s['target']) and unconstrained(target)
                if not preserve:
                    s['changed'] = stamp
                    s['lows'].clear()
            s['target'] = target
