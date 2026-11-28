import asyncio
import copy
import time
import unittest
from unittest.mock import patch
from demanda_ev import DemandTracker, load_demand_policy
from datos_control import iso
from backend_control import BackendSteVe, BackendDemo
from control_adaptativo import Controlador
from asignacion_inteligente import load_policy
from modelo_aceptacion import acceptance_limit
from configuracion_evse import obtener_configuraciones_validacion
from evse import EVSE


CONFIG = {b: dict(id=b, potencia_min_kw=1.4, potencia_max_kw=11, demo_id_tag=b, reporta_soc=False) for b in ['A', 'B']}
USERS = {b: {'name': b, 'priority': .5} for b in CONFIG}


class Reserve:
    class reference:
        interval_s = 10
        @staticmethod
        def expected(t): return 5
    def update(self, t, base): return {'reserve_kw': 1}
    def reset_recent(self): pass


class AcceptanceBackend(BackendDemo):
    """El modelo del entorno limita consumo, sin revelar el maximo al controlador."""
    def __init__(self):
        super().__init__(list(CONFIG.values()), lambda e: None)
        self.accepts = {'A': 3.6, 'B': 11}
        self.limits = {'A': 0, 'B': 0}
    def advance(self, t):
        super().advance(t)
        self.power = {b: min(self.limits[b], self.accepts[b]) for b in self.limits}
    def apply(self, targets, before):
        self.last_order = self.t
        self.limits = dict(targets)
        self.power = {b: min(v, self.accepts[b]) for b, v in targets.items()}
        return self.snapshot(), [], {}
    def zero(self):
        self.limits = {b: 0 for b in self.limits}
        return super().zero()


