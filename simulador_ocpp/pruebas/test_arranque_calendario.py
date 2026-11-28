import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from aislamiento_control import Isolation, MissingPower
from datos_control import iso
from entradas_programadas import EntrySchedule, load_entries
from configuracion_evse import obtener_configuraciones_validacion
from threading import Event


class StartupAndSchedule(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.isolation = Isolation({'A':{'potencia_max_kw':7}}, self.log.append)
        self.backend = Mock(age=15)
        self.tx = {'transaction_pk':'1','start_timestamp':iso(time.time()-5)}
        self.backend.cached = {'A':self.tx}
        self.backend.read.side_effect = MissingPower('sin potencia')
        self.backend.send_limit.return_value={'status':'Accepted'}

    def test_first_read_then_missing_again(self):
        iso_ = self.isolation
        self.assertEqual(iso_.snapshot(self.backend), {})
        self.assertEqual(iso_.held_power(),7)
        self.assertFalse(iso_.faults)
        self.backend.read.side_effect=None
        self.backend.read.return_value={'A':{'power_kw':2}}
        self.assertEqual(iso_.snapshot(self.backend)['A']['power_kw'],2)
        self.assertEqual(iso_.held_power(),0)
        self.backend.read.side_effect=MissingPower('sin potencia')
        iso_.snapshot(self.backend)
        self.assertIn('A',iso_.faults)
        self.backend.send_limit.assert_called_once()

    def test_first_timeout_or_transport_error_isolated(self):
        self.tx['start_timestamp']=iso(time.time()-16)
        self.isolation.snapshot(self.backend)
        self.assertEqual(self.isolation.held_power(),7)
        self.assertTrue(self.isolation.faults['A']['zero_accepted'])
        self.assertFalse(self.isolation.waiting)

    def test_transport_failure_not_startup(self):
        self.backend.read.side_effect=ConnectionError('sin enlace')
        self.isolation.snapshot(self.backend)
        self.assertTrue(self.isolation.faults)
        self.assertFalse(self.isolation.waiting)

    def test_existing_calendar_only_supplies_arrivals(self):
        configs=obtener_configuraciones_validacion()
        plan=Path(__file__).resolve().parents[1]/'configuracion/ensayo_cuatro_ac.json'
        rows=load_entries(plan,configs,12000)
        self.assertEqual([r[0] for r in rows],[0,5,10,15])
        self.assertEqual([r[-1] for r in rows],['SIM0001','SIM0002','SIM0016','SIM0017'])
        with self.assertRaises(ValueError):load_entries(plan,configs,600)

    def test_worker_confirms_without_duplicate_and_cancels_future(self):
        with TemporaryDirectory() as tmp, patch('entradas_programadas.SteveAdapter') as w, patch('entradas_programadas.SteveApiAdapter') as a:
            w.return_value.request.return_value=('', 'SIM1 SIM2')
            w.return_value.connected_stations.return_value={'A','B'}
            w.return_value.start.return_value={'status':'Accepted'}
            a.return_value.transactions.side_effect=[[],[],[{'charge_box_id':'A','evse_id':'1','id_tag':'SIM1','transaction_pk':'9'}]]
            done=Event()
            from entradas_programadas import append_json
            def journal(path,record):
                append_json(path,record)
                if record['event']=='confirmado':done.set()
            with patch('entradas_programadas.append_json',side_effect=journal):
                job=EntrySchedule([(0,'A','A',1,'SIM1'),(5,'B','B',1,'SIM2')],Path(tmp))
                job.start(time.monotonic())
                try:self.assertTrue(done.wait(2))
                finally:job.close()
                self.assertEqual(job.confirmed,1)
                self.assertIsNone(job.error)
                w.return_value.start.assert_called_once_with('A','SIM1',1)
