"""Contrato v2: reloj, recuperacion, caidas y envio selectivo con restricciones."""
import math
import threading
import time
import unittest
from supervision_reserva import SupervisionReserva, EnvioSelectivo, DEFAULT_POLICY, validate_supervision_policy
from reserva_adaptativa import ReservaAdaptativa
from control_adaptativo import Controlador
from backend_control import BackendDemo
from recepcion_medidor import ReplayMedidor


class Ref:
    end = -1
    interval_s = 10
    horizon = 40
    def expected(self, t): return 10.0
    def error_rise(self, t): return 0.5


class SupervisionTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.q = dict(DEFAULT_POLICY)
        self.a = SupervisionReserva(ReservaAdaptativa(Ref()), self.q, lambda:self.now)

    def feed(self, t, p=10, quality='observada', stamp=None):
        self.now = t
        self.a.ingest(dict(t=t, p=p, quality=quality, received_monotonic=t if stamp is None else stamp))
        return self.a.snapshot()

    def normal(self):
        for t in range(0, 330, 10): self.feed(t)

    def test_startup_three_then_margin_300s(self):
        self.assertTrue(self.feed(0)['force_zero'])
        self.assertTrue(self.feed(10)['force_zero'])
        s=self.feed(20)
        self.assertFalse(s['force_zero'])
        self.assertEqual(s['stabilization_extra_kw'],2)
        for t in range(30,320,10): self.feed(t)
        self.assertEqual(self.feed(320)['stabilization_extra_kw'],0)

    def test_isolated_gap_keeps_half_until_three(self):
        self.normal()
        s=self.feed(330,None,'missing')
        self.assertEqual(s['missing_extra_kw'],.5)
        self.assertFalse(s['force_zero'])
        for t in (340,350):
            s=self.feed(t)
            self.assertTrue(s['forbid_increase'])
            self.assertEqual(s['missing_extra_kw'],.5)
        s=self.feed(360)
        self.assertEqual(s['missing_extra_kw'],0)
        self.assertEqual(s['stabilization_extra_kw'],0)

    def test_long_gap_zero_at_sixty_and_recovers(self):
        self.normal()
        for t in range(330,380,10):
            s=self.feed(t,None,'missing')
            self.assertFalse(s['force_zero'])
        self.assertTrue(self.feed(380,None,'missing')['force_zero'])
        self.assertTrue(self.feed(390)['force_zero'])
        self.assertTrue(self.feed(400)['force_zero'])
        s=self.feed(410)
        self.assertFalse(s['force_zero'])
        self.assertEqual(s['stabilization_extra_kw'],2)
        self.assertEqual(s['missing_extra_kw'],0)

    def test_bad_between_three_restarts_counter(self):
        self.feed(0);self.feed(10,None,'missing');self.feed(20)
        self.assertTrue(self.feed(30,None,'missing')['force_zero'])
        self.assertEqual(self.feed(40)['recovery_valid_samples'],1)
        self.assertTrue(self.feed(50)['force_zero'])
        self.assertFalse(self.feed(60)['force_zero'])

    def test_bad_during_stabilization_goes_zero(self):
        self.feed(0);self.feed(10);self.feed(20)
        self.assertTrue(self.feed(30,None,'missing')['force_zero'])

    def test_silence_without_messages(self):
        self.normal();self.now=381
        self.assertTrue(self.a.snapshot()['force_zero'])

    def test_interleaved_good_cannot_extend_continuity_forever(self):
        self.normal()
        for t in (330,350,370):
            self.feed(t,None,'missing');self.feed(t+10)
        self.assertTrue(self.a.snapshot()['force_zero'])

    def test_invalid_numeric_is_gap_not_learning(self):
        self.normal();n=len(self.a.reserve.samples)
        s=self.feed(330,math.nan)
        self.assertEqual(len(self.a.reserve.samples),n)
        self.assertTrue(s['forbid_increase'])

    def test_repeated_timestamp_errors(self):
        self.feed(0)
        with self.assertRaisesRegex(ValueError,'repetida'):self.feed(0)

    def test_burst_old_samples_not_three_current_readings(self):
        self.now=100
        for t in (0,10,20):self.a.ingest(dict(t=t,p=10,quality='observada',received_monotonic=t))
        self.assertTrue(self.a.snapshot()['force_zero'])

    def test_drop_three_additional_readings_and_rise_immediate(self):
        for t in (0,10,20):self.feed(t,18)
        self.assertEqual(self.feed(30,6)['drop_hold_kw'],12)
        self.assertGreater(self.feed(40,6)['drop_hold_kw'],0)
        self.assertGreater(self.feed(50,6)['drop_hold_kw'],0)
        self.assertEqual(self.feed(60,6)['drop_hold_kw'],0)
        s=self.feed(70,25)
        self.assertEqual(s['base_kw'],25)
        self.assertEqual(s['drop_hold_kw'],0)

    def test_snapshot_is_copy_and_intermediates_feed_memory(self):
        self.feed(0);self.feed(10,15);s=self.feed(20)
        s['sample']['p']=999
        self.assertEqual(self.a.snapshot()['sample']['p'],10)
        self.assertEqual(len(self.a.reserve.samples),3)
        self.assertEqual(self.a.reserve.samples[1][1],15)

    def test_policy_validation(self):
        for key,value in [('recovery_samples',0),('missing_step_s',0),('stabilization_kw',math.nan),('drop_relative',2)]:
            with self.assertRaises(ValueError):validate_supervision_policy(self.q|{key:value})

    def test_analysis_independent_of_consumer(self):
        class Fast(Ref): interval_s=.02;horizon=.04
        # No se consulta el consumidor hasta que el productor termina.
        class SimpleReserve:
            interval_s=.02
            def __init__(self):self.count=0
            def update(self,t,p):self.count+=1;return dict(base_kw=p,reserve_kw=1)
            def reset_recent(self):pass
        r=SimpleReserve();a=SupervisionReserva(r,self.q)
        receiver=ReplayMedidor([dict(t=i*.02,p=10,quality='observada') for i in range(6)],analysis=a).start()
        receiver.thread.join(2)
        self.assertFalse(receiver.thread.is_alive())
        self.assertEqual(r.count,6)
        self.assertEqual(len(receiver.take(0)[0]),6)
        receiver.close()

    def test_timer_independent_silence(self):
        a=SupervisionReserva(ReservaAdaptativa(Ref()),self.q|{'freshness_s':.02,'max_missing_s':.05,'supervisor_tick_s':.005})
        a.ingest(dict(t=0,p=10,quality='observada'))
        a.start()
        try:
            time.sleep(.08)
            self.assertEqual(a.status,'SIN_DATOS_FIABLES')
        finally:a.close()


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.q=DEFAULT_POLICY|{'increase_stable_s':0}
        self.d=EnvioSelectivo(self.q)
        self.configs={b:dict(potencia_max_kw=7) for b in ('A','B')}
        self.m={b:dict(transaction_id=b,power_kw=4) for b in self.configs}
        self.d.commit({'A':4,'B':4},self.m,0)

    def select(self,desired,t=10,budget=14):
        return self.d.select(desired,self.m,self.configs,budget,t)

    def test_unchanged_sends_nothing_and_refreshes(self):
        self.assertEqual(self.select({'A':4,'B':4})[1],{})
        self.assertEqual(len(self.select({'A':4,'B':4},20)[1]),2)

    def test_tiny_reduction_never_suppressed(self):
        actual,send,_=self.select({'A':3.99,'B':4},budget=7.99)
        self.assertEqual(send['A'],3.99)
        self.assertLessEqual(sum(actual.values()),7.99)

    def test_small_increase_keeps_actual_not_desired(self):
        actual,send,_=self.select({'A':4.1,'B':4})
        self.assertEqual(actual['A'],4)
        self.assertNotIn('A',send)

    def test_new_transaction_forces_send(self):
        self.m['A']['transaction_id']='NEW'
        self.assertIn('A',self.select({'A':4,'B':4})[1])

    def test_increase_stability(self):
        self.d.policy=DEFAULT_POLICY
        self.assertNotIn('A',self.select({'A':5,'B':4},10)[1])
        self.assertIn('A',self.select({'A':5,'B':4},20)[1])

    def test_confirmed_not_committed_on_select(self):
        self.select({'A':3,'B':5})
        self.assertEqual(self.d.confirmed['A']['kw'],4)

    def test_shared_slot_switch_not_preserve_old_positive(self):
        for c in self.configs.values():c.update(equipment_id='X',equipment_max_kw=7,max_active_connectors=1)
        self.d.commit({'A':7,'B':0},self.m,0)
        actual,send,_=self.select({'A':0,'B':7},budget=7)
        self.assertEqual(actual['A'],0)
        self.assertEqual(sum(v>0 for v in actual.values()),1)


class ControllerV2Tests(unittest.TestCase):
    def test_full_cycle_start_gap_recovery_and_suppression(self):
        configs=[dict(id='A',potencia_max_kw=7),dict(id='B',potencia_max_kw=7)]
        b=BackendDemo(configs,lambda e:None)
        m=Controlador(b,ReservaAdaptativa(Ref()),capacity=30,supervision_policy=DEFAULT_POLICY)
        states=[]
        for t in range(0,430,10):
            p=None if 330<=t<=380 else 10
            b.advance(t)
            s=m.step(t,p,'missing' if p is None else 'observada')
            states.append(s)
        self.assertEqual(states[0]['budget_kw'],0)
        self.assertGreater(states[2]['assigned_total_kw'],0)
        self.assertTrue(any(s.get('dispatch_skipped') for s in states))
        self.assertEqual(states[38]['budget_kw'],0)
        self.assertEqual(states[39]['budget_kw'],0)
        self.assertEqual(states[40]['budget_kw'],0)
        self.assertEqual(states[41]['stabilization_extra_kw'],2)
        self.assertGreater(states[41]['assigned_total_kw'],0)
        self.assertTrue(all(s.get('excess_kw') in (0,None) for s in states))


if __name__=='__main__':unittest.main()