class DemandTests(unittest.TestCase):
    def make(self):
        backend = AcceptanceBackend()
        policy=load_demand_policy(); policy.update(probe_interval_s=60,probe_step_kw=1)
        controller = Controlador(backend, Reserve(), 16, 'inteligente', 1, load_policy(), USERS, demand_policy=policy)
        return backend, controller

    def tick(self, b, c, t):
        b.advance(t)
        s = c.step(t, 5)
        self.assertFalse(s['status'].startswith('FALLO'), s.get('reason'))
        self.assertLessEqual(sum(s['targets_kw'].values()), 10 + 1e-8)
        return s

    def test_lower_acceptance_is_redistributed_without_soc(self):
        b, c = self.make()
        states = [self.tick(b,c,t) for t in range(0,100,10)]
        self.assertLessEqual(states[-1]['targets_kw']['A'], 3.71)
        self.assertGreater(states[-1]['targets_kw']['B'], 6.2)
        self.assertAlmostEqual(states[-1]['measured_ev_total_kw'], 9.9, delta=.01)
        self.assertTrue(all(x['measurements']['A']['soc_percent'] is None for x in states))

    def test_one_low_reading_does_not_change_cap(self):
        b,c=self.make(); b.accepts['A']=11
        for t in range(0,50,10): self.tick(b,c,t)
        b.accepts['A']=0
        self.tick(b,c,50)
        b.accepts['A']=11
        s=self.tick(b,c,60)
        self.assertEqual(s['demand_tracking']['A']['estimated_acceptance_cap_kw'],11)

    def test_zero_demand_releases_budget_without_releasing_connector(self):
        b,c=self.make(); b.accepts['A']=0
        states=[self.tick(b,c,t) for t in range(0,90,10)]
        self.assertEqual(states[-1]['targets_kw']['A'],0)
        self.assertAlmostEqual(states[-1]['targets_kw']['B'],10,places=3)
        self.assertTrue(states[-1]['demand_tracking']['A']['occupied'])
        self.assertFalse(states[-1]['demand_tracking']['A']['battery_full_confirmed'])

    def test_zero_demand_can_return_through_budgeted_probe(self):
        b,c=self.make(); b.accepts['A']=0
        for t in range(0,90,10): self.tick(b,c,t)
        b.accepts['A']=7
        states=[self.tick(b,c,t) for t in range(90,401,10)]
        self.assertTrue(any(s['targets_kw']['A']>=1.4 for s in states))
        self.assertGreater(states[-1]['targets_kw']['A'],3)

    def test_positive_cap_can_rise_again(self):
        b,c=self.make()
        for t in range(0,100,10): self.tick(b,c,t)
        b.accepts['A']=7
        states=[self.tick(b,c,t) for t in range(100,301,10)]
        self.assertGreater(states[-1]['targets_kw']['A'],4.5)

    def test_both_zero_then_recover_never_deadlock(self):
        b,c=self.make(); b.accepts={'A':0,'B':0}
        for t in range(0,90,10): last=self.tick(b,c,t)
        self.assertEqual(sum(last['targets_kw'].values()),0)
        b.accepts={'A':7,'B':7}
        for t in range(90,401,10): last=self.tick(b,c,t)
        self.assertGreater(last['measured_ev_total_kw'],5)

    def test_scarcity_zero_is_not_learned_as_full(self):
        b,c=self.make(); c.capacity=6
        for t in range(0,200,10):
            b.advance(t); s=c.step(t,5)
        self.assertTrue(all(d['estimated_acceptance_cap_kw']==11 for d in s['demand_tracking'].values()))

    def test_following_a_small_command_does_not_imply_low_vehicle_maximum(self):
        b,c=self.make(); b.accepts={'A':11,'B':11}; c.capacity=9
        for t in range(0,200,10): last=self.tick(b,c,t)
        self.assertEqual(last['budget_kw'],3)
        self.assertTrue(all(d['estimated_acceptance_cap_kw']==11 for d in last['demand_tracking'].values()))

    def test_fault_resets_estimation_and_does_not_reuse_low_power(self):
        b,c=self.make()
        for t in range(0,100,10): self.tick(b,c,t)
        b.advance(100)
        failed=c.step(100,None)
        self.assertEqual(failed['status'],'FALLO_CARGA_CERO')
        self.assertEqual(c.demand.sessions,{})

    def test_gap_does_not_join_discontinuous_low_samples(self):
        tr=DemandTracker()
        def row(t): return {'A':dict(transaction_id='1',timestamp_utc=iso(t),power_kw=0)}
        tr.observe(CONFIG,row(0));tr.confirmed({'A':5},row(0))
        tr.observe(CONFIG,row(30));tr.observe(CONFIG,row(40))
        caps,d=tr.observe(CONFIG,row(100))
        self.assertEqual(caps['A'],11)
        self.assertEqual(d['A']['evidence_samples'],0)

    def test_five_second_updates_still_cover_twenty_second_observation(self):
        tr=DemandTracker()
        def row(t): return {'A':dict(transaction_id='1',timestamp_utc=iso(t),power_kw=2)}
        tr.observe(CONFIG,row(0));tr.confirmed({'A':7},row(0))
        for t in range(5,55,5): caps,_=tr.observe(CONFIG,row(t))
        self.assertAlmostEqual(caps['A'],2.1)

    def test_new_transaction_resets_estimate_and_duplicate_sample_ignored(self):
        tracker=DemandTracker()
        def row(t,tx='1'): return {'A':dict(transaction_id=tx,timestamp_utc=iso(t),power_kw=0)}
        tracker.observe(CONFIG,row(0)); tracker.confirmed({'A':5},row(0))
        for _ in range(10): caps,_=tracker.observe(CONFIG,row(30))
        self.assertEqual(caps['A'],11)
        tracker.observe(CONFIG,row(40)); caps,_=tracker.observe(CONFIG,row(50))
        self.assertEqual(caps['A'],0)
        caps,_=tracker.observe(CONFIG,row(60,'2'))
        self.assertEqual(caps['A'],11)

    def test_small_nonzero_demand_preserves_technical_minimum(self):
        b,c=self.make(); b.accepts['A']=.5
        for t in range(0,90,10): last=self.tick(b,c,t)
        self.assertEqual(last['targets_kw']['A'],1.4)

    def test_reduces_old_permission_before_increasing_other_even_if_draw_is_low(self):
        b=BackendSteVe(list(CONFIG.values()),lambda x: None)
        b.cached={k:dict(transaction_pk=k,charge_box_id=k,evse_id="1") for k in CONFIG}
        b.limit_bounds={'A':('A',7),'B':('B',3)}
        events=[]
        class Adapter:
            def set_limit(self,box,tx,p):
                events.append(('send',box,p)); return {'status':'Accepted'}
        b.adapter=Adapter()
        def read(txs):
            events.append(('read',tuple(txs)))
            return {k:dict(power_kw=3 if k=='A' else 6.3,timestamp_utc=iso(time.time())) for k in txs}
        b.read=read
        b.apply({'B':6.3,'A':3.7},{'A':{'power_kw':3},'B':{'power_kw':3}})
        self.assertEqual(events[0],('send','A',3.7))
        self.assertEqual(events[1],('read',('A',)))
        self.assertEqual(events[2],('send','B',6.3))

    def test_failed_reduction_never_sends_increase(self):
        b=BackendSteVe(list(CONFIG.values()),lambda x: None,confirmation_s=.001)
        b.cached={k:dict(transaction_pk=k,charge_box_id=k,evse_id="1") for k in CONFIG}
        b.limit_bounds={'A':('A',7),'B':('B',3)}
        sent=[]
        class Adapter:
            def set_limit(self,box,tx,p):
                sent.append(box); return {'status':'Accepted'}
        b.adapter=Adapter()
        b.read=lambda txs: {k:dict(power_kw=7,timestamp_utc=iso(time.time())) for k in txs}
        with self.assertRaises(TimeoutError):
            b.apply({'B':6.3,'A':3.7},{'A':{'power_kw':3},'B':{'power_kw':3}})
        self.assertEqual(sent,['A'])

    def test_simulated_ev_nominal_taper_thermal_and_full(self):
        cfg={'potencia_max_kw':11,'modelo_ev':{'max_kw':7,'taper_start_soc':80,'taper_end_soc':100,'end_fraction':.1,
             'thermal_events':[{'after_s':100,'factor':.5},{'after_s':200,'factor':1}]}}
        self.assertEqual(acceptance_limit(cfg,50,100,0),7)
        self.assertLess(acceptance_limit(cfg,90,100,0),7)
        self.assertEqual(acceptance_limit(cfg,50,100,100),3.5)
        self.assertEqual(acceptance_limit(cfg,50,100,200),7)
        self.assertEqual(acceptance_limit(cfg,100,100,200),0)

    def test_ocpp_meter_reports_actual_not_offered(self):
        cfg=obtener_configuraciones_validacion()[1]
        cfg=dict(cfg, soc_inicial=50, modelo_ev={'max_kw':3.6})  # caso de prueba, independiente del banco activo
        e=EVSE(cfg['id'],None,cfg); e.transaccion_activa=1; e.potencia_asignada_kw=9
        captured=[]
        async def call(req): captured.append(req)
        e.call=call
        asyncio.run(e.enviar_meter_values())
        values=captured[0].meter_value[0]['sampled_value']
        self.assertEqual(next(x['value'] for x in values if x['measurand']=='Power.Active.Import'),'3600')
        self.assertEqual(e.potencia_asignada_kw,9)


if __name__=='__main__': unittest.main()
