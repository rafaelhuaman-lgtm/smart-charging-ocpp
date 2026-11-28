"""Huecos aislados, rachas, recuperacion, calidad y canal de control."""
import math
import unittest
import asyncio
import time
from unittest.mock import patch
from backend_control import BackendDemo
from control_adaptativo import Controlador
from reserva_adaptativa import ReservaAdaptativa
from continuidad_medicion import validate_policy
from evse import EVSE
from configuracion_evse import obtener_configuraciones_validacion


class Reference:
    end = -1
    horizon = 40
    interval_s = 10
    def expected(self, t): return 8.0
    def error_rise(self, t): return 0.5


class Tests(unittest.TestCase):
    def setUp(self):
        self.b = BackendDemo([{'id':'A','potencia_max_kw':7}, {'id':'B','potencia_max_kw':7}], lambda _:None)
        self.r = ReservaAdaptativa(Reference())
        self.m = Controlador(self.b, self.r, 20, continuity_policy={
            'max_missing_s':20, 'minimum_growth_kw_per_s':0.05})
        for t in [0,10,20]: self.tick(t)

    def tick(self,t,p=8,q='observada'):
        self.b.advance(t)
        return self.m.step(t,p,q)

    def test_isolated_missing_is_estimate_not_measurement_or_training(self):
        n=len(self.r.samples); previous=self.m.last_authorized_kw
        s=self.tick(30,None,'missing')
        self.assertEqual(s['status'],'DEGRADADO_BASE')
        self.assertIsNone(s['base_kw']); self.assertIsNone(s['measured_total_kw'])
        self.assertIsNone(s['excess_kw']); self.assertIsNone(s['headroom_kw'])
        self.assertEqual(s['base_estimated_kw'],8)
        self.assertEqual(s['base_age_s'],10)
        self.assertEqual(s['reserve_kw'],2)
        self.assertEqual(len(self.r.samples),n)
        self.assertGreater(sum(s['targets_kw'].values()),0)
        self.assertLessEqual(sum(s['targets_kw'].values()),previous)
        self.assertLessEqual(s['estimated_total_after_command_kw']+s['reserve_kw'],20)

    def test_two_missing_then_timeout_zero_and_hard_recovery(self):
        a=self.tick(30,None,'missing');b=self.tick(40,None,'base_missing')
        self.assertGreater(b['reserve_kw'],a['reserve_kw'])
        self.assertLessEqual(sum(b['targets_kw'].values()),sum(a['targets_kw'].values()))
        c=self.tick(50,None,'missing')
        self.assertEqual(c['status'],'FALLO_CARGA_CERO')
        self.assertEqual(sum(c['targets_kw'].values()),0)
        for t in [60,70]: self.assertEqual(self.tick(t)['status'],'RECUPERANDO')
        self.assertEqual(self.tick(80)['status'],'CONTROLADO')

    def test_return_of_valid_data_requires_three_before_increase(self):
        s=self.tick(30,None,'missing'); limit=sum(s['targets_kw'].values())
        for t in [40,50]:
            s=self.tick(t,4)
            self.assertEqual(s['status'],'RECUPERANDO_BASE')
            self.assertLessEqual(sum(s['targets_kw'].values()),limit)
        self.assertEqual(self.tick(60,4)['status'],'CONTROLADO')

    def test_invalid_or_explicit_disconnect_cannot_use_grace(self):
        for p,q in [(math.nan,'observada'),(-1,'observada'),(None,'communication_loss')]:
            self.setUp()
            self.assertEqual(self.tick(30,p,q)['status'],'FALLO_CARGA_CERO')

    def test_stale_uses_same_bounded_policy_as_missing(self):
        state=self.tick(30,None,'base_stale')
        self.assertEqual(state['status'],'DEGRADADO_BASE')
        self.assertIsNone(state['base_kw'])
        self.assertEqual(state['base_age_s'],10)

    def test_missing_without_prior_stable_state_is_zero(self):
        self.m=Controlador(self.b,ReservaAdaptativa(Reference()),20)
        self.assertEqual(self.tick(30,None,'missing')['status'],'FALLO_CARGA_CERO')

    def test_control_channel_failure_still_unknown_during_grace(self):
        self.b.offline=True
        s=self.tick(30,None,'missing')
        self.assertEqual(s['status'],'FALLO_SIN_CONFIRMACION')
        self.assertIsNone(s['measured_total_kw'])
        self.assertFalse(self.m.continuity_allowed)

    def test_wall_age_cannot_be_hidden_by_slow_csv_clock(self):
        self.b.kind='steve'
        self.m.last_valid_wall=0
        with patch('control_adaptativo.time.monotonic',return_value=25):
            self.assertEqual(self.tick(30,None,'missing')['status'],'FALLO_CARGA_CERO')

    def test_zero_tolerance_disables_grace(self):
        self.m.continuity['max_missing_s']=0
        self.assertEqual(self.tick(30,None,'missing')['status'],'FALLO_CARGA_CERO')

    def test_invalid_configuration_rejected(self):
        for v in [-1,math.nan,True]:
            with self.assertRaises(ValueError):
                validate_policy({'max_missing_s':v,'minimum_growth_kw_per_s':0.05})

    def test_watchdog_operates_while_meter_response_is_blocked(self):
        async def scenario():
            cfg=obtener_configuraciones_validacion()[0]
            e=EVSE(cfg['id'],None,cfg)
            e.transaccion_activa=1; e.potencia_asignada_kw=5
            e.watchdog_s=0.08; e.ultimo_perfil_monotonic=time.monotonic()
            waiting=asyncio.Event()
            async def blocked_call(_):
                waiting.set()
                await asyncio.Event().wait()
            e.call=blocked_call
            meter=asyncio.create_task(e.enviar_meter_values())
            watchdog=asyncio.create_task(e.vigilar_ordenes())
            try:
                await waiting.wait()
                await asyncio.sleep(0.15)
                self.assertFalse(meter.done())
                self.assertEqual(e.potencia_asignada_kw,0)
            finally:
                meter.cancel(); watchdog.cancel()
                await asyncio.gather(meter,watchdog,return_exceptions=True)
        asyncio.run(scenario())


if __name__=='__main__':unittest.main()
