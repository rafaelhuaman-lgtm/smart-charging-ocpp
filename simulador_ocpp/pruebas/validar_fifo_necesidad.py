"""Ensayo controlado de siete horas; no usa Trondheim ni transporte OCPP."""
from datetime import datetime, timezone
import math
from datos_control import ROOT, iso, write_json
from resultados import RunResults
from exportar_graficos import guardar_graficos
from backend_control import BackendDemo
from control_adaptativo import Controlador
from configuracion_evse import obtener_configuraciones_validacion
from asignacion_inteligente import load_policy, load_users

class Reserve:
    class reference:
        interval_s=10
        @staticmethod
        def expected(t):return 4
    def update(self,t,base):return {'reserve_kw':2}

class ScheduledBackend(BackendDemo):
    def snapshot(self):
        result=super().snapshot()
        elapsed=self.t-self.started
        for b in list(result):
            arrival,departure=SCHEDULE[b]
            if not arrival<=elapsed<departure:
                del result[b]
            else:
                result[b]['session_age_s']=elapsed-arrival
        return result
    def apply(self,targets,before):
        # Mantener claves de equipos para permitir llegadas posteriores.
        result=super().apply(targets,before)
        for b in self.configs:self.power.setdefault(b,0)
        return result

SCHEDULE={'EVSE_01':(0,10800),'EVSE_02':(600,25200),
          'EVSE_03':(1200,25200),'EVSE_04':(14400,25200)}

def main():
    start=datetime(2026,10,27,tzinfo=timezone.utc).timestamp()
    configs=obtener_configuraciones_validacion()
    policy=load_policy();users=load_users()
    folder=ROOT/'resultados_integracion'/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_fifo_necesidad')
    folder.mkdir(parents=True)
    name='FIFO de necesidad: llegadas escalonadas, cumplimiento y sobrantes'
    cfg=dict(scenario_name=name,algorithm='inteligente',backend='demo',capacity=14,
             allocation_policy=policy,user_registry=users,evse_configuration=configs,
             schedule_s=SCHEDULE,claim='Ensayo controlado sintÃ©tico de 7 horas, sin OCPP; no es ensayo mensual Trondheim.')
    write_json(folder/'config.json',cfg)
    backend=ScheduledBackend(configs,lambda e:None)
    controller=Controlador(backend,Reserve(),14,'inteligente',1,policy,users)
    results=RunResults(folder,2520)
    stages=set();checkpoints={}
    for i in range(2520):
        t=start+i*10;backend.advance(t)
        state=controller.step(t,4,cycle=i+1)
        state.update(interval_s=10,data_provenance=cfg['claim'])
        assert not state['status'].startswith('FALLO'),state.get('reason')
        assert sum(state['targets_kw'].values())<=8+1e-6
        for d in state.get('allocation',{}).get('sessions',{}).values():stages.add(d.get('allocation_stage'))
        results.add(state)
        if i*10 in (600,1830,4640,6930,14400):
            checkpoints[str(i*10)] = state['targets_kw']
    assert checkpoints['600']['EVSE_01']==7 and checkpoints['600']['EVSE_02']==1
    # Comprobar restricciones y minimos sin depender de instantes de cumplimiento antiguos.
    for targets in checkpoints.values():
        assert all(v == 0 or v >= 1 for v in targets.values())
        assert sum(targets.values()) <= 8 + 1e-6
    assert checkpoints['14400']['EVSE_04']==3.6
    assert {'required_fifo','weighted_surplus'}<=stages
    closure=backend.zero();results.export_json()
    write_json(folder/'cierre.json',closure)
    view=results.view(False,closure=closure,scenario_name=name)
    write_json(folder/'vista.json',view)
    write_json(folder/'resumen.json',dict(cycles=results.count,execution_error=None,checkpoints=checkpoints,**results.stats,claim=cfg['claim']))
    guardar_graficos(folder,view)
    write_json(ROOT/'resultados_integracion'/'ultimo.json',{'folder':folder.name})
    print(folder)

if __name__=='__main__':main()
