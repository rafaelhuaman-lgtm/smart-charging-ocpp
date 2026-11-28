import unittest
from registro_instalacion import installation_point


class InstallationTests(unittest.TestCase):
    def test_base_gap_is_not_evse_disconnect(self):
        p=installation_point(dict(status='DEGRADADO_BASE',measured_total_kw=None))
        self.assertEqual((p['incident_base'],p['incident_evse'],p['incident_unknown']),(1,0,1))

    def test_individual_fault_preserves_evidence(self):
        s=dict(status='DEGRADADO_CONECTOR',isolated_connectors={'A':{'error':'medicion vencida'}},measured_total_kw=None)
        p=installation_point(s)
        self.assertEqual(p['incident_evse'],1)
        self.assertEqual(p['isolated_connectors'],s['isolated_connectors'])
        self.assertEqual(p['incident_base'],0)

    def test_slow_not_automatically_failure(self):
        p=installation_point(dict(status='CONTROLADO',slow_cycle_warning=True,measured_total_kw=20))
        self.assertEqual(p['incident_slow'],1)
        self.assertEqual(p['incident_failure'],0)

    def test_daily_allocation_keeps_measured_power_and_need_decision(self):
        p = installation_point(dict(status='CONTROLADO', targets_kw={'A':7},
            measurements={'A':dict(power_kw=3.6,session_energy_kwh=2,transaction_id=8)},
            allocation=dict(required_energy_first=True,sessions={'A':dict(required_energy_kwh=5,need_pending=True)})))
        self.assertEqual(p['targets_kw']['A'],7)
        self.assertEqual(p['measurements']['A']['power_kw'],3.6)
        self.assertEqual(p['allocation']['sessions']['A']['required_energy_kwh'],5)
        self.assertTrue(p['allocation']['sessions']['A']['need_pending'])
