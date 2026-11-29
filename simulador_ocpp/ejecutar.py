"""Entrada unica del laboratorio Smart Charging."""
from pathlib import Path
import runpy
import sys
ROOT=Path(__file__).resolve().parent
COMMANDS={
 'restaurar-datos': ('controlador/restaurar_datos.py','Restaurar o verificar las entradas incluidas en GitHub'),
 'cambiar-vehiculo': ('pruebas/cambiar_vehiculo.py','Cerrar solo un conector y preparar otro usuario con bateria nueva'),
 'capacidad-fija': ('controlador/control_capacidad_fija.py','Repartir kW exclusivos EV, sin medidor base ni reserva'),
 'validar-criterios-reserva': ('pruebas/validar_criterios_reserva.py','Escenario explicativo de los tres candidatos de reserva'),
 'calendario-mensual': ('pruebas/preparar_calendario_mensual.py','Preparar calendario Trondheim con usuarios, estancias y ocupacion prevista'),
 'validar-fifo': ('pruebas/validar_fifo_necesidad.py','Siete horas virtuales: prioridad por necesidad y llegada'),
 'ensayo-escalonado': ('pruebas/ensayo_escalonado.py','Ensayo SteVe con --plan, entradas escalonadas y cierre automatico'),
 'barrido': ('pruebas/barrido_capacidad_semillas.py','81 casos virtuales: capacidades, semillas, periodos y reservas'),
 'comparar-reservas': ('pruebas/comparar_reservas.py','Comparar reserva fija, completa y ablaciones: anual + Trondheim, sin OCPP'),
 'referencia': ('controlador/grafico_referencia.py','Generar grafico completo de la referencia historica'),
 'auditar-continuidad': ('pruebas/auditar_continuidad.py','Revisar limites, degradacion y tiempos de un ensayo guardado'),
 'validar-mes': ('pruebas/validar_mes_trondheim.py','Reproducir 30 dias Trondheim con reloj virtual, sin OCPP'),
 'importar': ('controlador/importar_referencia.py','Importar Excel/CSV y reconstruir escenario y perfil'),
 'evses': ('simuladores/evses_validacion.py','Conectar equipos y conectores configurados'),
 'preparar': ('pruebas/preparar_prueba_ocpp.py','Iniciar sesiones ficticias'),
 'control': ('controlador/control_adaptativo.py','Gestionar carga con la referencia activa'),
 'panel': ('controlador/panel_operador.py','Abrir servidor del panel en puerto 8092'),
 'cerrar': ('pruebas/cerrar_prueba.py','Cerrar sesiones ficticias'),
 'evaluar': ('pruebas/evaluar_reserva.py','Evaluar la reserva sobre el escenario activo'),
 'tests': ('pruebas/ejecutar_tests.py','Ejecutar todas las pruebas vigentes'),
 'watchdog': ('pruebas/validar_watchdog.py','Validar caducidad local de las ordenes'),
 'validar-api': ('pruebas/validar_api.py','Comprobar contrato JSON y permisos de SteVe'),
 'validar-redistribucion': ('pruebas/validar_redistribucion.py','Comprobar aceptacion EV variable en banco virtual y generar graficos'),
}
def main():
 if len(sys.argv)==1 or sys.argv[1] in ('-h','--help'):
  print('Uso: python ejecutar.py ACCION [opciones]\n')
  for name,(_,description) in COMMANDS.items(): print(f'{name:12} {description}')
  return
 action=sys.argv[1]
 if action not in COMMANDS: raise SystemExit('Accion desconocida. Usa python ejecutar.py --help')
 sys.path[:0]=[str(ROOT/d) for d in ('controlador','simuladores','pruebas')]
 target=ROOT/COMMANDS[action][0]
 sys.argv=[str(target),*sys.argv[2:]]
 runpy.run_path(str(target),run_name='__main__')
if __name__=='__main__': main()
