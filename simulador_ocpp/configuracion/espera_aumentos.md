# Espera temporal durante el aprendizaje de aceptacion

DemandTracker conserva las condiciones existentes: permiso comprobado, arranque,
estabilizacion y diferencia mayor que max(0,2 kW, 5 % del permiso).
Con dos observaciones validas inferiores al permiso se limita temporalmente el
techo usado por el reparto al permiso observado. No se modifica el techo aprendido.

El plazo es observation_s + settle_s (actualmente 30 segundos), contado desde la
activacion y sin renovarlo durante el mismo episodio. Termina al aprender, al
recuperarse el consumo, al invalidarse la evidencia o al vencer el plazo.
No bloquea reducciones ni interviene en un sondeo explicito. Los cambios se cargan
al reiniciar el controlador; no requieren reiniciar SteVe ni los simuladores.

La auditoria de ciclos incluye increase_hold_active, increase_hold_limit_kw,
increase_hold_remaining_s y allocation_cap_kw dentro de demand_tracking.
estimated_acceptance_cap_kw y learned_acceptance_cap_kw conservan su significado.

Validacion: pruebas de activacion, muestras duplicadas, aprendizaje, recuperacion,
plazo, perdida de validez, cambio de sesion, reduccion, sondeo y reparto con otro
conector. Falta comparar una nueva prueba SteVe con la anterior; estas pruebas
no demuestran una mejora cuantificada de energia ni latencia en el sistema real.
