"""Registro completo en disco y vista de todo el ensayo con memoria acotada."""
import json
import math
import shutil
import uuid
from pathlib import Path
from datos_control import append_json, digest, epoch, iso
from consumo_medido import ConsumoMedido
from registro_instalacion import installation_point, InstallationEstimate

SCALARS = ('display_estimate_kw', 'budget_kw', 'base_kw', 'reference_base_kw', 'reserve_kw', 'measured_total_kw',
           'estimated_total_before_command_kw', 'capacity_kw', 'deviation_kw',
           'recent_rise_kw', 'excess_kw', 'headroom_kw', 'assigned_total_kw',
           'measured_ev_total_kw', 'unused_assigned_kw', 'unallocated_budget_kw',
           'base_estimated_kw', 'estimated_total_after_command_kw', 'base_age_s', 'degraded_extra_kw',
           'missing_extra_kw', 'stabilization_extra_kw', 'drop_hold_kw', 'stabilization_remaining_s',
           'delay_extra_kw', 'cycle_wall_s', 'cycle_overrun_s', 'decision_base_age_end_s')


class RunResults:
    def __init__(self, folder, planned_samples, bins=300):
        if (planned_samples is not None and planned_samples < 1) or bins < 1:
            raise ValueError('Muestras y bloques deben ser positivos')
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.width = 6 if planned_samples is None else max(1, math.ceil(planned_samples / bins))
        self.max_buckets = bins
        self.planned = planned_samples
        self.buckets = {}
        self.count = 0
        self.last = None
        self.display_estimator = InstallationEstimate()
        self.final_readings = set()
        self.closure_points = []
        self.consumption = ConsumoMedido(self.folder)
        self.stats = dict(fault_cycles=0, max_observed_excess_kw=0,
                          max_estimated_before_excess_kw=0, unknown_total_cycles=0, degraded_cycles=0)

    def add(self, state):
        if self.planned is not None and self.count >= self.planned:
            raise ValueError('Se excedio la duracion declarada')
        state = self.display_estimator.annotate(state)
        append_json(self.folder / 'ciclos.ndjson', state)
        self.consumption.add(state)
        if state.get('source_timestamp_utc'):
            append_json(self.folder / ('instalacion_' + state['source_timestamp_utc'][:10] + '.ndjson'), installation_point(state))
        self.count += 1
        self.last = state
        self.stats['fault_cycles'] += state['status'].startswith('FALLO')
        self.stats['degraded_cycles'] += state['status'].startswith('DEGRADADO') or state['status'] == 'RECALCULAR_CONECTOR_AISLADO'
        self.stats['unknown_total_cycles'] += state.get('measured_total_kw') is None
        for dest, source in [('max_observed_excess_kw', 'excess_kw'),
                             ('max_estimated_before_excess_kw', 'estimated_excess_before_command_kw')]:
            value = state.get(source)
            if value is not None:
                self.stats[dest] = max(self.stats[dest], value)
        point = {k: state.get(k) for k in (*SCALARS, 'cycle', 'source_timestamp_utc', 'status', 'reason', 'analysis_state', 'dispatch_skipped')}
        point['targets_kw'] = dict(state.get('targets_kw', {}))
        point['allocation'] = installation_point(state)['allocation']
        point['measurements'] = {b: {'session_energy_kwh': v.get('session_energy_kwh'), 'power_kw': v.get('power_kw'), 'equipment_id': v.get('equipment_id'), 'transaction_id': v.get('transaction_id'), 'id_tag': v.get('id_tag')}
                                 for b, v in state.get('measurements', {}).items()}
        point['injected_events'] = state.get('injected_events', [])
        metrics = {k: point[k] for k in SCALARS}
        metrics.update({'power:' + b: v for b, v in point['targets_kw'].items()})
        metrics.update({'energy:' + b: v['session_energy_kwh'] for b, v in point['measurements'].items()})
        metrics.update({'measured:' + b: v['power_kw'] for b, v in point['measurements'].items()})
        bucket = self.buckets.setdefault((self.count - 1) // self.width, {})
        if self.planned is None:
            while len(self.buckets) > self.max_buckets:
                del self.buckets[next(iter(self.buckets))]
        bucket.setdefault('first', (0, point))
        bucket['last'] = (0, point)
        bucket.setdefault('status:' + state['status'], (0, point))
        if point['injected_events']:
            bucket.setdefault('event', (0, point))
        for key, value in metrics.items():
            if value is None:
                bucket.setdefault('missing:' + key, (0, point))
                continue
            for label, better in [('min:', lambda a, b: a < b), ('max:', lambda a, b: a > b)]:
                name = label + key
                if name not in bucket or better(value, bucket[name][0]):
                    bucket[name] = (value, point)

    def record_closure(self, closure):
        """Contabilizar lecturas finales sin inventar ciclos de reparto ni reescribirlos."""
        if not self.last:
            return
        for box, row in closure.get('measurements', {}).items():
            previous = self.last.get('measurements', {}).get(box)
            if not previous or str(previous.get('transaction_id')) != str(row.get('transaction_id')):
                continue
            identity = (box,str(row['transaction_id']),row.get('timestamp_utc'),row.get('session_energy_kwh'))
            if identity in self.final_readings:
                continue
            value, old = row.get('session_energy_kwh'), previous.get('session_energy_kwh')
            if value is None or old is None or not math.isfinite(value) or value < old:
                continue
            # Reloj de medicion EVSE -> reloj del ensayo conservando el desfase observado.
            if not row.get('timestamp_utc') or not previous.get('timestamp_utc'):
                continue
            dt=epoch(row['timestamp_utc'])-epoch(previous['timestamp_utc'])
            if dt < 0 or (dt == 0 and value == old):
                continue
            stamp=iso(epoch(self.last['source_timestamp_utc'])+dt)
            final=dict(source_timestamp_utc=stamp,record_type='closure_measurement',
                cycle=None,status='LECTURA_FINAL',measurements={box:row},
                allocation=self.last.get('allocation',{}),targets_kw={},
                interval_s=self.last.get('interval_s',10),backend=self.last.get('backend'))
            self.consumption.add(final)
            append_json(self.folder/'lecturas_cierre.ndjson',final)
            append_json(self.folder/('instalacion_'+stamp[:10]+'.ndjson'),installation_point(final))
            self.closure_points.append(installation_point(final))
            self.final_readings.add(identity)

    def view(self, running, **extra):
        selected = {point['cycle']: point for bucket in self.buckets.values()
                    for _, point in bucket.values()}
        return dict(running=running, state=self.last or {'status': 'SIN_CICLOS'},
                    history=[selected[k] for k in sorted(selected)]+sorted(self.closure_points,key=lambda p:p['source_timestamp_utc']), run=self.folder.name,
                    consumption=self.consumption.view(),
                    history_info={'mode': 'ventana_movil' if self.planned is None else 'extrema_por_bloque', 'cycles': self.count,
                                  'display_points': len(selected)+len(self.closure_points), 'closure_points':len(self.closure_points), 'bucket_cycles': self.width,
                                  'complete_raw_file': 'ciclos.ndjson'}, **extra)

    def export_json(self):
        """Exportar el registro sin cargar el ensayo entero en memoria."""
        temporary = self.folder / 'ciclos.json.tmp'
        source = self.folder / 'ciclos.ndjson'
        with temporary.open('w', encoding='utf-8') as out:
            out.write('[')
            first = True
            if source.exists():
                with source.open(encoding='utf-8') as stream:
                    for line in stream:
                        if not line.strip():
                            continue
                        json.loads(line)
                        out.write(('' if first else ',\n') + line.rstrip())
                        first = False
            out.write(']\n')
        temporary.replace(self.folder / 'ciclos.json')


def snapshot_inputs(paths, results_root):
    """Copias por contenido independientes de datos/actual, sin duplicar iguales."""
    store = Path(results_root) / '_entradas'
    store.mkdir(parents=True, exist_ok=True)
    result = {}
    for name, source in paths.items():
        source = Path(source)
        sha = digest(source)
        target = store / (sha + source.suffix)
        if not target.exists():
            temp = store / (uuid.uuid4().hex + '.tmp')
            try:
                shutil.copyfile(source, temp)
                if digest(temp) != sha:
                    raise ValueError('Entrada cambio durante copia: ' + name)
                temp.replace(target)
            finally:
                if temp.exists():
                    temp.unlink()
        elif digest(target) != sha:
            raise ValueError('Copia de entrada alterada: ' + str(target))
        result[name] = {'sha256': sha, 'path': '../_entradas/' + target.name}
    return result
