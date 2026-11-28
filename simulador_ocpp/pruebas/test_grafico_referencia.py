import unittest
from grafico_referencia import payload

class Tests(unittest.TestCase):
    def model(self):
        return dict(profile=[1.,None,3.],first_timestamp=0,last_timestamp=2690,
            profile_interval_s=900,timezone='UTC',source_sha256='test')
    def test_missing_blocks_are_not_zero_and_values_are_unchanged(self):
        m=self.model();d=payload(m)
        self.assertEqual(d['values'],[1.,None,3.])
        self.assertEqual(d['mean'],2.)
        self.assertEqual(d['missing'],1)
        self.assertEqual(d['interval'],900)
    def test_invalid_profile_is_rejected(self):
        for values in [[None],[float('nan')],[-1]]:
            m=self.model();m['profile']=values
            with self.assertRaises(ValueError):payload(m)
