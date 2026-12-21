from unittest import TestCase
from unittest.mock import Mock,patch
from tempfile import TemporaryDirectory
from pathlib import Path
from progreso_corte import Progreso
from retorno_banco import reanudar
from backend_control import BackendSteVe
from datos_control import iso

class Corte(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'state.json'
        self.j=Mock()
        self.p=Progreso(self.path,self.j)
        self.b='ESP32_TEST_01'
        self.a=Mock()
        self.t=dict(transaction_pk='21',charge_box_id=self.b,evse_id='1',
                     id_tag='U04',start_timestamp=iso(100000),start_value=5000)
        self.e=dict(id=21,chargeBoxId=self.b,connectorId=1,ocppIdTag='U04',startValue=5000,
                    stopValue=7000,stopTimestamp=iso(101000),stopReason='PowerLoss',stopEventActor='station')
        self.a.transaction_details.return_value={'transaction':self.e}
        self.a.transactions.return_value=[]
        self.p.open(self.b,self.t,self.a)
    def new(self,gap,**kw):
        return {**self.t,'transaction_pk':'22','start_value':7000,'start_timestamp':iso(101000+gap),**kw}
    def test_repeated(self):
        self.p.close(self.b,self.t,self.e)
        self.p.close(self.b,self.t,self.e)
        for i in range(3):
            self.assertEqual(Progreso(self.path,self.j).open(self.b,self.new(3540),self.a),2000)
    def test_hour(self):
        self.assertEqual(self.p.open(self.b,self.new(3600),self.a),2000)
    def test_over_hour(self):
        self.assertEqual(self.p.open(self.b,self.new(3601),self.a),0)
    def test_other_user(self):
        self.assertEqual(self.p.open(self.b,self.new(5,id_tag='U01'),self.a),0)
    def test_normal(self):
        self.e['stopReason']='Remote'
        self.assertEqual(self.p.open(self.b,self.new(5),self.a),0)
    def test_no_rollback(self):
        with self.assertRaises(ValueError):self.p.open(self.b,self.new(5,start_value=0),self.a)
    def test_two_cuts(self):
        t=self.new(10)
        self.p.open(self.b,t,self.a)
        self.p.close(self.b,t,dict(self.e,id=22,startValue=7000,stopValue=7350,stopTimestamp=iso(102000)))
        self.assertEqual(self.p.open(self.b,self.new(1100,transaction_pk='23',start_value=7350),self.a),2350)
    def test_reauth(self):
        w=Mock()
        w.connected_stations.return_value={self.b}
        for tag,remaining in [('U01',100),('U04',-20)]:
            self.assertFalse(reanudar(self.a,w,self.t,tag,remaining,self.j))
        w.start.assert_not_called()
        self.assertTrue(reanudar(self.a,w,self.t,'U04',100,self.j))
        w.start.assert_called_once_with(self.b,'U04',1)
    def test_freshness(self):
        a=BackendSteVe([dict(id=self.b,potencia_max_kw=7,potencia_min_kw=1)],self.j)
        a.adapter=self.a
        self.a.readings.return_value=[dict(measurand='Power.Active.Import',unit='W',value='1600',valueTimestamp=iso(100010))]
        with patch('backend_control.time.time',return_value=100030):
            self.assertEqual(a.read({self.b:self.t})[self.b]['power_kw'],1.6)
        with patch('backend_control.time.time',return_value=100030.1):
            with self.assertRaisesRegex(RuntimeError,'vencida'):a.read({self.b:self.t})
