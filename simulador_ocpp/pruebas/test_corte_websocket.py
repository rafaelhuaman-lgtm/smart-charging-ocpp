"""Retomar una sesion en dos WebSockets reales contra un CSMS local de prueba."""
import asyncio
import json
import unittest
from unittest.mock import patch

import websockets
from equipo_ocpp import ejecutar_equipo
from configuracion_evse import obtener_configuraciones_validacion


class CorteControlado(unittest.IsolatedAsyncioTestCase):
    async def test_reconexion_conserva_transaccion_contador_y_watchdog(self):
        cfg = dict(obtener_configuraciones_validacion()[0], intervalo_medicion_segundos=.2, watchdog_s=1)
        open_socket = websockets.connect
        first_measure = asyncio.Event()
        recovered = asyncio.Event()
        samples, starts, stops, boots = [], [], [], []
        connections = []
        unexpected = getattr(self, "unexpected", False)

        async def central(ws):
            connections.append(ws)
            link = len(connections)
            async for raw in ws:
                data = json.loads(raw)
                if data[0] != 2:
                    continue
                _, uid, action, body = data
                reply = {}
                if action == 'BootNotification':
                    boots.append(link)
                    reply = dict(status='Accepted', interval=30, currentTime='2026-11-11T12:00:00Z')
                if action == 'StartTransaction':
                    starts.append(link)
                    reply = dict(transactionId=173, idTagInfo={'status':'Accepted'})
                if action == 'StopTransaction':
                    stops.append(link)
                if action == 'MeterValues':
                    values = {v['measurand']:float(v['value']) for v in body['meterValue'][0]['sampledValue']}
                    samples.append((link,body['transactionId'],values['Energy.Active.Import.Register'],values['Power.Active.Import']))
                await ws.send(json.dumps([3,uid,reply]))
                if action == 'BootNotification' and link == 1:
                    await ws.send(json.dumps([2,'inicio','RemoteStartTransaction',{'idTag':cfg['demo_id_tag'],'connectorId':1}]))
                if action == 'StatusNotification' and body['status']=='Charging' and link==1:
                    profile = dict(chargingProfileId=1,stackLevel=1,transactionId=173,
                        chargingProfilePurpose='TxProfile',chargingProfileKind='Relative',
                        chargingSchedule={'chargingRateUnit':'W','chargingSchedulePeriod':[{'startPeriod':0,'limit':6000}]})
                    await ws.send(json.dumps([2,'limite','SetChargingProfile',{'connectorId':1,'csChargingProfiles':profile}]))
                if action == 'MeterValues':
                    if link==1 and samples[-1][3]>0 and samples[-1][2]>0:
                        first_measure.set()
                        if unexpected:
                            await ws.close(code=1011,reason='Fallo de enlace de prueba')
                    if link==2: recovered.set()

        async def trigger(equipment):
            await first_measure.wait()

        async with websockets.serve(central,'127.0.0.1',0,subprotocols=['ocpp1.6']) as server:
            url='ws://127.0.0.1:'+str(server.sockets[0].getsockname()[1])
            with patch('equipo_ocpp.websockets.connect',side_effect=lambda _,**kw:open_socket(url,**kw)), \
                 patch('equipo_ocpp.esperar_carga_estable',side_effect=trigger):
                runner=asyncio.create_task(ejecutar_equipo([cfg],None if unexpected else 1.5))
                try:
                    await asyncio.wait_for(recovered.wait(),10)
                finally:
                    runner.cancel()
                    await asyncio.gather(runner,return_exceptions=True)
        self.assertEqual(boots,[1,2])
        self.assertEqual(starts,[1])
        self.assertEqual(stops,[])
        self.assertEqual({s[1] for s in samples},{173})
        self.assertGreaterEqual(samples[-1][2],max(s[2] for s in samples if s[0]==1))
        self.assertEqual(samples[-1][3],0)

    async def test_desconexion_inesperada_reconecta_misma_sesion(self):
        self.unexpected = True
        await self.test_reconexion_conserva_transaccion_contador_y_watchdog()
