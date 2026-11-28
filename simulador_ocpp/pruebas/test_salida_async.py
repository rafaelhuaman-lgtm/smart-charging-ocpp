"""El registro lento/roto no debe bloquear una respuesta SetChargingProfile."""
import asyncio
import io
import threading
import time
import unittest
from evse import EVSE
from configuracion_evse import obtener_configuraciones_validacion
from salida_async import AsyncOutput, emit


class Tests(unittest.TestCase):
    def test_profile_and_watchdog_run_while_output_is_blocked(self):
        entered=threading.Event(); release=threading.Event()
        class SlowSink:
            def write(self, text):
                entered.set(); release.wait(timeout=2)
            def flush(self): pass
        async def scenario():
            cfg=obtener_configuraciones_validacion()[0]
            ev=EVSE(cfg['id'],None,cfg);ev.transaccion_activa=1
            ev.watchdog_s=.08
            ev.ultimo_perfil_monotonic=time.monotonic()
            response=await ev.recibir_set_charging_profile(1,{
                'transaction_id':1,'charging_profile_id':1,
                'charging_schedule':{'charging_rate_unit':'W',
                'charging_schedule_period':[{'start_period':0,'limit':4000}]}})
            self.assertEqual(response.status,'Accepted')
            self.assertEqual(ev.potencia_asignada_kw,4)
            watchdog=asyncio.create_task(ev.vigilar_ordenes())
            try:
                await asyncio.sleep(.15)
                self.assertEqual(ev.potencia_asignada_kw,0)
            finally:
                watchdog.cancel()
                await asyncio.gather(watchdog,return_exceptions=True)
        with AsyncOutput(SlowSink()) as output:
            emit('bloqueo controlado del escritor')
            self.assertTrue(entered.wait(timeout=1))
            try:
                began=time.monotonic()
                asyncio.run(scenario())
                self.assertLess(time.monotonic()-began,1)
                self.assertFalse(release.is_set())
            finally:
                release.set()

    def test_full_queue_drops_only_diagnostic_text_without_waiting(self):
        entered=threading.Event();release=threading.Event()
        class SlowSink:
            def write(self,text):entered.set();release.wait(timeout=2)
            def flush(self):pass
        with AsyncOutput(SlowSink(),capacity=2) as out:
            try:
                emit('first');self.assertTrue(entered.wait(timeout=1))
                for i in range(10):emit('mensaje',i)
                self.assertEqual(out.queue.qsize(),2)
                self.assertEqual(out.dropped,8)
            finally:release.set()

    def test_complete_lines_and_order_are_preserved(self):
        stream=io.StringIO()
        with AsyncOutput(stream) as out:
            emit('A',1);emit('B',2)
        self.assertEqual(stream.getvalue(),'A 1\nB 2\n')
        self.assertEqual(out.written,2)

    def test_broken_writer_does_not_raise_in_producer(self):
        class Broken:
            def write(self,text):raise OSError('disco no disponible')
            def flush(self):pass
        with AsyncOutput(Broken()) as out:emit('diagnostico')
        self.assertEqual(out.errors,1)


if __name__=='__main__':unittest.main()
