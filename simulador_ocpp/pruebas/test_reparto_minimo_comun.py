"""Regresion de la politica de minimos por llegada y excedente ponderado."""
import unittest
from asignacion_inteligente import allocate_intelligent, load_policy
from infraestructura import obtener_infraestructura
from demanda_ev import DemandTracker
from datos_control import iso


class MinimoComunTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {b: dict(potencia_min_kw=1, potencia_max_kw=cap,
                           potencia_disponible_kw=cap)
                    for b, cap in zip('ABCD', [7, 3.7, 7, 3.6])}
        self.rows = {b: dict(id_tag=b, session_energy_kwh=0,
                            session_age_s=400-i*100)
                     for i, b in enumerate('ABCD')}
        self.users = {b: dict(name=b, priority=.5, required_energy_kwh=5) for b in 'ABCD'}
        self.policy = load_policy()

    def run_allocation(self, budget=20):
        return allocate_intelligent(self.cfg, self.rows, budget, self.policy, self.users)

    def test_fifo_reserves_all_minima_and_respects_learned_caps(self):
        out, _ = self.run_allocation()
        self.assertEqual(out, dict(A=7, B=3.7, C=7, D=2.3))

    def test_completed_oldest_keeps_minimum_and_pending_get_excess(self):
        self.rows['A']['session_energy_kwh'] = 5
        out, _ = self.run_allocation(10)
        self.assertEqual(out, dict(A=1, B=3.7, C=4.3, D=1))

    def test_scarcity_admits_by_arrival_even_if_completed(self):
        self.rows['A']['session_energy_kwh'] = 5
        out, _ = self.run_allocation(2.5)
        self.assertEqual(out, dict(A=1, B=1.5, C=0, D=0))
        self.assertEqual(sum(self.run_allocation(.9)[0].values()), 0)

    def test_equal_scores_redistribute_saturated_caps(self):
        for row in self.rows.values():
            row.update(session_energy_kwh=5, session_age_s=3600)
        out, _ = self.run_allocation()
        self.assertEqual(out, dict(A=6.35, B=3.7, C=6.35, D=3.6))

    def test_age_keeps_increasing_after_hour_and_less_energy_favored(self):
        for b, row in self.rows.items():
            row.update(session_energy_kwh=5, session_age_s=3600)
            self.cfg[b]['potencia_disponible_kw'] = self.cfg[b]['potencia_max_kw'] = 11
        self.rows['A']['session_age_s'] = 7200
        out, details = self.run_allocation()
        self.assertGreater(out['A'], out['B'])
        self.assertAlmostEqual(details['sessions']['A']['components']['age'], 2/3)
        self.rows['B']['session_energy_kwh'] = 8
        out, _ = self.run_allocation()
        self.assertGreater(out['A'], out['B'])

    def test_zero_learned_cap_does_not_receive_minimum(self):
        self.cfg['A']['potencia_disponible_kw'] = 0
        out, _ = self.run_allocation()
        self.assertEqual(out['A'], 0)
        self.assertEqual(out['B'], 3.7)
        self.assertAlmostEqual(sum(out.values()), 14.3)

    def test_bank_minima_are_one_kw(self):
        self.assertTrue(all(c['potencia_min_kw'] == 1 for c in obtener_infraestructura()))

    def test_own_zero_and_minimum_consumption_do_not_create_false_zero_caps(self):
        tracker = DemandTracker()
        for t in range(0, 121, 10):
            rows = {b: dict(transaction_id=b, timestamp_utc=iso(t),
                            power_kw=0 if b == 'A' else 1)
                    for b in 'AB'}
            caps, _ = tracker.observe(self.cfg, rows)
            tracker.confirmed({'A': 0, 'B': 1}, rows)
        self.assertEqual(caps, {'A': 7, 'B': 3.7})

    def test_invalid_permission_never_learns_zero(self):
        tracker = DemandTracker()
        for t in range(0, 121, 10):
            rows = {'A': dict(transaction_id='A', timestamp_utc=iso(t), power_kw=0,
                              permission_valid=False, limit_evidence_ready=False)}
            caps, _ = tracker.observe(self.cfg, rows)
            tracker.confirmed({'A': 7}, rows)
        self.assertEqual(caps['A'], 7)

    def test_zero_recovery_probe_respects_one_kw_and_is_serialized(self):
        tracker = DemandTracker()
        saw_probe = False
        for t in range(0, 601, 10):
            rows = {b: dict(transaction_id=b, timestamp_utc=iso(t), power_kw=0)
                    for b in 'ABCD'}
            caps, details = tracker.observe(self.cfg, rows)
            active = [b for b, d in details.items() if d['probe_active']]
            self.assertLessEqual(len(active), 1)
            if active:
                saw_probe = True
                self.assertEqual(details[active[0]]['probe_target_kw'], 1)
            tracker.confirmed(caps, rows)
        self.assertTrue(saw_probe)


if __name__ == '__main__':
    unittest.main()
