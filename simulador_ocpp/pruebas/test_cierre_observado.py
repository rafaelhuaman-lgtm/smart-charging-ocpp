import time
import unittest
from unittest.mock import Mock
from backend_control import BackendSteVe
from datos_control import iso


class ClosedSession(unittest.TestCase):
    def setup_backend(self, actor='station'):
        cfg = {'id':'A','equipment_id':'A','potencia_max_kw':7,'equipment_max_kw':7,
               'max_active_connectors':1}
        log = []
        backend = BackendSteVe([cfg],log.append)
        backend.cached = {'A':dict(transaction_pk='12',charge_box_id='A',evse_id='1',
                                  start_timestamp=iso(time.time()-60),start_value='100')}
        backend.adapter = Mock()
        backend.adapter.transactions.return_value = []
        ended = dict(id=12,chargeBoxId='A',connectorId=1,stopTimestamp=iso(time.time()-1),
                     stopValue='200',stopEventActor=actor)
        backend.adapter.transaction_details.return_value = dict(transaction=ended)
        return backend, ended, log

    def test_station_stop_releases_power(self):
        b,ended,log = self.setup_backend()
        self.assertEqual(b.snapshot(),{})
        self.assertEqual(b.held_power(),0)
        self.assertEqual(log[0]['event'],'sesion_finalizada_ocpp')
        self.assertFalse(b.missing_sessions)

    def test_manual_stop_keeps_unknown_power(self):
        b,ended,log = self.setup_backend('manual')
        b.snapshot()
        self.assertEqual(b.held_power(),7)
        self.assertIn('A',b.isolation.faults)

    def test_late_ocpp_stop_recovers_without_new_transaction(self):
        b,ended,log = self.setup_backend()
        b.adapter.transaction_details.side_effect = ConnectionError('consulta fallida')
        b.snapshot()
        self.assertEqual(b.held_power(),7)
        b.adapter.transaction_details.side_effect = None
        b.snapshot()
        self.assertEqual(b.held_power(),0)
        self.assertFalse(b.isolation.faults)

    def test_invalid_or_other_session_cannot_release(self):
        for field,value in [('id',13),('chargeBoxId','B'),('connectorId',2),
                            ('stopValue','nan'),('stopValue','99'),('stopTimestamp',None)]:
            with self.subTest(field=field,value=value):
                b,ended,log = self.setup_backend()
                ended[field]=value
                b.snapshot()
                self.assertEqual(b.held_power(),7)

    def test_confirmed_end_clears_old_permission_evidence(self):
        b,ended,log = self.setup_backend()
        b.pending={'A':{}}
        b.verified={'A':('12',7)}
        b.permissions={'A':{}}
        b.snapshot()
        self.assertFalse(b.pending or b.verified or b.permissions)
