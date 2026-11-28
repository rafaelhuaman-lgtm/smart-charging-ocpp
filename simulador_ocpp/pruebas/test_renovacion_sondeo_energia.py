import unittest
from unittest.mock import patch
from test_confirmacion_continua import EvidenciaTest
from demanda_ev import DemandTracker
from datos_control import iso
from evse import EVSE
from configuracion_evse import obtener_configuraciones_validacion


class RenewalTests(EvidenciaTest):
    def test_renewal_preserves_pending_evidence_and_deadline(self):
        self.b.configs['A']['watchdog_s']=35
        with patch('confirmacion_continua.time.time',return_value=100), patch('confirmacion_continua.time.monotonic',return_value=100):
            self.b.issue('A',3,'reduce_permission')
        self.b.pending['A']['count']=2
        with patch('confirmacion_continua.time.time',return_value=120), patch('confirmacion_continua.time.monotonic',return_value=120):
            self.b.renew_due({'A':4},{'A':{}})
        self.assertEqual(self.b.pending['A']['count'],2)
        self.assertEqual(self.b.pending['A']['sent'],100)
        self.assertEqual(self.b.permissions['A']['sent'],120)
        self.assertEqual(self.b.permissions['A']['kw'],3)

    def test_expired_permission_cannot_reuse_old_evidence(self):
        self.b.configs['A']['watchdog_s']=35
        with patch('confirmacion_continua.time.time',return_value=100), patch('confirmacion_continua.time.monotonic',return_value=100):self.b.issue('A',3,'reduce_permission')
        self.b.verified['A']=('1',3)
        with patch('confirmacion_continua.time.time',return_value=140), patch('confirmacion_continua.time.monotonic',return_value=140):
            self.assertFalse(self.b.permission_valid('A',139))
            self.b.issue('A',3,'renew_permission')
            self.assertNotIn('A',self.b.verified)
            self.assertFalse(self.b.permission_valid('A',139))

    def test_renewal_never_overrides_requested_reduction(self):
        self.b.configs['A']['watchdog_s']=35
        with patch('confirmacion_continua.time.time',return_value=100), patch('confirmacion_continua.time.monotonic',return_value=100):self.b.issue('A',3,'reduce_permission')
        with patch('confirmacion_continua.time.time',return_value=120), patch('confirmacion_continua.time.monotonic',return_value=120):
            self.assertFalse(self.b.renew_due({'A':2},{'A':{}}))


class ProbeEnergyTests(unittest.TestCase):
    def test_single_global_probe_and_no_stacking(self):
        tracker=DemandTracker()
        cfg={b:dict(potencia_max_kw=11,potencia_min_kw=1.4) for b in 'AB'}
        def rows(t):return {b:dict(transaction_id=b,timestamp_utc=iso(t),power_kw=3.6) for b in cfg}
        tracker.observe(cfg,rows(0));tracker.confirmed({'A':7,'B':7},rows(0))
        for t in (30,40,50):tracker.observe(cfg,rows(t))
        for t in (100,200,349):
            tracker.observe(cfg,rows(t))
            self.assertFalse(any(s['probe'] for s in tracker.sessions.values()))
        caps,_=tracker.observe(cfg,rows(350))
        self.assertEqual(sum(s['probe'] is not None for s in tracker.sessions.values()),1)
        self.assertLessEqual(max(caps.values()),4.00001)
        for t in (360,370,380):
            caps,_=tracker.observe(cfg,rows(t))
            self.assertLessEqual(sum(s['probe'] is not None for s in tracker.sessions.values()),1)
            self.assertLessEqual(max(caps.values()),4.00001)

    def test_zero_with_invalid_permission_cannot_reduce_cap(self):
        tracker=DemandTracker();cfg={'A':dict(potencia_max_kw=7,potencia_min_kw=1.4)}
        def row(t):return {'A':dict(transaction_id='A',timestamp_utc=iso(t),power_kw=0,permission_valid=False)}
        tracker.observe(cfg,row(0));tracker.confirmed({'A':7},row(0))
        for t in range(10,400,10):caps,_=tracker.observe(cfg,row(t))
        self.assertEqual(caps['A'],7)

    def test_energy_integrates_changes_and_caps_at_watchdog_expiry(self):
        cfg=obtener_configuraciones_validacion()[0]
        e=EVSE(cfg['id'],None,cfg);e.transaccion_activa=1
        e.energia_monotonic=100;e.ultimo_perfil_monotonic=100;e.potencia_asignada_kw=3.6
        e.integrar_energia(105.5)
        e.potencia_asignada_kw=1.8
        e.integrar_energia(110)
        self.assertAlmostEqual(e.energia_sesion_wh,(3.6*5.5+1.8*4.5)/3.6)
        e.integrar_energia(150)
        self.assertAlmostEqual(e.energia_sesion_wh,(3.6*5.5+1.8*29.5)/3.6)
