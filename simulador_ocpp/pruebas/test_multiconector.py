"""Aislamiento de sesiones, limites compartidos y compatibilidad de infraestructura."""
import asyncio
import copy
import random
import time
import unittest
from pathlib import Path
from configuracion_evse import obtener_configuraciones_validacion
from asignacion_inteligente import allocate_intelligent, load_policy, load_users
from smc_core import allocate
from topologia import validate_targets, connector_key
from equipo_ocpp import EquipoOCPP
from backend_control import BackendSteVe
from datos_control import iso

SOURCE=Path(__file__).resolve().parents[1]/'configuracion/infraestructura_multiconector.json'


class MultiTests(unittest.TestCase):
    def setUp(self):
        self.configs=obtener_configuraciones_validacion(SOURCE)
        self.cfg={c['id']:c for c in self.configs}
        self.rows={k:dict(id_tag=c['demo_id_tag'],session_energy_kwh=0,session_age_s=50,soc_percent=None)
                   for k,c in self.cfg.items()}

    def test_default_preserves_four_original_connectors(self):
        cfg=obtener_configuraciones_validacion()
        self.assertEqual([c['id'] for c in cfg],['EVSE_01','EVSE_02','EVSE_03','EVSE_04'])
        self.assertTrue(all(c['connector_id']==1 for c in cfg))

    def test_intelligent_random_group_and_installation_limits(self):
        rng=random.Random(21)
        for i in range(500):
            budget=rng.uniform(0,35)
            for r in self.rows.values():r['session_energy_kwh']=rng.uniform(0,25)
            targets,detail=allocate_intelligent(self.cfg,self.rows,budget,load_policy(),load_users())
            validate_targets(self.cfg,targets)
            self.assertLessEqual(sum(targets.values()),budget+1e-8)
            for k,v in targets.items():self.assertTrue(v==0 or v>=self.cfg[k]['potencia_min_kw'])
        targets,_=allocate_intelligent(self.cfg,self.rows,40,load_policy(),load_users())
        self.assertAlmostEqual(sum(targets.values()),18,places=3)

    def test_shared_slots_exclude_only_positive_power(self):
        cfg=copy.deepcopy(self.cfg)
        for c in cfg.values():c['max_active_connectors']=1
        targets,detail=allocate_intelligent(cfg,self.rows,40,load_policy(),load_users())
        self.assertEqual(sum(v>0 for v in targets.values()),2)
        self.assertFalse(detail['all_minima_feasible'])
        validate_targets(cfg,targets)

    def test_baselines_obey_shared_cap(self):
        for name in ['fifo','uniforme','equidad']:
            p=allocate({k:c['potencia_max_kw'] for k,c in self.cfg.items()},30,name,configs=self.cfg)
            validate_targets(self.cfg,p)
            self.assertAlmostEqual(sum(p.values()),18,places=3)

    def equipment(self):
        e=EquipoOCPP('EVSE_01',None,self.configs[:2])
        for n,c in e.connectors.items():c.transaccion_activa=100+n
        return e

    @staticmethod
    def profile(tx,kw):
        return {'transaction_id':tx,'charging_profile_id':9,'charging_schedule':{
            'charging_rate_unit':'W','charging_schedule_period':[{'start_period':0,'limit':kw*1000}]}}

    def test_profile_routes_to_connector_and_rejects_crossed_session(self):
        e=self.equipment()
        async def check():
            self.assertEqual((await e.profile(2,self.profile(102,4))).status,'Accepted')
            self.assertEqual(e.connectors[1].potencia_asignada_kw,0)
            self.assertEqual(e.connectors[2].potencia_asignada_kw,4)
            self.assertEqual((await e.profile(2,self.profile(101,2))).status,'Rejected')
            self.assertEqual((await e.profile(3,self.profile(103,2))).status,'Rejected')
            self.assertEqual(e.connectors[2].potencia_asignada_kw,4)
        asyncio.run(check())

    def test_simulator_rejects_shared_overload_and_nonfinite(self):
        e=self.equipment()
        async def check():
            self.assertEqual((await e.profile(1,self.profile(101,7))).status,'Accepted')
            self.assertEqual((await e.profile(2,self.profile(102,5))).status,'Rejected')
            self.assertEqual((await e.profile(2,self.profile(102,4))).status,'Accepted')
            self.assertEqual((await e.profile(2,self.profile(102,float('nan')))).status,'Rejected')
        asyncio.run(check())

    def test_stop_only_affects_its_transaction_and_configuration_reports_two(self):
        e=self.equipment()
        async def check():
            result=await e.configuration(['NumberOfConnectors'])
            self.assertEqual(result.configuration_key[0]['value'],'2')
            self.assertEqual((await e.remote_start('SIM0001')).status,'Rejected')
            self.assertEqual((await e.remote_stop(999)).status,'Rejected')
            self.assertEqual((await e.remote_stop(102)).status,'Accepted')
            self.assertFalse(e.connectors[1].detencion_programada)
            self.assertTrue(e.connectors[2].detencion_programada)
            await e.shutdown()
        asyncio.run(check())

    def test_meter_identity_and_watchdog_are_per_connector(self):
        e=self.equipment();captured=[]
        async def capture(req):captured.append(req)
        for c in e.connectors.values():c.call=capture
        async def check():
            await e.profile(1,self.profile(101,3));await e.profile(2,self.profile(102,3))
            e.connectors[1].ultimo_perfil_monotonic=time.monotonic()-40
            for c in e.connectors.values():await c.enviar_meter_values()
            self.assertEqual([r.connector_id for r in captured],[1,2])
            self.assertEqual([r.transaction_id for r in captured],[101,102])
            self.assertEqual(e.connectors[1].potencia_real_kw(),0)
            self.assertGreater(e.connectors[2].potencia_real_kw(),0)
            await e.shutdown()
            self.assertTrue(all(c.potencia_asignada_kw==0 for c in e.connectors.values()))
        asyncio.run(check())

    def test_backend_accepts_two_sessions_same_station_and_rejects_duplicate_connector(self):
        b=BackendSteVe(self.configs,lambda x:None)
        tx=[dict(charge_box_id='EVSE_01',evse_id=str(n),transaction_pk=str(100+n),start_timestamp=iso(0)) for n in [1,2]]
        class Adapter:
            def transactions(self):return tx
        b.adapter=Adapter();b.read=lambda rows:rows
        self.assertEqual(set(b.snapshot()),{'EVSE_01','EVSE_01/C2'})
        tx[1]['evse_id']='1'
        with self.assertRaisesRegex(RuntimeError,'mismo conector'):b.snapshot()

    def test_backend_sends_connector_two_and_reduces_before_increase(self):
        b=BackendSteVe(self.configs,lambda x:None)
        b.cached={k:dict(charge_box_id='EVSE_01',evse_id=str(n),transaction_pk=str(100+n))
                  for n,k in [(1,'EVSE_01'),(2,'EVSE_01/C2')]}
        b.limit_bounds={'EVSE_01':('101',7),'EVSE_01/C2':('102',4)}
        sent=[]
        class Adapter:
            def set_limit(self,box,tx,kw,connector=1):sent.append((box,connector,kw));return {'status':'Accepted'}
        b.adapter=Adapter()
        targets={'EVSE_01/C2':7,'EVSE_01':4}
        b.read=lambda rows:{k:dict(power_kw=targets[k],timestamp_utc=iso(time.time())) for k in rows}
        b.apply(targets,{k:dict(power_kw=3) for k in targets})
        self.assertEqual(sent,[('EVSE_01',1,4),('EVSE_01',2,7)])
        with self.assertRaisesRegex(ValueError,'compartido'):
            b.apply({'EVSE_01':7,'EVSE_01/C2':7},{})

    def test_rounded_measurement_cannot_turn_permission_increase_into_reduction(self):
        b=BackendSteVe(self.configs,lambda x:None)
        b.cached={k:dict(charge_box_id='EVSE_02',evse_id=str(n),transaction_pk=str(200+n))
                  for n,k in [(1,'EVSE_02'),(2,'EVSE_02/C2')]}
        b.limit_bounds={'EVSE_02':('201',3.7098),'EVSE_02/C2':('202',3.2902)}
        sent=[]
        class Adapter:
            def set_limit(self,box,tx,kw,connector=1):sent.append(connector);return {'status':'Accepted'}
        b.adapter=Adapter()
        targets={'EVSE_02':3.7099,'EVSE_02/C2':3.2901}
        b.read=lambda rows:{k:dict(power_kw=targets[k],timestamp_utc=iso(time.time())) for k in rows}
        b.apply(targets,{'EVSE_02':dict(power_kw=3.710),'EVSE_02/C2':dict(power_kw=3.290)})
        self.assertEqual(sent,[2,1])
