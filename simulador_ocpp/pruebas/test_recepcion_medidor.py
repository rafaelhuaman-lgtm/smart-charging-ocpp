"""Pruebas de causalidad, retrasos y bloqueo de decisiones antiguas."""
import threading
import time
import unittest
from recepcion_medidor import ReceptorMedidor, ReplayMedidor, check_live_decision, delay_margin
from control_adaptativo import Controlador
from reserva_adaptativa import ReservaAdaptativa
from backend_control import BackendDemo, BackendSteVe
from datos_control import iso


def row(t, p=8):
    return dict(t=t, p=p, quality='synthetic', injected_events=[])


class Reference:
    end = -1
    horizon = 40
    interval_s = 10
    def expected(self, t): return 8 + t/1000
    def error_rise(self, t): return .5


class Tests(unittest.TestCase):
    def test_replay_rechecks_early_wakeup_and_preserves_late_sample_age(self):
        clock = [100.0]
        received = []
        source = ReplayMedidor([row(1609480800+i*10) for i in range(3)],
                              journal=lambda s: received.append((s, clock[0])))
        source.clock = lambda: clock[0]
        class EarlyWait:
            calls = 0
            def is_set(self): return False
            def wait(self, delay):
                self.calls += 1
                # First wakeup is early; second late. Third exactly on time.
                clock[0] += delay - .002 if self.calls == 1 else delay + (.01 if self.calls == 2 else 0)
                return False
        source.stop_event = EarlyWait()
        source._run()
        self.assertIsNone(source.error)
        self.assertEqual(len(received), 3)
        self.assertEqual(source.stop_event.calls, 3)
        self.assertTrue(all(s['received_monotonic'] <= at for s, at in received))
        self.assertEqual(received[1][0]['received_monotonic'], 110)
        self.assertAlmostEqual(received[1][0]['publication_lag_s'], .01)

    def test_replay_stop_during_wait_does_not_publish_next_sample(self):
        received = []
        source = ReplayMedidor([row(0), row(10)], journal=received.append)
        source.clock = lambda: 100
        class StopWait:
            stopped = False
            def is_set(self): return self.stopped
            def wait(self, delay): self.stopped = True; return True
        source.stop_event = StopWait()
        source._run()
        self.assertIsNone(source.error)
        self.assertEqual(len(received), 1)

    def test_future_sample_still_rejected_with_diagnostic(self):
        source = ReceptorMedidor(clock=lambda: 100)
        with self.assertRaisesRegex(ValueError, 'advance_s=0.5'):
            source.publish(row(0), observed_at=100.5)
        self.assertIsNone(source.current)

    def test_producer_continues_without_consumer_and_never_publishes_future(self):
        finished = threading.Event()
        received = []
        def record(s):
            received.append((s, time.monotonic()))
            if s['source_sequence'] == 4: finished.set()
        source = ReplayMedidor([row(i*.03) for i in range(4)], journal=record).start()
        try:
            self.assertTrue(finished.wait(2))
            batch, overflow = source.take(.1)
            self.assertFalse(overflow)
            self.assertEqual(len(batch), 4)
            self.assertTrue(all(at >= s['received_monotonic'] for s, at in received))
            self.assertEqual(batch[-1]['t'], .09)
        finally:
            source.close()

    def test_bounded_buffer_reports_loss_and_keeps_latest(self):
        source = ReceptorMedidor(capacity=2)
        for t in [0, 10, 20]: source.publish(row(t))
        batch, overflow = source.take(0)
        self.assertTrue(overflow)
        self.assertEqual([s['t'] for s in batch], [10,20])
        self.assertEqual(source.latest()['t'], 20)

    def test_cannot_refresh_an_old_sample_or_publish_out_of_order(self):
        source = ReceptorMedidor(clock=lambda: 100)
        sample = source.publish(row(0), observed_at=80)
        with self.assertRaisesRegex(TimeoutError, 'vencida'):
            check_live_decision(source,sample,5,30,1,.5,99,15,20,clock=lambda:100)
        with self.assertRaises(ValueError): source.publish(row(0))

    def test_new_demand_during_confirmation_aborts_unsafe_permission(self):
        source = ReceptorMedidor(clock=lambda:100)
        sample = source.publish(row(0,8))
        source.publish(row(10,19))
        with self.assertRaisesRegex(RuntimeError, 'agota margen'):
            check_live_decision(source,sample,12,30,1,.5,99,15,20,clock=lambda:100)
        check_live_decision(source,sample,5,30,1,.5,99,15,20,clock=lambda:100)

    def test_cycle_deadline_and_extra_margin(self):
        source = ReceptorMedidor(clock=lambda:100)
        sample = source.publish(row(0))
        with self.assertRaisesRegex(TimeoutError, 'Duracion maxima'):
            check_live_decision(source,sample,0,30,1,.5,70,15,20,clock=lambda:100)
        self.assertEqual(delay_margin(4,40,2,13,10,.05), .5)
        self.assertEqual(delay_margin(4,40,0,5,10,.05), 0)

    def test_latest_after_snapshot_and_intermediate_history_use_source_time(self):
        source = ReceptorMedidor()
        sample = source.publish(row(0))
        source.take(0)
        backend = BackendDemo([dict(id='A',potencia_max_kw=7)],lambda e:None)
        backend.advance(0)
        original = backend.snapshot
        def snapshot():
            if source.latest()['t']==0:
                source.publish(row(10,9)); source.publish(row(20,10))
            return original()
        backend.snapshot = snapshot
        manager = Controlador(backend,ReservaAdaptativa(Reference()),capacity=30)
        state=manager.step(0,8,live=dict(receiver=source,sample=sample,skipped=0,growth=.05,max_age=15,max_cycle=20))
        self.assertEqual(state['source_timestamp_utc'],iso(20))
        self.assertEqual(state['reference_base_kw'],8.02)
        self.assertEqual(state['base_kw'],10)
        self.assertEqual(state['skipped_control_samples'],2)
        self.assertEqual([s[0] for s in manager.reserve.samples],[0,10,20])

    def test_expired_decision_results_in_zero_without_positive_order(self):
        source = ReceptorMedidor()
        sample = source.publish(row(0), observed_at=time.monotonic()-16)
        source.take(0)
        backend=BackendDemo([dict(id='A',potencia_max_kw=7)],lambda e:None)
        backend.advance(0)
        manager=Controlador(backend,ReservaAdaptativa(Reference()),capacity=30)
        state=manager.step(0,8,live=dict(receiver=source,sample=sample,skipped=0,growth=.05,max_age=15,max_cycle=20))
        self.assertEqual(state['status'],'FALLO_CARGA_CERO')
        self.assertEqual(backend.power['A'],0)

    def test_guard_stops_increase_after_confirmed_reduction(self):
        backend=BackendSteVe([dict(id='A',potencia_max_kw=7),dict(id='B',potencia_max_kw=7)],lambda e:None)
        backend.cached={b:dict(transaction_pk=str(i),charge_box_id=b) for i,b in enumerate(['A','B'],1)}
        backend.limit_bounds={'A':('1',7),'B':('2',0)}
        sent=[]
        class Adapter:
            def set_limit(self,box,tx,value): sent.append((box,value)); return dict(status='Accepted')
        backend.adapter=Adapter()
        def guard():
            if backend.limit_bounds['A'][1]==2: raise TimeoutError('decision vencida')
        backend.guard=guard
        backend.read=lambda tx:{b:dict(timestamp_utc=iso(time.time()),power_kw=2) for b in tx}
        with self.assertRaises(TimeoutError): backend.apply({'A':2,'B':5},{})
        self.assertEqual(sent,[('A',2)])


if __name__=='__main__': unittest.main()
