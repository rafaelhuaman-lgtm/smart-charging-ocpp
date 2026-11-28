"""Una conexion OCPP por equipo; estado y tareas independientes por conector."""
import asyncio
import websockets
from ocpp.routing import on
from ocpp.v16 import ChargePoint, call_result
from ocpp.v16.enums import Action
from evse import EVSE
from salida_async import emit as print


class EquipoOCPP(ChargePoint):
    def __init__(self, station, connection, configs):
        super().__init__(station, connection)
        self.connectors = {}
        self.maximum = configs[0]['equipment_max_kw']
        self.slots = configs[0]['max_active_connectors']
        for cfg in configs:
            child = EVSE(cfg['id'], connection, cfg)
            child.call = self.call  # Una cola/lock de transporte, no conexiones duplicadas.
            child.equipment = self
            self.connectors[child.connector_id] = child

    def accepts_power(self, connector, power):
        powers = [power if n == connector else c.potencia_asignada_kw for n,c in self.connectors.items()]
        return sum(powers) <= self.maximum + 1e-8 and sum(p > 0 for p in powers) <= self.slots

    @on(Action.remote_start_transaction)
    async def remote_start(self, id_tag, connector_id=None, **kwargs):
        # Sin conector explicito solo se acepta si no hay ambiguedad.
        if connector_id is None and len(self.connectors) == 1:
            connector_id = next(iter(self.connectors))
        child = self.connectors.get(connector_id)
        if child is None:
            return call_result.RemoteStartTransaction(status='Rejected')
        return await child.recibir_inicio_remoto(id_tag, connector_id, **kwargs)

    @on(Action.remote_stop_transaction)
    async def remote_stop(self, transaction_id, **kwargs):
        for child in self.connectors.values():
            if child.transaccion_activa == transaction_id:
                return await child.recibir_detencion_remota(transaction_id, **kwargs)
        return call_result.RemoteStopTransaction(status='Rejected')

    @on(Action.set_charging_profile)
    async def profile(self, connector_id, cs_charging_profiles, **kwargs):
        child = self.connectors.get(connector_id)
        if child is None:
            return call_result.SetChargingProfile(status='Rejected')
        return await child.recibir_set_charging_profile(connector_id, cs_charging_profiles, **kwargs)

    @on(Action.get_configuration)
    async def configuration(self, key=None, **kwargs):
        response = await next(iter(self.connectors.values())).recibir_get_configuration(key)
        for item in response.configuration_key:
            if item['key'] == 'NumberOfConnectors':
                item['value'] = str(len(self.connectors))
            if item['key'] in ('MeterValuesSampledData','StopTxnSampledData'):
                values = item['value'].split(',')
                if any(c.config['reporta_soc'] for c in self.connectors.values()) and 'SoC' not in values:
                    values.append('SoC')
                item['value'] = ','.join(values)
        return response

    async def shutdown(self):
        tasks=[]
        for child in self.connectors.values():
            child.potencia_asignada_kw=0.0
            for name in ('tarea_carga','tarea_watchdog','tarea_heartbeat','tarea_inicio','tarea_detencion'):
                task=getattr(child,name,None)
                if task:
                    task.cancel();tasks.append(task)
        await asyncio.gather(*tasks,return_exceptions=True)


async def esperar_carga_estable(equipment):
    # Empezar la prueba solamente si ya hay consumo observable.
    loop = asyncio.get_running_loop()
    since = None
    while True:
        charging = any(c.transaccion_activa is not None and c.potencia_real_kw() > 0
                       for c in equipment.connectors.values())
        if charging:
            if since is None:
                since = loop.time()
            if loop.time() - since >= 30:
                return
        else:
            since = None
        await asyncio.sleep(.5)


