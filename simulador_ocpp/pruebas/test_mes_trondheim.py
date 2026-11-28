import unittest
from validar_mes_trondheim import TrondheimBackend


class MonthlyTests(unittest.TestCase):
    def config(self):
        return [dict(id='A', potencia_max_kw=7,potencia_min_kw=1.4,
                     modelo_ev={'max_kw':3.6},acceso={'tipo':'compartido','residentes':['U','V']})]

    def session(self, sid='1', user='U', arrival=0, departure=100, target=.005):
        return dict(source_session=sid,id_tag=user,arrival=arrival,departure=departure,target_kwh=target)

    def test_energy_cap_and_occupied_until_departure_without_future_leak(self):
        b=TrondheimBackend(self.config(),[self.session(),self.session('2','V',20,90)])
        b.window_start=0
        b.advance(0)
        b.apply({'A':7},b.snapshot())
        self.assertEqual(b.snapshot()['A']['power_kw'],3.6)
        self.assertNotIn('departure',b.snapshot()['A'])
        self.assertNotIn('target_kwh',b.snapshot()['A'])
        self.assertIsNone(b.snapshot()['A']['soc_percent'])
        b.advance(10)
        self.assertAlmostEqual(b.snapshot()['A']['meter_kwh'],.005)
        self.assertEqual(b.snapshot()['A']['power_kw'],0)
        b.advance(20)
        self.assertEqual(b.outcomes[1]['reason'],'ocupado_sin_cola')
        b.advance(100)
        self.assertEqual(b.snapshot(),{})
        self.assertAlmostEqual(sum(s['month_energy'] for s in b.outcomes),.005)

    def test_departure_before_arrival_and_no_energy_outside_connection(self):
        b=TrondheimBackend(self.config(),[self.session(departure=15,target=10),self.session('2','V',20,40,10)])
        b.window_start=0;b.advance(0);b.apply({'A':7},b.snapshot())
        b.advance(20)
        self.assertAlmostEqual(b.outcomes[0]['energy'],3.6*15/3600)
        self.assertEqual(b.snapshot()['A']['transaction_id'],'TR_2')
        self.assertEqual(b.snapshot()['A']['power_kw'],0)

    def test_private_owner_gets_private_first_and_no_user_double_connection(self):
        configs=self.config()+[dict(id='P',potencia_max_kw=7,potencia_min_kw=1.4,
                                   acceso={'tipo':'privado','propietario':'U'})]
        b=TrondheimBackend(configs,[self.session(),self.session('2','U',10,90)])
        b.advance(0)
        self.assertEqual(set(b.active),{'P'})
        b.advance(10)
        self.assertEqual(b.outcomes[1]['reason'],'usuario_ya_conectado')

    def test_month_counter_excludes_warmup(self):
        b=TrondheimBackend(self.config(),[self.session(target=1)])
        b.window_start=20;b.advance(0);b.apply({'A':7},b.snapshot())
        b.advance(10);b.advance(20);b.advance(30)
        self.assertAlmostEqual(b.outcomes[0]['energy'],.03)
        self.assertAlmostEqual(b.outcomes[0]['month_energy'],.01)


if __name__=='__main__':unittest.main()
