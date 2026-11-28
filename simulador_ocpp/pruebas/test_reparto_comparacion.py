import copy
import random
import unittest
from asignacion_inteligente import allocate_intelligent, load_policy
from reparto_comparacion import allocate_baseline


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.policy = load_policy()
        self.configs = {b:dict(potencia_min_kw=1, potencia_max_kw=7) for b in 'ABCD'}
        self.rows = {b:dict(id_tag=b, session_energy_kwh=0, session_age_s=100-i*10) for i,b in enumerate('ABCD')}
        self.users = {b:dict(name=b, priority=.5, required_energy_kwh=5) for b in 'ABCD'}

    def alloc(self, method, budget):
        return allocate_baseline(self.configs, self.rows, budget, self.policy, self.users, method)

    def test_fifo_no_upfront_minima_and_ignores_completed_need(self):
        self.rows['A']['session_energy_kwh'] = 10
        p,_ = self.alloc('fifo_puro', 10)
        self.assertEqual(p, dict(A=7, B=3, C=0, D=0))

    def test_required_energy_does_not_change_either_baseline(self):
        for method in ('fifo_puro','ponderado_puro'):
            p,_ = self.alloc(method, 12)
            for u in self.users.values():
                u['required_energy_kwh'] = 999
            self.assertEqual(p,self.alloc(method,12)[0])

    def test_weighted_from_zero_matches_scores_not_minimum_plus_surplus(self):
        self.rows['A']['session_energy_kwh'] = 25
        p,d = self.alloc('ponderado_puro', 10)
        total = sum(s['score'] for s in d['sessions'].values())
        for b in p:
            self.assertAlmostEqual(p[b],10*d['sessions'][b]['score']/total,delta=.0003)
        _,intelligent = allocate_intelligent(self.configs,self.rows,10,self.policy,self.users)
        for b in p:
            self.assertEqual(d['sessions'][b]['score'],intelligent['sessions'][b]['score'])

    def test_ceiling_surplus_redistributed(self):
        for r in self.rows.values(): r['session_age_s']=0
        self.configs['A']['potencia_disponible_kw'] = 2
        p,_ = self.alloc('ponderado_puro',20)
        self.assertEqual(p,dict(A=2,B=6,C=6,D=6))

    def test_zero_ceiling_and_insufficient_budget(self):
        self.configs['A']['potencia_disponible_kw']=0
        for method in ('fifo_puro','ponderado_puro'):
            p,_ = self.alloc(method,.9)
            self.assertEqual(sum(p.values()),0)
            p,_ = self.alloc(method,1.5)
            self.assertEqual(p['A'],0)
            self.assertEqual(sum(v>0 for v in p.values()),1)
            self.assertAlmostEqual(sum(p.values()),1.5)

    def test_shared_limits_and_slots(self):
        for b in 'AB':
            self.configs[b].update(equipment_id='shared',equipment_max_kw=5,max_active_connectors=1)
        for method in ('fifo_puro','ponderado_puro'):
            p,_ = self.alloc(method,25)
            self.assertLessEqual(p['A']+p['B'],5)
            self.assertLessEqual(sum(p[b]>0 for b in 'AB'),1)
            self.assertEqual(sum(p.values()),19)

    def test_randomized_budget_caps_and_minima(self):
        rng=random.Random(51)
        for _ in range(400):
            budget=rng.uniform(0,32)
            for b in self.rows:
                self.rows[b]['session_energy_kwh']=rng.uniform(0,100)
                self.configs[b]['potencia_disponible_kw']=rng.uniform(0,7)
            for method in ('fifo_puro','ponderado_puro'):
                p,_=self.alloc(method,budget)
                self.assertLessEqual(sum(p.values()),budget+1e-8)
                for b,v in p.items():
                    self.assertTrue(v==0 or 1<=v<=self.configs[b]['potencia_disponible_kw']+1e-8)


if __name__ == '__main__': unittest.main()
