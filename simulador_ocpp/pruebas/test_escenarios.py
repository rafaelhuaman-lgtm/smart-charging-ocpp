import unittest
from escenarios import DEFAULT, synthetic_samples
from referencia import ReferenciaHistorica
from reserva_adaptativa import ReservaAdaptativa
from control_adaptativo import Controlador
from backend_control import BackendDemo


class Tests(unittest.TestCase):
    def test_seed_reproduces_and_other_seed_changes(self):
        data=[5.]*1000
        a=list(synthetic_samples(data,DEFAULT))
        self.assertEqual(a,list(synthetic_samples(data,DEFAULT)))
        self.assertNotEqual(a,list(synthetic_samples(data,DEFAULT|{'seed':43})))

    def test_missing_measurement_is_not_filled(self):
        values=list(synthetic_samples([5.,float('nan'),6.],DEFAULT|{'delay_s':0}))
        self.assertIsNone(values[1][0])

    def test_identity_scenario_and_persistent_delay(self):
        cfg=DEFAULT|dict(scale=1,relative_std=0,delay_s=10,daily_event_probability=0)
        values=list(synthetic_samples([1.,2.,3.,4.],cfg))
        self.assertEqual([v[0] for v in values],[1.,1.,2.,3.])

    def reference(self):
        return ReferenciaHistorica(dict(first_timestamp=0,last_timestamp=1790,
            horizon_s=40,profile=[5.,15.],error_rise={},global_error_rise=.5),10000)

    def test_period_alignment_and_different_season_position(self):
        r=self.reference()
        self.assertEqual(r.expected(10000),5)
        self.assertEqual(r.expected(10900),15)
        self.assertEqual(r.expected(10450),10)

    def test_future_current_values_do_not_change_previous_decisions(self):
        def run(values):
            r=ReservaAdaptativa(self.reference())
            return [r.update(10000+i*10,p)['reserve_kw'] for i,p in enumerate(values)]
        a=run([5.]*100)
        b=run([5.]*50+[25.]*50)
        self.assertEqual(a[:50],b[:50])
        self.assertNotEqual(a[50],b[50])

    def test_missing_reference_goes_to_safe_fault(self):
        r=self.reference();r.model['profile'][0]=None
        b=BackendDemo([{'id':'A','potencia_max_kw':7}],lambda _:None)
        b.advance(10000)
        s=Controlador(b,ReservaAdaptativa(r)).step(10000,5,'synthetic')
        self.assertEqual(s['status'],'FALLO_CARGA_CERO')
        self.assertIsNone(s['measured_total_kw'])


if __name__=='__main__': unittest.main()
