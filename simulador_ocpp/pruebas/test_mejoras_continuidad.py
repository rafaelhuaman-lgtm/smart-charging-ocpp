"""Regresiones: evidencia bajo reparto variable, aislamiento y silencio."""
import time
import unittest
from unittest.mock import patch
from datos_control import iso
from demanda_ev import DemandTracker
from backend_control import BackendSteVe
from aislamiento_control import Isolation
from control_adaptativo import Controlador
from reserva_adaptativa import ReservaAdaptativa
from recepcion_medidor import ReceptorMedidor, check_live_decision
from test_continuidad import Reference


class Improvements(unittest.TestCase):
    def test_repeated_changes_do_not_starve_unconstrained_evidence(self):
        tracker = DemandTracker()
        cfg = {'A': dict(potencia_max_kw=11, potencia_min_kw=1.4)}
        for t in range(0, 61, 10):
            row = {'A': dict(transaction_id='1', timestamp_utc=iso(t), power_kw=3.6)}
            caps, _ = tracker.observe(cfg, row)
            tracker.confirmed({'A': 7 if t % 20 else 6}, row)
        self.assertAlmostEqual(caps['A'], 3.7)

    def test_constraining_limit_discards_low_evidence(self):
        tracker = DemandTracker()
        cfg = {'A': dict(potencia_max_kw=11)}
        def row(t): return {'A': dict(transaction_id='1', timestamp_utc=iso(t), power_kw=3.6)}
        tracker.observe(cfg,row(0)); tracker.confirmed({'A':7},row(0))
        tracker.observe(cfg,row(30))
        tracker.confirmed({'A':3.6},row(30))
        self.assertEqual(len(tracker.sessions['A']['lows']),0)

    def test_changes_before_settle_do_not_postpone_initial_window_forever(self):
        tracker=DemandTracker()
        cfg={'A':dict(potencia_max_kw=11)}
        def row(t): return {'A':dict(transaction_id='1',timestamp_utc=iso(t),power_kw=3.6)}
        for t in range(0,71,10):
            caps,_=tracker.observe(cfg,row(t))
            tracker.confirmed({'A':7 if t%20 else 6},row(t+3))
        self.assertAlmostEqual(caps['A'],3.7)

    def test_repeated_same_low_cap_does_not_postpone_probe_forever(self):
        tracker=DemandTracker()
        cfg={'A':dict(potencia_max_kw=11,potencia_min_kw=1.4)}
        saw_probe=False
        for t in range(0,401,10):
            row={'A':dict(transaction_id='1',timestamp_utc=iso(t),power_kw=.5)}
            caps,detail=tracker.observe(cfg,row)
            saw_probe |= detail['A']['reason']=='sondeo_recuperacion'
            tracker.confirmed({'A':caps['A']},row)
        self.assertTrue(saw_probe)

    def test_silence_event_does_not_insert_a_fake_sample(self):
        from backend_control import BackendDemo
        backend=BackendDemo([dict(id='A',potencia_max_kw=7)],lambda e:None)
        backend.kind='steve'
        manager=Controlador(backend,ReservaAdaptativa(Reference()),20,recovery_samples=1)
        source=ReceptorMedidor()
        backend.advance(0)
        manager.step(0,8)
        sample=source.publish(dict(t=0,p=8,quality='observada'),observed_at=time.monotonic()-10)
        source.take(0)
        manager.last_valid_wall=sample['received_monotonic']
        n=len(manager.reserve.samples)
        silence=dict(sample,p=None,quality='source_silence')
        state=manager.step(0,None,'source_silence',live=dict(receiver=source,sample=silence,
            skipped=0,growth=.05,max_age=15,max_cycle=20))
        self.assertEqual(state['status'],'DEGRADADO_BASE',state['reason'])
        self.assertEqual(len(manager.reserve.samples),n)
        self.assertEqual(source.sequence,1)
        self.assertIsNone(state['base_kw'])

    def test_failed_reduction_quarantines_only_failure_and_blocks_increase(self):
        backend=self.make_backend();self.failed=False
        backend.snapshot()
        backend.limit_bounds={'A':('1',7),'B':('2',2)}
        original=backend.adapter.set_limit
        def send(box,tx,value):
            if box=='A': raise ConnectionError('fallo al reducir')
            return original(box,tx,value)
        backend.adapter.set_limit=send
        from aislamiento_control import ConnectorFault
        with self.assertRaises(ConnectorFault):
            backend.apply({'A':3,'B':6},{})
        self.assertEqual(set(backend.isolation.faults),{'A'})
        self.assertFalse(any(b=='B' and p==6 for b,p in self.sent))

    def make_backend(self):
        configs = [dict(id=b,potencia_max_kw=7) for b in ['A','B']]
        backend = BackendSteVe(configs, lambda e:None)
        self.tx = [dict(transaction_pk=str(i),charge_box_id=b,evse_id=1,
            start_timestamp=iso(time.time()-100),start_value=0,id_tag=b) for i,b in enumerate(['A','B'],1)]
        self.power = {'A':0,'B':0}
        self.failed = True
        self.sent = []
        outer = self
        class Adapter:
            def transactions(self): return outer.tx
            def set_limit(self,box,tx,value):
                outer.sent.append((box,value))
                if box=='A' and outer.failed: raise ConnectionError('sin canal A')
                outer.power[box]=value
                return dict(status='Accepted')
        backend.adapter=Adapter()
        def read(txs):
            result={}
            for b,tx in txs.items():
                if b=='A' and self.failed: raise RuntimeError('medicion vencida')
                result[b]=dict(power_kw=self.power[b],timestamp_utc=iso(time.time()),
                    transaction_id=tx['transaction_pk'],meter_kwh=0,session_age_s=100)
            return result
        backend.read=read
        return backend

    def test_bad_connector_keeps_nominal_bound_after_one_minute(self):
        backend=self.make_backend()
        self.assertEqual(set(backend.snapshot()),{'B'})
        backend.isolation.faults['A']['since']-=3600
        self.assertEqual(backend.held_power(),7)
        manager=Controlador(backend,ReservaAdaptativa(Reference()),capacity=20,recovery_samples=1)
        state=manager.step(0,8)
        self.assertEqual(state['status'],'DEGRADADO_CONECTOR')
        self.assertGreater(state['targets_kw']['B'],0)
        self.assertLessEqual(state['targets_kw']['B']+7+8+state['reserve_kw'],20+.002)
        self.assertIsNone(state['measured_total_kw'])

    def test_recovery_requires_zero_accepted_and_three_distinct_measurements(self):
        backend=self.make_backend();backend.snapshot()
        self.failed=False
        backend.isolation.faults['A']['next_retry']=0
        backend.snapshot() # envio cero; aun retenido
        self.assertEqual(backend.held_power(),7)
        for _ in range(2):
            backend.snapshot();self.assertEqual(backend.held_power(),7)
        self.assertIn('A',backend.snapshot())
        self.assertEqual(backend.held_power(),0)

    def test_shared_equipment_capacity_and_slots_not_double_spent(self):
        configs={b:dict(id=b,equipment_id='X',potencia_max_kw=7,equipment_max_kw=10,
            max_active_connectors=2) for b in ['A','B']}
        isolation=Isolation(configs,lambda e:None);isolation.fail('A','fallo')
        effective=isolation.available_configs({'B':configs['B']})
        self.assertEqual(effective['B']['potencia_disponible_kw'],3)
        self.assertEqual(effective['B']['max_active_connectors'],1)

    def test_guard_missing_can_continue_but_not_increase_or_outlive_grace(self):
        source=ReceptorMedidor(clock=lambda:100)
        sample=source.publish(dict(t=0,p=8,quality='observada'),observed_at=90)
        source.publish(dict(t=10,p=None,quality='base_missing'),observed_at=100)
        context=dict(allowed=True,last_wall=90,base=8,reserve=2,horizon=40,
            policy={'max_missing_s':20,'minimum_growth_kw_per_s':.05},authorized=10)
        check_live_decision(source,sample,5,20,1,0,99,15,20,clock=lambda:100,continuity=context)
        with self.assertRaises(RuntimeError):
            check_live_decision(source,sample,11,30,1,0,99,15,20,clock=lambda:100,continuity=context)
        with self.assertRaises(TimeoutError):
            check_live_decision(source,sample,0,20,1,0,120,15,20,clock=lambda:121,continuity=context)


if __name__=='__main__': unittest.main()
