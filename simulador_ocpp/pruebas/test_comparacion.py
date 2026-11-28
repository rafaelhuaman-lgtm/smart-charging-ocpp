"""Contratos comunes de los metodos base ante escasez y limites compartidos."""
import random
import unittest
from smc_core import allocate
from topologia import validate_targets


class Tests(unittest.TestCase):
    def test_exact_sum_of_minima_not_rejected_by_float_roundoff(self):
        cfg = {str(i): dict(potencia_min_kw=1.4, potencia_max_kw=7) for i in range(4)}
        out = allocate({b:1.4 for b in cfg}, 5.6, configs=cfg)
        self.assertEqual(list(out.values()), [1.4]*4)

    def test_minima_budget_and_shared_constraints(self):
        rng = random.Random(42)
        configs = {b: dict(potencia_min_kw=m, potencia_max_kw=7,
                          equipment_id='E', equipment_max_kw=10,
                          max_active_connectors=2)
                   for b, m in [('a', 1.4), ('b', 2.8), ('c', 1.4)]}
        for method in ('fifo', 'uniforme', 'equidad'):
            for _ in range(500):
                caps = {b: rng.uniform(0, 7) for b in configs}
                budget = rng.uniform(0, 20)
                out = allocate(caps, budget, method, configs=configs)
                validate_targets(configs, out)
                self.assertLessEqual(sum(out.values()), budget + 1e-8)
                for b, p in out.items():
                    self.assertLessEqual(p, caps[b] + 1e-8)
                    self.assertTrue(p == 0 or p >= configs[b]['potencia_min_kw'])

    def test_fifo_reserves_feasible_minima_before_surplus(self):
        cfg = {b: dict(potencia_min_kw=1.4, potencia_max_kw=7) for b in ('a', 'b')}
        self.assertEqual(allocate({'a': 7, 'b': 7}, 5, 'fifo', configs=cfg),
                         {'a': 3.6, 'b': 1.4})
