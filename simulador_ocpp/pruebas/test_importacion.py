import csv
import json
import tempfile
import unittest
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
import openpyxl
import importar_referencia as importer
from escenarios import DEFAULT
from referencia import load_reference
from reserva_adaptativa import ReservaAdaptativa


class Tests(unittest.TestCase):
    def workbook(self,path,step=10,values=None):
        book=openpyxl.Workbook();sheet=book.active;sheet.title='Consumo'
        sheet.append(['Fecha','Potencia (W)'])
        for i,p in enumerate(values or [1000,2000,3000,4000,5000,6000]):
            sheet.append([datetime(2025,1,1)+timedelta(seconds=i*step),p])
        book.save(path);book.close()

    def test_excel_dates_units_and_sort(self):
        with tempfile.TemporaryDirectory() as d:
            d=Path(d);self.workbook(d/'in.xlsx')
            info=importer.normalize_source(d/'in.xlsx',d/'out.csv',{'timezone':'UTC'})
            self.assertEqual(info['interval_s'],10)
            rows=list(csv.DictReader((d/'out.csv').open(),delimiter=';'))
            self.assertEqual(float(rows[0]['p_installation_kw']),1)
            self.assertEqual(len(rows),6)

    def test_ambiguous_column_and_energy_rejected(self):
        with self.assertRaisesRegex(ValueError,'power-columns'):
            importer.choose(['timestamp','Power A (kW)','Power B (kW)'])
        with self.assertRaisesRegex(ValueError,'ACTIVA'):
            importer.choose(['timestamp','Energy (kWh)'],power_columns=['Energy (kWh)'],unit='kW')
        with self.assertRaisesRegex(ValueError,'contradice'):
            importer.choose(['timestamp','Power W'],unit='kW')

    def test_timezone_and_dst_not_guessed(self):
        with self.assertRaisesRegex(ValueError,'timezone'): importer.parse_time('2025-01-01 00:00:00')
        with self.assertRaisesRegex(ValueError,'ambigua'): importer.parse_time('2025-11-02 01:30:00','America/New_York')

    def test_gaps_remain_missing_and_duplicate_dates_fail(self):
        with tempfile.TemporaryDirectory() as d:
            d=Path(d);source=d/'input.csv'
            source.write_text('timestamp_utc;power_kw\n2025-01-01T00:00:20Z;3\n2025-01-01T00:00:00Z;1\n2025-01-01T00:00:30Z;4\n')
            info=importer.normalize_source(source,d/'out.csv',{})
            self.assertEqual(info['interval_s'],10);self.assertEqual(info['missing'],1)
            source.write_text('timestamp_utc;power_kw\n2025-01-01T00:00:00Z;1\n2025-01-01T00:00:00Z;2\n')
            with self.assertRaisesRegex(ValueError,'duplicadas'): importer.normalize_source(source,d/'out.csv',{})

    def test_full_refresh_on_edit_and_failure_preserves_current(self):
        with tempfile.TemporaryDirectory() as d:
            d=Path(d);source=d/'input.xlsx';self.workbook(source)
            with patch.object(importer,'INPUTS',d/'data'):
                folder=importer.prepare(source,{'timezone':'UTC'},DEFAULT)
                before=json.loads((folder/'perfil_40s.json').read_text())
                self.workbook(source,values=[2000,3000,4000,5000,6000,7000])
                importer.refresh_active()
                after=json.loads((folder/'perfil_40s.json').read_text())
                self.assertNotEqual(before['source_sha256'],after['source_sha256'])
                self.assertGreater(after['profile'][0],before['profile'][0])
                saved=(folder/'escenario.json').read_bytes()
                source.write_bytes(b'not an Excel workbook')
                with self.assertRaises(Exception): importer.refresh_active()
                self.assertEqual((folder/'escenario.json').read_bytes(),saved)

    def test_coarse_excel_preserves_resolution_and_adjusts_horizon(self):
        with tempfile.TemporaryDirectory() as d:
            d=Path(d);source=d/'in.xlsx';self.workbook(source,step=900)
            with patch.object(importer,'INPUTS',d/'data'):
                folder=importer.prepare(source,{'timezone':'UTC'},DEFAULT)
                self.assertTrue((folder/'perfil_900s.json').exists())
                with self.assertRaisesRegex(ValueError,'Horizonte'): load_reference(folder,40)
                reference,manifest=load_reference(folder,900)
                self.assertEqual(manifest['rows'],6)
                reserve=ReservaAdaptativa(reference,recent_s=1800)
                t=manifest['offset_s']+reference.model['first_timestamp']
                state=reserve.update(t,2)
                state=reserve.update(t+900,3)
                self.assertEqual(state['recent_observed_s'],900)


if __name__=='__main__': unittest.main()
