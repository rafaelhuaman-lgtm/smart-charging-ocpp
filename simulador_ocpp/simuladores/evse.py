import asyncio
import time
import math
from datetime import datetime, timezone

from ocpp.routing import on
from ocpp.v16 import ChargePoint as ChargePoint16
from ocpp.v16 import call, call_result
from ocpp.v16.enums import Action
from acceso import motivo_denegacion
from modelo_aceptacion import acceptance_limit
from salida_async import emit as print


# ============================================================
# La configuración se entrega desde configuracion_evse.py y evses_validacion.py.
# Este archivo contiene únicamente la lógica reutilizable.
# ============================================================

def fecha_ocpp():
    """
    Devuelve fecha y hora UTC en formato ISO 8601.
    """

    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class EVSE(ChargePoint16):

    def __init__(self, charge_point_id, connection, config):
        super().__init__(charge_point_id, connection)

        self.config = config
        self.connector_id = config.get("connector_id", 1)
        self.equipment = None
        self.tarea_inicio = None
        self.tarea_detencion = None
        self.evse_id = charge_point_id
        self.transaccion_activa = None
        self.potencia_asignada_kw = 0.0
        self.id_tag_activo = None
        self.tarea_carga = None
        self.tarea_heartbeat = None
        self.tarea_watchdog = None
        self.stop_pendiente = None
        self.estado_actual = "Available"

        self.capacidad_bateria_kwh = float(config["capacidad_kwh"])
        self.soc_actual = float(config["soc_inicial"])
        self.soc_objetivo = float(config.get("soc_objetivo", 100.0))
        self.potencia_max_kw = float(config["potencia_max_kw"])
        # Potencia nominal o límite físico del EVSE.
        self.potencia_carga_kw = self.potencia_max_kw
        # Potencia dinámica asignada por Smart Charging.
        self.potencia_asignada_kw = float(config.get('potencia_inicial_kw', self.potencia_max_kw))
        self.watchdog_s = float(config.get('watchdog_s', 0))
        self.ultimo_perfil_monotonic = time.monotonic()
        # Identificador del último perfil OCPP recibido.
        self.perfil_carga_id = None

        self.intervalo_medicion_segundos = float(
            config.get("intervalo_medicion_segundos", 5)
        )
        self.intervalo_heartbeat_segundos = float(
            config.get("intervalo_heartbeat_segundos", 30)
        )
        self.factor_aceleracion = float(
            config.get("factor_aceleracion", 60.0)
        )
        self.eficiencia_carga = float(
            config.get("eficiencia_carga", 0.92)
        )

        self.energia_sesion_wh = 0.0
        self.energia_monotonic = None
        self.tiempo_sesion_simulado_s = 0.0
        self.inicio_programado = False
        self.detencion_programada = False

    # ========================================================
    # CÁLCULOS DE BATERÍA
    # ========================================================

    def energia_bateria_kwh(self):
        """
        Energía actualmente almacenada en la batería.
        """

        return (
            self.soc_actual
            / 100.0
            * self.capacidad_bateria_kwh
        )

    def potencia_real_kw(self):
        """Lectura de potencia: limitada por EVSE, orden y aceptacion EV independiente."""
        if self.watchdog_s and time.monotonic() - self.ultimo_perfil_monotonic > self.watchdog_s:
            return 0.0
        return min(self.potencia_asignada_kw, self.potencia_max_kw,
                   acceptance_limit(self.config, self.soc_actual, self.soc_objetivo, self.tiempo_sesion_simulado_s))

    def integrar_energia(self, now=None):
        """Integrar antes de cada cambio de permiso; subdividir aceptacion a <=1 s real."""
        now = time.monotonic() if now is None else now
        previous = self.energia_monotonic
        self.energia_monotonic = now
        if previous is None or self.transaccion_activa is None or now <= previous:
            return
        end = min(now,self.ultimo_perfil_monotonic+self.watchdog_s) if self.watchdog_s else now
        current = previous
        while current < now:
            step = min(1.0, now-current)
            active = max(0.0,min(current+step,end)-current)
            power = min(self.potencia_asignada_kw,self.potencia_max_kw,
                acceptance_limit(self.config,self.soc_actual,self.soc_objetivo,self.tiempo_sesion_simulado_s))
            energy = power*active*self.factor_aceleracion/3600
            if self.eficiencia_carga > 0:
                energy = min(energy,max(0,self.energia_faltante_kwh())/self.eficiencia_carga)
            self.energia_sesion_wh += energy*1000
            self.soc_actual = min(self.soc_objetivo,self.soc_actual+energy*self.eficiencia_carga/self.capacidad_bateria_kwh*100)
            self.tiempo_sesion_simulado_s += step*self.factor_aceleracion
            current += step

    def energia_objetivo_kwh(self):
        """
        Energía correspondiente al SOC objetivo.
        """

        return (
            self.soc_objetivo
            / 100.0
            * self.capacidad_bateria_kwh
        )

    def energia_faltante_kwh(self):
        """
        Energía que falta para alcanzar el SOC objetivo.
        """

        faltante = (
            self.energia_objetivo_kwh()
            - self.energia_bateria_kwh()
        )

        return max(0.0, faltante)

    def mostrar_datos_bateria(self):
        """
        Muestra en la terminal los datos principales.
        """

        print("\nDatos del vehículo:")
        print(
            f"Capacidad de batería: "
            f"{self.capacidad_bateria_kwh:.2f} kWh"
        )
        print(f"SOC actual: {self.soc_actual:.2f} %")
        print(f"SOC objetivo: {self.soc_objetivo:.2f} %")
        print(
            f"Energía almacenada: "
            f"{self.energia_bateria_kwh():.2f} kWh"
        )
        print(
            f"Energía faltante: "
            f"{self.energia_faltante_kwh():.2f} kWh"
        )
        print(
            f"Potencia de carga: "
            f"{self.potencia_carga_kw:.2f} kW"
        )

    # ========================================================
    # REGISTRO Y ESTADO DEL EVSE
    # ========================================================

    async def enviar_boot(self):
        """
        Registra el EVSE en SteVe.
        """

        print("\nEnviando BootNotification...")

        solicitud = call.BootNotification(
            charge_point_vendor="SimuladorPython",
            charge_point_model="EVSE_SOC",
            firmware_version="2.0"
        )

        respuesta = await self.call(solicitud)

        print("BootNotification respondido por SteVe")
        print("Estado:", respuesta.status)

        print(
            "Intervalo solicitado:",
            getattr(respuesta, "interval", "No informado"),
            "segundos"
        )

        return respuesta

    async def enviar_estado(self, estado):
        """
        Envía StatusNotification al CSMS.
        """

        self.estado_actual = estado

        solicitud = call.StatusNotification(
            connector_id=self.connector_id,
            error_code="NoError",
            status=estado,
            timestamp=fecha_ocpp()
        )

        await self.call(solicitud)

        print(f"Estado enviado: {estado}")

    async def enviar_heartbeat(self):
        """
        Informa periódicamente a SteVe que el EVSE sigue conectado.
        """

        while True:
            try:
                await asyncio.sleep(
                    self.intervalo_heartbeat_segundos
                )

                respuesta = await self.call(
                    call.Heartbeat()
                )

                print(
                    f"\n[{self.evse_id}] Heartbeat enviado. "
                    f"Hora del servidor: {respuesta.current_time}"
                    )


            except asyncio.CancelledError:
                print("Tarea de Heartbeat finalizada.")
                raise

            except ConnectionClosed:
                print(
                    "Heartbeat detenido: "
                    "la conexión fue cerrada."
                )
                return

            except Exception as error:
                print("Error enviando Heartbeat:", error)

    # ========================================================
    # INICIO DE CARGA
    # ========================================================

    async def iniciar_carga_con_retraso(self, id_tag):
        """
        Espera antes de comenzar para responder primero
        RemoteStartTransaction Accepted a SteVe.
        """

        await asyncio.sleep(1)

        try:
            await self.iniciar_carga(id_tag)

        except Exception as error:
            print("\nError al iniciar la carga:", error)

            self.transaccion_activa = None
            self.potencia_asignada_kw = 0.0
            self.id_tag_activo = None

            try:
                await self.enviar_estado("Available")
            except Exception:
                pass

        finally:
            self.inicio_programado = False

    async def iniciar_carga(self, id_tag):
        """
        Inicia una nueva sesión de carga.
        """

        reason = motivo_denegacion(self.config, id_tag, self.transaccion_activa is not None)
        if reason:
            print('Conexion no iniciada:', reason)
            return
        if self.transaccion_activa is not None:
            print(
                "No se puede iniciar:",
                "ya existe una transacción activa."
            )
            return

        if self.soc_actual >= self.soc_objetivo:
            print("\nNo se puede comenzar la carga.")
            print("La batería ya alcanzó el SOC objetivo.")
            await self.enviar_estado("Available")
            return

        self.potencia_asignada_kw = 0.0
        self.id_tag_activo = id_tag
        self.energia_sesion_wh = 0.0
        self.energia_monotonic = None
        self.tiempo_sesion_simulado_s = 0.0
        self.detencion_programada = False

        print("\nIniciando proceso de carga...")
        print("OCPP ID Tag:", id_tag)

        self.mostrar_datos_bateria()

        await self.enviar_estado("Preparing")

        solicitud = call.StartTransaction(
            connector_id=self.connector_id,
            id_tag=id_tag,
            meter_start=0,
            timestamp=fecha_ocpp()
        )

        respuesta = await self.call(solicitud)

        if getattr(respuesta, 'id_tag_info', {}).get('status') != 'Accepted':
            self.id_tag_activo = None
            await self.enviar_estado('Available')
            print('Inicio rechazado por SteVe; no se inicia carga.')
            return

        transaction_id = getattr(
            respuesta,
            "transaction_id",
            None
        )

        if transaction_id is None:
            print(
                "SteVe no entregó un Transaction ID."
            )

            await self.enviar_estado("Available")
            return

        self.transaccion_activa = int(transaction_id)
        self.energia_monotonic = time.monotonic()

        print("\nStartTransaction aceptado.")
        print(
            "Transaction ID:",
            self.transaccion_activa
        )

        await self.enviar_estado("Charging")

        self.tarea_carga = asyncio.create_task(
            self.ejecutar_carga()
        )

    # ========================================================
    # SIMULACIÓN DE LA CARGA
    # ========================================================

    async def vigilar_ordenes(self):
        """Proteccion local independiente de las esperas de MeterValues/Heartbeat."""
        while True:
            await asyncio.sleep(min(1.0, self.watchdog_s / 4) if self.watchdog_s > 0 else 1.0)
            if (self.watchdog_s > 0 and self.transaccion_activa is not None
                    and time.monotonic() - self.ultimo_perfil_monotonic >= self.watchdog_s):
                self.integrar_energia()
                previous_limit = self.potencia_asignada_kw
                self.potencia_asignada_kw = 0.0
                if previous_limit > 0:
                    from datos_control import ROOT, append_json
                    try:
                        append_json(ROOT/'registros/watchdog_evses.ndjson',dict(
                            wall_utc=fecha_ocpp(),box=self.evse_id,transaction_id=self.transaccion_activa,
                            event='watchdog_expired',previous_limit_kw=previous_limit))
                    except OSError as exc:
                        print(f'[{self.evse_id}] No se pudo registrar el watchdog: {exc}')

    async def ejecutar_carga(self):
        """
        Calcula energía y SOC durante la sesión.
        """

        print("\nComenzando simulación de batería...")

        try:
            while self.transaccion_activa is not None:

                await asyncio.sleep(
                    self.intervalo_medicion_segundos
                )

                if self.transaccion_activa is None:
                    break

                self.integrar_energia()

                await self.enviar_meter_values()

                print(f"\n[{self.evse_id}] Medición de carga:")
                print(
                    f"[{self.evse_id}] Potencia aplicada: "
                    f"{self.potencia_real_kw():.2f} kW"
                )
                print(
                    f"Energía de la sesión: "
                    f"{self.energia_sesion_wh:.2f} Wh"
                )
                print(
                    f"SOC actual: "
                    f"{self.soc_actual:.2f} %"
                )
                print(
                    f"Energía faltante: "
                    f"{self.energia_faltante_kwh():.2f} kWh"
                )

                # Carga terminada no equivale a desconexion: el punto sigue ocupado.
                if self.soc_actual >= self.soc_objetivo:
                    print(
                        "\nSOC objetivo alcanzado."
                    )
                    print(
                        "Sin consumo; conector ocupado hasta finalizar la sesión."
                    )

                    self.potencia_asignada_kw = 0.0
                    if self.estado_actual != 'SuspendedEV':
                        await self.enviar_estado('SuspendedEV')

        except asyncio.CancelledError:
            print("Tarea de carga detenida.")
            raise

        except ConnectionClosed:
            print(
                "No se pueden enviar mediciones:",
                "la conexión fue cerrada."
            )

        except Exception as error:
            print(
                "Error durante la simulación de carga:",
                error
            )

    async def enviar_meter_values(self):
        """
        Envía a SteVe:
        - energía acumulada de la sesión;
        - potencia activa;
        - SOC de la batería.
        """

        if self.transaccion_activa is None:
            return

        energia_entera_wh = int(
            round(self.energia_sesion_wh)
        )

        potencia_w = int(round(self.potencia_real_kw() * 1000.0))

        soc_redondeado = round(
            self.soc_actual,
            2
        )

        solicitud = call.MeterValues(
            connector_id=self.connector_id,
            transaction_id=self.transaccion_activa,
            meter_value=[
                {
                    "timestamp": fecha_ocpp(),
                    "sampled_value": [
                        {
                            "value": str(
                                energia_entera_wh
                            ),
                            "context": "Sample.Periodic",
                            "format": "Raw",
                            "measurand":
                                "Energy.Active.Import.Register",
                            "location": "Outlet",
                            "unit": "Wh"
                        },
                        {
                            "value": str(potencia_w),
                            "context": "Sample.Periodic",
                            "format": "Raw",
                            "measurand": "Power.Active.Import",
                            "location": "Outlet",
                            "unit": "W"
                        },
                        {
                            "value": str(soc_redondeado),
                            "context": "Sample.Periodic",
                            "format": "Raw",
                            "measurand": "SoC",
                            "location": "EV",
                            "unit": "Percent"
                        }
                    ]
                }
            ]
        )

        if not self.config.get('reporta_soc', False):
            solicitud.meter_value[0]['sampled_value'] = [
                v for v in solicitud.meter_value[0]['sampled_value'] if v['measurand'] != 'SoC'
            ]

        await self.call(solicitud)

        print(
            "MeterValues enviado correctamente."
        )

    # ========================================================
    # FINALIZACIÓN DE CARGA
    # ========================================================

    async def finalizar_carga_con_retraso(
        self,
        motivo="Remote"
    ):
        """
        Permite contestar primero RemoteStopTransaction.
        """

        await asyncio.sleep(1)

        try:
            await self.finalizar_carga(
                motivo=motivo
            )

        except Exception as error:
            print(
                "\nError al finalizar la carga:",
                error
            )

        finally:
            self.detencion_programada = False

    async def finalizar_carga(
        self,
        motivo="Remote"
    ):
        """
        Finaliza la sesión y envía StopTransaction.
        """

        if self.transaccion_activa is None:
            print(
                "No existe una transacción activa "
                "para detener."
            )
            return

        transaction_id = self.transaccion_activa
        id_tag = self.id_tag_activo

        self.integrar_energia()
        energia_final_wh = int(
            round(self.energia_sesion_wh)
        )

        if self.stop_pendiente is None:
            self.stop_pendiente = dict(transaction_id=transaction_id, meter_stop=energia_final_wh,
                                       timestamp=fecha_ocpp(), reason=motivo)
            if id_tag is not None:
                self.stop_pendiente['id_tag'] = id_tag
        self.potencia_asignada_kw = 0.0

        print("\nFinalizando carga...")
        print("Transaction ID:", transaction_id)
        print(
            "Energía final:",
            energia_final_wh,
            "Wh"
        )
        print(
            "SOC final:",
            f"{self.soc_actual:.2f} %"
        )
        print("Motivo de término:", motivo)

        tarea_actual = asyncio.current_task()

        if (
            self.tarea_carga is not None
            and self.tarea_carga is not tarea_actual
            and not self.tarea_carga.done()
        ):
            self.tarea_carga.cancel()

            try:
                await self.tarea_carga
            except asyncio.CancelledError:
                pass

        self.tarea_carga = None

        await self.enviar_estado("Finishing")

        respuesta = await self.call(call.StopTransaction(**self.stop_pendiente))
        if respuesta is None:
            raise RuntimeError("StopTransaction sin confirmacion; cierre pendiente")
        self.stop_pendiente = None
        self.transaccion_activa = None
        self.id_tag_activo = None

        print(
            "StopTransaction enviado correctamente."
        )

        await self.enviar_estado("Available")

        print("Carga finalizada.")
        print(
            "EVSE disponible para una nueva sesión."
        )

    # ========================================================
    # MENSAJES RECIBIDOS DESDE STEVE
    # ========================================================

    @on(Action.remote_start_transaction)
    async def recibir_inicio_remoto(
        self,
        id_tag,
        connector_id=None,
        charging_profile=None,
        **kwargs
    ):
        """
        Atiende RemoteStartTransaction.
        """

        print(
            "\nOrden RemoteStartTransaction recibida"
        )
        print("OCPP ID Tag:", id_tag)
        print("Connector ID:", connector_id)

        reason = motivo_denegacion(self.config, id_tag,
                                  self.transaccion_activa is not None or self.inicio_programado)
        if connector_id not in (None, self.connector_id) or reason:
            print('Conexion no iniciada:', reason or 'conector_no_disponible')
            return call_result.RemoteStartTransaction(status='Rejected')

        if (
            self.transaccion_activa is not None
            or self.inicio_programado
        ):
            print(
                "RemoteStartTransaction rechazado:",
                "ya existe una carga activa "
                "o programada."
            )

            return call_result.RemoteStartTransaction(
                status="Rejected"
            )

        if self.soc_actual >= self.soc_objetivo:
            print(
                "RemoteStartTransaction rechazado:",
                "el SOC objetivo ya fue alcanzado."
            )

            return call_result.RemoteStartTransaction(
                status="Rejected"
            )

        self.inicio_programado = True

        self.tarea_inicio = asyncio.create_task(
            self.iniciar_carga_con_retraso(
                id_tag
            )
        )

        print(
            "RemoteStartTransaction aceptado."
        )

        return call_result.RemoteStartTransaction(
            status="Accepted"
        )

    @on(Action.remote_stop_transaction)
    async def recibir_detencion_remota(
        self,
        transaction_id,
        **kwargs
    ):
        """
        Atiende RemoteStopTransaction.
        """

        print(
            "\nOrden RemoteStopTransaction recibida"
        )
        print(
            "Transaction ID solicitado:",
            transaction_id
        )
        print(
            "Transaction ID activo:",
            self.transaccion_activa
        )

        try:
            transaction_id_solicitado = int(
                transaction_id
            )

        except (TypeError, ValueError):
            print("Transaction ID inválido.")

            return call_result.RemoteStopTransaction(
                status="Rejected"
            )

        if self.transaccion_activa is None:
            print(
                "RemoteStopTransaction rechazado:",
                "no existe una transacción activa."
            )

            return call_result.RemoteStopTransaction(
                status="Rejected"
            )

        if self.detencion_programada:
            print(
                "RemoteStopTransaction rechazado:",
                "la detención ya está programada."
            )

            return call_result.RemoteStopTransaction(
                status="Rejected"
            )

        if transaction_id_solicitado != int(
            self.transaccion_activa
        ):
            print(
                "RemoteStopTransaction rechazado:",
                "el Transaction ID no coincide."
            )

            return call_result.RemoteStopTransaction(
                status="Rejected"
            )

        self.detencion_programada = True

        self.tarea_detencion = asyncio.create_task(
            self.finalizar_carga_con_retraso(
                motivo="Remote"
            )
        )

        print(
            "RemoteStopTransaction aceptado."
        )

        return call_result.RemoteStopTransaction(
            status="Accepted"
        )


    # ========================================================
    # SET CHARGING PROFILE
    # ========================================================
    @on(Action.set_charging_profile)
    async def recibir_set_charging_profile(
        self,
        connector_id,
        cs_charging_profiles,
        **kwargs
    ):
        """
        Recibe desde SteVe un límite dinámico de carga.
        """

        if self.stop_pendiente is not None or self.detencion_programada:
            return call_result.SetChargingProfile(status='Rejected')
        print(
            f"\n[{self.evse_id}] "
            "SetChargingProfile recibido"
        )
        print(
            f"[{self.evse_id}] Connector ID: "
            f"{connector_id}"
        )

        try:
            perfil_id = cs_charging_profiles.get(
                "charging_profile_id"
            )
            if connector_id != self.connector_id:
                return call_result.SetChargingProfile(status="Rejected")
            profile_tx = cs_charging_profiles.get('transaction_id')
            if profile_tx is not None and profile_tx != self.transaccion_activa:
                return call_result.SetChargingProfile(status="Rejected")

            schedule = cs_charging_profiles.get(
                "charging_schedule",
                {}
            )

            unidad = schedule.get(
                "charging_rate_unit"
            )

            periodos = schedule.get(
                "charging_schedule_period",
                []
            )

            if not periodos:
                print(
                    f"[{self.evse_id}] Perfil rechazado: "
                    "no contiene períodos."
                )

                return call_result.SetChargingProfile(
                    status="Rejected"
                )

            limite = float(
                periodos[0]["limit"]
            )

            if not math.isfinite(limite) or limite < 0:
                print(
                    f"[{self.evse_id}] Perfil rechazado: "
                    "el límite no puede ser negativo."
                )

                return call_result.SetChargingProfile(
                    status="Rejected"
                )

            if unidad == "W":
                potencia_solicitada_kw = (
                    limite / 1000.0
                )

            elif unidad == "A":
                # Aproximación monofásica a 230 V.
                potencia_solicitada_kw = (
                    limite * 230.0 / 1000.0
                )

            else:
                print(
                    f"[{self.evse_id}] Perfil rechazado: "
                    f"unidad no soportada: {unidad}"
                )

                return call_result.SetChargingProfile(
                    status="Rejected"
                )

            # Nunca se supera el límite físico del EVSE.
            potencia_aplicada_kw = min(
                potencia_solicitada_kw,
                self.potencia_max_kw
            )

            if self.equipment and not self.equipment.accepts_power(self.connector_id, potencia_aplicada_kw):
                return call_result.SetChargingProfile(status="Rejected")
            self.integrar_energia()
            self.potencia_asignada_kw = potencia_aplicada_kw

            self.perfil_carga_id = perfil_id
            self.ultimo_perfil_monotonic = time.monotonic()

            print(
                f"[{self.evse_id}] Perfil aceptado."
            )
            print(
                f"[{self.evse_id}] Perfil ID: "
                f"{self.perfil_carga_id}"
            )
            print(
                f"[{self.evse_id}] Potencia solicitada: "
                f"{potencia_solicitada_kw:.2f} kW"
            )
            print(
                f"[{self.evse_id}] Potencia máxima física: "
                f"{self.potencia_max_kw:.2f} kW"
            )
            print(
                f"[{self.evse_id}] Potencia aplicada: "
                f"{self.potencia_asignada_kw:.2f} kW"
            )

            return call_result.SetChargingProfile(
                status="Accepted"
            )

        except (
            KeyError,
            TypeError,
            ValueError,
            AttributeError
        ) as error:
            print(
                f"[{self.evse_id}] Perfil rechazado: "
                f"{error}"
            )

            return call_result.SetChargingProfile(
                status="Rejected"
            )




    # ========================================================
    # GET CONFIGURATION
    # ========================================================

    @on(Action.get_configuration)
    async def recibir_get_configuration(
        self,
        key=None,
        **kwargs
    ):
        """
        Entrega parámetros y capacidades del EVSE.
        """

        print("\nGetConfiguration recibido.")
        print("Claves solicitadas:", key)

        configuraciones = [
            {
                "key": "HeartbeatInterval",
                "readonly": False,
                "value": str(
                    self.intervalo_heartbeat_segundos
                )
            },
            {
                "key": "MeterValueSampleInterval",
                "readonly": False,
                "value": str(
                    self.intervalo_medicion_segundos
                )
            },
            {
                "key": "NumberOfConnectors",
                "readonly": True,
                "value": "1"
            },
            {
                "key": "SupportedFeatureProfiles",
                "readonly": True,
                "value": (
                    "Core,"
                    "SmartCharging,"
                    "RemoteTrigger"
                )
            },
            {
                "key": "MeterValuesSampledData",
                "readonly": False,
                "value": (
                    "Energy.Active.Import.Register,"
                    "Power.Active.Import,"
                    "SoC"
                )
            },
            {
                "key": "StopTxnSampledData",
                "readonly": False,
                "value": (
                    "Energy.Active.Import.Register,"
                    "SoC"
                )
            }
        ]

        if not self.config.get('reporta_soc', False):
            for item in configuraciones:
                if item['key'] in ('MeterValuesSampledData', 'StopTxnSampledData'):
                    item['value'] = ','.join(x for x in item['value'].split(',') if x != 'SoC')

        if not key:
            return call_result.GetConfiguration(
                configuration_key=configuraciones,
                unknown_key=[]
            )

        claves_solicitadas = set(key)

        configuraciones_encontradas = [
            configuracion
            for configuracion in configuraciones
            if configuracion["key"]
            in claves_solicitadas
        ]

        claves_encontradas = {
            configuracion["key"]
            for configuracion
            in configuraciones_encontradas
        }

        claves_desconocidas = [
            clave
            for clave in key
            if clave not in claves_encontradas
        ]

        return call_result.GetConfiguration(
            configuration_key=(
                configuraciones_encontradas
            ),
            unknown_key=claves_desconocidas
        )
