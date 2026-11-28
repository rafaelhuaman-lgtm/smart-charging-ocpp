import unittest
from demanda_ev import DemandTracker, load_demand_policy
from datos_control import iso
from asignacion_inteligente import allocate_intelligent, load_policy


class IncreaseHoldTests(unittest.TestCase):
    def setUp(self):
        self.tracker = DemandTracker()
        self.config = {'A': dict(id='A', potencia_max_kw=7, potencia_min_kw=1)}

    def observe(self, t, power=1.8, verified=True, valid=True, tx='1'):
        row = dict(timestamp_utc=iso(t), power_kw=power, transaction_id=tx,
                   permission_valid=valid, limit_evidence_ready=verified)
        self.row = {'A': row}
        return self.tracker.observe(self.config, self.row)

    def begin(self):
        self.observe(0)
        self.tracker.confirmed({'A': 2.5}, self.row)
        self.observe(30)

    def test_two_readings_hold_then_learning_releases(self):
        self.begin()
        self.assertEqual(self.observe(30)[0]['A'], 7)  # duplicate is not a sample
        caps, detail = self.observe(40)
        self.assertEqual(caps['A'], 2.5)
        self.assertEqual(detail['A']['learned_acceptance_cap_kw'], 7)
        self.assertEqual(detail['A']['increase_hold_remaining_s'], 30)
        caps, detail = self.observe(50)
        self.assertAlmostEqual(caps['A'], 1.9)
        self.assertFalse(detail['A']['increase_hold_active'])

    def test_consumption_recovers_without_artificial_cap(self):
        self.begin()
        self.observe(40)
        caps, detail = self.observe(50, 2.45)
        self.assertEqual(caps['A'], 7)
        self.assertFalse(detail['A']['increase_hold_active'])

    def test_timeout_is_not_extended_while_confirmation_pending(self):
        self.begin()
        self.observe(40)
        for t in [50, 60]:
            self.assertEqual(self.observe(t, verified=False)[0]['A'], 2.5)
        for t in [70, 80, 90]:
            self.assertEqual(self.observe(t, verified=False)[0]['A'], 7)

    def test_invalid_permission_or_new_session_cannot_keep_hold(self):
        for kwargs in [dict(valid=False), dict(tx='2')]:
            self.setUp()
            self.begin()
            self.observe(40)
            self.assertFalse(self.observe(50, **kwargs)[1]['A']['increase_hold_active'])

    def test_reduction_invalidates_low_observations(self):
        self.begin()
        self.observe(40)
        self.tracker.confirmed({'A': 1}, self.row)
        self.assertFalse(self.observe(50, 1)[1]['A']['increase_hold_active'])

    def test_explicit_probe_is_not_clamped_by_hold(self):
        self.begin()
        self.observe(40)
        state = self.tracker.sessions['A']
        state['probe'] = dict(target=2.8, requested=40, observed_since=None, samples=0, good=0)
        self.assertEqual(self.tracker.increase_hold(state, self.row['A'], 40, 1.8), (None, 0))

    def test_allocation_redistributes_without_blocking_budget_reduction(self):
        self.begin()
        caps, _ = self.observe(40)
        configs = {key: dict(id=key, potencia_min_kw=1, potencia_max_kw=7,
                            potencia_disponible_kw=caps['A'] if key=='A' else 7)
                   for key in ['A', 'B']}
        measured = {key: dict(id_tag=key, session_energy_kwh=0, run_energy_kwh=0,
                              session_age_s=100 if key=='A' else 50)
                    for key in configs}
        users = {key: dict(name=key, priority=.5, required_energy_kwh=5) for key in configs}
        targets, _ = allocate_intelligent(configs, measured, 6, load_policy(), users)
        self.assertAlmostEqual(targets['A'], 2.5)
        self.assertAlmostEqual(targets['B'], 3.5)
        targets, _ = allocate_intelligent(configs, measured, 2, load_policy(), users)
        self.assertEqual(targets, {'A': 1, 'B': 1})
