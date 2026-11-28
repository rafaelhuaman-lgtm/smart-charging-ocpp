import json
import tempfile
import unittest
from pathlib import Path
from reloj_panel import execution_rows


class PanelClockTests(unittest.TestCase):
    def test_actual_timestamps_and_incremental_partial_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder/'ciclos.ndjson'
            first = dict(cycle=1, source_timestamp_utc='2021-11-01T12:00:00Z',
                         wall_utc='2026-11-18T13:56:23Z', status='CONTROLADO')
            second = dict(first, cycle=3, wall_utc='2026-11-18T13:56:35Z')
            path.write_text(json.dumps(first)+'\n'+json.dumps(second)[:20], encoding='utf-8')
            result = execution_rows(folder)
            self.assertEqual(result['cursor'], 1)
            self.assertEqual(result['rows'][0]['wall_utc'], first['wall_utc'])
            self.assertEqual(result['rows'][0]['source_timestamp_utc'], first['source_timestamp_utc'])
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(second)[20:]+'\n')
            result = execution_rows(folder, 1)
            self.assertEqual(result['cursor'], 2)
            self.assertEqual([r['cycle'] for r in result['rows']], [3])
            self.assertEqual(execution_rows(folder, 2)['rows'], [])
