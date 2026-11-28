"""Ensayo reproducible de aceptacion variable. Banco virtual; NO valida latencia OCPP."""
import json
from datetime import datetime, timezone
from datos_control import ROOT, iso, write_json
from resultados import RunResults
from exportar_graficos import guardar_graficos
from test_demanda import AcceptanceBackend, Reserve, CONFIG, USERS
from control_adaptativo import Controlador
from asignacion_inteligente import load_policy
from demanda_ev import load_demand_policy


def main():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    folder = ROOT/'resultados_integracion'/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_aceptacion')
    folder.mkdir(parents=True)
    scenario = 'Aceptacion variable EV; demanda base constante sintetica, sin OCPP'
    cfg = {'scenario_name': scenario, 'run_label': '3.6 kW -> 1.8 kW -> cero -> recuperacion 7 kW',
           'algorithm': 'inteligente', 'backend': 'demo', 'capacity': 16, 'base_kw': 5, 'reserve_kw': 1,
           'evse_configuration': CONFIG, 'user_registry': USERS, 'allocation_policy': load_policy(),
           'demand_policy': load_demand_policy(),
           'phases_s': [[0,120,3.6],[120,240,1.8],[240,360,0],[360,3600,7]],
           'claim': 'Banco virtual de telemetria sin SOC; cero representa pausa, no bateria llena demostrada.'}
    write_json(folder/'config.json',cfg)
    backend = AcceptanceBackend()
    manager = Controlador(backend,Reserve(),16,'inteligente',1,load_policy(),USERS)
    results = RunResults(folder,360)
    checkpoints = {}
    for i in range(360):
        elapsed = i*10
        backend.accepts['A'] = 3.6 if elapsed<120 else 1.8 if elapsed<240 else 0 if elapsed<360 else 7
        backend.advance(start+elapsed)
        state = manager.step(start+elapsed,5,cycle=i+1)
        state['data_provenance']=scenario
        state['interval_s']=10
        if state['status'].startswith('FALLO'):
            raise AssertionError(state['reason'])
        assert sum(state['targets_kw'].values()) <= 10 + 1e-8
        assert state['measured_ev_total_kw'] <= 10 + 1e-8
        results.add(state)
        if elapsed in (0,90,190,210,310,890,3590):
            checkpoints[str(elapsed)]={'targets_kw':state['targets_kw'],
                                      'measured_kw':{b:r['power_kw'] for b,r in state['measurements'].items()},
                                      'acceptance_caps':{b:r['estimated_acceptance_cap_kw'] for b,r in state['demand_tracking'].items()}}
    assert checkpoints['90']['targets_kw']['B'] > 6.2
    assert checkpoints['190']['targets_kw']['B'] > 8
    assert checkpoints['310']['targets_kw']['A'] == 0
    # Sondeos vigentes de 0.3 kW cada 300 s: observar recuperacion durante una hora virtual.
    assert checkpoints['3590']['targets_kw']['A'] > 3.6
    zero=backend.zero()
    results.export_json()
    write_json(folder/'cierre.json',zero)
    view=results.view(False,closure=zero,scenario_name=scenario,run_label=cfg['run_label'])
    write_json(folder/'vista.json',view)
    guardar_graficos(folder,view)
    write_json(folder/'resumen.json',dict(cycles=results.count,**results.stats,checkpoints=checkpoints,claim=cfg['claim']))
    # No desplazar ultimo.json de un posible ensayo SteVe activo.
    print(json.dumps({'folder':str(folder),'checkpoints':checkpoints},ensure_ascii=False))


if __name__=='__main__': main()
