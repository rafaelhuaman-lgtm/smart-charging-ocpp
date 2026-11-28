import unittest
import csv
import tempfile
from pathlib import Path
from datos_control import iso
from comparar_reservas import score_annual
from reservas_experimentales import value, ExperimentalReserve
from reserva_adaptativa import ReservaAdaptativa


class Ref:
    end=-1;horizon=40;interval_s=10
    def expected(self,t):return 8+t*.01
    def error_rise(self,t):return 2


class Tests(unittest.TestCase):
    def test_future_scoring_and_right_censoring(self):
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder);source=folder/'input.csv'
            with source.open('w',newline='') as f:
                w=csv.writer(f,delimiter=';');w.writerow(['timestamp_utc','p_installation_kw','quality'])
                for i in range(186):w.writerow([iso(i*10),8 if i<182 else 13,'synthetic'])
            stats,counts=score_annual(Ref(),source,{'fija_1_5':1.5},30,folder)
            self.assertEqual(stats['fija_1_5']['n'],2)
            self.assertEqual(stats['fija_1_5']['uncovered_windows'],2)
            self.assertEqual(stats['fija_1_5']['uncovered_max'],3.5)
            self.assertEqual(counts['right_censored_windows'],4)

    def test_missing_future_window_is_not_counted_safe(self):
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder);source=folder/'input.csv'
            with source.open('w',newline='') as f:
                w=csv.writer(f,delimiter=';');w.writerow(['timestamp_utc','p_installation_kw','quality'])
                for i in range(186):w.writerow([iso(i*10),'' if i==184 else 8,'synthetic'])
            stats,counts=score_annual(Ref(),source,{'fija_1_5':1.5},30,folder)
            self.assertEqual(stats['fija_1_5']['n'],0)
            self.assertEqual(counts['windows_discarded_invalid'],4)

    def test_complete_identical_to_operational_model(self):
        a=ReservaAdaptativa(Ref());b=ExperimentalReserve(Ref(),'completa')
        for t in range(0,2000,10):
            x=a.update(t,8+(t%70)/10);y=b.update(t,8+(t%70)/10)
            self.assertEqual(x['reserve_kw'],y['reserve_kw'])

    def test_ablation_definitions(self):
        s=dict(minimum_kw=1,uncertainty_kw=.5,recent_rise_kw=3,
               forecast_peak_kw=16,recent_bias_kw=2,base_kw=10,
               historical_error_rise_kw=2,recent_error_rise_kw=4,
               expected_rise_kw=6,reserve_kw=12.5)
        self.assertEqual(value(s,'sin_historico'),3.5)
        self.assertEqual(value(s,'sin_reciente'),6.5)
        self.assertEqual(value(s,'fija_6',6),6)

    def test_no_historical_component_ignores_reference_values(self):
        class Different(Ref):
            def expected(self,t):return 100+t
            def error_rise(self,t):return 99
        a=ExperimentalReserve(Ref(),'sin_historico')
        b=ExperimentalReserve(Different(),'sin_historico')
        for t in range(0,2000,10):
            self.assertEqual(a.update(t,8+(t%70)/10)['reserve_kw'],
                             b.update(t,8+(t%70)/10)['reserve_kw'])
