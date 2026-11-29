# Entradas portables de simulación

El paquete `distribucion/` permite repetir los ensayos en otro computador sin
las rutas personales del computador original. No contiene resultados ni credenciales.
Los CSV grandes se guardan con gzip, sin pérdida y sin Git LFS. Los demás archivos
se pueden consultar directamente en GitHub. Se conserva la resolución original.

## Restauración

Desde `simulador_ocpp/`, después de instalar Python y las dependencias:

```text
python ejecutar.py restaurar-datos
python ejecutar.py restaurar-datos --verificar
```

La primera orden verifica el paquete y restaura los archivos. La segunda verifica
las copias restauradas sin escribir. Si existen archivos distintos, se detiene y
los conserva. Para probar sin tocar la fuente activa local:

```text
python ejecutar.py restaurar-datos --destino datos/verificacion.local
python ejecutar.py restaurar-datos --destino datos/verificacion.local --verificar
```

Ese destino alternativo sirve para comprobar el paquete, no cambia el directorio
de trabajo de los ensayos. Los resultados nuevos siguen escribiéndose en
`resultados_integracion/` y no se suben a GitHub.

## Archivos que se restauran

| Archivo dentro de `datos/` | Función |
| --- | --- |
| `actual/referencia.csv` | Consumo histórico normalizado: 3.153.600 muestras cada 10 s del periodo local de 2019. Es la entrada histórica, no el consumo actual del edificio de la universidad. |
| `actual/consumo_simulado.csv` | Consumo sintético: 3.153.600 muestras cada 10 s trasladadas al periodo de 2021. Alimenta el medidor simulado. |
| `actual/perfil_40s.json` | Curva histórica por bloques de 15 min, interpolación y márgenes de subida residual por mes/hora para un horizonte de 40 s. Se conserva el perfil ya calculado. |
| `actual/escenario.json` | Cobertura temporal, zona horaria, desfase, parámetros y huellas de los CSV. Declara que el consumo sintético deriva de la referencia. |
| `actual/parametros_generacion.json` | Semilla, escala, variabilidad, retardo y eventos empleados al construir el escenario. |
| `actual/importacion.json` | Procedencia, columnas, unidades, muestreo y huecos detectados durante la importación. |
| `sesiones/trondheim_30dias/calendario_mensual.csv` | 205 conexiones admitidas, con idTag, usuario, entrada, salida, EVSE y conector. La necesidad energética se consulta en `configuracion/usuarios.csv`. |
| `sesiones/trondheim_30dias/calendario.json` | Periodo mensual y procedencia: 267 solicitudes adaptadas, 205 admitidas y 62 sin punto libre. Su infraestructura interna es una fotografía antigua de la generación; no configura el ensayo actual. |
| `sesiones/trondheim_30dias/exclusiones_fuente.json` | Registros descartados al leer la fuente original por fechas, duración o energía inválidas. Es distinto de las 62 solicitudes sin punto libre. |
| `sesiones/trondheim_30dias/LEEME.txt` | Descripción del calendario y de sus columnas. |
| `fuente_activa.json` | Selección portable del escenario congelado. Comprueba las huellas y evita intentar abrir una ruta de OneDrive. |

`distribucion/manifest.json` relaciona cada archivo comprimido con su destino,
su tamaño y su SHA-256 antes/después de comprimir. Los CSV, el perfil y el calendario
de conexiones conservan exactamente los bytes del original. Se adaptaron únicamente
metadatos de procedencia y selección para quitar las rutas absolutas; no se cambian
los valores, fechas o sesiones. No se rellenan los huecos existentes.

El calendario abarca desde `2021-11-01T04:00:00+00:00` hasta
`2021-12-01T04:00:00+00:00` (fin exclusivo): 720 horas. Contiene sesiones que cruzan
los extremos. El ámbito de evaluación del cumplimiento distingue esas sesiones de
las completas. Los husos horarios originales se conservan: no se convierten
silenciosamente a la hora actual de Chile.

## Repetir pruebas

Ensayo mensual combinado sin OCPP (259.200 ciclos virtuales; puede tardar):

```text
python ejecutar.py validar-mes --calendar datos/sesiones/trondheim_30dias/calendario_mensual.csv --algorithm inteligente --capacity 30
```

Los comparadores usan el mismo calendario con `--algorithm fifo_puro` o
`--algorithm ponderado_puro`. Para una comparación se deben mantener iguales las
entradas, las políticas y las configuraciones, y ejecutar cada método por separado.
El ensayo usa `configuracion/infraestructura.json`, `simulacion.json` y `usuarios.csv`
actuales, no la infraestructura antigua contenida en `calendario.json`.

Comprobar el plan nocturno sin conectarse a SteVe ni iniciar sesiones:

```text
python ejecutar.py ensayo-escalonado --plan configuracion/ensayo_nocturno_continuo.json --simulacion configuracion/simulacion_nocturna.json --validar-plan
```

Para ejecutar ese ensayo completo se necesitan SteVe operativo, credenciales,
equipos y usuarios registrados y los simuladores en ejecución. Restaurar datos no
crea la base de datos de SteVe ni inicia cargas. La base Trondheim original y su
mapa de identidades no se incluyen: se entrega el calendario ya preparado. La
orden mensual anterior no necesita esos archivos originales externos.

En un despliegue Docker, restaurar estos datos en el volumen de trabajo del
controlador antes de iniciar un ensayo con reserva. La configuración Docker
completa para Raspberry sigue pendiente de validación.
