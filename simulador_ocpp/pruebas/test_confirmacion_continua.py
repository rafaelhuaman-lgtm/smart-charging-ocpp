import unittest
from unittest.mock import Mock
from confirmacion_continua import BackendSteVeContinuo
from datos_control import iso


class EvidenciaTest(unittest.TestCase):
    def setUp(self):
        self.b = BackendSteVeContinuo([dict(id=k, potencia_max_kw=7, potencia_min_kw=1) for k in 'AB'], lambda e: None)
        self.b.cached = {k:dict(transaction_pk=str(i), charge_box_id=k, evse_id='1') for i,k in enumerate('AB',1)}
        self.b.limit_bounds = {'A':('1',7), 'B':('2',2)}
        self.b.adapter = Mock()
        self.b.adapter.set_limit.return_value = {'status':'Accepted'}

    def test_reduction_pending_across_cycles_blocks_only_increase(self):
        self.b.apply({'A':3,'B':6},{})
        self.assertEqual(self.b.actual_sent_targets,{'A':3})
        start = self.b.pending['A']['sent']
        self.b.apply({'A':3,'B':6},{})
        self.assertFalse(self.b.actual_sent_targets)
        self.assertEqual(self.b.limit_bounds['A'],('1',7))
        # Simular muestras con fechas conocidas, sin esperar tiempo de pared.
        from unittest.mock import patch
        def power(dt, val):
            return dict(measurand='Power.Active.Import',valueTimestamp=iso(start+dt),value=str(val),unit='kW')
        with patch('confirmacion_continua.time.time',return_value=start+12):
            rows = [power(-1,0),power(1,3),power(2,3),power(3,4),power(4,3),power(5,3),power(5,3)]
            self.b.observe_readings('A',self.b.cached['A'],rows)
            self.b.observe_readings('A',self.b.cached['A'],rows)
            self.assertEqual(self.b.pending['A']['count'],2)
            self.b.observe_readings('A',self.b.cached['A'],[power(6,3),power(7,3),power(8,4)])
            self.assertEqual(self.b.pending['A']['count'],0)
            self.b.observe_readings('A',self.b.cached['A'],[power(8+i/2,2.5) for i in range(1,5)])
            self.assertEqual(self.b.verified['A'],('1',3))
            self.b.apply({'B':6},{})
            self.assertEqual(self.b.actual_sent_targets,{'B':6})

    def test_stricter_order_supersedes_pending_order(self):
        self.b.apply({'A':4},{})
        self.b.apply({'A':2},{})
        self.assertEqual(self.b.actual_sent_targets,{'A':2})
        self.assertEqual(self.b.pending['A']['count'],0)
        self.assertEqual(self.b.limit_bounds['A'],('1',7))