async def ejecutar_equipo(configs, corte_s=None):
    station=configs[0]['equipment_id']
    url=f'ws://127.0.0.1:8180/steve/websocket/CentralSystemService/{station}'
    # OCPP JSON no necesita compresion; evitar negociar extensiones de trama
    # reduce problemas de interoperabilidad. No cambia plazos ni confirmaciones.
    retained = None
    equipment = None
    try:
        while True:
            try:
                async with websockets.connect(url, subprotocols=['ocpp1.6'], compression=None,
                                              ping_interval=20, ping_timeout=20, close_timeout=10) as socket:
                    if socket.subprotocol != 'ocpp1.6':
                        raise RuntimeError('SteVe no negocio ocpp1.6')
                    equipment = EquipoOCPP(station, socket, configs)
                    if retained is not None:
                        equipment.connectors = retained
                        for child in retained.values():
                            child.call = equipment.call
                            child.equipment = equipment
                    receiver = asyncio.create_task(equipment.start())
                    trigger = None
                    vehicle_control = None
                    try:
                        first = next(iter(equipment.connectors.values()))
                        response = await first.enviar_boot()
                        if response.status != 'Accepted':
                            raise RuntimeError('BootNotification rechazado')
                        for child in equipment.connectors.values():
                            if child.tarea_watchdog is None or child.tarea_watchdog.done():
                                child.tarea_watchdog = asyncio.create_task(child.vigilar_ordenes())
                            if child.stop_pendiente is not None or child.detencion_programada:
                                try:
                                    await child.finalizar_carga()
                                finally:
                                    child.detencion_programada = False
                            elif child.transaccion_activa is not None:
                                child.integrar_energia()
                                await child.enviar_estado('SuspendedEV' if child.soc_actual >= child.soc_objetivo
                                                          else 'SuspendedEVSE' if child.potencia_asignada_kw == 0
                                                          else 'Charging')
                                child.tarea_carga = asyncio.create_task(child.ejecutar_carga())
                            else:
                                await child.enviar_estado('Available')
                        first.tarea_heartbeat = asyncio.create_task(first.enviar_heartbeat())
                        print(station, 'conectado, transacciones:', [c.transaccion_activa for c in equipment.connectors.values()])
                        from cambio_vehiculo import serve
                        vehicle_control = asyncio.create_task(serve(equipment, station))
                        if corte_s is None or retained is not None:
                            await receiver
                            return
                        trigger = asyncio.create_task(esperar_carga_estable(equipment))
                        await asyncio.wait((receiver, trigger), return_when=asyncio.FIRST_COMPLETED)
                        if receiver.done():
                            await receiver
                            return
                        await trigger
                        retained = equipment.connectors
                        # Pausar solo los emisores de red. El watchdog local sigue activo.
                        senders = [task for c in retained.values() for task in (c.tarea_carga, c.tarea_heartbeat) if task]
                        for task in senders:
                            task.cancel()
                        await asyncio.gather(*senders, return_exceptions=True)
                        await socket.close(reason='Ensayo local de aislamiento')
                    finally:
                        tasks = [receiver] if trigger is None else [receiver, trigger]
                        if vehicle_control is not None:
                            tasks.append(vehicle_control)
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
            except (websockets.exceptions.ConnectionClosed, OSError, asyncio.TimeoutError) as exc:
                if equipment is not None:
                    retained = equipment.connectors
                    for child in retained.values():
                        child.integrar_energia()
                    senders = [task for c in retained.values() for task in
                               (c.tarea_carga, c.tarea_heartbeat, c.tarea_inicio, c.tarea_detencion)
                               if task and not task.done()]
                    for task in senders:
                        task.cancel()
                    await asyncio.gather(*senders, return_exceptions=True)
                from datos_control import ROOT, append_json, iso
                import time
                append_json(ROOT/'registros/reconexiones_evses.ndjson', dict(
                    wall_utc=iso(time.time()), equipment_id=station, error=str(exc),
                    event='reintento_conexion', retry_s=5))
                print(station, 'enlace perdido; reconexion en 5 s:', str(exc))
                await asyncio.sleep(5)
                continue
            print(station, 'CORTE DE PRUEBA (s):', corte_s)
            await asyncio.sleep(corte_s)
    finally:
        if equipment is not None:
            await equipment.shutdown()
