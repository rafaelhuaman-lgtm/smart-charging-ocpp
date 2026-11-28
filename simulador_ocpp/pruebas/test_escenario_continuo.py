import unittest
import tempfile
from itertools import islice
from types import SimpleNamespace
from escenario_continuo import parse_duration, repetir_tramo, ReferenciaRepetida
from resultados import RunResults
from test_resultados import state

class ContinuousTests(unittest.TestCase):
    def test_duration(self):
        self.assertIsNone(parse_duration(None))
        self.assertEqual(parse_duration(10800),10800)
        for bad in [0,-1,65,float('nan'),float('inf')]:
            with self.assertRaises(ValueError): parse_duration(bad)

    def test_replay_preserves_missing_and_increasing_clock(self):
        source=[dict(t=100+i*10,p=None if i==1 else i,quality='missing' if i==1 else 'synthetic') for i in range(3)]
        out=list(islice(repetir_tramo(source,100,30,10),7))
        self.assertEqual([r['t'] for r in out],list(range(100,170,10)))
        self.assertIsNone(out[4]['p'])
        self.assertEqual(out[6]['replay_iteration'],2)
        self.assertEqual(out[6]['replay_original_timestamp'],100)

    def test_incomplete_source_fails_before_publication(self):
        with self.assertRaises(ValueError): next(repetir_tramo([dict(t=100,p=1)],100,30,10))

    def test_reference_wraps_forecast_and_keeps_warmup(self):
        ref=ReferenciaRepetida(SimpleNamespace(end=0,horizon=40,interval_s=10,expected=lambda t:t,error_rise=lambda t:t),100,30)
        self.assertEqual(ref.expected(90),90)
        self.assertEqual(ref.expected(130),100)
        self.assertEqual(ref.error_rise(160),100)

    def test_unlimited_record_and_bounded_chart(self):
        with tempfile.TemporaryDirectory() as folder:
            result=RunResults(folder,None,2)
            for i in range(1,50): result.add(state(i))
            self.assertEqual(result.count,49)
            self.assertLessEqual(len(result.buckets),2)
            self.assertEqual(result.view(True)['history_info']['mode'],'ventana_movil')
            from pathlib import Path
            self.assertEqual(len((Path(folder)/'ciclos.ndjson').read_text().splitlines()),49)

if __name__=='__main__': unittest.main()
