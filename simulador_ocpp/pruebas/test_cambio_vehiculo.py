import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import cambio_vehiculo as change


def child():
    return SimpleNamespace(config={'acceso': {'tipo': 'compartido', 'residentes': ['SIM0003']}},
        soc_objetivo=90, soc_actual=88, transaccion_activa=None, stop_pendiente=None,
        inicio_programado=False, detencion_programada=False, potencia_asignada_kw=3,
        energia_sesion_wh=3000, tiempo_sesion_simulado_s=500, id_tag_activo='OLD')


class VehicleChangeTests(unittest.TestCase):
    def test_idle_new_battery_without_inheriting_permission_or_energy(self):
        ev = child()
        change.prepare(ev, 'SIM0003', 20)
        self.assertEqual((ev.soc_actual, ev.potencia_asignada_kw, ev.energia_sesion_wh), (20, 0, 0))
        self.assertIsNone(ev.id_tag_activo)

    def test_active_or_pending_cannot_be_reset(self):
        for field, value in [('transaccion_activa', 189), ('stop_pendiente', {}),
                             ('inicio_programado', True), ('detencion_programada', True)]:
            ev = child()
            setattr(ev, field, value)
            with self.assertRaises(ValueError):
                change.prepare(ev, 'SIM0003', 20)
            self.assertEqual(ev.soc_actual, 88)

    def test_invalid_soc_and_private_access(self):
        for soc in [-1, 90, float('nan'), float('inf')]:
            with self.assertRaises(ValueError):
                change.prepare(child(), 'SIM0003', soc)
        ev = child()
        ev.config['acceso'] = {'tipo': 'privado', 'propietario': 'SIM0001'}
        with self.assertRaises(ValueError):
            change.prepare(ev, 'SIM0003', 20)

    def test_mailbox_rejects_stale_instance_and_affects_only_target(self):
        async def scenario(directory):
            ev, other = child(), child()
            equipment = SimpleNamespace(connectors={1: ev, 2: other})
            task = asyncio.create_task(change.serve(equipment, 'EVSE_02'))
            try:
                await asyncio.sleep(.05)
                state = json.loads((directory/'EVSE_02.status.json').read_text())
                for identifier, instance, ok in [('old', 'invalid', False),
                                                 ('new', state['instance'], True)]:
                    change.write_json(directory/'EVSE_02.request.json', dict(id=identifier,
                        instance=instance, expires=time.time()+10, connector=1, tag='SIM0003', soc=20))
                    await asyncio.sleep(.6)
                    result = json.loads((directory/'EVSE_02.reply.json').read_text())
                    self.assertEqual(result['ok'], ok)
                self.assertEqual(ev.soc_actual, 20)
                self.assertEqual(other.soc_actual, 88)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(change, 'DIRECTORY', Path(temporary)):
                asyncio.run(scenario(Path(temporary)))
