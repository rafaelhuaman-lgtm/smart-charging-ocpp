"""Regresiones de seguridad y separacion temporal del controlador v2."""
import unittest
import time
from datos_control import iso
from reserva_adaptativa import ReservaAdaptativa
from control_adaptativo import Controlador
from backend_control import BackendDemo, BackendSteVe


class Reference:
    end = -1
    horizon = 40
    def expected(self, t):
        return 8.0
    def error_rise(self, t):
        return .5


CONFIG = [{'id': 'A', 'potencia_max_kw': 7}, {'id': 'B', 'potencia_max_kw': 3.6}]


class Tests(unittest.TestCase):
    def test_three_reserve_candidates_and_extra_once(self):
        class Historical(Reference):
            def error_rise(self,t):return 7
        cases=[(ReservaAdaptativa(Reference(),minimum_kw=3),8,3.5),
               (ReservaAdaptativa(Reference()),13,5.5),
               (ReservaAdaptativa(Historical()),8,7.5)]
        for reserve,new_base,expected in cases:
            with self.subTest(expected=expected):
                for t in range(0,100,10):reserve.update(t,8)
                s=reserve.update(100,new_base)
                self.assertAlmostEqual(s['reserve_kw'],expected)
                self.assertNotIn('anomaly_margin_kw',s)

    def make(self):
        backend = BackendDemo(CONFIG, lambda event: None)
        manager = Controlador(backend, ReservaAdaptativa(Reference()), capacity=20)
        return backend, manager

    def tick(self, backend, manager, t, base=8, quality='observada'):
        backend.advance(t)
        return manager.step(t, base, quality)

    def test_constant_bias_not_counted_as_consumption_twice(self):
        r = ReservaAdaptativa(Reference())
        for t in range(0, 2000, 10):
            state = r.update(t, 12)
        self.assertEqual(state['deviation_kw'], 4)
        self.assertEqual(state['recent_bias_kw'], 4)
        self.assertNotIn('anomaly_margin_kw', state)
        self.assertEqual(state['reserve_kw'], 1.5)

    def test_surprise_rise_increases_margin(self):
        r = ReservaAdaptativa(Reference())
        for t in range(0, 100, 10):
            before = r.update(t, 8)
        after = r.update(100, 13)
        self.assertEqual(after['recent_rise_kw'], 5)
        self.assertEqual(after['reserve_kw'], 5.5)
        self.assertGreater(after['reserve_kw'], before['reserve_kw'])

    def test_expected_future_rise_is_covered(self):
        class Rising(Reference):
            def expected(self, t):
                return 12 if t >= 100 else 8
        s = ReservaAdaptativa(Rising()).update(70, 8)
        self.assertEqual(s['expected_rise_kw'], 4)
        self.assertGreaterEqual(s['reserve_kw'], 4)

    def test_no_training_overlap(self):
        ref = Reference()
        ref.end = 100
        with self.assertRaisesRegex(ValueError, 'Fuga temporal'):
            ReservaAdaptativa(ref).update(100, 8)

    def test_recent_gap_resets_not_bridge_false_ramp(self):
        r = ReservaAdaptativa(Reference())
        r.update(0, 8)
        s = r.update(1000, 20)
        self.assertEqual(s['recent_rise_kw'], 0)
        self.assertEqual(s['recent_observed_s'], 0)

    def test_bad_base_zero_and_three_samples_recovery(self):
        b, m = self.make()
        for t in [0, 10, 20]:
            state = self.tick(b, m, t)
        self.assertGreater(sum(b.power.values()), 0)
        failed = self.tick(b, m, 30, None)
        self.assertEqual(failed['status'], 'FALLO_CARGA_CERO')
        self.assertIsNone(failed['measured_total_kw'])
        self.assertEqual(sum(b.power.values()), 0)
        for t in [40, 50]:
            self.assertEqual(self.tick(b, m, t)['status'], 'RECUPERANDO')
            self.assertEqual(sum(b.power.values()), 0)
        self.assertEqual(self.tick(b, m, 60)['status'], 'CONTROLADO')

    def test_stale_base_is_not_replaced_by_profile(self):
        b, m = self.make()
        state = self.tick(b, m, 0, 8, 'base_stale')
        self.assertEqual(state['budget_kw'], 0)
        self.assertIsNone(state['base_kw'])

    def test_communication_loss_unknown_then_local_watchdog(self):
        b, m = self.make()
        for t in [0, 10, 20]:
            self.tick(b, m, t)
        b.offline = True
        s = self.tick(b, m, 30)
        self.assertEqual(s['status'], 'FALLO_SIN_CONFIRMACION')
        self.assertFalse(s['zero_confirmed'])
        self.assertIsNone(s['measured_total_kw'])
        self.assertGreater(sum(b.power.values()), 0)
        self.tick(b, m, 60)
        self.assertEqual(sum(b.power.values()), 0)

    def test_base_over_capacity_cannot_be_hidden_by_zero_evs(self):
        b, m = self.make()
        for t in [0, 10, 20]:
            s = self.tick(b, m, t, 25)
        self.assertEqual(s['status'], 'BASE_SUPERA_CAPACIDAD')
        self.assertEqual(s['excess_kw'], 5)
        self.assertEqual(sum(b.power.values()), 0)

    def test_without_soc_all_allocators_still_work(self):
        for algorithm in ['fifo', 'uniforme', 'equidad']:
            b, m = self.make()
            m.algorithm = algorithm
            for t in [0, 10, 20, 30]:
                s = self.tick(b, m, t)
            self.assertEqual(s['status'], 'CONTROLADO')
            self.assertTrue(all(v['soc_percent'] is None for v in s['measurements'].values()))
            self.assertLessEqual(sum(s['targets_kw'].values()), s['budget_kw'] + 1e-8)

    def test_meter_reset_causes_safe_fault(self):
        b, m = self.make()
        for t in [0, 10, 20, 30]:
            self.tick(b, m, t)
        b.energy['A'] = -100
        s = self.tick(b, m, 40)
        self.assertTrue(s['status'].startswith('FALLO'))
        self.assertEqual(sum(b.power.values()), 0)

    def test_steve_rejects_old_power_and_does_not_invent_soc(self):
        class Adapter:
            age = 0
            def readings(self, transaction):
                return [dict(measurand='Power.Active.Import', unit='W', value='1500',
                             valueTimestamp=iso(time.time()-self.age))]
        b = BackendSteVe(CONFIG, lambda event: None)
        b.adapter = Adapter()
        tx = {'A': dict(transaction_pk='1', id_tag='SIM', start_timestamp=iso(time.time()))}
        row = b.read(tx)['A']
        self.assertEqual(row['power_kw'], 1.5)
        self.assertIsNone(row['soc_percent'])
        self.assertIsNone(row['meter_kwh'])
        b.adapter.age = 20
        with self.assertRaisesRegex(RuntimeError, 'vencida'):
            b.read(tx)

    def test_unknown_session_blocks_claim_of_confirmed_zero(self):
        class Adapter:
            def transactions(self):
                return [dict(charge_box_id='UNKNOWN')]
            def set_limit(self, *args):
                return {'status': 'Accepted'}
        b = BackendSteVe(CONFIG, lambda event: None)
        b.adapter = Adapter()
        b.cached = {'A': {'transaction_pk':'1'}}
        with self.assertRaisesRegex(RuntimeError, 'fuera de configuracion'):
            b.snapshot()
        b.read = lambda _: {'A': dict(timestamp_utc=iso(time.time()), power_kw=0)}
        self.assertFalse(b.zero()['confirmed'])

    def test_equity_requires_energy_but_uniform_does_not(self):
        for algorithm in ['uniforme', 'equidad']:
            b, m = self.make()
            original = b.snapshot
            def without_energy():
                return {k: dict(v, meter_kwh=None) for k, v in original().items()}
            b.snapshot = without_energy
            m.algorithm = algorithm
            for t in [0, 10, 20]:
                s = self.tick(b, m, t)
            self.assertEqual(s['status'], 'CONTROLADO' if algorithm=='uniforme' else 'FALLO_CARGA_CERO')


if __name__ == '__main__':
    unittest.main()
