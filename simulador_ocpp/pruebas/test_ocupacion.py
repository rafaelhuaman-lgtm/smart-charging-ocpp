import json
import tempfile
import unittest
from pathlib import Path
from ocupacion import load_occupancy


class OccupancyTests(unittest.TestCase):
    def fixture(self,p,sessions):
        cfg=dict(backend='demo',simulation_start='2021-11-01T00:00:00Z',
                 simulation_stop_exclusive='2021-11-02T00:00:00Z',
                 evse_configuration=[dict(id='A',equipment_id='A',connector_id=1)])
        (p/'config.json').write_text(json.dumps(cfg))
        (p/'sesiones.json').write_text(json.dumps(sessions))
        (p/'resumen.json').write_text(json.dumps(dict(execution_error=None)))

    def row(self,**extra):
        return dict(admitted=True,box='A',connected_at='2021-10-31T23:00:00Z',
                    closed_at='2021-11-01T02:00:00Z',id_tag='u',source_session='1',**extra)

    def test_clips_carry_in_excludes_rejected_and_ignores_energy(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p,[self.row(energy=0),dict(admitted=False)])
            v=load_occupancy(p)
            self.assertEqual(len(v['intervals']),1)
            self.assertEqual(v['intervals'][0]['start'],v['start'])
            self.assertEqual(v['intervals'][0]['end']-v['start'],7200)

    def test_no_data_is_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(load_occupancy(Path(d))['available'])

    def test_overlap_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p,[self.row(),self.row()])
            with self.assertRaisesRegex(ValueError,'Solapamiento'):load_occupancy(p)
