import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import websockets
from configuracion_evse import obtener_configuraciones_validacion
from confirmacion_continua import BackendSteVeContinuo
from equipo_ocpp import ejecutar_equipo
from evse import EVSE


class CierreYWatchdog(unittest.IsolatedAsyncioTestCase):
    def test_aislado_sin_medidas_no_confirma_cero(self):
        backend = BackendSteVeContinuo([{'id':'A','potencia_max_kw':7}], lambda e:None)
        backend.adapter = Mock()
        backend.adapter.transactions.return_value = []
        backend.missing_sessions['A'] = {'transaction_pk':'12'}
        backend.isolation.fail('A','sin evidencia')
        result = backend.zero()
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['unknown_connectors'],['A'])
        self.assertEqual(backend.held_power(),7)

    async def test_conserva_stop_hasta_respuesta(self):
        cfg = obtener_configuraciones_validacion()[0]
        ev = EVSE(cfg['id'],None,cfg)
        ev.transaccion_activa = 173
        ev.id_tag_activo = 'SIM0001'
        ev.energia_sesion_wh = 546
        ev.enviar_estado = AsyncMock()
        ev.call = AsyncMock(side_effect=[ConnectionError(),None,object()])
        for exc in (ConnectionError,RuntimeError):
            with self.assertRaises(exc):
                await ev.finalizar_carga()
            self.assertEqual(ev.transaccion_activa,173)
            self.assertEqual(ev.stop_pendiente['meter_stop'],546)
            self.assertEqual(ev.potencia_asignada_kw,0)
        await ev.finalizar_carga()
        self.assertIsNone(ev.stop_pendiente)
        self.assertIsNone(ev.transaccion_activa)
        self.assertEqual(ev.call.await_args_list[0],ev.call.await_args_list[-1])
        ev.enviar_estado.assert_awaited_with('Available')

    async def test_watchdog_tras_corte_en_boot(self):
        ready = asyncio.Event()
        boots = []
        async def server(ws):
            async for msg in ws:
                _,uid,action,body = json.loads(msg)
                reply = {}
                if action=='BootNotification':
                    boots.append(uid)
                    if len(boots)==1:
                        await ws.close(code=1011)
                        return
                    reply=dict(status='Accepted',interval=30,currentTime='2026-11-13T12:00:00Z')
                await ws.send(json.dumps([3,uid,reply]))
        async def watchdog(ev):
            ready.set()
            await asyncio.Event().wait()
        connect=websockets.connect
        cfg=obtener_configuraciones_validacion()[0]
        async with websockets.serve(server,'127.0.0.1',0,subprotocols=['ocpp1.6']) as srv:
            url='ws://127.0.0.1:'+str(srv.sockets[0].getsockname()[1])
            with patch('equipo_ocpp.websockets.connect',side_effect=lambda _,**kw:connect(url,**kw)), patch.object(EVSE,'vigilar_ordenes',watchdog):
                task=asyncio.create_task(ejecutar_equipo([cfg]))
                try:
                    await asyncio.wait_for(ready.wait(),45)
                    self.assertEqual(len(boots),2)
                finally:
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
