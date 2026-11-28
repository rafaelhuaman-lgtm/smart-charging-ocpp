import unittest
from backend_control import BackendDemo
from control_adaptativo import Controlador
from configuracion_evse import obtener_configuraciones_validacion
from supervision_reserva import load_supervision_policy
from validar_criterios_reserva import evaluate


class FixedCapacityTests(unittest.TestCase):
    def test_fixed_mode_does_not_require_any_base_or_reference(self):
        b=BackendDemo(obtener_configuraciones_validacion(),lambda e:None)
        c=Controlador(b,None,15,'inteligente',supervision_policy=load_supervision_policy(),capacity_mode='fixed_ev')
        self.assertIsNone(c.analysis)
        for t in range(1000,1600,10):
            b.advance(t);s=c.step(t,None)
            self.assertFalse(s['status'].startswith('FALLO'),s['reason'])
            self.assertEqual(s['budget_kw'],15)
            self.assertLessEqual(sum(s['targets_kw'].values()),15.002)
            self.assertIsNone(s['reserve_kw'])
            self.assertIsNone(s['base_kw'])
            self.assertEqual(s['total_scope'],'ev_only')

    def test_unknown_power_is_still_retained(self):
        b=BackendDemo(obtener_configuraciones_validacion(),lambda e:None)
        b.held_power=lambda:7
        c=Controlador(b,None,15,'inteligente',capacity_mode='fixed_ev')
        b.advance(1000);s=c.step(1000,None)
        self.assertEqual(s['budget_kw'],8)
        self.assertLessEqual(sum(s['targets_kw'].values()),8.002)

    def test_no_mixed_mode_with_reserve(self):
        with self.assertRaises(ValueError):
            Controlador(None,object(),15,capacity_mode='fixed_ev')

    def test_three_exclusive_winners_and_formula(self):
        _,rows=evaluate()
        for i in (1,2,3):self.assertTrue(any(r['winners']==[i] for r in rows))
        for r in rows:self.assertAlmostEqual(r['reserve_kw'],r['formula_check_kw'])
        bytime={r['elapsed_s']:r for r in rows}
        self.assertEqual(bytime[0]['winners'],[1])
        self.assertEqual(bytime[3600]['winners'],[3])
        self.assertEqual(bytime[4500]['winners'],[2])
        self.assertEqual(bytime[7200]['winners'],[1])
