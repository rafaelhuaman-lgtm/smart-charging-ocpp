# Adaptación del banco virtual a EVSE físicos

La primera validación utilizará un presupuesto fijo de potencia autorizado para
recarga. Los datos históricos ahora incluidos son entradas experimentales; no
describen el consumo real de la instalación universitaria.

## Recorrido que se mantiene

El controlador calcula los objetivos; el backend gestiona órdenes y comprobación;
`steve_api.py` accede a la extensión REST. `SmartChargingController.java` recibe la
solicitud y `SmartChargingService.java` construye el perfil OCPP y utiliza SteVe
para enviarlo. Las sesiones y mediciones reales vuelven por SteVe y su API.
El panel y los registros pueden conservarse, identificando siempre el origen de
las mediciones y el modo del ensayo.

## Preparación por etapas

| Etapa | Qué se debe adaptar o comprobar |
| --- | --- |
| 1. Raspberry y Docker | ARM64, memoria/almacenamiento, reloj sincronizado, persistencia de MariaDB y resultados, arranque de SteVe/controlador/panel y acceso por red. El compose actual no despliega todos esos servicios. |
| 2. Registro de equipos | Identificadores OCPP, conectores y dirección de SteVe en cada EVSE. Confirmar BootNotification, estados y mediciones. No arrancar `ejecutar.py evses` para representar equipos físicos. |
| 3. Infraestructura real | Crear `configuracion/infraestructura.local.json` con IDs, máximos, mínimos y acceso verificados. Los 21/7 kW planteados deben confirmarse en placa/configuración. No trasladar automáticamente el mínimo simulado de 1 kW. |
| 4. Restricciones eléctricas | Obtener una capacidad autorizada y revisar límites por fase. El reparto actual de kW agregados no implementa por sí solo un balance trifásico. Será necesaria una extensión si esa restricción resulta limitante. |
| 5. Perfil aceptado | La extensión Java actual solicita límites en W con TxProfile. Verificar soporte, resolución, fases y límites. Si el equipo exige A, adaptar explícitamente la conversión y el contrato; no cambiar solo la etiqueta de la unidad. |
| 6. Usuarios y sesiones | Registrar idTag en SteVe y en el registro del controlador. Probar inicio remoto o tarjeta, StartTransaction, cierre y contador final. No utilizar comandos de cambio de batería/SOC del simulador en hardware. |
| 7. Telemetría | Verificar Power.Active.Import y Energy.Active.Import.Register, unidades, total/fases, timestamps, frecuencia y continuidad del contador. Revisar `steve_api.py`, `backend_control.py`, `confirmacion_continua.py` y `consumo_medido.py` según lo que reporte el fabricante. |
| 8. Comprobación y aprendizaje | Conservar la separación entre respuesta Accepted, comprobación de lecturas y aprendizaje. Ajustar antigüedad admisible, arranque, estabilización y sondeos con tiempos medidos del equipo real. Cuatro lecturas cada 30 s no tienen la latencia de cuatro lecturas cada 5 s. |
| 9. Continuidad | Probar pérdida/recuperación de comunicación y reducción local. El watchdog de 35 s solo está implementado en el simulador; verificar la alternativa del fabricante o perfiles temporales con respaldo probado antes de confiar en ella. |
| 10. Reserva posterior | Incorporar entrada base real o sintética explícita, referencia apropiada y reloj coherente. Si la base es sintética, es un ensayo híbrido, no una medición real del edificio. Mantener un límite real autorizado independiente del escenario sintético. |

El archivo `control_capacidad_fija.py` ya puede utilizar el backend SteVe sin
necesitar batería ficticia ni consumo base. Sin embargo, actualmente utiliza un
número finito de muestras. Para operación continua habrá que definir el ciclo de
vida del servicio, la parada controlada y la recuperación; no basta con un reinicio
automático de Docker.

## Qué deja de ser una entrada física

El calendario de Trondheim no debe crear sesiones ficticias encima de vehículos
reales. Las entradas y salidas se observan mediante las transacciones y estados.
Los SOC, capacidades de batería y curvas de aceptación de `simulacion*.json` son
exclusivos del simulador. El controlador seguirá usando consumo medido, energía
entregada y la necesidad declarada del usuario, sin inferir SOC como dato disponible.

Primero se probará un equipo con un límite conservador, inicio, cambio de límite,
medición y cierre. Después se incorporarán varios equipos para verificar el reparto.
Los ajustes físicos dependen del modelo y firmware: esta guía no afirma que los
cargadores ya sean compatibles ni modifica su configuración.
