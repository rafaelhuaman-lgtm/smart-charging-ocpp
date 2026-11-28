import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_confirmacion_continua import EvidenciaTest
from resultados import RunResults
from datos_control import iso
from control_adaptativo import Controlador
from demanda_ev import DemandTracker


class TimingAndBudgetTests(EvidenciaTest):
    def test_wall_clock_change_does_not_expire_permission(self):
        self.b.configs['A']['watchdog_s']=35
        with patch('confirmacion_continua.time.time',return_value=100),patch('confirmacion_continua.time.monotonic',return_value=1000):
            self.b.issue('A',3,'reduce_permission')
        with patch('confirmacion_continua.time.time',return_value=100000),patch('confirmacion_continua.time.monotonic',return_value=1010):
            self.assertTrue(self.b.permission_valid('A'))
        with patch('confirmacion_continua.time.time',return_value=80),patch('confirmacion_continua.time.monotonic',return_value=1040):
            self.assertFalse(self.b.permission_valid('A'))
            with self.assertRaises(Exception):self.b.observe_readings('A',self.b.cached['A'],[])

    def test_controller_uses_only_capacity_free_with_old_bounds(self):
        from unittest.mock import Mock
        def row(b,tx,p):return dict(transaction_id=tx,id_tag='x',power_kw=p,timestamp_utc=iso(100),
            meter_kwh=0,session_energy_kwh=0,session_age_s=100)
        self.b.snapshot=Mock(return_value={'A':row('A','1',3),'B':row('B','2',2)})
        self.b.latest_snapshot=self.b.snapshot()
        self.b.held_power=lambda:0
        with patch('confirmacion_continua.time.time',return_value=100):
            self.b.issue('A',3,'reduce_permission')
            c=Controlador(self.b,None,14,'uniforme',capacity_mode='fixed_ev')
            state=c.step(100,None)
        # A sigue potencialmente en 7; B puede subir a 7 porque hay 14 disponibles.
        self.assertEqual(self.b.actual_sent_targets.get('B'),7)
        self.assertEqual(self.b.bound('A'),7)
        self.assertNotIn('B',state.get('deferred_increases_kw',{}))

    def test_changed_order_excluded_from_renewal(self):
        self.b.configs['A']['watchdog_s']=35
        with patch('confirmacion_continua.time.monotonic',return_value=100):self.b.issue('A',3,'test')
        with patch('confirmacion_continua.time.monotonic',return_value=120):
            self.assertEqual(self.b.renew_due({'A':4},{'A':{}},exclude={'A'}),{})

    def test_pending_reduction_does_not_create_free_power(self):
        from unittest.mock import Mock
        self.b.snapshot=Mock(return_value={b:dict(transaction_id=str(i),id_tag='x',power_kw=2,
            timestamp_utc=iso(100),meter_kwh=0,session_energy_kwh=0,session_age_s=10)
            for i,b in enumerate('AB',1)})
        self.b.held_power=lambda:0
        with patch('confirmacion_continua.time.time',return_value=100):
            self.b.issue('A',3,'reduce_permission')
            c=Controlador(self.b,None,8,'uniforme',capacity_mode='fixed_ev')
            state=c.step(100,None)
        self.assertNotIn('B',self.b.actual_sent_targets)
        self.assertIn('B',state['deferred_increases_kw'])
        self.assertEqual(self.b.bound('A'),7)

    def test_shared_limit_is_checked_with_unconfirmed_bounds(self):
        from unittest.mock import Mock
        for cfg in self.b.configs.values():cfg.update(equipment_id='EQUIPO',equipment_max_kw=9,max_active_connectors=2)
        self.b.snapshot=Mock(return_value={b:dict(transaction_id=str(i),id_tag='x',power_kw=2,
            timestamp_utc=iso(100),meter_kwh=0,session_energy_kwh=0,session_age_s=10)
            for i,b in enumerate('AB',1)})
        self.b.held_power=lambda:0
        with patch('confirmacion_continua.time.time',return_value=100):
            self.b.issue('A',3,'reduce_permission')
            state=Controlador(self.b,None,14,'uniforme',capacity_mode='fixed_ev').step(100,None)
        self.assertNotIn('B',self.b.actual_sent_targets)
        self.assertIn('B',state['deferred_increases_kw'])


class FinalEnergyTests(unittest.TestCase):
    def test_closure_energy_is_accounted_once_without_extra_cycle(self):
        with tempfile.TemporaryDirectory() as folder:
            r=RunResults(folder,1)
            def measurement(t,e):return dict(transaction_id='1',id_tag='SIM1',timestamp_utc=iso(t),
                power_kw=0,session_energy_kwh=e,equipment_id='A')
            r.add(dict(cycle=1,status='CONTROLADO',source_timestamp_utc=iso(1000),
                measurements={'A':measurement(100,.481)},targets_kw={'A':0},allocation={}))
            closure={'measurements':{'A':measurement(105,.486)}}
            r.record_closure(closure);r.record_closure(closure)
            self.assertEqual(r.count,1)
            view=r.view(False)
            self.assertAlmostEqual(view['consumption']['sessions'][0]['session_energy_kwh'],.486)
            self.assertAlmostEqual(view['consumption']['months']['1970-01']['connectors']['A'],.005)
            self.assertEqual(len((Path(folder)/'lecturas_cierre.ndjson').read_text().splitlines()),1)
            self.assertEqual(view['state']['measurements']['A']['session_energy_kwh'],.481)
            self.assertEqual(view['history'][-1]['record_type'],'closure_measurement')

    def test_wrong_transaction_and_older_reading_are_not_counted(self):
        with tempfile.TemporaryDirectory() as folder:
            r=RunResults(folder,1)
            r.add(dict(cycle=1,status='CONTROLADO',source_timestamp_utc=iso(1000),
                measurements={'A':dict(transaction_id='1',id_tag='X',timestamp_utc=iso(100),session_energy_kwh=1)},targets_kw={}))
            for tx,t in [('2',110),('1',90)]:
                r.record_closure({'measurements':{'A':dict(transaction_id=tx,timestamp_utc=iso(t),session_energy_kwh=2)}})
            self.assertEqual(r.consumption.view()['sessions'][0]['session_energy_kwh'],1)


class ExtendedProbeTests(unittest.TestCase):
    def test_two_hours_recovery_backoff_single_probe_and_physical_caps(self):
        tracker=DemandTracker()
        cfg={b:dict(potencia_max_kw=7,potencia_min_kw=1.4) for b in 'AB'}
        targets={b:7 for b in cfg};waits=[];recovered=False
        for t in range(0,7201,10):
            acceptance={'A':3.6 if t<600 else 7,'B':2.4 if t<1800 else 6}
            rows={b:dict(transaction_id=b,timestamp_utc=iso(t),power_kw=min(targets[b],acceptance[b])) for b in cfg}
            caps,detail=tracker.observe(cfg,rows)
            self.assertLessEqual(sum(x['probe_active'] for x in detail.values()),1)
            self.assertTrue(all(0<=v<=7 for v in caps.values()))
            waits.extend(x['probe_wait_s'] for x in detail.values())
            targets=caps;tracker.confirmed(targets,rows)
            recovered |= t>600 and detail['A']['learned_acceptance_cap_kw']>4
        self.assertTrue(recovered)
        self.assertGreaterEqual(max(waits),600)
