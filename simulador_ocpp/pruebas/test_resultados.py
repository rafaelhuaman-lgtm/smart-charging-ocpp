import json
import tempfile
import unittest
import io
from contextlib import redirect_stdout
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
from resultados import RunResults, snapshot_inputs
from datos_control import iso
from datos_control import digest


def state(i):
    return dict(cycle=i, source_timestamp_utc=iso(i * 10), status='CONTROLADO',
                base_kw=5, measured_total_kw=10, reserve_kw=1, excess_kw=0,
                estimated_excess_before_command_kw=0, targets_kw={'A': 5},
                measurements={'A': {'session_energy_kwh': i/100}}, operations=[])


class ResultsTests(unittest.TestCase):
    def test_controller_end_to_end_keeps_two_runs_and_full_duration(self):
        import control_adaptativo as control
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root/'datos'; data.mkdir()
            ref = data/'referencia.csv'
            ref.write_text('timestamp_utc;p_installation_kw;quality\n'+iso(0)+';5;observada\n')
            current = data/'consumo_simulado.csv'
            current.write_text('timestamp_utc;p_installation_kw;quality\n'+''.join(
                f'{iso(10000+i*10)};5;synthetic\n' for i in range(620)))
            scenario = {'interval_s': 10, 'rows': 620, 'simulation_start': iso(10000),
                        'offset_s': 10000, 'claim': 'fixture sintetico de prueba'}
            (data/'escenario.json').write_text(json.dumps(scenario))
            (data/'perfil_40s.json').write_text('{}')
            reference = SimpleNamespace(interval_s=10, horizon=40, end=0,
                expected=lambda t: 5, error_rise=lambda t: 0,
                model={'source_sha256': digest(ref), 'first_timestamp': 0, 'method': 'fixture'})
            argv = ['control', '--backend', 'demo', '--samples', '620', '--pace-s', '0',
                    '--start', iso(10000), '--log-every', '1000', '--view-bins', '10',
                    '--scenario-name', 'prueba', '--run-label', 'dos ejecuciones']
            with patch.object(control, 'ROOT', root), \
                 patch.object(control, 'refresh_active', return_value=data), \
                 patch.object(control, 'load_reference', return_value=(reference, scenario)), \
                 patch('sys.argv', argv), redirect_stdout(io.StringIO()):
                control.main()
                control.main()
            runs = [p for p in (root/'resultados_integracion').iterdir() if (p/'config.json').exists()]
            self.assertEqual(len(runs), 2)
            for run in runs:
                v = json.loads((run/'vista.json').read_text(encoding='utf-8'))
                self.assertEqual(v['history'][0]['cycle'], 1)
                self.assertEqual(v['history'][-1]['cycle'], 620)
                self.assertEqual(len(json.loads((run/'ciclos.json').read_text())), 620)
                self.assertEqual(json.loads((run/'resumen.json').read_text())['unknown_total_cycles'], 0)
                self.assertIn('window.SAVED_RUN=', (run/'graficos.html').read_text(encoding='utf-8'))

    def test_full_record_overview_preserves_early_spike_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = RunResults(tmp, 2000, bins=10)
            for i in range(1, 2001):
                s = state(i)
                if i == 7:
                    s.update(measured_total_kw=100, excess_kw=70, status='EXCESO_OBSERVADO')
                if i == 120:
                    s.update(measured_total_kw=None, status='FALLO_SIN_CONFIRMACION')
                r.add(s)
            v = r.view(False)
            cycles = {s['cycle'] for s in v['history']}
            self.assertTrue({1, 7, 120, 2000}.issubset(cycles))
            self.assertLess(len(cycles), 200)
            self.assertEqual(r.stats['max_observed_excess_kw'], 70)
            self.assertEqual(r.stats['unknown_total_cycles'], 1)
            self.assertEqual(r.stats['fault_cycles'], 1)
            r.export_json()
            raw = json.loads((Path(tmp)/'ciclos.json').read_text())
            self.assertEqual(len(raw), 2000)
            self.assertEqual(raw[6]['measured_total_kw'], 100)

    def test_interrupted_run_keeps_every_completed_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = RunResults(tmp, 1000)
            for i in range(1, 4):
                r.add(state(i))
            raw = (Path(tmp)/'ciclos.ndjson').read_text().splitlines()
            self.assertEqual(len(raw), 3)
            r.export_json()
            self.assertEqual(len(json.loads((Path(tmp)/'ciclos.json').read_text())), 3)
            self.assertEqual(r.view(False)['history'][-1]['cycle'], 3)

    def test_input_copies_survive_reimport_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'source.csv'
            source.write_text('original')
            one = snapshot_inputs({'reference': source}, root/'results')
            self.assertEqual(one, snapshot_inputs({'reference': source}, root/'results'))
            source.write_text('changed')
            two = snapshot_inputs({'reference': source}, root/'results')
            self.assertNotEqual(one, two)
            self.assertEqual(len(list((root/'results'/'_entradas').glob('*.csv'))), 2)
            self.assertEqual((root/'results'/'run'/one['reference']['path']).resolve().read_text(), 'original')
