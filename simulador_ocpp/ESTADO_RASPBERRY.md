# Controlador de la Raspberry Pi · 21 de diciembre de 2026

Esta revisión recoge el código del banco basado en el commit a63b81d9. Para estudiar el sistema desde otro equipo, comenzar por los siguientes archivos.

| Pregunta | Archivos |
|---|---|
| ¿Cómo se calcula y distribuye la potencia? | `controlador/control_adaptativo.py`, `controlador/asignacion_inteligente.py` y `controlador/demanda_ev.py` |
| ¿Cuándo se renueva una consigna y cómo se comprueba con MeterValues? | `controlador/supervision_reserva.py`, `controlador/confirmacion_continua.py` y `configuracion/supervision.json` |
| ¿Qué ocurre al perder el enlace o la alimentación? | `controlador/aislamiento_control.py`, `controlador/progreso_corte.py` y `controlador/retorno_banco.py` |
| ¿Qué parte de la potencia total es estimada? | `controlador/registro_instalacion.py` e `interfaz/consumo_panel.js` |
| ¿Cómo se envía el límite OCPP? | `controlador/steve_api.py` y [SmartChargingService.java](../src/main/java/de/rwth/idsg/steve/service/SmartChargingService.java) |

## Estado del respaldo

La ruta automática de SteVe genera un TxProfile relativo de un período en W. La renovación de un límite existente y la programación de un segundo período son funciones distintas. El ensayo manual con un perfil absoluto de 4.000 W desde el inicio y 0 W desde el segundo 180 es una propuesta en evaluación. Falta verificar la sustitución del inicio, la ejecución sin WebSocket y el retorno. Una respuesta Accepted por sí sola no acredita la entrega de potencia. Contrastar UTC, transactionId y límites efectivos antes de interpretar los datos.

## Pruebas locales sin conexión al banco

Desde `simulador_ocpp` en Linux, con el entorno Python del proyecto activo, ejecutar

```sh
PYTHONPATH=controlador:pruebas python3 -m unittest test_aprendizaje test_enlace16 test_progreso_corte test_retorno_fifo test_total_visual
```

El guion `pruebas/banco_retorno.py` opera sobre sesiones de emulación y debe reservarse para un banco libre. Esta actualización conserva el firmware que ya estaba en GitHub. La configuración privada de usuarios, las credenciales, los guiones locales y los registros de la Raspberry quedan fuera de la publicación.
