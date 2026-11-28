import unittest,math,asyncio
from datetime import datetime,timezone,timedelta
from smc_core import allocate
from evse import EVSE
from configuracion_evse import obtener_configuraciones

class Tests(unittest.TestCase):
    def test_allocations_caps_and_budget(self):
        for alg in ['fifo','uniforme','equidad']:
            for budget in [0,.1,4,10,50]:
                p=allocate({'a':2,'b':7,'c':3.6},budget,alg,{'a':1,'b':5})
                self.assertLessEqual(sum(p.values()),budget+1e-8)
                self.assertTrue(all(0<=p[k]<=v for k,v in {'a':2,'b':7,'c':3.6}.items()))

    def test_meter_reports_assigned_power(self):
        e=EVSE('EVSE_01',None,obtener_configuraciones()[0]);e.transaccion_activa=1;e.potencia_asignada_kw=2
        captured=[]
        async def call(req):captured.append(req)
        e.call=call
        asyncio.run(e.enviar_meter_values())
        values=captured[0].meter_value[0]['sampled_value']
        self.assertEqual(next(x['value'] for x in values if x['measurand']=='Power.Active.Import'),'2000')

    def test_profile_wrong_connector_rejected(self):
        e=EVSE('EVSE_01',None,obtener_configuraciones()[0])
        response=asyncio.run(e.recibir_set_charging_profile(99,{}))
        self.assertEqual(response.status,'Rejected')

    def test_nonfinite_budget_rejected(self):
        for value in [float('nan'),float('inf'),-float('inf')]:
            with self.assertRaises(ValueError):allocate({'a':7},value)

    def test_profile_wrong_transaction_rejected(self):
        e=EVSE('EVSE_01',None,obtener_configuraciones()[0]);e.transaccion_activa=123
        response=asyncio.run(e.recibir_set_charging_profile(1,{'transaction_id':999}))
        self.assertEqual(response.status,'Rejected')

if __name__=='__main__': unittest.main()
