"""Vista diaria de potencia e incidencias; no atribuye toda falta de datos a OCPP."""

def installation_point(state):
    status = state.get('status', '')
    isolated = state.get('isolated_connectors') or {}
    return {k:state.get(k) for k in ('source_timestamp_utc','cycle','base_kw','reference_base_kw',
        'budget_kw','measured_total_kw','reserve_kw','capacity_kw','status','reason','interval_s','backend','record_type')} | dict(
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
