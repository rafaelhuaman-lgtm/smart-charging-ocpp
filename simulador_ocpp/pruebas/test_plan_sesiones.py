import json
import threading
import time
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import plan_sesiones as module
from plan_sesiones import validate_events, EventScheduler, prepare_idle_vehicle
from configuracion_evse import obtener_configuraciones_validacion
from asignacion_inteligente import load_users
from datos_control import ROOT
import tempfile

class Tests(unittest.TestCase):
    def setUp(self):
        self.configs=obtener_configuraciones_validacion(simulation_path=ROOT/'configuracion/simulacion_nocturna.json')
        self.users=load_users()
        self.plan=json.loads((ROOT/'configuracion/ensayo_nocturno_continuo.json').read_text(encoding='utf-8'))
    def test_seven_sessions_continuous(self):
        e=self.plan['events'];active=validate_events(e,self.configs,self.users,None)
        self.assertIsNone(self.plan['duration_s'])
        self.assertEqual(sum(x[1]=='start' for x in e),7)
        self.assertEqual(len(active),4)
        self.assertEqual([x[0] for x in e[:4]],[0,5,10,15])
    def test_reject_overlap_and_private_access(self):
        e=deepcopy(self.plan['events']);e.insert(1,[1,'start','EVSE_01','SIM0001',55])
        with self.assertRaises(ValueError):validate_events(e,self.configs,self.users)
        with self.assertRaises(ValueError):validate_events([[0,'start','EVSE_01','SIM0004',50]],self.configs,self.users)
        with self.assertRaises(ValueError):validate_events([[0,'start','EVSE_01','SIM0001',90]],self.configs,self.users)
    def test_scheduler_does_not_block_control_and_keeps_order(self):
        entered=threading.Event();release=threading.Event();calls=[]
        def callback(e):
            calls.append(e);entered.set();release.wait(2)
        events=[[0,'start','A'],[0,'stop','A']];s=EventScheduler(events,callback)
        try:
            s.tick(0);self.assertTrue(entered.wait(2))
            s.tick(0);self.assertEqual(calls,[events[0]])
            release.set();s.future.result(2);s.tick(1);s.close()
            self.assertEqual(calls,events);self.assertEqual(s.index,2)
        finally:release.set();s.pool.shutdown(wait=True)
    def test_scheduler_surfaces_error(self):
        def callback(e):raise RuntimeError('rejected')
        s=EventScheduler([[0,'start','A']],callback);s.tick(0)
        with self.assertRaises(RuntimeError):s.close()
    def test_idle_battery_request_confirmed(self):
        c=self.configs[0]
        with tempfile.TemporaryDirectory() as d, patch.object(module,'DIRECTORY',Path(d)):
            folder=Path(d)
            status=dict(instance='instance',updated=time.time(),connectors={'1':dict(transaction=None,busy=False,target_soc=90,access=c['acceso'])})
            (folder/'EVSE_01.status.json').write_text(json.dumps(status))
            def simulator():
                request=folder/'EVSE_01.request.json'
                for _ in range(200):
                    if request.exists():
                        data=json.loads(request.read_text());self.assertEqual(data['soc'],55)
                        (folder/'EVSE_01.reply.json').write_text(json.dumps(dict(id=data['id'],ok=True)))
                        return
                    time.sleep(.01)
            t=threading.Thread(target=simulator);t.start()
            prepare_idle_vehicle(c,'SIM0001',55);t.join()
            status['connectors']['1']['transaction']=123
            (folder/'EVSE_01.status.json').write_text(json.dumps(status))
            with self.assertRaises(RuntimeError):prepare_idle_vehicle(c,'SIM0001',55)
