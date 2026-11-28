"""Ensayo OCPP con pausas INYECTADAS. Requiere EVSE ficticios y sesiones preparadas.

No usar con hardware. No modifica timeouts ni configura pausas en uso normal.
"""
from pathlib import Path
import json
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'controlador'),str(ROOT/'simuladores')]
from backend_control import BackendSteVe
from control_adaptativo import main

snapshot_original=BackendSteVe.snapshot
apply_original=BackendSteVe.apply
calls={'snapshot':0,'apply':0}

def slow_snapshot(self):
    calls['snapshot']+=1
    if calls['snapshot']==1:
        print('PAUSA INYECTADA: 12 s consultando; el receptor debe seguir publicando.',flush=True)
        time.sleep(12)
    return snapshot_original(self)

def slow_apply(self,targets,before):
    calls['apply']+=1
    if calls['apply']==4:
        print('PAUSA INYECTADA: 16 s antes de aplicar; la decision debe vencer.',flush=True)
        time.sleep(16)
    return apply_original(self,targets,before)

if __name__=='__main__':
    BackendSteVe.snapshot=slow_snapshot
    BackendSteVe.apply=slow_apply
    sys.argv=[sys.argv[0],'--backend','steve','--samples','6','--capacity','30',
              '--scenario-name','Retrasos_inyectados','--run-label','12s_consulta_16s_decision']
    try:
        main()
        folder=ROOT/'resultados_integracion'/json.loads((ROOT/'resultados_integracion/ultimo.json').read_text())['folder']
        states=[json.loads(line) for line in (folder/'ciclos.ndjson').read_text().splitlines()]
        checks={
            'latest_sample_after_slow_query':states[0].get('source_sequence',0)>=2,
            'history_kept':states[0].get('skipped_control_samples',0)>=1,
            'expired_decision_zero':any(s['status']=='FALLO_CARGA_CERO' and 'vencida' in s['reason'] for s in states),
            'end_zero':json.loads((folder/'cierre.json').read_text())['confirmed'],
        }
        (folder/'validacion_retrasos.json').write_text(json.dumps({
            'injections':{'first_snapshot_s':12,'fourth_apply_s':16},'checks':checks,
            'passed':all(checks.values())},indent=2),encoding='utf-8')
        if not all(checks.values()):
            raise RuntimeError('Ensayo de retrasos no cumple todas las comprobaciones: '+str(checks))
    finally:
        BackendSteVe.snapshot=snapshot_original
        BackendSteVe.apply=apply_original
