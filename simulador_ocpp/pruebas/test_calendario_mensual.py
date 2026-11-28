import csv
import tempfile
import unittest
from pathlib import Path
from preparar_calendario_mensual import read_calendar
from validar_mes_trondheim import TrondheimBackend


class CalendarTests(unittest.TestCase):
    def load(self, **changes):
        row=dict(id_tag='SIM0001',usuario='Residente 1',entrada='2021-11-01T00:00:00+00:00',
                 salida='2021-11-01T01:00:00+00:00',evse='A',conector='1')
        row.update(changes)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'calendar.csv'
            with p.open('w',newline='',encoding='utf-8-sig') as f:
                w=csv.DictWriter(f,row.keys(),delimiter=';');w.writeheader();w.writerow(row)
            return read_calendar(p,{'SIM0001':{'name':'Residente 1'}},1635724800,1638403200,
                                 [dict(id='A',acceso={'tipo':'privado','propietario':'SIM0001'})])

    def test_explicit_point_and_no_future_information_to_controller(self):
        sessions=self.load()
        cfg=[dict(id=b,potencia_max_kw=7,acceso={'tipo':'privado','propietario':'SIM0001'}) for b in ['0','A']]
        b=TrondheimBackend(cfg,sessions);b.advance(sessions[0]['arrival'])
        self.assertTrue(b.outcomes[0]['admitted'])
        self.assertEqual(b.outcomes[0]['box'],'A')
        self.assertNotIn('departure',b.snapshot()['A'])

    def test_unknown_tag_point_name_and_naive_time_rejected(self):
        for changes in ({'id_tag':'UNKNOWN'},{'evse':'UNKNOWN'},{'conector':'2'},{'usuario':'Otro'},
                        {'entrada':'2021-11-01T00:00:00'},
                        {'salida':'2021-10-31T00:00:00+00:00'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):self.load(**changes)


if __name__=='__main__':unittest.main()
