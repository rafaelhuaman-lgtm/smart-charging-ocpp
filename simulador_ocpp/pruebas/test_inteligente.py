import asyncio
import copy
import random
import time
import unittest
from asignacion_inteligente import allocate_intelligent, load_policy, load_users
from backend_control import BackendSteVe, BackendDemo
from control_adaptativo import Controlador
from configuracion_evse import obtener_configuraciones_validacion
from evse import EVSE
from datos_control import iso


class IntelligentTests(unittest.TestCase):
    def setUp(self):
        self.policy = load_policy()
        self.users = {'A': {'name': 'A', 'priority': .5}, 'B': {'name': 'B', 'priority': .5}}
        self.cfg = {b: {'potencia_min_kw': 1.4, 'potencia_max_kw': 7, 'reporta_soc': True} for b in 'AB'}
        self.rows = {b: dict(id_tag=b, session_energy_kwh=0, session_age_s=0, soc_percent=None) for b in 'AB'}

    def allocate(self, budget=8):
        return allocate_intelligent(self.cfg, self.rows, budget, self.policy, self.users)

    def test_minima_and_budget_randomized(self):
        rng = random.Random(7)
        for _ in range(500):
            budget = rng.uniform(0, 20)
            for b in self.rows:
                self.rows[b]['session_energy_kwh'] = rng.uniform(0, 60)
            p, detail = self.allocate(budget)
            self.assertLessEqual(sum(p.values()), budget + 1e-9)
            self.assertTrue(all(v == 0 or 1.4 <= v <= 7 for v in p.values()))
            if budget >= 2.8:
                self.assertTrue(all(v >= 1.4 for v in p.values()))
            self.assertEqual(detail['all_minima_feasible'], budget >= 2.8)

    def test_more_energy_reduces_priority_and_surplus(self):
        p0, _ = self.allocate()
        self.rows['A']['session_energy_kwh'] = 10
        p1, detail = self.allocate()
        self.assertLess(p1['A'], p0['A'])
        self.assertLess(detail['sessions']['A']['score'], detail['sessions']['B']['score'])

    def test_soc_weight_can_overcome_other_advantages(self):
        self.rows['A'].update(session_energy_kwh=30, session_age_s=3600, soc_percent=0)
        self.rows['B'].update(session_energy_kwh=0, session_age_s=0, soc_percent=100)
        self.users['A']['priority']=1
        self.users['B']['priority']=0
        p, _ = self.allocate()
        self.assertGreater(p['A'], p['B'])

    def test_user_and_age_increase_surplus(self):
        self.policy['user_priority_enabled'] = True
        self.users['A']['priority']=1
        p, _ = self.allocate()
        self.assertGreater(p['A'],p['B'])
        self.users['A']['priority']=.5
        self.rows['A']['session_age_s']=3600
        p, _ = self.allocate()
        self.assertGreater(p['A'],p['B'])

    def test_soc_modes_and_capability(self):
        self.rows['B']['soc_percent']=70
        self.rows['A']['soc_percent']=10
        p, _ = self.allocate()
        self.assertGreater(p['A'],p['B'])
        self.cfg['A']['reporta_soc']=False
        self.rows['B']['soc_percent']=None
        p, detail = self.allocate()
        self.assertEqual(p['A'],p['B'])
        self.assertIsNone(detail['sessions']['A']['soc_used_percent'])
        self.assertEqual(detail['sessions']['A']['priority_mode'], 'without_soc')
        self.assertEqual(detail['sessions']['A']['weighted_components']['soc'], 0)

    def test_invalid_soc_falls_back_without_losing_minima(self):
        for invalid in [None, 'invalid', float('nan'), -1, 101]:
            self.rows['A']['soc_percent'] = invalid
            p, d = self.allocate()
            self.assertEqual(p['A'], p['B'])
            self.assertEqual(d['sessions']['A']['effective_weights']['soc'], 0)

    def test_soc_alone_is_not_an_automatic_bonus(self):
        self.rows['A']['soc_percent'] = 100
        p, _ = self.allocate()
        self.assertGreater(p['B'], p['A'])
        self.assertGreaterEqual(p['A'], 1.4)

    def test_scarcity_zero_or_minimum_not_trickle(self):
        p,_ = self.allocate(1.3999)
        self.assertEqual(sum(p.values()),0)
        self.rows['A']['session_energy_kwh']=10
        p,d = self.allocate(2)
        self.assertEqual(p['A'],2)
        self.assertEqual(p['B'],0)
        self.assertFalse(d['all_minima_feasible'])

    def test_invalid_inputs_and_unknown_identity(self):
        for value in [None,-1,float('nan')]:
            self.rows['A']['session_energy_kwh']=value
            with self.assertRaises((ValueError,TypeError)):self.allocate()
        self.rows['A']['session_energy_kwh']=0
        self.rows['A']['id_tag']='UNKNOWN'
        with self.assertRaisesRegex(ValueError,'no registrado'):self.allocate()

    def test_caps_redistribute_surplus(self):
        self.cfg['A']['potencia_max_kw']=1.5
        p,_=self.allocate(8)
        self.assertEqual(p['A'],1.5)
        self.assertAlmostEqual(p['B'],6.5,places=3)

    def test_start_counter_and_wall_age_survive_backend_restart(self):
        class Adapter:
            soc_age=0
            soc_value='20'
            def readings(self,tx):
                return [dict(measurand=m,unit=u,value=v,valueTimestamp=iso(time.time()-age))
                        for m,u,v,age in [('Power.Active.Import','W','1400',0),
                                         ('Energy.Active.Import.Register','Wh','12000',0),
                                         ('SoC','Percent',self.soc_value,self.soc_age)]]
        cfg=[dict(id='A',**self.cfg['A'])]
        tx={'A':dict(transaction_pk='1',id_tag='A',start_timestamp=iso(time.time()-600),start_value='10000')}
        for _ in range(2):
            b=BackendSteVe(cfg,lambda x:None);b.adapter=Adapter()
            row=b.read(tx)['A']
            self.assertEqual(row['session_energy_kwh'],2)
            self.assertAlmostEqual(row['session_age_s'],600,delta=2)
            self.assertEqual(row['soc_percent'],20)
            b.adapter.soc_age=60
            self.assertIsNone(b.read(tx)['A']['soc_percent'])
            b.adapter.soc_age=0
            b.adapter.soc_value='invalid'
            self.assertIsNone(b.read(tx)['A']['soc_percent'])
            b.adapter.soc_value='20'
            b.adapter.soc_age=5
            tx['A']['start_timestamp']=iso(time.time()-1)
            self.assertIsNone(b.read(tx)['A']['soc_percent'])
            tx['A']['start_timestamp']=iso(time.time()-600)

    def test_simulator_omits_soc_when_unavailable(self):
        for cfg in obtener_configuraciones_validacion():
            evse=EVSE(cfg['id'],None,cfg);evse.transaccion_activa=1
            captured=[]
            async def call(req):captured.append(req)
            evse.call=call
            asyncio.run(evse.enviar_meter_values())
            names=[v['measurand'] for v in captured[0].meter_value[0]['sampled_value']]
            self.assertEqual('SoC' in names,cfg['reporta_soc'])

    def test_demo_controller_uses_session_energy(self):
        class Reserve:
            class reference:
                interval_s=10
                @staticmethod
                def expected(t):return 5
            def update(self,t,base):return {'reserve_kw':2}
        b=BackendDemo(obtener_configuraciones_validacion(),lambda x:None)
        b.advance(100)
        b.energy['EVSE_02']=20
        m=Controlador(b,Reserve(),30,'inteligente',1)
        s=m.step(100,5)
        self.assertEqual(s['status'],'CONTROLADO')
        self.assertEqual(s['measurements']['EVSE_02']['run_energy_kwh'],0)
        self.assertEqual(s['allocation']['sessions']['EVSE_02']['session_energy_kwh'],20)
        # Restarting the controller must not reset the allocation's session energy.
        m=Controlador(b,Reserve(),30,'inteligente',1)
        self.assertEqual(m.step(100,5)['allocation']['sessions']['EVSE_02']['session_energy_kwh'],20)


if __name__=='__main__':unittest.main()
