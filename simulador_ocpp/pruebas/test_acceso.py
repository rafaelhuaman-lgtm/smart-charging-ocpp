import asyncio
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from acceso import motivo_denegacion
from configuracion_evse import obtener_configuraciones_validacion
from evse import EVSE


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.configs = obtener_configuraciones_validacion()

    def test_private_owner_only(self):
        for index, owner in [(0, 'SIM0001'), (2, 'SIM0016')]:
            self.assertIsNone(motivo_denegacion(self.configs[index], owner))
            self.assertEqual(motivo_denegacion(self.configs[index], 'SIM0002'), 'privado_otro_residente')

    def test_groups_and_no_queue(self):
        cfg = self.configs[1]
        self.assertIsNone(motivo_denegacion(cfg, 'SIM0015'))
        self.assertEqual(motivo_denegacion(cfg, 'SIM0016'), 'residente_no_autorizado')
        self.assertEqual(motivo_denegacion(cfg, 'EXTERNAL'), 'residente_no_autorizado')
        self.assertEqual(motivo_denegacion(cfg, 'SIM0002', True), 'ocupado_sin_cola')

    def test_remote_denied_does_not_schedule_a_retry(self):
        async def scenario():
            e = EVSE('EVSE_01', None, self.configs[0])
            self.assertEqual((await e.recibir_inicio_remoto('SIM0002', 1)).status, 'Rejected')
            e.transaccion_activa = 1
            self.assertEqual((await e.recibir_inicio_remoto('SIM0001', 1)).status, 'Rejected')
            self.assertFalse(e.inicio_programado)
            self.assertIsNone(e.tarea_carga)
        asyncio.run(scenario())

    def test_direct_start_cannot_bypass_owner(self):
        e = EVSE('EVSE_01', None, self.configs[0])
        asyncio.run(e.iniciar_carga('SIM0002'))
        self.assertIsNone(e.transaccion_activa)

    def test_steve_rejection_never_starts_power(self):
        e = EVSE('EVSE_01', None, self.configs[0])
        async def call(req):
            return SimpleNamespace(id_tag_info={'status': 'Blocked'}, transaction_id=8)
        e.call = call
        asyncio.run(e.iniciar_carga('SIM0001'))
        self.assertIsNone(e.transaccion_activa)
        self.assertIsNone(e.tarea_carga)
        self.assertEqual(e.estado_actual, 'Available')

    def test_full_battery_remains_occupied_and_reports_zero(self):
        async def scenario():
            e = EVSE('EVSE_01', None, self.configs[0])
            e.transaccion_activa = 123
            e.soc_actual = e.soc_objetivo
            e.potencia_asignada_kw = 7
            captured = []
            async def call(req):
                captured.append(req)
            e.call = call
            calls = 0
            async def sleep(_):
                nonlocal calls
                calls += 1
                if calls > 1:
                    raise asyncio.CancelledError()
            with patch('evse.asyncio.sleep', sleep):
                with self.assertRaises(asyncio.CancelledError):
                    await e.ejecutar_carga()
            self.assertEqual(e.transaccion_activa, 123)
            self.assertEqual(e.estado_actual, 'SuspendedEV')
            values = captured[0].meter_value[0]['sampled_value']
            self.assertEqual(next(x['value'] for x in values if x['measurand'] == 'Power.Active.Import'), '0')
            self.assertEqual((await e.recibir_inicio_remoto('SIM0001', 1)).status, 'Rejected')
        asyncio.run(scenario())
