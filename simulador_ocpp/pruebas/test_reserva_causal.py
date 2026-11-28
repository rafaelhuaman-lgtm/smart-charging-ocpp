import unittest
from reserva_adaptativa import ReservaAdaptativa


class Reference:
    end = -1
    horizon = 40
    interval_s = 10
    def expected(self, t): return 8
    def error_rise(self, t): return .5


class Tests(unittest.TestCase):
    def test_future_observed_data_cannot_change_prefix(self):
        def replay(values):
            r = ReservaAdaptativa(Reference())
            return [r.update(i*10, p) for i, p in enumerate(values)]
        prefix = [8, 9, 8, 10, 9, 8]
        self.assertEqual(replay(prefix + [100, 1])[:6], replay(prefix + [8, 8])[:6])

    def test_horizon_uses_initial_value_not_window_minimum(self):
        r = ReservaAdaptativa(Reference())
        for t, p in enumerate([10, 5, 6, 8]):
            s = r.update(t*10, p)
        self.assertEqual(s['recent_rise_kw'], 0)
        s = r.update(40, 9)
        self.assertEqual(s['recent_rise_kw'], 0)
        s = r.update(50, 9)
        self.assertEqual(s['recent_rise_kw'], 4)

    def test_old_rise_expires(self):
        r = ReservaAdaptativa(Reference(), recent_s=60)
        for t, p in enumerate([8, 8, 8, 8, 13]):
            s = r.update(t*10, p)
        self.assertEqual(s['recent_rise_kw'], 5)
        for t in range(50, 150, 10): s = r.update(t, 13)
        self.assertEqual(s['recent_rise_kw'], 0)
