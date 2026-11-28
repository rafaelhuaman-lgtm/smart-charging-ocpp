import unittest
from unittest.mock import Mock
from continuidad_ensayo import close_transactions,stop_after_faults
from test_supervision_reserva import SupervisionTests

class Recovery(SupervisionTests):
    def test_transient_recovers_after_three_fresh_samples(self):
        self.normal();self.a.transient_error='pausa'
        with self.assertRaises(TimeoutError):self.a.snapshot()
        self.assertTrue(self.feed(330)['force_zero'])
        self.assertTrue(self.feed(340)['force_zero'])
        s=self.feed(350);self.assertFalse(s['force_zero']);self.assertEqual(s['stabilization_extra_kw'],2)
    def test_permanent_error_not_cleared(self):
        self.normal();self.a.fail('invalid configuration')
        with self.assertRaises(RuntimeError):self.feed(330)
        self.assertIsNotNone(self.a.error)

class Closure(unittest.TestCase):
    def test_late_stop_reconciled_no_resend(self):
        tx=dict(transaction_pk='1',charge_box_id='EVSE_01');api=Mock();web=Mock()
        api.transactions.side_effect=[[tx],[tx],[]];web.stop.side_effect=TimeoutError('late')
        out=close_transactions(web,api,{'1'},sleep=lambda _:None)
        self.assertTrue(out['sessions_ended']);self.assertFalse(out['session_close_errors']);self.assertTrue(out['session_close_warnings']);web.stop.assert_called_once()
    def test_still_active_not_success(self):
        api=Mock();api.transactions.return_value=[dict(transaction_pk='1',charge_box_id='EVSE_01')]
        self.assertFalse(close_transactions(Mock(),api,{'1'},timeout=0)['sessions_ended'])
    def test_query_error_not_success(self):
        api=Mock();api.transactions.side_effect=ConnectionError('offline')
        self.assertFalse(close_transactions(Mock(),api,{'1'},timeout=0)['sessions_ended'])
    def test_only_continuous_survives_fault_counter(self):
        self.assertFalse(stop_after_faults(None,100));self.assertTrue(stop_after_faults(60,3))
