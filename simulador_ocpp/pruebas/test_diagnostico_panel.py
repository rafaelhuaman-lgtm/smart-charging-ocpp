import json
import tempfile
import unittest
from pathlib import Path
from diagnostico_panel import tail_rows, diagnostics
from supervision_reserva import SupervisionReserva

class DiagnosticsTests(unittest.TestCase):
    def test_renewal_does_not_label_pending_order_as_superseded(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            (p/'vista.json').write_text('{"running":true}')
            events=[dict(event='respuesta',box='A',sent_at='2026-01-01T00:00:00+00:00',status='Accepted'),
                    dict(event='respuesta',box='A',sent_at='2026-01-01T00:00:20+00:00',status='Accepted',
                         confirmation_mode='renewal_preserves_existing_evidence')]
            (p/'operaciones.ndjson').write_text('\n'.join(json.dumps(e) for e in events))
            orders=diagnostics(p)['orders']
            self.assertEqual(orders[0]['status'],'Accepted')
            self.assertTrue(orders[1]['preserves_evidence'])

    def test_first_post_order_reading_is_not_confused_with_first_valid(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);(p/'vista.json').write_text('{"running":true}')
            events=[dict(event='evidencia_perfil',box='A',sent_at='2026-01-01T00:00:00+00:00',
                         sample_utc='2026-01-01T00:00:05+00:00',measured_kw=7,consecutive=0,sample_delay_s=5),
                    dict(event='evidencia_perfil',box='A',sent_at='2026-01-01T00:00:00+00:00',
                         sample_utc='2026-01-01T00:00:10+00:00',measured_kw=3,consecutive=1,sample_delay_s=10)]
            (p/'operaciones.ndjson').write_text('\n'.join(json.dumps(e) for e in events))
            order=diagnostics(p)['orders'][0]
            self.assertEqual(order['first_reading_kw'],7)
            self.assertEqual(order['first_sample_s'],10)

    def test_partial_tail_is_not_a_measurement(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'tail.ndjson'
            p.write_text('{"cycle":1}\n{"cycle":2}\n{"cycle":',encoding='utf-8')
            self.assertEqual(tail_rows(p),[{'cycle':1},{'cycle':2}])

    def test_fourth_reading_does_not_invent_verification(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            (p/'vista.json').write_text('{"running":true}')
            event=dict(event='evidencia_perfil',box='A',sent_at='2026-01-01T00:00:00+00:00',
                       consecutive=4,sample_delay_s=18,target_kw=3)
            (p/'operaciones.ndjson').write_text(json.dumps(event)+'\n')
            order=diagnostics(p)['orders'][0]
            self.assertEqual(order['fourth_sample_s'],18)
            self.assertNotIn('observed_s',order)

    def test_supervisor_start_refreshes_initial_heartbeat(self):
        now=[0.0]
        supervisor=SupervisionReserva(None,clock=lambda:now[0])
        now[0]=100.0
        supervisor.start()
        try:self.assertEqual(supervisor.heartbeat,100.0)
        finally:supervisor.close()
