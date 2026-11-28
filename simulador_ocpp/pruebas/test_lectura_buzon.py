import json,tempfile,threading,time,unittest
from pathlib import Path
from unittest.mock import patch
from plan_sesiones import read_mailbox,check_idle_simulators
import plan_sesiones as module
from cambio_vehiculo import write_json

class Reads(unittest.TestCase):
    def test_permission_then_fresh_read(self):
        with patch.object(Path,'read_text',side_effect=[PermissionError('locked'),'{"updated": 123}']):
            self.assertEqual(read_mailbox(Path('state'))['updated'],123)
    def test_persistent_denial_bounded(self):
        start=time.monotonic()
        with patch.object(Path,'read_text',side_effect=PermissionError('locked')):
            with self.assertRaises(RuntimeError):read_mailbox(Path('state'),start+.1)
        self.assertLess(time.monotonic()-start,.5)
    def test_retry_never_accepts_stale_state(self):
        with patch.object(Path,'read_text',side_effect=[PermissionError(),json.dumps(dict(updated=0,connectors={}))]):
            with self.assertRaisesRegex(RuntimeError,'sin estado reciente'):
                check_idle_simulators([dict(equipment_id='TEST',connector_id=1)])
    def test_concurrent_atomic_writer_reader(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'state.json';write_json(p,dict(sequence=0,payload='x'*1000))
            errors=[]
            def writer():
                try:
                    for n in range(1,101):
                        end=time.monotonic()+2
                        while True:
                            try:write_json(p,dict(sequence=n,payload='x'*1000));break
                            except PermissionError:
                                if time.monotonic()>end:raise
                                time.sleep(.001)
                except Exception as exc:errors.append(exc)
            t=threading.Thread(target=writer);t.start();last=0;reads=0
            while t.is_alive():
                r=read_mailbox(p);self.assertGreaterEqual(r['sequence'],last);last=r['sequence']
                self.assertEqual(len(r['payload']),1000);reads+=1
            t.join();self.assertFalse(errors);self.assertEqual(read_mailbox(p)['sequence'],100)
            self.assertGreater(reads,0)
