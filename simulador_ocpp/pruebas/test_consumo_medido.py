import tempfile
import unittest
from pathlib import Path
from consumo_medido import ConsumoMedido
from asignacion_inteligente import load_users, load_policy, allocate_intelligent


class ConsumptionTests(unittest.TestCase):
    def test_counters_not_limits_unknown_and_midnight(self):
        with tempfile.TemporaryDirectory() as d:
            report = ConsumoMedido(Path(d))
            def add(stamp, energy, tx='1'):
                report.add(dict(source_timestamp_utc=stamp, targets_kw={'A': 99},
                    measurements={'A': dict(transaction_id=tx, id_tag='u', power_kw=None,
                                             session_energy_kwh=energy)}))
            add('2026-01-01T23:59:30+00:00', 2)
            add('2026-01-01T23:59:40+00:00', 2.1)
            add('2026-01-01T23:59:50+00:00', None)
            add('2026-01-02T00:00:00+00:00', 2.3)
            add('2026-01-02T00:00:10+00:00', 0, '2')
            add('2026-01-02T00:00:20+00:00', .1, '2')
            v = report.view()
            self.assertAlmostEqual(v['months']['2026-01']['connectors']['A'], .2)
            self.assertAlmostEqual(v['unlocated_kwh'], .2)
            self.assertEqual(len(v['sessions']), 2)

    def test_required_km_conversion_and_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'u.csv'
            p.write_text('id_tag,name,priority,required_km,consumption_kwh_per_100km,charging_efficiency\nu,User,0.5,50,16,0.8\n')
            self.assertEqual(load_users(p)['u']['required_energy_kwh'], 10)
            p.write_text('id_tag,name,priority,required_energy_kwh,required_km\nu,User,0.5,10,50\n')
            with self.assertRaises(ValueError): load_users(p)

    def test_minima_preserved_before_need_fifo_then_releases(self):
        policy = load_policy()
        cfg = {b: dict(potencia_min_kw=1.4, potencia_max_kw=7, reporta_soc=False) for b in 'AB'}
        users = {b: dict(name=b, priority=.5, required_energy_kwh=5) for b in 'AB'}
        rows = {b: dict(id_tag=b, session_energy_kwh=0, session_age_s=1) for b in 'AB'}
        rows['B']['session_energy_kwh'] = 5
        out, detail = allocate_intelligent(cfg, rows, 8, policy, users)
        self.assertAlmostEqual(out['A'], 6.6)
        self.assertAlmostEqual(out['B'], 1.4)
        rows['A']['session_energy_kwh'] = 5
        out, detail = allocate_intelligent(cfg, rows, 8, policy, users)
        self.assertAlmostEqual(out['A'], 4)
        self.assertAlmostEqual(out['B'], 4)

    def test_user_role_disabled_by_default(self):
        policy = load_policy()
        cfg = {b: dict(potencia_min_kw=1.4, potencia_max_kw=7) for b in 'AB'}
        rows = {b: dict(id_tag=b, session_energy_kwh=0, session_age_s=1) for b in 'AB'}
        users = {'A':dict(name='A',priority=1),'B':dict(name='B',priority=0)}
        out, _ = allocate_intelligent(cfg, rows, 8, policy, users)
        self.assertEqual(out['A'],out['B'])

    def test_pending_need_overrides_soc_score_and_respects_budget(self):
        policy = load_policy()
        cfg = {b: dict(potencia_min_kw=1.4, potencia_max_kw=7, reporta_soc=True) for b in 'AB'}
        users = {b: dict(name=b, priority=.5, required_energy_kwh=5) for b in 'AB'}
        rows = {'A': dict(id_tag='A', session_energy_kwh=4, session_age_s=1, soc_percent=95),
                'B': dict(id_tag='B', session_energy_kwh=5, session_age_s=3600, soc_percent=5)}
        out, detail = allocate_intelligent(cfg, rows, 8, policy, users)
        self.assertLess(detail['sessions']['A']['score'], detail['sessions']['B']['score'])
        self.assertEqual(out, {'A': 6.6, 'B': 1.4})
        self.assertEqual(detail['sessions']['A']['pending_energy_kwh'], 1)
        # Si no caben los dos minimos, prevalece la llegada incluso con necesidad satisfecha.
        out, _ = allocate_intelligent(cfg, rows, 1.4, policy, users)
        self.assertEqual(out, {'A': 0, 'B': 1.4})
        rows['A']['session_energy_kwh'] = 5
        out, detail = allocate_intelligent(cfg, rows, 8, policy, users)
        self.assertGreater(out['B'], out['A'])
        self.assertFalse(detail['sessions']['A']['need_pending'])
        self.assertLessEqual(sum(out.values()), 8)

    def test_fifo_arrival_completion_new_arrival_and_effective_cap(self):
        policy = load_policy()
        cfg = {b: dict(potencia_min_kw=1.4, potencia_max_kw=7) for b in 'ABC'}
        users = {b: dict(name=b, priority=.5, required_energy_kwh=5) for b in 'ABC'}
        rows = {b: dict(id_tag=b, session_energy_kwh=0, session_age_s=age)
                for b, age in [('A',300),('B',200),('C',100)]}
        out, _ = allocate_intelligent(cfg, rows, 10, policy, users)
        self.assertEqual(out, dict(A=7,B=1.6,C=1.4))
        rows['A']['session_energy_kwh']=5
        out, _ = allocate_intelligent(cfg, rows, 10, policy, users)
        self.assertEqual(out, dict(A=1.4,B=7,C=1.6))
        rows['B']['session_energy_kwh']=5
        rows['C']['session_energy_kwh']=5
        out, _ = allocate_intelligent(cfg, rows, 10, policy, users)
        self.assertTrue(all(v>0 for v in out.values()))
        rows['C'].update(session_energy_kwh=0,session_age_s=0)
        out, _ = allocate_intelligent(cfg, rows, 10, policy, users)
        self.assertEqual(out['C'],7)
        self.assertAlmostEqual(out['A']+out['B'],3)
        cfg['C']['potencia_disponible_kw']=3.6
        out, _ = allocate_intelligent(cfg, rows, 10, policy, users)
        self.assertEqual(out['C'],3.6)
        self.assertAlmostEqual(sum(out.values()),10)
        del rows['C']
        out, _ = allocate_intelligent(cfg, rows, 10, policy, users)
        self.assertEqual(set(out),{'A','B'})

    def test_fifo_shared_equipment_limit_and_stable_tie(self):
        policy=load_policy()
        cfg={b:dict(potencia_min_kw=1.4,potencia_max_kw=7,
                    equipment_id='shared',equipment_max_kw=5,max_active_connectors=2) for b in 'AB'}
        users={b:dict(name=b,priority=.5,required_energy_kwh=5) for b in 'AB'}
        rows={b:dict(id_tag=b,session_energy_kwh=0,session_age_s=10) for b in 'BA'}
        out,d=allocate_intelligent(cfg,rows,20,policy,users)
        self.assertEqual(out,dict(A=3.6,B=1.4))
        self.assertEqual(d['sessions']['A']['need_fifo_rank'],1)
        cfg['A']['potencia_disponible_kw']=3.6
        out,d=allocate_intelligent(cfg,rows,20,policy,users)
        self.assertEqual(out,dict(A=3.6,B=1.4))

    def test_configured_synthetic_needs_for_all_users(self):
        users = load_users()
        self.assertEqual(len(users), 30)
        for user in users.values():
            self.assertEqual(user['requirement_source'], 'km_estimated')
            self.assertAlmostEqual(user['required_energy_kwh'], user['required_km'] * .16 / .9)
