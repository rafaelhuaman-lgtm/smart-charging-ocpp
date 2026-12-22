import unittest
from unittest.mock import Mock,patch
from pathlib import Path
from tempfile import TemporaryDirectory
from datos_control import iso
from confirmacion_continua import BackendSteVeContinuo
from progreso_corte import Progreso
from asignacion_inteligente import allocate_intelligent,load_policy

class Retorno(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'ledger.json'
        self.a,self.b='ESP32_TEST_01','ESP32_TEST_03'
        self.cfg={b:dict(id=b,potencia_min_kw=1.3,potencia_max_kw=7,potencia_disponible_kw=7) for b in (self.a,self.b)}
        self.events=[]
        self.backend=BackendSteVeContinuo(list(self.cfg.values()),self.events.append)
        self.api=self.backend.adapter=Mock()
        self.online=self.backend.link_status=Mock(return_value=set(self.cfg))
        self.tx=dict(transaction_pk='119',charge_box_id=self.a,evse_id='1',id_tag='U01',start_timestamp=iso(100),start_value=1000)
        self.api.transactions.return_value=[self.tx]
        self.api.set_limit.return_value=dict(status='Accepted')
        self.now=Mock(return_value=500)
        clock=patch('time.time',self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.backend.progress=Progreso(self.path,self.events.append)
        self.sample(500)
        self.backend.snapshot()
        self.backend.permissions[self.a]=dict(tx='119',kw=6.7,valid_from=101,sent_mono=1)

    def sample(self,t,w=6600,e=1700):
        self.now.return_value=t
        self.api.readings.return_value=[
            dict(measurand='Power.Active.Import',valueTimestamp=iso(t),value=w,unit='W'),
            dict(measurand='Energy.Active.Import.Register',valueTimestamp=iso(t),value=e,unit='Wh')]
    def stale(self,accept=False):
        self.now.return_value=523
        self.assertFalse(self.backend.snapshot())
        if not accept:self.api.set_limit.side_effect=TimeoutError('sin red')
        self.now.return_value=543
        self.assertFalse(self.backend.snapshot())
        self.api.set_limit.assert_called_once_with(self.a,'119',0)
        self.api.set_limit.side_effect=None
        self.assertEqual(self.backend.held_power(),7)
        self.backend.isolation.faults[self.a]['next_retry']=0

    def test_120(self):
        self.stale()
        self.sample(575,e=1838)
        r=self.backend.snapshot()
        self.assertEqual(self.backend.held_power(),0)
        self.assertEqual(self.backend.bound(self.a),7)
        self.assertAlmostEqual(r[self.a]['request_energy_kwh'],.838)
        self.backend.apply({self.a:6.7},r)
        self.assertEqual([c.args[2] for c in self.api.set_limit.call_args_list],[0,6.7])
        self.assertIn('reintento_cero_cancelado',[e['event'] for e in self.events])
    def test_zero_already_accepted(self):
        self.stale(True)
        self.sample(575)
        self.assertFalse(self.backend.snapshot())
        self.assertEqual(self.backend.held_power(),7)
    def test_over_limit(self):
        self.stale()
        self.sample(575,7100)
        self.assertFalse(self.backend.snapshot())
        self.assertEqual(self.api.set_limit.call_count,2)
    def test_no_meter(self):
        self.stale()
        self.now.return_value=650
        self.assertFalse(self.backend.snapshot())
        self.assertEqual(self.api.set_limit.call_count,2)
    def test_no_permission(self):
        self.stale()
        self.backend.permissions.clear()
        self.sample(575)
        self.assertFalse(self.backend.snapshot())
    def test_retencion_enlace(self):
        self.backend.issue(self.a,6.7,'renew_permission')
        self.online.return_value=set()
        self.assertFalse(self.backend.snapshot())
        self.assertEqual(self.backend.held_power(),6.7)
        event=next(e for e in self.events if e['event']=='conector_aislado')
        self.assertEqual(event['held_kw'],6.7)
        self.assertEqual(self.backend.isolated_configs(self.cfg)[self.a]['equipment_max_kw'],7-6.7)

    def test_reduccion_sin_comprobar(self):
        self.backend.issue(self.a,4,'reduce_permission')
        self.online.return_value=set()
        self.backend.snapshot()
        self.assertEqual(self.backend.held_power(),7)

    def test_caducidad_aislado(self):
        self.backend.configs[self.a]['watchdog_s']=35
        self.online.return_value=set()
        with patch('time.monotonic',return_value=20) as clock:
            self.backend.snapshot()
            self.assertEqual(self.backend.held_power(),6.7)
            clock.return_value=36
            self.assertEqual(self.backend.held_power(),7)

    def test_sin_permiso_aislado(self):
        self.backend.permissions.clear()
        self.online.return_value=set()
        self.backend.snapshot()
        self.assertEqual(self.backend.held_power(),7)

    def test_cambio_transaccion_aislado(self):
        self.backend.permissions[self.a]['tx']='118'
        self.online.return_value=set()
        self.backend.snapshot()
        self.assertEqual(self.backend.held_power(),7)

    def test_desaparicion_sin_cierre(self):
        self.online.return_value=set()
        self.backend.snapshot()
        self.assertEqual(self.backend.held_power(),6.7)
        self.api.transactions.return_value=[]
        self.api.transaction_details.return_value={}
        self.backend.snapshot()
        self.assertEqual(self.backend.held_power(),7)

    def test_offline_long(self):
        self.online.return_value=set()
        for t in (525,560,601):
            self.now.return_value=t
            self.assertFalse(self.backend.snapshot())
        self.online.return_value=set(self.cfg)
        self.sample(605,e=1890)
        self.assertIn(self.a,self.backend.snapshot())
        self.api.set_limit.assert_not_called()
    def resume(self,gap,linked,tag='U01'):
        self.api.transaction_details.return_value={'transaction':dict(id=119,chargeBoxId=self.a,connectorId=1,ocppIdTag='U01',startValue=1000,stopValue=1800,stopTimestamp=iso(600),stopReason='PowerLoss',stopEventActor='station')}
        tx=dict(self.tx,transaction_pk='122',start_timestamp=iso(600+gap),start_value=1800,id_tag=tag)
        self.api.transactions.return_value=[tx]
        self.sample(610+gap,1300,1810)
        self.backend.progress=Progreso(self.path,self.events.append)
        r=self.backend.snapshot()
        self.assertAlmostEqual(r[self.a]['request_energy_kwh'],.81 if linked else .01)
        self.assertEqual(r[self.a]['session_age_s'],10)
        self.assertEqual(r[self.a]['fifo_start'],iso(100) if linked else tx['start_timestamp'])
        r[self.b]=dict(id_tag='U03',session_energy_kwh=.5,session_age_s=410+gap)
        users={u:dict(priority=.5,name=u,required_energy_kwh=5) for u in (tag,'U03')}
        limits,detail=allocate_intelligent(self.cfg,r,8.3,load_policy(),users)
        self.assertEqual(detail['sessions'][self.a]['need_fifo_rank'],1 if linked else 2)
        self.assertEqual(limits[self.a],7 if linked else 1.3)
    def test_short(self):self.resume(3599,True)
    def test_boundary(self):self.resume(3600,True)
    def test_long(self):self.resume(3601,False)
    def test_new_tag(self):self.resume(50,False,'U04')
