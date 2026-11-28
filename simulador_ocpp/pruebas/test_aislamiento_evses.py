"""Una averia de transporte no debe derribar las otras estaciones."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import evses_validacion as simulador


class AislamientoEVSE(unittest.IsolatedAsyncioTestCase):
    async def test_fallo_se_registra_y_otro_equipo_sigue_vivo(self):
        healthy_started = asyncio.Event()
        healthy_finished = asyncio.Event()
        release = asyncio.Event()

        async def station(items):
            if items[0]['equipment_id'] == 'A':
                await healthy_started.wait()
                raise RuntimeError('fallo de transporte inyectado')
            healthy_started.set()
            try:
                await release.wait()
            finally:
                healthy_finished.set()

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(simulador, 'ROOT', root), patch.object(simulador, 'ejecutar_equipo', station):
                healthy = asyncio.create_task(simulador.supervisar_equipo([{'equipment_id': 'B'}]))
                try:
                    failed = await simulador.supervisar_equipo([{'equipment_id': 'A'}])
                    self.assertFalse(failed)
                    self.assertFalse(healthy.done())
                    self.assertFalse(healthy_finished.is_set())
                    record = json.loads((root/'registros/desconexiones_evses.ndjson').read_text(encoding='utf-8'))
                    self.assertEqual(record['equipment_id'], 'A')
                    self.assertIn('fallo de transporte inyectado', record['traceback'])
                    release.set()
                    self.assertTrue(await healthy)
                finally:
                    healthy.cancel()
                    await asyncio.gather(healthy, return_exceptions=True)

    async def test_cancelacion_del_operador_se_propaga(self):
        async def station(items):
            raise asyncio.CancelledError()
        with patch.object(simulador, 'ejecutar_equipo', station):
            with self.assertRaises(asyncio.CancelledError):
                await simulador.supervisar_equipo([{'equipment_id': 'A'}])
