"""Vista diaria de potencia e incidencias; no atribuye toda falta de datos a OCPP."""

def installation_point(state):
    status = state.get('status', '')
    isolated = state.get('isolated_connectors') or {}
    return {k:state.get(k) for k in ('source_timestamp_utc','cycle','base_kw','reference_base_kw',
        'budget_kw','display_estimate_kw','display_limits_kw','measured_total_kw','reserve_kw','capacity_kw','status','reason','interval_s','backend','record_type')} | dict(
        incident_base=int(bool(state.get('base_estimated') or status == 'DEGRADADO_BASE' or
            state.get('analysis_state') in ('DEGRADADO','SIN_DATOS_FIABLES'))),
        incident_evse=int(bool(isolated) or status=='RECALCULAR_CONECTOR_AISLADO'),
        incident_failure=int(status.startswith('FALLO')),
        incident_slow=int(bool(state.get('slow_cycle_warning'))),
        incident_excess=int((state.get('excess_kw') or 0)>.002 or
                            (state.get('estimated_excess_before_command_kw') or 0)>.002),
        incident_unknown=int(state.get('measured_total_kw') is None),
        isolated_connectors=isolated,
        injected_events=state.get('injected_events',[]),
        targets_kw=state.get('targets_kw', {}),
        measurements={b: {k: m.get(k) for k in ('power_kw', 'session_energy_kwh',
                      'transaction_id', 'id_tag', 'equipment_id')}
                      for b, m in state.get('measurements', {}).items()},
        allocation={'method': state.get('allocation', {}).get('method'), 'required_energy_first': state.get('allocation', {}).get('required_energy_first'),
                    'sessions': {b: {k: s.get(k) for k in ('required_energy_kwh', 'need_pending', 'minimum_kw',
                                  'maximum_kw', 'score', 'need_fifo_rank', 'allocation_stage', 'session_age_s', 'pending_energy_kwh')}
                                 for b, s in state.get('allocation', {}).get('sessions', {}).items()}})


class InstallationEstimate:
    '''Solo presentación. Nunca sustituye la telemetría, el presupuesto ni la energía.'''
    def __init__(self):
        self.last = {}

    def annotate(self, row):
        import math
        def valid(x):
            return type(x) in (int, float) and math.isfinite(x) and x >= 0
        faults = row.get('isolated_connectors') or {}
        meters = row.get('measurements') or {}
        # Evita reutilizar consignas de otra sesión, estación o corrida.
        active = {(b, str(m.get('transaction_id'))) for b, m in meters.items()}
        active.update((b, str(f.get('transaction'))) for b, f in faults.items())
        self.last = {k:v for k,v in self.last.items() if k in active}
        for op in row.get('operations') or []:
            if not isinstance(op, dict):
                continue
            if op.get('status') == 'Accepted' and valid(op.get('target_kw')) and op.get('transaction_id') is not None:
                self.last[op.get('box'), str(op['transaction_id'])] = op['target_kw']
        for b, f in faults.items():
            key = (b, str(f.get('transaction')))
            if f.get('zero_accepted'):
                self.last[key] = 0.0
        if (not faults or row.get('status') != 'DEGRADADO_CONECTOR'
                or row.get('measured_total_kw') is not None or row.get('waiting_first_meter')
                or row.get('base_estimated') or not valid(row.get('base_kw'))
                or set(row.get('targets_kw') or {}) - meters.keys() - faults.keys()):
            return row
        parts = {}
        total = row['base_kw']
        for b, m in meters.items():
            if b in faults or not valid(m.get('power_kw')):
                return row
            total += m['power_kw']
        for b, f in faults.items():
            tx = f.get('transaction')
            if tx in (None,'') or f.get('reason') == 'PowerLoss':
                return row
            key = (b, str(tx))
            limit = self.last.get(key)
            if limit is None and f.get('renewal') and str(f.get('link_tx')) == str(tx):
                limit = f.get('previous_kw')
            if limit is None:
                proof = (row.get('verified_limits') or {}).get(b)
                if proof and str(proof[0]) == str(tx):
                    limit = proof[1]
            if not valid(limit):
                return row
            parts[b] = limit
        return dict(row, display_estimate_kw=total + sum(parts.values()), display_limits_kw=parts)
