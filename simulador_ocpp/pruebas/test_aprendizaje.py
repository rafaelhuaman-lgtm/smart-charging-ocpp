import unittest,tempfile
from pathlib import Path
from datos_control import iso
from progreso_corte import Progreso
from demanda_ev import DemandTracker

class Learning(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/'ledger.json'
        self.cfg={'A':dict(potencia_min_kw=1.3,potencia_max_kw=7.)}
        self.tx=dict(transaction_pk='10',charge_box_id='A',evse_id='1',id_tag='U01',start_timestamp=iso(1000),start_value=500)
        self.reload()
        self.read(1000)
        self.tr.confirmed({'A':7},self.row)
        for n in range(1010,1110,10):self.read(n)
        self.assertAlmostEqual(self.cap,6.7)
        self.left=self.d['probe_remaining_s']
        self.assertTrue(0<self.left<300)

    def reload(self):
        self.p=Progreso(self.path,lambda e:None)
        self.p.open('A',self.tx,None)
        self.tr=DemandTracker(progress=self.p)

    def read(self,t,p=6.6,valid=True):
        self.row={'A':dict(timestamp_utc=iso(t),id_tag=self.tx['id_tag'],transaction_id=self.tx['transaction_pk'],
                           power_kw=p,permission_valid=valid)}
        c,d=self.tr.observe(self.cfg,self.row)
        self.cap,self.d=c['A'],d['A']

    def power(self,gap,tag='U01',reason='PowerLoss'):
        self.p.close('A',self.tx,dict(id=10,chargeBoxId='A',connectorId=1,ocppIdTag='U01',stopEventActor='station',
            startValue=500,stopValue=700,stopTimestamp=iso(1105),stopReason=reason))
        self.tx.update(transaction_pk='11',start_timestamp=iso(1105+gap),start_value=700,id_tag=tag)
        self.reload()
        self.read(1110+gap,0,False)

    def restored(self):
        self.assertAlmostEqual(self.cap,6.7)
        self.assertEqual(self.d['probe_remaining_s'],self.left)
        self.assertTrue(self.d['acceptance_restored'])
        self.assertFalse(self.d['probe_active'])
        self.assertIsNone(self.d['previous_confirmed_limit_kw'])
    def test_link(self):
        self.tr.observe(self.cfg,{})
        self.read(1170)
        self.restored()
        for t in range(1180,int(1170+self.left),10):
            self.read(t)
            self.assertFalse(self.d['probe_active'])
        self.read(1170+self.left)
        self.assertTrue(self.d['probe_active'])
    def test_missing_cycles(self):
        self.read(1170)
        self.restored()
    def test_short_power(self):
        self.power(3599)
        self.restored()
    def test_restart(self):
        self.reload()
        self.read(1200)
        self.restored()
    def test_hour(self):
        self.power(3600)
        self.assertFalse(self.d['acceptance_restored'])
        self.assertEqual(self.cap,7)
    def test_long(self):
        self.power(3601)
        self.assertEqual(self.cap,7)
    def test_other_tag(self):
        self.power(60,'U04')
        self.assertEqual(self.cap,7)
    def test_normal_end(self):
        self.power(60,reason='Remote')
        self.assertEqual(self.cap,7)
    def test_interrupted_probe(self):
        for t in range(1110,1050+301,10):self.read(t)
        self.assertTrue(self.d['probe_active'])
        self.power(10)
        self.assertAlmostEqual(self.cap,6.7)
        self.assertFalse(self.d['probe_active'])
    def test_backoff(self):
        for t in range(1110,1411,10):self.read(t)
        self.assertEqual(self.d['probe_wait_s'],600)
        self.left=self.d['probe_remaining_s']
        self.power(70)
        self.restored()
        self.assertEqual(self.d['probe_wait_s'],600)
