import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import cambio_vehiculo as mailbox
import plan_sesiones as plan

class MailboxTests(unittest.IsolatedAsyncioTestCase):
    async def test_transient_write_failure_recovers_and_cancel_stops(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);folder=root/'registros'/'vehiculos_control';folder.mkdir(parents=True)
            child=SimpleNamespace(transaccion_activa=None,inicio_programado=False,detencion_programada=False,stop_pendiente=None,soc_objetivo=90,config={})
            real=mailbox.write_json; failed=False
            def flaky(path,value):
                nonlocal failed
                if not failed:
                    failed=True
                    raise PermissionError('simulated sharing violation')
                real(path,value)
            with patch.object(mailbox,'ROOT',root),patch.object(mailbox,'DIRECTORY',folder),patch.object(mailbox,'write_json',flaky):
                task=asyncio.create_task(mailbox.serve(SimpleNamespace(connectors={1:child}),'TEST'))
                try:
                    for _ in range(40):
                        await asyncio.sleep(.05)
                        path=folder/'TEST.status.json'
                        if path.exists() and json.loads(path.read_text())['updated']>0:break
                    self.assertFalse(task.done())
                    self.assertGreater(json.loads(path.read_text())['updated'],0)
                    self.assertIn('PermissionError',(root/'registros/fallos_buzon_vehiculos.ndjson').read_text())
                    # A malformed request must not permanently kill the service.
                    (folder/'TEST.request.json').write_text('{broken')
                    await asyncio.sleep(1.8)
                    self.assertFalse(task.done())
                    self.assertLess(time.time()-json.loads(path.read_text())['updated'],1)
                    self.assertIn('JSONDecodeError',(root/'registros/fallos_buzon_vehiculos.ndjson').read_text())
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):await task
                self.assertEqual(json.loads(path.read_text())['updated'],0)

    async def test_preflight_rejects_stale_or_missing_connector(self):
        with tempfile.TemporaryDirectory() as d,patch.object(plan,'DIRECTORY',Path(d)):
            p=Path(d)/'TEST.status.json';c=[dict(equipment_id='TEST',connector_id=1)]
            p.write_text(json.dumps(dict(updated=0,connectors={})))
            with self.assertRaises(RuntimeError):plan.check_idle_simulators(c)
            p.write_text(json.dumps(dict(updated=time.time(),connectors={})))
            with self.assertRaises(RuntimeError):plan.check_idle_simulators(c)
            p.write_text(json.dumps(dict(updated=time.time(),connectors={'1':dict(transaction=None,busy=False)})))
            plan.check_idle_simulators(c)
