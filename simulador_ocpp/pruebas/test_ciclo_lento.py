"""Demora no implica cero: seguridad actual y aislamiento siguen vigentes."""
import time
import unittest
from types import SimpleNamespace
from backend_control import BackendSteVe, BackendDemo
from control_adaptativo import Controlador
from datos_control import iso
from reserva_adaptativa import ReservaAdaptativa
from test_supervision_reserva import Ref


class SlowCycleTests(unittest.TestCase):
    def manager(self, **changes):
        manager = Controlador(BackendDemo([dict(id='A',potencia_max_kw=7)],lambda e:None),
                              ReservaAdaptativa(Ref()), capacity=30)
        snapshot = dict(force_zero=False, latest_input=None, forbid_increase=False,
                        base_kw=8, reserve_kw=3)
        snapshot.update(changes)
        manager.analysis = SimpleNamespace(snapshot=lambda:snapshot)
        return manager

    def test_slow_safe_budget_keeps_load(self):
        m = self.manager()
        m.check_analysis(18,time.monotonic()-25,20)
        self.assertTrue(m.slow_cycle)

    def test_slow_unsafe_budget_still_rejected(self):
        m = self.manager(base_kw=11)
        with self.assertRaisesRegex(RuntimeError,'invalida'):
            m.check_analysis(18,time.monotonic()-25,20)

    def test_missing_meter_still_requires_suspension(self):
        m = self.manager(force_zero=True,analysis_state='SIN_DATOS_FIABLES')
        with self.assertRaisesRegex(TimeoutError,'exige cero'):
            m.check_analysis(0,time.monotonic()-25,20)

    def backend(self):
        b = BackendSteVe([dict(id=x,potencia_max_kw=7) for x in 'AB'],lambda e:None,confirmation_s=.001)
        b.cached={x:dict(transaction_pk=x,charge_box_id=x,evse_id='1') for x in 'AB'}
        b.limit_bounds={'A':('A',7),'B':('B',3)}
        sent=[]
        class Adapter:
            def set_limit(self,box,tx,p):
                sent.append((box,p));return dict(status='Accepted')
        b.adapter=Adapter()
        b.read=lambda txs:{x:dict(power_kw=3 if x=='A' else 3,timestamp_utc=iso(time.time())) for x in txs}
        return b,sent

    def test_slow_cycle_finishes_reduction_defers_increase(self):
        b,sent=self.backend()
        b.increases_allowed=lambda:False
        b.apply({'A':3.7,'B':6.3},{'A':dict(power_kw=7),'B':dict(power_kw=3)})
        self.assertEqual(sent,[('A',3.7)])
        self.assertEqual(b.applied_targets,{'A':3.7,'B':3})
        self.assertEqual(b.actual_sent_targets,{'A':3.7})
        self.assertEqual(b.deferred_increases,{'B':6.3})
        self.assertFalse(b.isolation.faults)

    def test_slow_refresh_allowed(self):
        b,sent=self.backend()
        b.increases_allowed=lambda:False
        b.read=lambda txs:{x:dict(power_kw=0,timestamp_utc=iso(time.time())) for x in txs}
        b.apply({'A':7,'B':3},{})
        self.assertEqual(sent,[('A',7),('B',3)])

    def test_failed_reduction_keeps_connector_isolation(self):
        b,sent=self.backend()
        b.increases_allowed=lambda:False
        b.read=lambda txs:{x:dict(power_kw=7,timestamp_utc=iso(time.time())) for x in txs}
        with self.assertRaises(TimeoutError):
            b.apply({'A':3.7,'B':6.3},{})
        self.assertEqual(set(b.isolation.faults),{'A'})
        self.assertEqual(sent,[('A',3.7)])
