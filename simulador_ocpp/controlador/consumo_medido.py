"""Contabilidad por diferencias de contadores; nunca integra permisos de carga.

Fechas UTC del reloj del ensayo. Un salto entre dias queda sin distribucion
temporal: no inventamos cuando se entrego la energia durante ese intervalo.
"""
import math
import json
from collections import defaultdict
from datetime import datetime
from datos_control import append_json


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class ConsumoMedido:
    def __init__(self, folder):
        self.folder = folder
        self.previous = {}
        self.months = defaultdict(lambda: {'connectors': {}, 'users': {}, 'intervals': 0})
        self.days = set()
        self.unlocated_kwh = 0.0
        self.reset_count = 0
        self.sessions = {}
        config = self.folder / 'config.json'
        self.users = (json.loads(config.read_text(encoding='utf-8')).get('user_registry') or {}) if config.exists() else {}

    def add(self, state):
        stamp = state.get('source_timestamp_utc')
        if not stamp:
            return
        day, month = stamp[:10], stamp[:7]
        datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        self.days.add(day)
        self.months[month]
        rows = {}
        for key, m in state.get('measurements', {}).items():
            tx = m.get('transaction_id')
            tag = m.get('id_tag') or 'sin_identificador'
            energy = m.get('session_energy_kwh')
            power = m.get('power_kw')
            identity = (key, str(tx))
            rows[key] = dict(power_kw=power if finite(power) else None,
                             session_energy_kwh=energy if finite(energy) else None,
                             transaction_id=tx, id_tag=tag,
                             equipment_id=m.get('equipment_id') or key.split('/C')[0])
            if tx is None or not finite(energy) or energy < 0:
                continue
            prior = self.previous.get(identity)
            # Primera observacion es una linea base: no asignar energia anterior al ensayo.
            if prior:
                delta = energy - prior['energy']
                if delta < -1e-6:
                    self.reset_count += 1
                elif delta > 0:
                    if prior['day'] == day:
                        entry = self.months[month]
                        for kind, name in [('connectors', key), ('users', tag)]:
                            entry[kind][name] = entry[kind].get(name, 0.0) + delta
                        entry['intervals'] += 1
                    else:
                        self.unlocated_kwh += delta
            self.previous[identity] = dict(energy=energy, day=day)
            allocation = state.get('allocation', {}).get('sessions', {}).get(key, {})
            user = self.users.get(tag, {})
            required = allocation.get('required_energy_kwh', user.get('required_energy_kwh'))
            session = self.sessions.setdefault(identity, dict(connector=key, transaction_id=tx,
                id_tag=tag, first_observed=stamp, initial_observed_kwh=energy))
            session.update(last_observed=stamp, session_energy_kwh=energy,
                required_energy_kwh=required,
                fulfillment=min(1,energy/required) if required else None,
                user_name=allocation.get('user_name', user.get('name', tag)))
        append_json(self.folder / ('mediciones_' + day + '.ndjson'),
                    dict(source_timestamp_utc=stamp, measurements=rows))

    def view(self):
        return dict(days=sorted(self.days), months=dict(self.months),
                    sessions=list(self.sessions.values()), unlocated_kwh=self.unlocated_kwh,
                    counter_resets=self.reset_count, timezone='UTC',
                    source='Diferencias positivas de contadores de energia de sesion; no limites',
                    limitation='Primer contador observado es linea base; sin cierre final no se afirma energia completa. Intervalos entre dias no se distribuyen artificialmente.')
