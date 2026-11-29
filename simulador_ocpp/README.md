# Smart Charging: código del proyecto y preparación de la Raspberry

Este directorio contiene el controlador, el panel y el laboratorio de simulación.
SteVe y la extensión Java de Smart Charging están en la raíz del repositorio y en
`src/`. Se conserva la licencia y la atribución del proyecto SteVe original.

## Qué se conserva en el repositorio

| Carpeta | Contenido |
| --- | --- |
| `controlador/` | Reparto, reserva, comprobación de órdenes, aislamiento, API y panel. |
| `interfaz/` | HTML y JavaScript del panel. |
| `configuracion/` | Políticas y ejemplos del banco simulado; no son parámetros aprobados para los equipos físicos. |
| `simuladores/` | Banco virtual para repetir las pruebas. No se debe arrancar para representar los cargadores físicos. |
| `pruebas/` | Verificaciones y herramientas de los ensayos. Se conservan para comprobar cambios. |

No se han eliminado módulos de reserva ni de simulación: el camino de capacidad
fija todavía importa parte de esos módulos. Quitarlos por no utilizarlos en una
prueba concreta rompería dependencias. Se separa su ejecución, no se borra su código.

## Qué permanece solo en el computador original

Git y el contexto de construcción Docker excluyen los registros, resultados de
integración, documentos de trabajo, respaldos, cachés y credenciales locales.
Los CSV de trabajo descomprimidos también se excluyen, pero sus copias portables,
el perfil histórico y el calendario mensual están ahora en `datos/distribucion/`.
Un clon contiene las entradas necesarias; no contiene resultados anteriores del panel.

Después de clonar, desde `simulador_ocpp/`, ejecutar:

```text
python ejecutar.py restaurar-datos
python ejecutar.py restaurar-datos --verificar
```

Se restauran 11 archivos (unos 448 MiB) desde un paquete de unos 63 MiB, sin acceso
a OneDrive ni descargas adicionales. Las huellas SHA-256 comprueban todos los datos.
No se sobrescriben entradas locales diferentes. En el computador original, donde
la fuente activa sigue apuntando a OneDrive, usar una carpeta nueva con `--destino`
si solo se desea verificar el paquete; no es necesario reemplazar sus entradas.
El modo de capacidad fija no necesita estos históricos.

La explicación de cada archivo y los comandos de ensayo están en
[datos/README.md](datos/README.md). La transición a hardware se describe en
[VALIDACION_FISICA.md](VALIDACION_FISICA.md).

Las exportaciones de código a `.txt` se retiraron de las carpetas activas y se
archivaron en `respaldos/copias_texto_*.zip`, con manifiesto y huellas SHA-256.
Los `.txt` de licencia, instrucciones y recursos originales de SteVe se conservan.

## Publicación en GitHub

1. Se puede utilizar un repositorio privado y clonar mediante una clave SSH
   autorizada. No es obligatorio hacerlo público para utilizar la Raspberry.
2. El remoto `origin` de esta copia apunta al repositorio propio
   `rafaelhuaman-lgtm/smart-charging-ocpp`. El remoto `upstream` conserva la referencia
   a `steve-community/steve`. Comprobar `git remote -v` antes de publicar y enviar
   los cambios del proyecto a `origin`.
3. Revisar `git status --short` y los archivos que se van a incluir. No subir
   `.secrets`, contraseñas SSH, bases de datos, registros ni información de personas.
   Un `.gitignore` no elimina secretos que ya se hayan guardado en el historial.
4. Conservar la licencia GPL y las atribuciones de SteVe. Las modificaciones Java
   del proyecto deben acompañar al código del controlador.
5. Para configuraciones reales locales, utilizar nombres como
   `infraestructura.local.json`; esos archivos están excluidos de Git y se deben
   transferir por un canal privado. El controlador de capacidad fija acepta
   `--infraestructura` para seleccionar el archivo.

Las credenciales de ejemplo que trae SteVe no son una configuración adecuada para
el servidor de la universidad. Las credenciales del nuevo servidor se provisionan
por separado; nunca se incorporan al repositorio.

## Estado real del despliegue Docker

El `docker-compose.yml` actual arranca MariaDB y SteVe. No arranca el controlador
Python ni el panel. El archivo local `docker-compose.override.yml` está excluido
porque depende de `.secrets/steve.env`. Su estructura pública se conserva en
`docker-compose.override.example.yml`; copiarla requiere provisionar el archivo de
credenciales. `SMC_API_BOOTSTRAP_SECRET` crea la cuenta de API `smc-controller` si
no existe; el cliente usa `STEVE_API_USER` y `STEVE_API_PASSWORD`. No son la cuenta
SSH de la Raspberry ni el usuario web administrador.

Antes de operar los EVSE físicos, falta completar y verificar con el ingeniero:

- Sistema operativo de 64 bits y compatibilidad ARM64 de imágenes y dependencias.
- Persistencia de MariaDB: el compose actual declara un volumen, pero no lo monta
  en el servicio `db`. No se debe usar como almacenamiento definitivo sin corregirlo.
- Contenedores o servicios del controlador y el panel, volúmenes de resultados,
  arranque, parada y recuperación. No iniciar cargas automáticamente al clonar.
- Red de los contenedores: `127.0.0.1` dentro de un contenedor no señala a otro.
  El adaptador actual exige HTTPS para destinos distintos de localhost. No se debe
  desactivar esa comprobación para resolver una dirección mal configurada.
- Acceso al panel: hoy escucha únicamente en `127.0.0.1`. Se puede planificar acceso
  mediante túnel SSH o proxy; publicar un puerto de Docker no cambia esa escucha.
- Potencia mínima y máxima, fases, unidades de perfiles, IDs y usuarios reales.
  Los mínimos de 1 kW y los nombres `EVSE_01` a `EVSE_04` son del laboratorio.
- Comportamiento ante caducidad de permisos y pérdida de comunicación. El watchdog
  programado en los EVSE simulados no existe automáticamente en el hardware real.
- Duración del modo de capacidad fija: actualmente usa `--samples` e intervalo
  (`360` muestras y `10` segundos por defecto). No es todavía un servicio indefinido.

La limpieza del repositorio no equivale a una validación en Raspberry ni a una
autorización de carga física. Primero se comprobarán conexión, telemetría y límites
con un solo equipo y una capacidad autorizada.

## Comprobaciones locales que no envían órdenes

Desde `simulador_ocpp/`:

```text
python ejecutar.py --help
python ejecutar.py capacidad-fija --help
python ejecutar.py panel --help
```

Estas órdenes muestran ayuda. No conectan EVSE simulados ni envían perfiles a
equipos reales. Los comandos `evses`, `ensayo-escalonado`, `preparar` y
`cambiar-vehiculo` pertenecen al laboratorio y no deben utilizarse como procedimiento
de puesta en marcha de los cargadores físicos.
